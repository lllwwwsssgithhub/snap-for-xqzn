# -*- coding: utf-8 -*-
"""斗地主 AI 电脑：配置文件读写、提示词构造、调用 OpenAI 兼容接口并解析动作。"""
import json
import os
import re
import threading
import urllib.error
import urllib.request

import ddz

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.environ.get("DDZ_AI_CONFIG") or os.path.join(HERE, "ddz_ai.json")

DEFAULTS = {
    "enabled": False,
    "url": "",
    "api_key": "",
    "model": "",
    "timeout_sec": 12.0,
    "max_tokens": 200,
    "temperature": 0.2,
    "max_candidates": 40,
}

TYPE_CN = {
    "single": "单张", "pair": "对子", "triple": "三张",
    "triple_single": "三带一", "triple_pair": "三带一对",
    "straight": "顺子", "pair_straight": "连对", "plane": "飞机",
    "plane_single": "飞机带单", "plane_pair": "飞机带对",
    "four_two_single": "四带二", "four_two_pair": "四带两对",
    "bomb": "炸弹", "rocket": "王炸",
}

_LOCK = threading.RLock()
_cache = {"key": None, "cfg": None}


def normalize_url(url):
    """接受完整 /chat/completions 地址，或以 /v1、/v4 等结尾的 base 地址。"""
    u = str(url or "").strip().rstrip("/")
    if not u:
        return ""
    if u.endswith("/chat/completions"):
        return u
    if re.search(r"/v\d+$", u):
        return u + "/chat/completions"
    return u + "/v1/chat/completions"


def _to_float(v, default, lo, hi):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f:                      # NaN
        return default
    return max(lo, min(hi, f))


def _to_int(v, default, lo, hi):
    try:
        i = int(v)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, i))


def _normalize(raw):
    cfg = dict(DEFAULTS)
    if isinstance(raw, dict):
        cfg["enabled"] = bool(raw.get("enabled", False))
        for k, lim in (("url", 500), ("api_key", 600), ("model", 120)):
            v = raw.get(k, "")
            cfg[k] = v.strip()[:lim] if isinstance(v, str) else ""
        cfg["timeout_sec"] = _to_float(raw.get("timeout_sec"), DEFAULTS["timeout_sec"], 1.0, 60.0)
        cfg["max_tokens"] = _to_int(raw.get("max_tokens"), DEFAULTS["max_tokens"], 16, 2000)
        cfg["temperature"] = _to_float(raw.get("temperature"), DEFAULTS["temperature"], 0.0, 1.5)
        cfg["max_candidates"] = _to_int(raw.get("max_candidates"), DEFAULTS["max_candidates"], 8, 120)
    return cfg


def load_config(force=False):
    """按文件修改时间缓存；手动改了 ddz_ai.json 也会自动生效。"""
    with _LOCK:
        try:
            st = os.stat(CONFIG_PATH)
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if not force and _cache["key"] == stamp and _cache["cfg"] is not None:
            return dict(_cache["cfg"])
        raw = {}
        if stamp is not None:
            try:
                with open(CONFIG_PATH, encoding="utf-8") as f:
                    raw = json.load(f)
            except (OSError, ValueError):
                raw = {}
        cfg = _normalize(raw)
        _cache.update(key=stamp, cfg=cfg)
        return dict(cfg)


