#!/usr/bin/env bash
# 定时拉取远程 main 并重启服务；由 cron 每分钟调用一次。
# 只做快进合并，语法检查不过会自动回滚，保证线上永远跑的是能启动的代码。
set -u

REPO="${DG_REPO:-/home/user/draw_guess}"
PORT="${DG_PORT:-8760}"
LOG="${DG_DEPLOY_LOG:-/tmp/draw_guess_deploy.log}"
LOCK="${DG_DEPLOY_LOCK:-/tmp/draw_guess_update.lock}"
FAILED="${DG_DEPLOY_FAILED:-/tmp/draw_guess_failed_commit}"
SKIP="${DG_DEPLOY_SKIP:-/tmp/draw_guess_skip_state}"
BRANCH="main"

log() { printf '[%s] %s\n' "$(date '+%F %T')" "$*" >>"$LOG"; }

# cron 里没有终端：禁止 git 交互式索要凭据，并给网络操作加超时，避免卡死占用锁
export GIT_TERMINAL_PROMPT=0
export GIT_ASKPASS=/bin/true
export LC_ALL=C.UTF-8

exec 9>"$LOCK"
flock -n 9 || exit 0

cd "$REPO" 2>/dev/null || { log "仓库目录不存在：$REPO"; exit 1; }

# 网络不稳时不要死等：连续 20 秒速度低于 1KB/s 就断开，整体最多 45 秒
GIT_NET=(-c http.lowSpeedLimit=1000 -c http.lowSpeedTime=20)

if ! timeout 45 git "${GIT_NET[@]}" fetch --quiet origin "$BRANCH" 2>>"$LOG"; then
  log "git fetch 失败或超时，跳过本次"
  exit 0
fi

LOCAL=$(git rev-parse HEAD)
REMOTE=$(git rev-parse "origin/$BRANCH")
[ "$LOCAL" = "$REMOTE" ] && exit 0

# 同一个坏提交只尝试并回滚一次，避免每分钟重复拉取
if [ "$REMOTE" = "$(cat "$FAILED" 2>/dev/null)" ]; then
  exit 0
fi

log "发现新提交 $LOCAL -> $REMOTE"
git log --oneline "$LOCAL..$REMOTE" 2>/dev/null | sed 's/^/    提交 /' >>"$LOG"

# 本地有未推送提交或历史分叉时不能快进，直接跳过（同一状态只提醒一次）
if ! git merge-base --is-ancestor "$LOCAL" "origin/$BRANCH"; then
  state="$LOCAL:$REMOTE"
  if [ "$(cat "$SKIP" 2>/dev/null)" != "$state" ]; then
    log "本地有未推送提交或历史分叉，暂不自动更新（先 git push 或 git pull --rebase 处理）"
    echo "$state" >"$SKIP"
  fi
  exit 0
fi
rm -f "$SKIP"

if ! git merge --ff-only --quiet "origin/$BRANCH" >>"$LOG" 2>&1; then
  log "无法快进合并（本地有未提交改动或历史冲突），已跳过，请手动处理"
  exit 1
fi

# 语法检查：失败则回滚，避免坏代码把线上服务打挂
if ! python3 -B -c 'import ast
for f in ("server.py", "ddz.py", "ddz_ai.py"):
    ast.parse(open(f, encoding="utf-8").read(), f)' 2>>"$LOG"; then
  log "语法检查失败，回滚到 $LOCAL（该提交已记录，修复后会自动重试）"
  git reset --hard --quiet "$LOCAL"
  echo "$REMOTE" >"$FAILED"
  exit 1
fi
rm -f "$FAILED"

PID=$(pgrep -f "server.py $PORT" | head -1)
if [ -n "${PID:-}" ]; then
  kill "$PID" 2>/dev/null
  for _ in $(seq 1 50); do kill -0 "$PID" 2>/dev/null || break; sleep 0.1; done
fi
# 9>&- 必须加上：否则新服务会继承锁文件描述符，导致之后的自动更新永远被 flock 挡掉
setsid nohup python3 -B "$REPO/server.py" "$PORT" > /tmp/draw_guess.log 2>&1 </dev/null 9>&- &
NEWPID=$!
sleep 1.5

if ! kill -0 "$NEWPID" 2>/dev/null; then
  log "新进程启动失败（可能是端口 $PORT 被占用），请查看 /tmp/draw_guess.log"
elif curl -fsS -o /dev/null --max-time 5 "http://127.0.0.1:$PORT/login"; then
  log "更新完成，服务已重启：$(git rev-parse --short HEAD) $(git log -1 --pretty=%s)"
else
  log "服务重启后健康检查失败，请查看 /tmp/draw_guess.log"
fi
