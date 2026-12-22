# snap-for-xqzn

局域网小游戏站点：你画我猜 + 三人斗地主。纯 Python 标准库实现，无第三方依赖。

## 运行

```bash
python3 -B server.py 8760
```

浏览器打开 `http://<本机内网IP>:8760/`。

## 目录

| 文件 | 作用 |
| --- | --- |
| `server.py` | HTTP 服务、页面路由、全部接口（你画我猜 + 斗地主 + 登录） |
| `ddz.py` | 斗地主规则引擎，纯逻辑不碰网络 |
| `ddz_ai.py` | 大模型电脑：提示词、接口调用、候选动作编号解析 |
| `index.html` | 首页游戏选择 |
| `draw.html` / `words.txt` | 你画我猜页面与词库 |
| `ddz.html` | 斗地主页面（含大模型设置面板） |
| `login.html` | 身份认证页 |
| `update.sh` | 自动拉取远程更新并重启服务（cron 每分钟调用） |

## 本地配置（不入库）

- `ddz_ai.json`：大模型配置，复制 `ddz_ai.example.json` 后填 URL / Key / 模型名。留空即普通电脑。
- `auth_secret`：登录签名密钥，首次启动自动生成，权限 600。删掉会让所有人重新登录。

这两个文件已写入 `.gitignore`，**不要提交**。

## 自动更新

`update.sh` 逻辑：`git fetch` → 比较 `HEAD` 与 `origin/main` → 有差异就快进合并 → 语法检查 → 重启 8760。

- 语法检查不通过会自动 `git reset --hard` 回滚，线上继续跑旧版本，同一个坏提交只尝试一次
- 本地有未提交改动或未推送提交时跳过，不会覆盖你的工作
- 日志：`/tmp/draw_guess_deploy.log`，服务输出：`/tmp/draw_guess.log`

安装定时任务：

```bash
(crontab -l; echo '* * * * * /home/user/draw_guess/update.sh >/dev/null 2>&1') | crontab -
```

## 协作流程

```bash
git clone https://github.com/lllwwwsssgithhub/snap-for-xqzn.git
cd snap-for-xqzn
git checkout -b feat/你的功能        # 每次改动开一个分支
# 改代码、本地跑起来测试
git add -A && git commit -m "做了什么、为什么"
git pull --rebase origin main        # 提交前先跟上主分支
git push origin feat/你的功能        # 推自己的分支
```

然后在 GitHub 上提 Pull Request，由仓库管理员审核合并。直接推 `main` 也可以，但多人协同容易冲突，推荐 PR。

查看别人改了什么：

```bash
git log --oneline --stat -10         # 最近 10 次提交及改了哪些文件
git log -p -1                        # 看某次提交的具体改动
git shortlog -sn                     # 每个人提交了多少次
git blame server.py                  # 某行代码是谁写的
```

## 身份认证

访问站点需先从名单中选择身份（周飞飞、李汶昇、郑淦玮、陈明康、唐舒畅），后端签发 30 天有效的签名 Cookie，未登录时页面跳转登录页、接口返回 401。名单在 `server.py` 的 `ALLOWED_USERS` 中调整。