def save_config(updates):
    """合并保存配置；api_key 为空表示保持原 Key 不变。"""
    updates = updates if isinstance(updates, dict) else {}
    with _LOCK:
        old = load_config(force=True)
        cfg = dict(old)
        if "enabled" in updates:
            cfg["enabled"] = bool(updates.get("enabled"))
        if isinstance(updates.get("url"), str):
            url = updates["url"].strip()[:500]
            if url and not re.match(r"^https?://\S+$", url, re.I):
                raise ValueError("接口地址必须以 http:// 或 https:// 开头")
            cfg["url"] = url
        if isinstance(updates.get("model"), str):
            cfg["model"] = updates["model"].strip()[:120]
        key = updates.get("api_key")
        if isinstance(key, str) and key.strip():
            cfg["api_key"] = key.strip()[:600]
        if "timeout_sec" in updates:
            cfg["timeout_sec"] = _to_float(updates["timeout_sec"], old["timeout_sec"], 1.0, 60.0)
        if "max_tokens" in updates:
            cfg["max_tokens"] = _to_int(updates["max_tokens"], old["max_tokens"], 16, 2000)
        if "temperature" in updates:
            cfg["temperature"] = _to_float(updates["temperature"], old["temperature"], 0.0, 1.5)
        if "max_candidates" in updates:
            cfg["max_candidates"] = _to_int(updates["max_candidates"], old["max_candidates"], 8, 120)
        cfg = _normalize(cfg)
        tmp = CONFIG_PATH + ".tmp.%d" % os.getpid()
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=2)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, CONFIG_PATH)
        except OSError as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise ValueError("保存配置失败：%s" % e)
        load_config(force=True)
        return dict(cfg)


def is_ready(cfg=None):
    cfg = cfg or load_config()
    return bool(cfg.get("enabled") and cfg.get("url") and cfg.get("api_key") and cfg.get("model"))


def public_config():
    """给页面的配置视图，永远不包含 api_key 原文。"""
    cfg = load_config()
    return {
        "enabled": bool(cfg["enabled"]),
        "url": cfg["url"],
        "model": cfg["model"],
        "timeout_sec": cfg["timeout_sec"],
        "has_key": bool(cfg["api_key"]),
        "ready": is_ready(cfg),
    }


# ---------------------------------------------------------------- 候选动作
def bid_options(game):
    opts = [{"score": 0}]
    for s in (1, 2, 3):
        if s > game.highest:
            opts.append({"score": s})
    return opts


def compact_moves(hand, moves, limit):
    """候选太多时压缩：保留炸弹/王炸、能一次出完的牌，以及每种牌型的最小和最大代表。

    输入按评分从优到劣排列，输出严格保持该顺序（只做子集筛选）。
    """
    if len(moves) <= limit:
        return list(moves)
    limit = max(4, limit)
    groups = {}
    wanted = set()

    finish = 0
    for mv in moves:
        h = ddz.classify(mv)
        if h is None:
            continue
        if h["type"] in ("bomb", "rocket"):
            wanted.add(tuple(mv))
        elif len(mv) == len(hand) and finish < 3:
            wanted.add(tuple(mv))
            finish += 1
        else:
            groups.setdefault((h["type"], h["len"]), []).append(mv)
    for lst in groups.values():
        chosen = lst if len(lst) <= 3 else lst[:2] + lst[-1:]
        wanted.update(tuple(mv) for mv in chosen)

    index = {tuple(m): i for i, m in enumerate(moves)}
    picks = sorted(index[k] for k in wanted if k in index)[:limit]
    if len(picks) < limit:                       # 代表不够就按顺序补齐
        taken = set(picks)
        for i in range(len(moves)):
            if i not in taken:
                picks.append(i)
                taken.add(i)
                if len(picks) >= limit:
                    break
        picks.sort()
    return [moves[i] for i in picks]


def play_options(game, seat, cfg=None):
    """候选动作：按策略规则评分从优到劣排序后压缩；rule_veto 开启时才用 veto 过滤。"""
    cfg = cfg or load_config()
    hand = game.hands[seat]
    ctx = game.strategy_ctx(seat)
    moves = game.moves(seat)
    score_of = {tuple(m): ddz.evaluate(hand, m, ctx) for m in moves}
    if cfg.get("rule_veto", False):
        kept = [m for m in moves if ddz.veto(hand, m, ctx) is None]
        if not kept:                # 全被否决就退回合法全集，避免没有候选
            kept = moves
    else:
        kept = list(moves)          # 禁用规则否决：所有合法牌型都交给大模型选
    kept.sort(key=lambda m: score_of[tuple(m)])
    kept = compact_moves(hand, kept, int(cfg.get("max_candidates") or 40))
    opts = [{"cards": list(m), "score": score_of[tuple(m)]} for m in kept]
    if game.target(seat) is not None:
        opts.append({"pass": True})
    return opts


def make_snapshot(game, seat, names):
    """只提取公开信息和自己手牌，不暴露其他两家的牌。"""
    last = None
    if game.last:
        last = {"seat": game.last["seat"], "cards": list(game.last["cards"]),
                "type": game.last["hand"]["type"]}
    return {
        "seat": seat,
        "names": [str(n)[:12] for n in names],
        "hand": list(game.hands[seat]),
        "landlord": game.landlord,
        "bottom": list(game.bottom) if game.landlord is not None else [],
        "highest": game.highest,
        "bid_log": [{"seat": b["seat"], "score": b["score"]} for b in game.bid_log],
        "counts": [len(h) for h in game.hands],
        "phase": game.phase,
        "last": last,
        "bombs": game.bombs,
        "base": game.base,
        "played": list(game.cards_played),
        "history": [dict(e) for e in getattr(game, "history", [])],
    }


def _cards_text(cards):
    ordered = sorted(cards, key=lambda c: (ddz.rank_of(c), c))
    return " ".join(ddz.card_text(c) for c in ordered)


def describe_option(kind, opt):
    if kind == "bid":
        s = opt.get("score", 0)
        return "叫 %d 分" % s if s else "不叫"
    if opt.get("pass"):
        return "不出（过牌）"
    cards = opt.get("cards", [])
    h = ddz.classify(cards)
    kind_cn = TYPE_CN.get(h["type"], h["type"]) if h else "未知"
    text = "出牌：%s（%s）" % (_cards_text(cards), kind_cn)
    score = opt.get("score")
    if score is not None:
        text += "｜评分 %d" % int(round(score))
    return text


def describe_last(last):
    """把座位最近一次动作（st.last）转成文字，用于 AI 思考记录。"""
    if not isinstance(last, dict):
        return ""
    t = last.get("type")
    if t == "bid":
        s = last.get("score", 0)
        return "叫 %d 分" % s if s else "不叫"
    if t == "pass":
        return "不出（过牌）"
    if t == "play":
        cards = last.get("cards") or []
        h = ddz.classify(cards)
        kind_cn = TYPE_CN.get(h["type"], h["type"]) if h else "未知"
        return "出牌：%s（%s）" % (_cards_text(cards), kind_cn)
    return ""


SYSTEM_PROMPT = (
    "你是一位斗地主高手，正在参加标准三人斗地主。请根据公开信息和自己的手牌做决策，目标是帮助自己一方获胜。"
    "叫分时综合考虑大小王、2、炸弹、A 的数量；出牌时农民要配合队友，地主注意控牌；"
    "除非必要不要拆散炸弹或大牌，能一次出完就出完。"
    "你只能从候选动作里选择一个编号，不能编造候选以外的牌或操作。"
    "只输出一个 JSON 对象，格式：{\"choice\": 编号, \"reason\": \"用一句不超过 40 字的中文说明这手的目的和考虑\"}，不要输出 JSON 以外的内容。"
)


def build_messages(snap, kind, options):
    names = snap["names"]
    seat = snap["seat"]
    landlord = snap["landlord"]
    lines = ["【对局信息】"]
    role = "待定（叫分阶段）" if landlord is None else ("地主" if landlord == seat else "农民")
    lines.append("你是座位 %d（%s），身份：%s。" % (seat, names[seat] if seat < len(names) else "你", role))
    if snap["phase"] == "bidding":
        lines.append("当前是叫分阶段，当前最高叫分：%d 分。" % snap["highest"])
        if snap["bid_log"]:
            logs = []
            for b in snap["bid_log"]:
                who = names[b["seat"]] if b["seat"] < len(names) else ("座位%d" % b["seat"])
                logs.append("%s %s" % (who, ("叫 %d 分" % b["score"]) if b["score"] else "不叫"))
            lines.append("叫分记录：" + "；".join(logs) + "。")
    else:
        who = names[landlord] if landlord is not None and landlord < len(names) else "?"
        lines.append("当前是出牌阶段，地主是座位 %s（%s），底牌：%s。" % (
            landlord, who, _cards_text(snap["bottom"]) if snap["bottom"] else "无"))
        if landlord is not None and landlord != seat:
            mate = [s for s in range(3) if s not in (seat, landlord)][0]
            mate_name = names[mate] if mate < len(names) else ("座位%d" % mate)
            lines.append("你的队友是座位 %d（%s）。队友出的牌一般不要压，除非你能直接出完或地主快走完。" % (mate, mate_name))
        lines.append("底分 %d，已出现炸弹 %d 个。" % (snap["base"], snap["bombs"]))
    counts = []
    for i, n in enumerate(snap["counts"]):
        who = names[i] if i < len(names) else ("座位%d" % i)
        counts.append("%s(%d) 剩 %d 张" % (who, i, n))
    lines.append("三家剩余牌数：" + "；".join(counts) + "。")
    if snap["last"]:
        ls = snap["last"]
        who = names[ls["seat"]] if ls["seat"] < len(names) else ("座位%d" % ls["seat"])
        tcn = TYPE_CN.get(ls["type"], ls["type"])
        lines.append("上一手牌：座位 %d（%s）出了 %s（%s）。" % (
            ls["seat"], who, _cards_text(ls["cards"]), tcn))
    else:
        lines.append("上一手牌：无（你可以自由首出）。")
    hist = snap.get("history") or []
    if hist:
        segs = []
        for e in hist:
            nm = names[e["seat"]] if e["seat"] < len(names) else ("座位%d" % e["seat"])
            if e.get("pass"):
                segs.append("%s 过" % nm)
            else:
                segs.append("%s 出 %s" % (nm, _cards_text(e.get("cards") or [])))
        lines.append("出牌历史（从早到晚）：" + "；".join(segs) + "。")
    else:
        lines.append("出牌历史：暂无。")
    if snap["phase"] != "bidding" and snap.get("landlord") is not None:
        seen = set(snap["hand"]) | set(snap["bottom"])
        for e in hist:
            seen.update(e.get("cards") or [])
        unseen = [c for c in ddz.deck() if c not in seen]
        cnt = {}
        for c in unseen:
            cnt[ddz.rank_of(c)] = cnt.get(ddz.rank_of(c), 0) + 1
        labels = {17: "大王", 16: "小王", 15: "2", 14: "A", 13: "K", 12: "Q", 11: "J"}
        parts = []
        for r in range(17, 2, -1):
            n = cnt.get(r, 0)
            if n:
                parts.append("%s×%d" % (labels.get(r, str(r)), n))
        lines.append("外面剩余牌（全副牌扣除你的手牌、底牌和所有已出牌）：" + (" ".join(parts) if parts else "无") + "。")
    lines.append("你的手牌（%d 张）：%s" % (len(snap["hand"]), _cards_text(snap["hand"])))
    lines.append("")
    lines.append("【候选动作】（只能从中选一个编号）")
    lines.append("候选按规则评分从优到劣排列，评分越低越优（综合剩余手数、大牌消耗、拆牌代价）。")
    for i, opt in enumerate(options):
        lines.append("%d. %s" % (i, describe_option(kind, opt)))
    lines.append("")
    lines.append("请只输出 JSON：{\"choice\": 编号, \"reason\": \"不超过 40 字的简短理由\"}")
    return [{"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "\n".join(lines)}]


# ---------------------------------------------------------------- 接口调用
def call_api(cfg, messages):
    body = {
        "model": cfg["model"],
        "messages": messages,
        "temperature": cfg.get("temperature", 0.2),
        "max_tokens": max(1024, int(cfg.get("max_tokens") or 200)),
        "stream": False,
    }
    if cfg.get("disable_thinking", True):
        # 推理型模型默认会花大量 token 思考，容易把 max_tokens 耗光导致正文为空；关闭思考更快更稳定
        body["thinking"] = {"type": "disabled"}
    req = urllib.request.Request(
        normalize_url(cfg["url"]),
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": "Bearer " + cfg["api_key"],
            "User-Agent": "draw-guess-ddz-ai/1.0",
        },
        method="POST",
    )
    timeout = float(cfg.get("timeout_sec") or 12)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(1024 * 1024)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read(300).decode("utf-8", "replace")
        except Exception:
            pass
        raise RuntimeError("接口返回 HTTP %s %s" % (e.code, detail[:120]))
    except urllib.error.URLError as e:
        raise RuntimeError("接口连接失败：%s" % e.reason)
    except (TimeoutError, OSError) as e:
        raise RuntimeError("接口请求失败：%s" % e)
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise RuntimeError("接口返回不是 JSON")
    choices = data.get("choices") if isinstance(data, dict) else None
    if not choices:
        err = data.get("error") if isinstance(data, dict) else None
        raise RuntimeError("接口无 choices：%s" % (str(err)[:120] if err else "未知格式"))
    c0 = choices[0] if isinstance(choices[0], dict) else {}
    msg = c0.get("message") if isinstance(c0.get("message"), dict) else {}
    content = msg.get("content")
    if isinstance(content, list):
        content = "".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in content)
    if not content:
        content = c0.get("text")
    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
    if isinstance(reasoning, list):
        reasoning = "".join(str(p.get("text", "")) if isinstance(p, dict) else str(p) for p in reasoning)
    reasoning = str(reasoning or "").strip()
    if not content and not reasoning:
        raise RuntimeError("接口未返回输出")
    return str(content or ""), reasoning


def parse_choice(text, count):
    """从模型回复中提取候选编号和理由，失败返回 (None, reason, 错误说明)。"""
    t = str(text or "").strip()
    if not t:
        return None, "", "模型返回为空"
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.I).strip()
    picked = None
    reason = ""
    try:
        obj = json.loads(t)
        if isinstance(obj, dict):
            for k in ("reason", "why", "explanation", "think", "thinking", "strategy", "analysis"):
                v = obj.get(k)
                if isinstance(v, str) and v.strip():
                    reason = re.sub(r"\s+", " ", v.strip())[:80]
                    break
            for k in ("choice", "action", "index", "option", "answer"):
                v = obj.get(k)
                if isinstance(v, int) and not isinstance(v, bool):
                    picked = v
                    break
                if isinstance(v, str) and re.fullmatch(r"-?\d+", v.strip()):
                    picked = int(v.strip())
                    break
            if picked is None:
                for v in obj.values():
                    if isinstance(v, int) and not isinstance(v, bool):
                        picked = v
                        break
        elif isinstance(obj, int) and not isinstance(obj, bool):
            picked = obj
        elif isinstance(obj, str) and re.fullmatch(r"-?\d+", obj.strip()):
            picked = int(obj.strip())
    except ValueError:
        pass
    if picked is None:
        m = re.search(r'["\'](?:choice|action|index|option|answer)["\']\s*[:=：]\s*(-?\d+)', t, re.I)
        if m:
            picked = int(m.group(1))
    if not reason:
        mr = re.search(r'"(?:reason|why|explanation)"\s*:\s*"([^"]{1,160})', t)
        if mr:
            reason = re.sub(r"\s+", " ", mr.group(1).strip())[:80]
    if picked is None:
        nums = re.findall(r"-?\d+", t)
        if nums:
            picked = int(nums[0])
    if picked is None:
        return None, reason, "无法解析模型返回：%s" % t[:80]
    if not (0 <= picked < count):
        return None, reason, "模型选择越界：%d（共 %d 个候选）" % (picked, count)
    return picked, reason, None


def choose(cfg, snap, kind, options):
    """返回 (index|None, error|None, raw_content, reason)；网络异常由调用方捕获。"""
    raw, reasoning = call_api(cfg, build_messages(snap, kind, options))
    idx, reason, err = parse_choice(raw, len(options))
    if idx is None and not raw and reasoning:
        # 推理型模型把 token 都花在思考里、正文为空：尝试从思考内容里提取选择
        m = re.findall(r'(?:choice|选择|编号|答案)[^\d]{0,12}(\d+)', reasoning, re.I)
        if m:
            cand = int(m[-1])
            if 0 <= cand < len(options):
                idx, err = cand, None
    if not reason and reasoning:
        reason = re.sub(r"\s+", " ", reasoning)[-80:]
    return idx, err, raw, reason

