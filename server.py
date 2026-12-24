#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""你画我猜 · 局域网版 —— 零依赖服务端（仅用 Python 标准库）

用法:
    python3 server.py            # 默认端口 8760
    python3 server.py 9000       # 指定端口

手机/电脑用浏览器打开打印出来的局域网地址即可，无需安装任何东西。
"""
import base64
import hashlib
import hmac
import json
import os
import queue
import random
import re
import secrets
import socket
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

sys.dont_write_bytecode = True      # 不在目录里留下 __pycache__

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import ddz  # noqa: E402
import ddz_ai  # noqa: E402
import zjh  # noqa: E402

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else int(os.environ.get("DG_PORT", "8760"))

MAX_PLAYERS = 12       # 单房间人数上限
CHOOSE_TIME = 10       # 作画者选词/换词窗口（秒），超时自动选第一个
END_TIME = 6           # 回合结算展示时长（秒）
OFFLINE_GRACE = 90     # 掉线后保留玩家身份的秒数

STICKER_DIR = os.environ.get("DG_STICKER_DIR") or os.path.join(os.path.expanduser("~"), "图片", "bqb")
STICKER_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}
STICKER_MAX = 5 * 1024 * 1024   # 单张表情包大小上限，超过不进列表
BG_DIR = os.path.join(HERE, "bg")   # 斗地主背景壁纸目录

LOCK = threading.RLock()
players = {}            # cid -> Player
rooms = {}              # code -> Room

# ---------------------------------------------------------------- 身份认证
ALLOWED_USERS = ("周飞飞", "李汶昇", "郑淦玮", "陈明康", "唐舒畅")
AUTH_COOKIE = "dg_user"


def load_auth_secret():
    path = os.environ.get("DG_AUTH_SECRET") or os.path.join(HERE, "auth_secret")
    try:
        with open(path, encoding="utf-8") as f:
            s = f.read().strip()
        if len(s) >= 32:
            return s
    except OSError:
        pass
    s = secrets.token_hex(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(s + "\n")
        os.chmod(path, 0o600)
    except OSError:
        pass
    return s


AUTH_SECRET = load_auth_secret()


def auth_token(name):
    payload = base64.urlsafe_b64encode(name.encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(AUTH_SECRET.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).hexdigest()
    return payload + "." + sig


def auth_user_from_token(token):
    payload, _, sig = (token or "").partition(".")
    if not payload or not sig:
        return None
    expect = hmac.new(AUTH_SECRET.encode("utf-8"), payload.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expect):
        return None
    try:
        raw = base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        name = raw.decode("utf-8")
    except Exception:
        return None
    return name if name in ALLOWED_USERS else None


# ---------------------------------------------------------------- 词库
def load_words():
    out, seen = [], set()
    with open(os.path.join(HERE, "words.txt"), encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) >= 3 and parts[1].isdigit():
                cat, diff, word = parts[0], int(parts[1]), "".join(parts[2:])
            else:
                cat, diff, word = "其他", 2, "".join(parts)
            if word and word not in seen:
                seen.add(word)
                out.append((cat, min(max(diff, 1), 3), word))
    return out


WORDS = load_words()
CATEGORIES = []
for _c, _, _w in WORDS:
    if _c not in CATEGORIES:
        CATEGORIES.append(_c)
CAT_OF = {_w: _c for _c, _, _w in WORDS}


def norm(s):
    """猜词比较用的归一化：去掉空白和标点，忽略大小写。"""
    return re.sub(r"[\W_]+", "", s).lower()


# ---------------------------------------------------------------- 数据结构
class Player:
    def __init__(self, cid):
        self.cid = cid
        self.name = "玩家" + cid[:4].upper()
        self.room = None
        self.score = 0
        self.q = queue.Queue(maxsize=4000)
        self.conn = None        # 当前 SSE 连接令牌
        self.online = True
        self.last_seen = time.time()


class Room:
    def __init__(self, code, name, private=False):
        self.code = code
        self.name = name
        self.private = private
        self.host = None
        self.players = {}       # cid -> Player（按加入顺序）
        self.settings = {"round_time": 80, "rounds": 3, "difficulty": 0, "category": "全部"}
        self.phase = "waiting"  # waiting / choosing / drawing / round_end / game_over
        self.order = []         # 作画顺序
        self.pos = -1
        self.round_no = 0
        self.turn_no = 0
        self.drawer = None
        self.word = None
        self.word_cat = ""
        self.cat_hinted = False
        self.choices = []
        self.drawer_gain = 0    # 本回合作画者待结算的得分
        self.guessed = set()
        self.used = set()
        self.ops = []           # 本回合画布操作
        self.chat_log = []
        self.deadline = 0.0
        self.phase_dur = 0.0


def send(p, msg):
    try:
        p.q.put_nowait(msg)
    except queue.Full:
        pass


def bcast(room, msg, exclude=None):
    for p in room.players.values():
        if p.cid != exclude:
            send(p, msg)


def chat_view(m, cid):
    """带答案的聊天，只对发送者本人显示原文，其他人看到 ***。"""
    return dict(m, text="***") if m.get("spoiler") and m.get("cid") != cid else m


def syschat(room, text):
    m = {"type": "chat", "kind": "sys", "text": text, "ts": int(time.time() * 1000)}
    room.chat_log.append(m)
    del room.chat_log[:-60]
    bcast(room, m)


# ---------------------------------------------------------------- 状态快照
def mask_for(room, p):
    """猜题者只会在回合结算时看到答案，其余时间不暴露题目、字数或任何字符。"""
    if room.word and (p.cid == room.drawer or room.phase == "round_end"):
        return room.word
    return ""


CAT_HINT_RATIO = 1 / 3.0   # 作画进行到这个比例后，向猜题者公布词库分类


def cat_hint_on(room):
    return room.phase == "drawing" and bool(room.word) and \
        time.time() >= room.deadline - room.phase_dur * (1 - CAT_HINT_RATIO)


def cat_hint(room, p):
    if room.phase != "drawing":
        return ""
    if p.cid == room.drawer or cat_hint_on(room):
        return room.word_cat
    return ""


def word_len_for(room, p):
    """字数始终公布（用于顶部问号提示），词本身只在作画者或结算时公布。"""
    if room.phase != "drawing" or not room.word:
        return 0
    return len(room.word)


def state_for(p):
    now = int(time.time() * 1000)
    s = {"type": "state", "now": now, "you": {"cid": p.cid, "name": p.name, "score": p.score},
         "lobby": {
             "rooms": [{"code": r.code, "name": r.name, "count": len(r.players),
                        "phase": r.phase,
                        "names": [x.name for x in r.players.values()
                                  if x.name in ALLOWED_USERS and x.online]}
                       for r in rooms.values() if not r.private],
             "categories": CATEGORIES,
             "words": len(WORDS),
         }}
    room = p.room
    if room is None:
        s["room"] = None
        return s
    pl = [{"cid": x.cid, "name": x.name, "score": x.score, "online": x.online,
           "drawer": x.cid == room.drawer, "guessed": x.cid in room.guessed}
          for x in room.players.values()]
    pl.sort(key=lambda d: -d["score"])
    s["room"] = {
        "code": room.code, "name": room.name, "host": room.host, "phase": room.phase,
        "players": pl, "settings": room.settings,
        "round": room.round_no, "rounds": room.settings["rounds"], "turn": room.turn_no,
        "drawer": room.drawer,
        "deadline": int(room.deadline * 1000) if room.deadline else 0,
        "phase_dur": room.phase_dur,
        "mask": mask_for(room, p),
        "category": cat_hint(room, p),
        "word_len": word_len_for(room, p),
        "choices": room.choices if (p.cid == room.drawer and room.phase == "choosing") else [],
        "guessed": len(room.guessed),
        "guessers": max(0, len(room.players) - 1),
    }
    return s


def push_states():
    for p in list(players.values()):
        send(p, state_for(p))


# ---------------------------------------------------------------- 游戏流程
def pick_words(room, k, exclude=()):
    d = room.settings["difficulty"]
    c = room.settings["category"]

    def pool():
        return [w for cat, diff, w in WORDS
                if (d == 0 or diff == d) and (c == "全部" or cat == c)
                and w not in room.used and w not in exclude]

    cand = pool()
    if len(cand) < k:
        room.used.clear()
        cand = pool()
    return random.sample(cand, min(k, len(cand)))


def game_over(room):
    room.phase = "game_over"
    room.drawer = None
    room.word = None
    room.choices = []
    room.ops = []
    room.deadline = 0.0
    syschat(room, "游戏结束！看看排行榜")
    push_states()


def abort_game(room):
    room.phase = "waiting"
    room.drawer = None
    room.word = None
    room.choices = []
    room.ops = []
    room.deadline = 0.0
    room.order = []
    room.pos = -1
    room.round_no = 0
    syschat(room, "人数不足，游戏已中断，回到准备阶段")
    push_states()


def next_turn(room):
    if len(room.players) < 2 or not room.order:
        abort_game(room)
        return
    cid = None
    for _ in range(len(room.order)):
        room.pos = (room.pos + 1) % len(room.order)
        if room.pos == 0:
            room.round_no += 1
        if room.order[room.pos] in room.players:
            cid = room.order[room.pos]
            break
    if cid is None or room.round_no > room.settings["rounds"]:
        game_over(room)
        return
    room.turn_no += 1
    room.drawer = cid
    room.phase = "choosing"
    room.word = None
    room.word_cat = ""
    room.cat_hinted = False
    room.guessed = set()
    room.ops = []
    room.drawer_gain = 0
    room.choices = pick_words(room, 3)
    room.phase_dur = CHOOSE_TIME
    room.deadline = time.time() + CHOOSE_TIME
    bcast(room, {"type": "canvas_reset", "ops": []})
    syschat(room, "第 %d 轮 · 轮到 %s 作画" % (room.round_no, room.players[cid].name))
    push_states()


def start_game(room):
    if len(room.players) < 2:
        return "至少需要 2 名玩家"
    for p in room.players.values():
        p.score = 0
    room.order = list(room.players.keys())
    room.pos = -1
    room.round_no = 0
    room.turn_no = 0
    room.used = set()
    syschat(room, "游戏开始！共 %d 轮，每轮每人作画一次" % room.settings["rounds"])
    next_turn(room)
    return None


def pick_word(room, i):
    if room.phase != "choosing" or not room.choices:
        return
    room.word = room.choices[min(max(int(i), 0), len(room.choices) - 1)]
    room.used.add(room.word)
    room.word_cat = CAT_OF.get(room.word, "")
    room.cat_hinted = False
    room.drawer_gain = 0
    room.choices = []
    room.phase = "drawing"
    room.phase_dur = float(room.settings["round_time"])
    room.deadline = time.time() + room.phase_dur
    syschat(room, "开始作画！")
    push_states()


REASONS = {"timeout": "时间到！", "all": "所有人都猜对了！", "skip": "作画者放弃了",
           "drawer_left": "作画者离开了"}


def end_round(room, reason):
    if room.phase not in ("choosing", "drawing"):
        return
    w = room.word
    drawer = room.players.get(room.drawer)
    if drawer and room.drawer_gain:
        if reason == "all":      # 全员猜中：作画者本回合不得分
            syschat(room, "全部猜中，作画者 %s 本回合不得分" % drawer.name)
        else:
            drawer.score += room.drawer_gain
            syschat(room, "作画者 %s +%d 分" % (drawer.name, room.drawer_gain))
    room.drawer_gain = 0
    room.phase = "round_end"
    room.phase_dur = float(END_TIME if w else 2)
    room.deadline = time.time() + room.phase_dur
    syschat(room, "%s 答案：%s" % (REASONS.get(reason, ""), w or "（未选定）"))
    push_states()


def leave_room(p):
    room = p.room
    if room is None:
        return
    p.room = None
    room.players.pop(p.cid, None)
    if p.cid in room.order:
        i = room.order.index(p.cid)
        room.order.pop(i)
        if i <= room.pos:
            room.pos -= 1
    room.guessed.discard(p.cid)
    if room.host == p.cid:
        room.host = next(iter(room.players), None)
    if not room.players:
        rooms.pop(room.code, None)
        return
    if room.drawer == p.cid and room.phase in ("choosing", "drawing"):
        end_round(room, "drawer_left")
    elif room.phase in ("choosing", "drawing", "round_end") and len(room.players) < 2:
        abort_game(room)
    syschat(room, "%s 离开了房间" % p.name)


# ---------------------------------------------------------------- 玩家动作
def sticker_list():
    """扫描表情包目录，只收常见图片格式且不超过大小上限的文件。"""
    try:
        names = os.listdir(STICKER_DIR)
    except OSError:
        return []
    out = []
    for n in sorted(names):
        p = os.path.join(STICKER_DIR, n)
        try:
            if (os.path.splitext(n)[1].lower() in STICKER_EXT
                    and os.path.isfile(p) and os.path.getsize(p) <= STICKER_MAX):
                out.append(n)
        except OSError:
            continue
    return out


def sticker_url(name):
    """地址带上文件修改时间和大小：文件被替换后地址会变，浏览器不会拿旧缓存。"""
    try:
        st = os.stat(os.path.join(STICKER_DIR, name))
        v = "%d-%d" % (int(st.st_mtime), st.st_size)
    except OSError:
        v = "0"
    return "/stickers/" + quote(name) + "?v=" + v


def sticker_magic_ok(data, ext):
    """按文件头校验确实是图片，防止改后缀上传任意文件。"""
    if ext == ".png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in (".jpg", ".jpeg"):
        return data.startswith(b"\xff\xd8\xff")
    if ext == ".gif":
        return data[:6] in (b"GIF87a", b"GIF89a")
    if ext == ".webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def save_sticker(filename, data):
    """保存上传的表情包，重名时自动加序号，返回 (文件名, 错误信息)。"""
    base = os.path.basename(str(filename or "").replace("\\", "/")).strip()
    stem, ext = os.path.splitext(base)
    ext = ext.lower()
    if not stem or ext not in STICKER_EXT:
        return None, "只支持 png / jpg / gif / webp 图片"
    if not data:
        return None, "文件是空的"
    if len(data) > STICKER_MAX:
        return None, "图片超过 5MB 上限"
    if not sticker_magic_ok(data, ext):
        return None, "文件内容不是有效的图片"
    stem = stem[:60]
    try:
        os.makedirs(STICKER_DIR, exist_ok=True)
        name = stem + ext
        n = 1
        while os.path.exists(os.path.join(STICKER_DIR, name)):
            name = "%s-%d%s" % (stem, n, ext)
            n += 1
        with open(os.path.join(STICKER_DIR, name), "wb") as f:
            f.write(data)
    except OSError:
        return None, "保存失败，请检查表情包目录权限"
    return name, None


def sticker_watch():
    """目录里的图片有增删或替换时，主动把新列表推给所有在线玩家。"""
    last = None
    while True:
        time.sleep(2)
        try:
            cur = [(n, sticker_url(n)) for n in sticker_list()]
        except OSError:
            continue
        if cur == last:
            continue
        last = cur
        msg = {"type": "stickers", "stickers": [{"name": n, "url": u} for n, u in cur]}
        with LOCK:
            for p in list(players.values()):
                send(p, msg)
            for p in list(ddz_players.values()):
                ddz_send(p, msg)
            for p in list(zjh_players.values()):
                zjh_send(p, msg)


def act_join(p, d):
    name = str(d.get("name", "")).strip()[:12]
    if name:
        p.name = name
    code = str(d.get("room", "") or "0000").strip()
    room = rooms.get(code)
    if room is None:
        return "房间不存在"
    if len(room.players) >= MAX_PLAYERS:
        return "房间已满"
    if p.room is room:           # 重复点击加入同一个房间，只同步昵称
        push_states()
        return None
    if p.room is not None:
        leave_room(p)
    room.players[p.cid] = p
    p.room = room
    if room.phase in ("choosing", "drawing", "round_end"):
        room.order.append(p.cid)      # 中途加入：本局后段轮到他作画
    if room.host is None or room.host not in room.players:
        room.host = p.cid
    syschat(room, "%s 加入了房间" % p.name)
    send(p, {"type": "canvas_reset", "ops": room.ops})
    push_states()
    return None


def act_create(p, d):
    name = str(d.get("name", "")).strip()[:16] or ("%s的房间" % p.name)
    private = bool(d.get("private"))
    for _ in range(100):
        code = str(random.randint(1000, 9999))
        if code not in rooms:
            break
    else:
        return "房间号分配失败，请重试"
    rooms[code] = Room(code, name, private)
    return act_join(p, {"room": code})


def act_settings(p, d):
    room = p.room
    if room is None or room.host != p.cid:
        return "只有房主可以修改设置"
    if room.phase not in ("waiting", "game_over"):
        return "游戏进行中不能修改设置"
    s = room.settings
    if "round_time" in d:
        s["round_time"] = min(max(int(d["round_time"]), 20), 300)
    if "rounds" in d:
        s["rounds"] = min(max(int(d["rounds"]), 1), 10)
    if "difficulty" in d:
        s["difficulty"] = int(d["difficulty"]) if int(d["difficulty"]) in (0, 1, 2, 3) else 0
    if "category" in d:
        cat = str(d["category"])
        s["category"] = cat if cat in CATEGORIES else "全部"
    push_states()
    return None


def act_start(p, d=None):
    room = p.room
    if room is None or room.host != p.cid:
        return "只有房主可以开始游戏"
    if room.phase not in ("waiting", "game_over"):
        return "游戏已经在进行中"
    return start_game(room)


def act_pick(p, d):
    room = p.room
    if room is None or room.phase != "choosing" or room.drawer != p.cid:
        return "现在不是你在选词"
    pick_word(room, d.get("index", 0))
    return None


def act_reroll(p, d=None):
    room = p.room
    if room is None or room.phase != "choosing" or room.drawer != p.cid:
        return "现在不是你在选词"
    room.choices = pick_words(room, 3, exclude=room.choices)
    push_states()
    return None


def act_sticker(p, d):
    room = p.room
    name = os.path.basename(str(d.get("name", "")))
    if room is None or name not in sticker_list():
        return "表情不存在"
    m = {"type": "chat", "kind": "sticker", "cid": p.cid, "name": p.name,
         "url": sticker_url(name), "ts": int(time.time() * 1000)}
    room.chat_log.append(m)
    del room.chat_log[:-60]
    bcast(room, m)
    return None


def act_skip(p, d=None):
    room = p.room
    if room is None or room.phase != "drawing" or room.drawer != p.cid:
        return "现在不是你在作画"
    end_round(room, "skip")
    return None


def clamp(v):
    return round(min(max(float(v), 0.0), 1.0), 4)


def clean_ops(ops):
    out = []
    for op in ops[:60]:
        if not isinstance(op, dict):
            continue
        t = op.get("t")
        color = str(op.get("c", "#000000"))[:16]
        try:
            if t == "s":
                pts = [[clamp(x), clamp(y)] for x, y in op.get("p", [])[:800]]
                w = min(max(float(op.get("w", 4)), 1.0), 60.0)
                if pts:
                    out.append({"t": "s", "c": color, "w": w, "p": pts})
            elif t == "f":
                out.append({"t": "f", "c": color, "x": clamp(op.get("x", 0)), "y": clamp(op.get("y", 0))})
            elif t == "c":
                out.append({"t": "c"})
        except (TypeError, ValueError):
            continue
    return out


def act_draw(p, d):
    room = p.room
    if room is None or room.phase != "drawing" or room.drawer != p.cid:
        return "现在不是你在作画"
    ops = clean_ops(d.get("ops", []))
    if not ops:
        return None
    # 同一笔的后续点合并进上一条操作，撤销时才能整笔撤回
    last_op = room.ops[-1] if room.ops else None
    if (d.get("cont") and ops[0]["t"] == "s" and last_op and last_op["t"] == "s"
            and last_op["c"] == ops[0]["c"] and last_op["w"] == ops[0]["w"]
            and len(last_op["p"]) < 4000):
        last_op["p"].extend(ops[0]["p"])
    else:
        room.ops.extend(ops)
    del room.ops[:-8000]
    bcast(room, {"type": "canvas", "ops": ops}, exclude=p.cid)
    return None


def act_undo(p, d=None):
    room = p.room
    if room is None or room.phase != "drawing" or room.drawer != p.cid:
        return "现在不是你在作画"
    if room.ops:
        room.ops.pop()
        bcast(room, {"type": "canvas_reset", "ops": room.ops})
    return None


def act_chat(p, d):
    room = p.room
    text = str(d.get("text", "")).strip()[:100]
    if room is None or not text:
        return None
    if room.phase == "drawing" and p.cid != room.drawer and p.cid not in room.guessed:
        g, a = norm(text), norm(room.word or "")
        if g and g == a:
            room.guessed.add(p.cid)
            ratio = max(0.0, room.deadline - time.time()) / room.phase_dur if room.phase_dur else 0.0
            pts = int(40 + 100 * ratio)
            p.score += pts
            drawer = room.players.get(room.drawer)
            if drawer:
                room.drawer_gain += 20   # 先记账，回合结束时再决定是否给作画者
            m = {"type": "chat", "kind": "correct", "text": "%s 猜对了！ +%d 分" % (p.name, pts),
                 "ts": int(time.time() * 1000)}
            room.chat_log.append(m)
            del room.chat_log[:-60]
            bcast(room, m)
            send(p, {"type": "notice", "text": "你猜对了！答案是「%s」 +%d 分" % (room.word, pts)})
            if drawer and drawer.cid != p.cid:
                send(drawer, {"type": "notice", "text": "%s 猜中了你的画" % p.name})
            push_states()
            others = [x for x in room.players.values() if x.cid != room.drawer]
            if others and all(x.cid in room.guessed for x in others):
                end_round(room, "all")
            return None
    # 聊天框对所有人开放；只有作画阶段消息里带答案的，别人看到的是 ***
    if room.phase == "drawing" and p.cid != room.drawer and p.cid not in room.guessed:
        send(p, {"type": "wrong"})   # 猜错反馈：前端抖动+红光
    m = {"type": "chat", "kind": "user", "cid": p.cid, "name": p.name, "text": text,
         "ts": int(time.time() * 1000)}
    if room.phase == "drawing" and room.word and norm(room.word) in norm(text):
        m["spoiler"] = True
    room.chat_log.append(m)
    del room.chat_log[:-60]
    for x in room.players.values():
        send(x, chat_view(m, x.cid))
    return None


ACTIONS = {
    "join": act_join,
    "create_room": act_create,
    "settings": act_settings,
    "start": act_start,
    "pick": act_pick,
    "reroll": act_reroll,
    "skip": act_skip,
    "draw": act_draw,
    "undo": act_undo,
    "chat": act_chat,
    "sticker": act_sticker,
}


def dispatch(p, d):
    t = d.get("type")
    if t == "leave":
        leave_room(p)
        push_states()
        return None
    fn = ACTIONS.get(t)
    if fn is None:
        return "未知操作"
    return fn(p, d)


# ---------------------------------------------------------------- 后台计时线程
def ticker():
    last_push = 0.0
    while True:
        time.sleep(0.2)
        now = time.time()
        with LOCK:
            for room in list(rooms.values()):
                if room.phase in ("choosing", "drawing", "round_end") and now >= room.deadline:
                    if room.phase == "choosing":
                        pick_word(room, 0)
                    elif room.phase == "drawing":
                        end_round(room, "timeout")
                    else:
                        next_turn(room)
                if cat_hint_on(room) and not room.cat_hinted:
                    room.cat_hinted = True
                    syschat(room, "提示：答案共 %d 个字，属于「%s」类" % (len(room.word), room.word_cat))
            for p in list(players.values()):
                if not p.online and now - p.last_seen > OFFLINE_GRACE:
                    leave_room(p)
                    players.pop(p.cid, None)
            if now - last_push >= 1.0:
                last_push = now
                for room in rooms.values():
                    if room.phase in ("choosing", "drawing", "round_end"):
                        for p in room.players.values():
                            send(p, state_for(p))


# ---------------------------------------------------------------- 斗地主
DDZ_BID_SEC = max(1.0, float(os.environ.get("DDZ_BID_SEC", "15")))      # 叫分超时
DDZ_PLAY_SEC = max(1.0, float(os.environ.get("DDZ_PLAY_SEC", "30")))    # 出牌超时
DDZ_START_SEC = max(0.2, float(os.environ.get("DDZ_START_SEC", "1")))   # 满座后多久发牌
DDZ_BOT_SEC = max(0.1, float(os.environ.get("DDZ_BOT_SEC", "1")))       # 电脑托管的出手间隔
DDZ_HOLD_SEC = max(0.0, float(os.environ.get("DDZ_HOLD_SEC", "5.9")))  # 进入出牌阶段后：收牌+发牌+1秒整理牌序期间禁止任何人出牌
DDZ_OFFLINE_SEC = max(1.0, float(os.environ.get("DDZ_OFFLINE_SEC", "20")))  # 等待/结算阶段离线座位保留时长

ddz_players = {}         # cid -> DPlayer
ddz_rooms = {}           # code -> DRoom


class DPlayer:
    def __init__(self, cid):
        self.cid = cid
        self.name = "玩家" + cid[:4].upper()
        self.room = None
        self.seat = -1
        self.q = queue.Queue(maxsize=4000)
        self.conn = None        # 当前 SSE 连接令牌
        self.online = True
        self.last_seen = time.time()


class DSeat:
    def __init__(self, cid, name):
        self.cid = cid
        self.name = name
        self.score = 0
        self.auto = False       # 掉线、离开或手动托管
        self.manual_auto = False  # 真人手动开启的托管模式
        self.gone = False       # 玩家主动离开了房间
        self.bot = False        # 电脑玩家
        self.again = False      # 结算后点了「再来一局」
        self.bids = []          # 本局叫分记录
        self.last = None        # 本轮最后动作
        self.ming = 0           # 本局明牌倍数（0 = 未明牌）
        self.ming_stage = ""    # 明牌时机描述


class DRoom:
    def __init__(self, code, name):
        self.code = code
        self.name = name
        self.seats = [None, None, None]
        self.game = None
        self.phase = "waiting"  # waiting / bidding / playing / over
        self.deadline = 0.0
        self.phase_dur = 0.0
        self.start_at = 0.0     # 满座后自动发牌的时间点
        self.play_at = 0.0      # 发牌/整理牌序结束、允许出牌的时间点
        self.bid_start = 0.0    # 进入叫分（开始发牌动画）的时间点，用于判定明牌阶段
        self.ming_mult = 0      # 本局明牌倍数（取全场最大）
        self.round = 0
        self.bot_seq = 0
        self.ai_token = 0       # 每次设置倒计时自增，用来丢弃过期的 AI 结果
        self.ai_pending = None  # 正在等待的 AI 决策
        self.chat_log = []
        self.ai_log = []        # 大模型决策记录（含理由/否决/回退）


def ddz_send(p, msg):
    try:
        p.q.put_nowait(msg)
    except queue.Full:
        pass


def ddz_seat_of(room, cid):
    for i, st in enumerate(room.seats):
        if st is not None and st.cid == cid:
            return i
    return -1


def ddz_sync_auto(room):
    """掉线或已离开的座位交给电脑托管，重连后恢复成人。"""
    for st in room.seats:
        if st is None:
            continue
        pl = ddz_players.get(st.cid)
        st.auto = st.bot or st.gone or st.manual_auto or not (pl is not None and pl.online)


def ddz_state_for(p):
    now = int(time.time() * 1000)
    s = {"type": "ddz_state", "now": now,
         "you": {"cid": p.cid, "name": p.name},
         "lobby": {"rooms": [{"code": r.code, "name": r.name, "phase": r.phase, "round": r.round,
                              "count": sum(1 for x in r.seats if x is not None),
                              "names": _room_seat_names(r, ddz_players)}
                             for r in sorted(ddz_rooms.values(), key=lambda x: x.code)]}}
    room = p.room
    if room is None:
        s["room"] = None
        return s
    g = room.game
    ai_on = ddz_ai.is_ready()
    seats = []
    for i, st in enumerate(room.seats):
        if st is None:
            seats.append({"seat": i, "empty": True})
            continue
        pl = ddz_players.get(st.cid)
        seats.append({"seat": i, "empty": False, "cid": st.cid, "name": st.name, "score": st.score,
                      "online": bool(pl is not None and pl.online), "auto": st.auto, "bot": st.bot,
                      "gone": st.gone, "manual_auto": st.manual_auto, "ai": bool(st.bot and ai_on),
                      "again": st.again, "bids": list(st.bids), "last": st.last,
                      "ming": st.ming, "ming_stage": st.ming_stage,
                      "shown": (list(g.hands[i]) if (g is not None and st.ming
                                                    and room.phase in ("bidding", "playing")) else None),
                      "landlord": bool(g is not None and g.landlord == i),
                      "count": len(g.hands[i]) if g is not None else 0})
    s["room"] = {
        "code": room.code, "name": room.name, "phase": room.phase, "round": room.round,
        "seats": seats, "you_seat": p.seat,
        "hand": list(g.hands[p.seat]) if g is not None else [],
        "bottom": list(g.bottom) if g is not None and g.landlord is not None else [],
        "turn": g.turn if g is not None else -1,
        "deadline": int(room.deadline * 1000) if room.deadline else 0,
        "phase_dur": room.phase_dur,
        "base": g.base if g is not None else 0,
        "highest": g.highest if g is not None else 0,
        "bid_stage": getattr(g, "bid_stage", "") if g is not None else "",
        "call_seat": getattr(g, "call_seat", -1) if g is not None else -1,
        "robs": getattr(g, "robs", 0) if g is not None else 0,
        "rob_mult": 2 ** getattr(g, "robs", 0) if g is not None else 1,
        "bombs": g.bombs if g is not None else 0,
        "ming_mult": room.ming_mult,
        "bid_start": int(room.bid_start * 1000) if room.bid_start else 0,
        "play_at": int(room.play_at * 1000) if room.play_at else 0,
        "last": ({"seat": g.last["seat"], "cards": list(g.last["cards"]),
                  "kind": g.last["hand"]["type"]} if g is not None and g.last else None),
        "result": g.result if g is not None else None,
        "hands": ([list(h) for h in g.hands] if g is not None and room.phase == "over" else None),
        "start_in": max(0, int((room.start_at - time.time()) * 1000)) if room.start_at else 0,
    }
    return s


def ddz_push():
    for p in list(ddz_players.values()):
        ddz_send(p, ddz_state_for(p))


def ddz_arm(room):
    """给当前行动的人设倒计时；AI 电脑/手动托管走后台请求，普通托管用短间隔。"""
    room.ai_token += 1
    room.ai_pending = None
    g = room.game
    if g is None or room.phase not in ("bidding", "playing") or g.phase not in ("bidding", "playing"):
        room.deadline = 0.0
        room.phase_dur = 0.0
        return
    seat = g.turn
    st = room.seats[seat] if 0 <= seat < 3 else None
    if g.phase == "playing" and room.play_at and time.time() < room.play_at:
        # 发牌 / 整理牌序阶段：先不启动任何行动（含电脑请求），到点再继续
        room.deadline = room.play_at
        room.phase_dur = 0.0
        return
    dur = DDZ_BID_SEC if g.phase == "bidding" else DDZ_PLAY_SEC
    use_ai = bool(st is not None and st.auto and (st.bot or st.manual_auto or st.gone)
                  and ddz_ai.is_ready())
    if use_ai and g.phase == "playing" and not g.moves(seat):
        use_ai = False              # 没有能压的牌：直接由规则托管过牌
    if st is not None and st.auto:
        if use_ai:
            cfg = ddz_ai.load_config()
            dur = float(cfg.get("timeout_sec") or 12.0) + 0.5
        else:
            dur = DDZ_BOT_SEC
    room.phase_dur = dur
    room.deadline = time.time() + dur
    if use_ai:
        ddz_ai_start(room, seat, g)


def ddz_ai_start(room, seat, g):
    """在持锁状态下抓取局面快照，然后交给后台线程请求模型。"""
    cfg = ddz_ai.load_config()
    if g.phase == "bidding":
        kind = "bid"
        options = ddz_ai.bid_options(g)
    else:
        kind = "play"
        options = ddz_ai.play_options(g, seat, cfg)
        if not options or (len(options) == 1 and options[0].get("pass")):
            return
    names = [st.name if st is not None else "座位%d" % i for i, st in enumerate(room.seats)]
    snap = ddz_ai.make_snapshot(g, seat, names)
    token = room.ai_token
    room.ai_pending = {"token": token, "seat": seat, "kind": kind}
    threading.Thread(target=ddz_ai_worker,
                     args=(room, token, seat, kind, snap, options, cfg),
                     daemon=True, name="ddz-ai").start()


def ddz_ai_worker(room, token, seat, kind, snap, options, cfg):
    """后台线程：请求模型；返回后校验局面未变化再执行，失败回退到规则策略。"""
    idx, err_text, reason = None, None, ""
    try:
        idx, err_text, _raw, reason = ddz_ai.choose(cfg, snap, kind, options)
    except Exception as e:
        idx, err_text = None, str(e)
    with LOCK:
        if ddz_rooms.get(room.code) is not room:
            return
        pend = room.ai_pending
        if not pend or pend.get("token") != token:
            return
        g = room.game
        st = room.seats[seat] if 0 <= seat < 3 else None
        if (g is None or st is None or not st.auto
                or not (st.bot or st.manual_auto or st.gone)
                or g.turn != seat or room.phase not in ("bidding", "playing")):
            return
        if not ddz_ai.is_ready():
            idx, err_text = None, "AI 已关闭"
        proposed = None
        if cfg.get("rule_veto", False) and idx is not None and 0 <= idx < len(options) and kind == "play":
            opt = options[idx]
            why = None if opt.get("pass") else ddz.veto(
                g.hands[seat], opt.get("cards") or [], g.strategy_ctx(seat))
            if why:                     # 模型选了规则明确禁止的一手：直接回退规则
                proposed = ddz_ai.describe_option(kind, opt)
                idx, err_text = None, "策略否决：%s" % why
        room.ai_pending = None
        ok, action_err, action_text = False, None, ""
        if idx is not None and 0 <= idx < len(options):
            opt = options[idx]
            if kind == "bid" and g.phase == "bidding" and "score" in opt:
                raw = opt.get("score") or 0
                if g.bid_stage == "call":
                    bid_act = "call" if raw > 0 else "pass"
                else:
                    bid_act = "rob" if raw >= 2 else "norob"
                action_err = ddz_do_bid(room, seat, bid_act)
            elif kind == "play" and g.phase == "playing":
                if opt.get("pass"):
                    action_err = ddz_do_pass(room, seat)
                else:
                    action_err = ddz_do_play(room, seat, opt.get("cards") or [])
            else:
                action_err = "决策阶段已变化"
            if action_err:
                err_text = action_err
            else:
                ok = True
                action_text = ddz_ai.describe_option(kind, opt)
        if not ok:
            if (room.game is g and g.turn == seat
                    and room.phase in ("bidding", "playing") and room.ai_token == token):
                room.ai_pending = None
                print("[DDZ AI] 回退规则 room=%s seat=%d reason=%s"
                      % (room.code, seat, str(err_text or "未知")[:160]), flush=True)
                ddz_auto(room)
                action_text = ddz_ai.describe_last(st.last)
        else:
            print("[DDZ AI] room=%s seat=%d %s=%d" % (room.code, seat, kind, idx), flush=True)
        if action_text:
            note = ""
            if not ok:
                note = str(err_text or "模型失败")
            ddz_bcast_ai(room, {
                "type": "ai_log", "ts": int(time.time() * 1000), "round": room.round,
                "seat": seat, "name": st.name, "kind": kind,
                "action": action_text, "reason": reason,
                "proposed": proposed or "",
                "fallback": not ok, "note": note,
            })
        ddz_push()


def ddz_start(room):
    room.round += 1
    room.game = ddz.Game(random.Random())
    room.phase = "bidding"
    room.start_at = 0.0
    room.play_at = 0.0      # 进入出牌阶段时才设置，与前端发牌动画对齐
    room.bid_start = time.time()
    room.ming_mult = 0
    for st in room.seats:
        if st is not None:
            st.bids = []
            st.last = None
            st.again = False
            st.ming = 0
            st.ming_stage = ""
    ddz_sync_auto(room)
    ddz_arm(room)


def ddz_settle(room):
    """一局结束：累加积分，释放托管/已离开的座位。"""
    g = room.game
    for i, st in enumerate(room.seats):
        if st is not None:
            st.score += g.result["deltas"][i]
            st.again = False
    room.phase = "over"
    room.deadline = 0.0
    room.phase_dur = 0.0
    room.start_at = 0.0
    room.play_at = 0.0
    room.ai_token += 1
    room.ai_pending = None
    for i, st in enumerate(room.seats):
        if st is None:
            continue
        pl = ddz_players.get(st.cid)
        if not st.bot and (st.gone or pl is None or not pl.online):
            room.seats[i] = None
            if pl is not None and pl.room is room:
                pl.room = None
                pl.seat = -1
    ddz_dissolve_if_empty(room)


def ddz_has_human(room):
    """房间里是否还有真人玩家（电脑和主动离开的座位不算）。"""
    return any(st is not None and not st.bot and not st.gone for st in room.seats)


def ddz_dissolve_if_empty(room):
    """真人都走了、只剩电脑时解散房间；常驻大厅 0000 只清空回到等待状态。"""
    if ddz_has_human(room):
        return False
    if (room.code == "0000" and room.phase == "waiting" and room.game is None
            and not any(room.seats)):
        return False                # 大厅本来就已经是空的等待状态
    for st in room.seats:
        if st is not None:
            pl = ddz_players.get(st.cid)
            if pl is not None and pl.room is room:
                pl.room = None
                pl.seat = -1
    if room.code == "0000":
        room.seats = [None, None, None]
        room.game = None
        room.phase = "waiting"
        room.deadline = 0.0
        room.phase_dur = 0.0
        room.start_at = 0.0
        room.round = 0
        room.bot_seq = 0
        room.ai_token += 1
        room.ai_pending = None
        room.chat_log = []
        room.ai_log = []
    else:
        ddz_rooms.pop(room.code, None)
    return True


def ddz_leave(p):
    room = p.room
    if room is None:
        return
    i = p.seat
    st = room.seats[i] if 0 <= i < 3 else None
    p.room = None
    p.seat = -1
    if st is None or st.cid != p.cid:
        return
    if room.phase in ("bidding", "playing"):
        st.gone = True              # 本局由电脑托管到结束
        st.auto = True
        g = room.game
        if g is not None and g.turn == i:
            ddz_arm(room)           # 正好轮到该座位：立刻切到电脑托管
    else:
        room.seats[i] = None
        room.start_at = 0.0
    ddz_dissolve_if_empty(room)


def ddz_join(p, code):
    room = ddz_rooms.get(code)
    if room is None:
        return "房间不存在"
    i = ddz_seat_of(room, p.cid)
    if i >= 0:                      # 已经在房间里：只同步昵称
        st = room.seats[i]
        st.name = p.name
        if not st.gone:
            return None
        if p.room is not None and p.room is not room:
            ddz_leave(p)
        old_auto = st.auto
        st.gone = False             # 离开后重新加入：恢复真人操作
        p.room = room
        p.seat = i
        ddz_sync_auto(room)
        for m in room.chat_log:
            ddz_send(p, m)
        for m in room.ai_log:
            ddz_send(p, m)
        g = room.game
        if (room.phase in ("bidding", "playing") and g is not None
                and g.turn == i and st.auto != old_auto):
            ddz_arm(room)
        return None
    if p.room is not None:
        ddz_leave(p)
    free = [i for i, st in enumerate(room.seats) if st is None]
    if not free:
        return "房间已满"
    i = free[0]
    room.seats[i] = DSeat(p.cid, p.name)
    p.room = room
    p.seat = i
    for m in room.chat_log:
        ddz_send(p, m)
    for m in room.ai_log:
        ddz_send(p, m)
    ddz_ready(room)
    return None


def ddz_do_bid(room, seat, action):
    g = room.game
    deals = g.deals
    err = g.bid(seat, action)
    if err:
        return err
    g.ming_mult = max(1, int(getattr(g, "ming_mult", 1) or 1), room.ming_mult)
    st = room.seats[seat]
    act = action if isinstance(action, str) else ("call" if action > 0 else "pass")
    if act not in ("call", "pass", "rob", "norob"):
        act = "call" if act not in ("pass", "norob") else "pass"
    if g.deals != deals:            # 三家都不叫，重新发牌
        for s in room.seats:
            if s is not None:
                s.bids = []
                s.last = None
    else:
        st.bids.append(act)
        st.last = {"type": "bid", "act": act}
    if g.phase == "playing":
        room.phase = "playing"
        room.play_at = time.time() + DDZ_HOLD_SEC   # 从现在起等收牌+发牌+整理牌序结束
        for s in room.seats:       # 叫地主结束，桌面清空
            if s is not None:
                s.last = None
    ddz_arm(room)
    return None


def ddz_do_play(room, seat, cards):
    g = room.game
    if room.play_at and time.time() < room.play_at:
        return "发牌/整理牌序中，请稍候"
    err = g.play(seat, cards)
    if err:
        return err
    room.seats[seat].last = {"type": "play", "cards": list(g.last["cards"]),
                             "kind": g.last["hand"]["type"]}
    if g.phase == "over":
        ddz_settle(room)
    else:
        ddz_arm(room)
    return None


def ddz_do_pass(room, seat):
    g = room.game
    if room.play_at and time.time() < room.play_at:
        return "发牌/整理牌序中，请稍候"
    err = g.pass_turn(seat)
    if err:
        return err
    room.seats[seat].last = {"type": "pass"}
    if g.last is None:              # 两家不出，桌面清空
        for s in room.seats:
            if s is not None:
                s.last = None
    ddz_arm(room)
    return None


def ddz_do_ming(room, seat):
    """明牌：按选择的时机给不同倍数，明牌者叫分优先，手牌对全场公开。"""
    g = room.game
    st = room.seats[seat] if 0 <= seat < 3 else None
    if g is None or st is None or room.phase not in ("bidding", "playing"):
        return "现在不能明牌"
    if st.ming:
        return "你已经明牌了"
    now = time.time()
    if g.phase == "bidding":
        t = now - room.bid_start
        if t < 0.9:
            mult, label = 5, "发牌前"
        elif t < 3.0:
            mult, label = 4, "发牌中"
        elif t < 6.2:
            mult, label = 3, "发牌中"
        else:
            return "已过明牌时机"
    elif g.phase == "playing":
        # 收完底牌：发牌动画结束、且还没有人出过牌
        if now - room.bid_start < 6.0:
            return "底牌还未收完，稍后再明牌"
        if any(g.cards_played) or any(g.plays):
            return "已经有人出牌，不能再明牌"
        mult, label = 2, "收完底牌"
    else:
        return "现在不能明牌"
    st.ming = mult
    st.ming_stage = label
    room.ming_mult = max(room.ming_mult, mult)
    g.ming_mult = max(1, int(getattr(g, "ming_mult", 1) or 1), room.ming_mult)
    # 叫分优先权：还没人叫分时，明牌者先叫
    if g.phase == "bidding" and not g.bid_log:
        g.turn = seat
        g.first_bidder = seat
        room.deadline = 0.0
        room.phase_dur = 0.0
        ddz_arm(room)
    m = {"type": "chat", "kind": "sys", "text": "%s 明牌（%s ×%d）" % (st.name, label, mult),
         "ts": int(time.time() * 1000)}
    ddz_bcast_chat(room, m)
    return None


def ddz_auto(room):
    """轮到电脑/托管座位或超时：电脑按牌力叫分，出牌按规则评估选最优的一手。"""
    g = room.game
    if g is None or room.phase not in ("bidding", "playing"):
        return
    seat = g.turn
    st = room.seats[seat]
    if st is None:
        return
    act, arg = g.bot_move(seat) if (st.bot or st.manual_auto or st.gone) else g.auto_move(seat)
    if act == "bid":
        ddz_do_bid(room, seat, arg)
    elif act == "play":
        ddz_do_play(room, seat, arg)
    else:
        ddz_do_pass(room, seat)


def ddz_act_join(p, d):
    name = str(d.get("name", "")).strip()[:12]
    if name:
        p.name = name
    return ddz_join(p, str(d.get("room", "") or "0000").strip())


def ddz_act_create(p, d):
    nick = str(d.get("name", "")).strip()[:12]
    if nick:
        p.name = nick
    name = str(d.get("room_name", "")).strip()[:16] or ("%s的房间" % p.name)
    for _ in range(100):
        code = str(random.randint(1000, 9999))
        if code not in ddz_rooms:
            break
    else:
        return "房间号分配失败，请重试"
    ddz_rooms[code] = DRoom(code, name)
    return ddz_join(p, code)


def ddz_act_leave(p, d=None):
    ddz_leave(p)
    return None


def ddz_act_auto(p, d=None):
    """真人手动开启/取消托管；当前回合立刻按新状态重设倒计时。"""
    room = p.room
    if room is None:
        return "你不在房间里"
    st = room.seats[p.seat] if 0 <= p.seat < len(room.seats) else None
    if st is None or st.bot:
        return "当前座位不支持托管"
    if st.gone:
        return "你已离开房间"
    if isinstance(d, dict) and d.get("enabled") is not None:
        new_val = bool(d.get("enabled"))
    else:
        new_val = not st.manual_auto
    if st.manual_auto == new_val:
        return None
    old_auto = st.auto
    st.manual_auto = new_val
    ddz_sync_auto(room)
    if (room.phase in ("bidding", "playing") and room.game is not None
            and room.game.turn == p.seat and st.auto != old_auto):
        ddz_arm(room)
    return None


def ddz_act_again(p, d=None):
    room = p.room
    if room is None or room.phase != "over":
        return "现在不能再来一局"
    st = room.seats[p.seat] if 0 <= p.seat < 3 else None
    if st is None:
        return "你已经不在座位上"
    st.again = True
    ddz_ready(room)
    return None


def ddz_ready(room):
    """等待阶段满座后定时发牌；结算阶段真人全部准备后发牌（电脑视为已准备）。"""
    if not all(room.seats):
        room.start_at = 0.0
        return
    if room.phase == "waiting":
        if not room.start_at:
            room.start_at = time.time() + DDZ_START_SEC
    elif room.phase == "over" and all(s.again or s.bot for s in room.seats):
        ddz_start(room)


def ddz_act_add_bot(p, d=None):
    room = p.room
    if room is None:
        return "你不在房间里"
    if room.phase not in ("waiting", "over"):
        return "对局进行中，不能添加电脑"
    free = [i for i, st in enumerate(room.seats) if st is None]
    if not free:
        return "房间已满"
    room.bot_seq += 1
    st = DSeat("bot-%d%04d" % (int(time.time() * 1000), random.randint(0, 9999)),
               "电脑%d" % room.bot_seq)
    st.bot = True
    st.auto = True
    room.seats[free[0]] = st
    ddz_ready(room)
    return None


def ddz_act_remove_bot(p, d):
    room = p.room
    if room is None:
        return "你不在房间里"
    if room.phase not in ("waiting", "over"):
        return "对局进行中，不能移除电脑"
    try:
        i = int(d.get("seat", -1))
    except (TypeError, ValueError):
        i = -1
    st = room.seats[i] if 0 <= i < 3 else None
    if st is None or not st.bot:
        return "这个座位不是电脑"
    room.seats[i] = None
    ddz_ready(room)
    return None


def ddz_act_bid(p, d):
    room = p.room
    if room is None or room.game is None or room.phase != "bidding":
        return "现在不是叫地主阶段"
    if room.game.turn != p.seat:
        return "还没轮到你"
    act = d.get("act")
    if act not in ("call", "pass", "rob", "norob"):
        try:                                  # 兼容旧版按分数叫分
            act = "call" if int(d.get("score", 0)) > 0 else "pass"
        except (TypeError, ValueError):
            return "叫地主操作无效"
    return ddz_do_bid(room, p.seat, act)


def ddz_act_play(p, d):
    room = p.room
    if room is None or room.game is None or room.phase != "playing":
        return "现在不是出牌阶段"
    if room.game.turn != p.seat:
        return "还没轮到你出牌"
    cards = d.get("cards")
    if not isinstance(cards, list):
        return "出牌参数错误"
    return ddz_do_play(room, p.seat, cards)


def ddz_act_pass(p, d=None):
    room = p.room
    if room is None or room.game is None or room.phase != "playing":
        return "现在不是出牌阶段"
    if room.game.turn != p.seat:
        return "还没轮到你出牌"
    return ddz_do_pass(room, p.seat)


def ddz_act_ming(p, d=None):
    room = p.room
    if room is None or room.game is None:
        return "当前不在对局中"
    return ddz_do_ming(room, p.seat)


def ddz_bcast_chat(room, m):
    room.chat_log.append(m)
    del room.chat_log[:-60]
    for st in room.seats:
        if st is None or st.bot:
            continue
        pl = ddz_players.get(st.cid)
        if pl is not None:
            ddz_send(pl, m)


def ddz_bcast_ai(room, m):
    """广播一条 AI 决策记录给房间里的真人玩家。"""
    room.ai_log.append(m)
    del room.ai_log[:-40]
    for st in room.seats:
        if st is None or st.bot:
            continue
        pl = ddz_players.get(st.cid)
        if pl is not None:
            ddz_send(pl, m)


def ddz_act_chat(p, d):
    room = p.room
    text = str(d.get("text", "")).strip()[:100]
    if room is None or not text:
        return None
    m = {"type": "chat", "kind": "user", "cid": p.cid, "name": p.name, "text": text,
         "ts": int(time.time() * 1000)}
    ddz_bcast_chat(room, m)
    return None


def ddz_act_sticker(p, d):
    room = p.room
    name = os.path.basename(str(d.get("name", "")))
    if room is None or name not in sticker_list():
        return "表情不存在"
    m = {"type": "chat", "kind": "sticker", "cid": p.cid, "name": p.name,
         "url": sticker_url(name), "ts": int(time.time() * 1000)}
    ddz_bcast_chat(room, m)
    return None


DDZ_ACTIONS = {
    "ddz_join": ddz_act_join,
    "ddz_create": ddz_act_create,
    "ddz_leave": ddz_act_leave,
    "ddz_again": ddz_act_again,
    "ddz_add_bot": ddz_act_add_bot,
    "ddz_remove_bot": ddz_act_remove_bot,
    "ddz_auto": ddz_act_auto,
    "ddz_bid": ddz_act_bid,
    "ddz_play": ddz_act_play,
    "ddz_pass": ddz_act_pass,
    "ddz_ming": ddz_act_ming,
    "ddz_chat": ddz_act_chat,
    "ddz_sticker": ddz_act_sticker,
}


def ddz_dispatch(p, d):
    """返回 (错误信息, 额外字段)。提示只读，不改变状态。"""
    t = d.get("type")
    if t == "ddz_hint":
        room = p.room
        if room is None or room.game is None or room.phase != "playing":
            return "现在不是出牌阶段", None
        if room.game.turn != p.seat:
            return "还没轮到你出牌", None
        try:
            idx = int(d.get("idx", 0))
        except (TypeError, ValueError):
            idx = 0
        moves = room.game.moves(p.seat)
        if not moves:
            return "没有能压过的牌", None
        return None, {"cards": moves[idx % len(moves)], "count": len(moves)}
    fn = DDZ_ACTIONS.get(t)
    if fn is None:
        return "未知操作", None
    return fn(p, d), None


def ddz_ticker():
    while True:
        time.sleep(0.2)
        now = time.time()
        with LOCK:
            changed = False
            for room in list(ddz_rooms.values()):
                before = [st.auto if st is not None else None for st in room.seats]
                ddz_sync_auto(room)
                after = [st.auto if st is not None else None for st in room.seats]
                if before != after:
                    changed = True
                    g0 = room.game
                    cur = g0.turn if g0 is not None and 0 <= g0.turn < 3 else -1
                    if room.phase in ("bidding", "playing") and cur >= 0 and before[cur] != after[cur]:
                        ddz_arm(room)
                if room.phase == "waiting":
                    if all(room.seats) and room.start_at and now >= room.start_at:
                        ddz_start(room)
                        changed = True
                        continue
                    if not all(room.seats):
                        room.start_at = 0.0
                if room.phase in ("waiting", "over"):
                    for i, st in enumerate(room.seats):
                        if st is None or st.gone or st.bot:
                            continue
                        pl = ddz_players.get(st.cid)
                        if pl is None or (not pl.online and now - pl.last_seen > DDZ_OFFLINE_SEC):
                            room.seats[i] = None
                            room.start_at = 0.0
                            if pl is not None and pl.room is room:
                                pl.room = None
                                pl.seat = -1
                            changed = True
                    if ddz_dissolve_if_empty(room):
                        continue
                elif room.phase == "playing" and room.play_at and now >= room.play_at:
                    room.play_at = 0.0
                    ddz_arm(room)
                    changed = True
                elif room.deadline and now >= room.deadline:
                    ddz_auto(room)
                    changed = True
            for p in list(ddz_players.values()):
                if not p.online and p.room is None and now - p.last_seen > OFFLINE_GRACE:
                    ddz_players.pop(p.cid, None)
            if changed:
                ddz_push()


# ---------------------------------------------------------------- 炸金花
ZJH_TURN_SEC = max(1.0, float(os.environ.get("ZJH_TURN_SEC", "25")))
ZJH_START_SEC = max(0.2, float(os.environ.get("ZJH_START_SEC", "2")))
ZJH_BOT_SEC = max(0.1, float(os.environ.get("ZJH_BOT_SEC", "0.9")))
ZJH_OFFLINE_SEC = max(1.0, float(os.environ.get("ZJH_OFFLINE_SEC", "20")))
ZJH_MAX_SEATS = 10
ZJH_BAN_SEC = 10 * 60
ZJH_MODES = {
    "high": {"name": "高端局", "initial": 10000, "base": 50},
    "road": {"name": "路边一条", "initial": 1000, "base": 10},
    "item": {"name": "道具赛", "initial": 1000000, "base": 100},
}
ZJH_MODE_ORDER = ("high", "road", "item")
# 道具赛道具获取规则
ZJH_ITEM_KEYS = ("swap", "peek")  # 道具赛道具：换牌 / 透视
ZJH_ITEM_INIT = 1                # 初始每种道具各 1 个
ZJH_ITEM_DROP_EVERY = (2, 4)     # 天降道具：每隔 2-4 局随机触发一次
ZJH_ITEM_DROP_TOTAL = (1, 2)     # 每次全场共随机发放 1-2 个（对象和道具都随机）
ZJH_ITEM_BIG_WIN_GAIN = 50000     # 单局净赢 >= 50000 分 触发大赢家奖励
ZJH_ITEM_STREAK_WIN = 3          # 3 连胜奖励 1 个
ZJH_REVIVE_HANDS = 10
ZJH_REVIVE_OPTIONS = (
    {"id": "small", "name": "轻量续命", "grant_ratio": 0.5, "target_ratio": 1.0},
    {"id": "standard", "name": "标准续命", "grant_ratio": 1.0, "target_ratio": 1.5},
    {"id": "big", "name": "高额续命", "grant_ratio": 2.0, "target_ratio": 3.0},
)
ZJH_BANS_FILE = os.path.join(HERE, "zjh_bans.json")
zjh_bans = {}


def zjh_load_bans():
    try:
        with open(ZJH_BANS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        now = time.time()
        if isinstance(data, dict):
            for k, v in data.items():
                try:
                    if isinstance(v, dict):
                        until = float(v.get("until") or 0)
                        sec = int(v.get("sec") or ZJH_BAN_SEC)
                    else:
                        until = float(v)
                        sec = ZJH_BAN_SEC
                except (TypeError, ValueError):
                    continue
                if until > now:
                    zjh_bans[str(k)] = {"until": until, "sec": sec}
    except (OSError, ValueError):
        pass


def zjh_save_bans():
    try:
        now = time.time()
        data = {}
        for k, v in zjh_bans.items():
            if isinstance(v, dict):
                if float(v.get("until") or 0) > now:
                    data[k] = {"until": float(v["until"]), "sec": int(v.get("sec") or ZJH_BAN_SEC)}
            elif float(v) > now:
                data[k] = {"until": float(v), "sec": ZJH_BAN_SEC}
        tmp = ZJH_BANS_FILE + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, ZJH_BANS_FILE)
    except OSError:
        pass


def zjh_ban_until(user):
    user = str(user or "").strip()
    if not user:
        return 0.0
    rec = zjh_bans.get(user, 0.0)
    until = float(rec.get("until") or 0) if isinstance(rec, dict) else float(rec or 0)
    if until <= time.time():
        if user in zjh_bans:
            zjh_bans.pop(user, None)
            zjh_save_bans()
        return 0.0
    return until


def zjh_ban_seconds(user):
    user = str(user or "").strip()
    rec = zjh_bans.get(user)
    if isinstance(rec, dict):
        return int(rec.get("sec") or ZJH_BAN_SEC)
    return ZJH_BAN_SEC


def zjh_ban_user(user, seconds=None):
    user = str(user or "").strip()
    if not user:
        return
    sec = max(1, int(seconds or ZJH_BAN_SEC))
    zjh_bans[user] = {"until": time.time() + sec, "sec": sec}
    zjh_save_bans()


def zjh_revive_options(room):
    init = room.initial_score
    return [
        {"id": "leave", "name": "离开房间", "desc": "移出本场并禁玩 10 分钟",
         "grant": 0, "target": 0, "hands": 0},
        *[
            {"id": o["id"], "name": o["name"],
             "desc": "领取 %d 分，%d 局内达到 %d 分，否则禁玩 30 分钟" % (
                 int(init * o["grant_ratio"]), ZJH_REVIVE_HANDS, int(init * o["target_ratio"])),
             "grant": int(init * o["grant_ratio"]),
             "target": int(init * o["target_ratio"]),
             "hands": ZJH_REVIVE_HANDS}
            for o in ZJH_REVIVE_OPTIONS
        ],
    ]


zjh_load_bans()

zjh_players = {}
zjh_rooms = {}


class ZPlayer:
    def __init__(self, cid):
        self.cid = cid
        self.user = ""
        self.name = "玩家" + cid[:4].upper()
        self.room = None
        self.seat = -1
        self.q = queue.Queue(maxsize=4000)
        self.conn = None
        self.online = True
        self.last_seen = time.time()


class ZSeat:
    def __init__(self, cid, name, score=0, user=""):
        self.cid = cid
        self.user = user
        self.name = name
        self.score = score
        self.auto = False
        self.manual_auto = False
        self.gone = False
        self.bot = False
        self.bot_mode = ""
        self.again = False
        self.revive_used = False
        self.revive_pending = False
        self.revive_challenge = None
        self.last = None


class ZRoom:
    def __init__(self, code, name, mode="high"):
        self.code = code
        self.name = name
        self.mode = mode if mode in ZJH_MODES else "high"
        self.mode_name = ZJH_MODES[self.mode]["name"]
        self.initial_score = ZJH_MODES[self.mode]["initial"]
        self.base = ZJH_MODES[self.mode]["base"]
        self.seats = [None] * ZJH_MAX_SEATS
        self.game = None
        self.phase = "waiting"
        self.deadline = 0.0
        self.phase_dur = 0.0
        self.start_at = 0.0
        self.round = 0
        self.bot_seq = 0
        self.chat_log = []
        self.log = []
        self.compare_event = None
        self.compare_seq = 0
        self.items = [{"swap": 0, "peek": 0} for _ in range(ZJH_MAX_SEATS)]
        self.win_streak = [0] * ZJH_MAX_SEATS
        self.item_drop_in = None
        # 激进人机对手超注可信度统计（跨局保留，按座位）
        self.reads = [{} for _ in range(ZJH_MAX_SEATS)]


def zjh_send(p, msg):
    try:
        p.q.put_nowait(msg)
    except queue.Full:
        pass


def zjh_reset_seat_data(room, i):
    if 0 <= i < len(room.seats):
        room.items[i] = {"swap": ZJH_ITEM_INIT, "peek": ZJH_ITEM_INIT} if room.mode == "item" \
            else {"swap": 0, "peek": 0}
        room.win_streak[i] = 0
        room.reads[i] = {}


def zjh_seat_of(room, cid):
    for i, st in enumerate(room.seats):
        if st is not None and st.cid == cid:
            return i
    return -1


def zjh_sync_auto(room):
    for st in room.seats:
        if st is None:
            continue
        pl = zjh_players.get(st.cid)
        st.auto = st.bot or st.gone or st.manual_auto or not (pl is not None and pl.online)


def zjh_log(room, text, to=None):
    """写入行动日志；to 为座位号时仅该座位玩家可见（用于道具等私密信息）。"""
    room.log.append((to, text))
    del room.log[:-200]


def zjh_state_for(p):
    now_ts = time.time()
    now = int(now_ts * 1000)
    ban_until = zjh_ban_until(p.user)
    s = {"type": "zjh_state", "now": now,
         "modes": [{"id": k, "name": ZJH_MODES[k]["name"], "initial": ZJH_MODES[k]["initial"],
                    "base": ZJH_MODES[k]["base"]}
                   for k in ZJH_MODE_ORDER],
         "you": {"cid": p.cid, "name": p.name,
                 "ban_until": int(ban_until * 1000),
                 "ban_remaining": max(0, int((ban_until - now_ts) * 1000)),
                 "ban_sec": zjh_ban_seconds(p.user) if ban_until > now_ts else 0,
                 "revive_pending": False, "revive_challenge": None, "revive_options": [],
                 "can_loan": False, "revive_used": False,
                 "items": {"swap": 0, "peek": 0}},
         "lobby": {"rooms": [{"code": r.code, "name": r.name, "phase": r.phase, "round": r.round,
                              "mode": r.mode, "mode_name": r.mode_name, "initial_score": r.initial_score,
                              "base": r.base,
                              "count": sum(1 for x in r.seats if x is not None),
                              "max": len(r.seats),
                              "names": _room_seat_names(r, zjh_players)}
                             for r in sorted(zjh_rooms.values(), key=lambda x: x.code)]}}
    room = p.room
    if room is None:
        s["room"] = None
        return s
    g = room.game
    you_st = room.seats[p.seat] if 0 <= p.seat < len(room.seats) else None
    if you_st is not None:
        can_loan = bool(
            room.mode == "item" and not you_st.bot and not you_st.gone
            and not you_st.revive_used and not you_st.revive_challenge
            and not you_st.revive_pending)
        s["you"]["revive_pending"] = bool(you_st.revive_pending)
        s["you"]["revive_challenge"] = you_st.revive_challenge
        s["you"]["revive_used"] = bool(you_st.revive_used)
        s["you"]["can_loan"] = can_loan
        s["you"]["revive_options"] = zjh_revive_options(room) \
            if (you_st.revive_pending or can_loan) else []
        s["you"]["items"] = g.items_left_for(p.seat) if g is not None else (
            dict(room.items[p.seat]) if room.mode == "item" and 0 <= p.seat < len(room.seats)
            else {"swap": 0, "peek": 0})
        peeks = {}
        if g is not None and 0 <= p.seat < len(room.seats):
            pk = g.peeks.get(p.seat)
            if pk and isinstance(pk.get("target"), int):
                peeks[str(pk["target"])] = {
                    "cards": list(pk.get("cards") or []), "text": pk.get("text", ""),
                    "stale": bool(pk.get("stale"))}
        s["you"]["peeks"] = peeks
    seats = []
    for i, st in enumerate(room.seats):
        if st is None:
            seats.append({"seat": i, "empty": True})
            continue
        pl = zjh_players.get(st.cid)
        seats.append({"seat": i, "empty": False, "cid": st.cid, "name": st.name, "score": st.score,
                      "chips_left": g.available(i) if g is not None else st.score,
                      "online": bool(pl is not None and pl.online), "auto": st.auto, "bot": st.bot,
                      "bot_mode": st.bot_mode,
                      "bot_mode_name": zjh.BOT_MODES.get(st.bot_mode, {}).get("name", ""),
                      "gone": st.gone, "manual_auto": st.manual_auto, "again": st.again,
                      "revive_pending": st.revive_pending,
                      "revive_challenge": st.revive_challenge,
                      "seen": bool(g is not None and g.seen[i]),
                      "alive": bool(g is not None and g.alive[i]),
                      "folded": bool(g is not None and g.folded[i]),
                      "last": st.last})
    hand = list(g.hands[p.seat]) if g is not None and 0 <= p.seat < len(room.seats) else []
    seen = bool(g is not None and 0 <= p.seat < len(room.seats) and g.seen[p.seat])
    s["room"] = {
        "code": room.code, "name": room.name, "phase": room.phase, "round": room.round,
        "mode": room.mode, "mode_name": room.mode_name, "initial_score": room.initial_score,
        "base": g.base if g is not None else room.base,
        "seats": seats, "you_seat": p.seat, "hand": hand, "seen": seen,
        "max_players": len(room.seats),
        "occupied": sum(1 for x in room.seats if x is not None),
        "hand_text": zjh.classify(hand)["text"] if hand and (seen or room.phase == "over") else "",
        "turn": g.turn if g is not None else -1,
        "round_no": g.round_no() if g is not None else 0,
        "stake": g.stake if g is not None else room.base,
        "raise_max": g.max_raise_for(p.seat) if g is not None and 0 <= p.seat < len(room.seats) else 0,
        "raise_levels": list(g.raise_levels) if g is not None else [v * room.base for v in zjh.RAISE_LEVELS],
        "pot": g.pot if g is not None else 0,
        "deadline": int(room.deadline * 1000) if room.deadline else 0,
        "phase_dur": room.phase_dur,
        "result": g.result if g is not None else None,
        "log": [t for (to, t) in room.log if to is None or to == p.seat][-200:],
        "compare_event": room.compare_event,
        "items_enabled": bool(g is not None and g.items_enabled),
        "item_pool": sorted(g.item_pool()) if g is not None and g.items_enabled else [],
        "start_in": max(0, int((room.start_at - time.time()) * 1000)) if room.start_at else 0,
    }
    return s


def zjh_push():
    for p in list(zjh_players.values()):
        zjh_send(p, zjh_state_for(p))


def zjh_arm(room):
    g = room.game
    if g is None or room.phase != "playing" or g.phase != "playing":
        room.deadline = 0.0
        room.phase_dur = 0.0
        return
    seat = g.turn
    st = room.seats[seat] if 0 <= seat < len(room.seats) else None
    dur = ZJH_BOT_SEC if st is not None and st.auto else ZJH_TURN_SEC
    room.phase_dur = dur
    room.deadline = time.time() + dur


def zjh_start(room):
    active = [st is not None for st in room.seats]
    seats = [i for i, on in enumerate(active) if on]
    if len(seats) < 2:
        room.start_at = 0.0
        return
    room.round += 1
    road = max(1, sum(1 for x in room.seats if x is not None))
    room.game = zjh.Game(random.Random(), first=random.choice(seats),
                         players=len(room.seats), active=active, base=room.base,
                         scores=[st.score if st is not None else 0 for st in room.seats],
                         bot_modes=[st.bot_mode if st is not None and st.bot else None for st in room.seats],
                         items=(room.mode == "item"), items_init=room.items,
                         reads_init=room.reads)
    room.phase = "playing"
    room.start_at = 0.0
    room.log = [(None, "新一局开始，每人底注 %d 分（%d 人）" % (room.base, road))]
    room.compare_event = None
    for st in room.seats:
        if st is not None:
            st.last = None
            st.again = False
    zjh_sync_auto(room)
    zjh_arm(room)


def zjh_drop_human(room, i, st, seconds, log_text=""):
    zjh_ban_user(st.user or st.name, seconds)
    if log_text:
        zjh_log(room, log_text)
    room.seats[i] = None
    pl = zjh_players.get(st.cid)
    if pl is not None and pl.room is room:
        pl.room = None
        pl.seat = -1


def zjh_bust_zero(room):
    for i, st in enumerate(list(room.seats)):
        if st is None:
            continue
        if st.bot:
            if st.score > 0:
                continue
            old = st.bot_mode
            opts = [k for k in zjh.BOT_MODE_KEYS if k != old] or list(zjh.BOT_MODE_KEYS)
            st.bot_mode = random.choice(opts)
            st.score = room.initial_score
            zjh_log(room, "%s 积分归零，切换为「%s」模式并补充 %d 分" % (
                st.name, zjh.BOT_MODES[st.bot_mode]["name"], st.score))
            continue
        if st.revive_challenge:
            ch = st.revive_challenge
            if st.score >= int(ch.get("target") or 0):
                target = ch.get("target")
                st.revive_challenge = None
                zjh_log(room, "%s 完成续命挑战：积分达到 %d 分，挑战成功" % (st.name, st.score))
                continue
            if st.score <= 0:
                st.revive_challenge = None
                zjh_drop_human(room, i, st, 30 * 60,
                               "%s 续命挑战中积分归零，挑战失败，移出本场并禁玩 30 分钟" % st.name)
                continue
            ch["hands_left"] = int(ch.get("hands_left", ZJH_REVIVE_HANDS)) - 1
            if ch["hands_left"] <= 0:
                target = ch.get("target")
                hands = ch.get("hands", ZJH_REVIVE_HANDS)
                st.revive_challenge = None
                zjh_drop_human(room, i, st, 30 * 60,
                               "%s 未在 %d 局内达到 %d 分，续命挑战失败，移出本场并禁玩 30 分钟" % (
                                   st.name, hands, target))
            else:
                zjh_log(room, "%s 续命挑战：当前 %d 分，目标 %d 分，剩余 %d 局" % (
                    st.name, st.score, ch.get("target"), ch["hands_left"]))
            continue
        if st.revive_pending:
            continue
        if st.score <= 0:
            if st.revive_used:
                zjh_drop_human(room, i, st, 30 * 60,
                               "%s 积分再次归零，移出本场并禁玩 30 分钟" % st.name)
            else:
                st.revive_pending = True
                st.again = False
                zjh_log(room, "%s 积分首次归零，请选择：离开房间（禁玩 10 分钟）或再拿一次积分（未达目标禁玩 30 分钟）" % st.name)


def zjh_item_rewards(room, g):
    """道具赛结算发放道具：随机天降、大赢家奖励、连胜奖励。"""
    if room.mode != "item" or g is None or not g.result:
        return
    res = g.result
    n = len(room.seats)
    occupied = [i for i, st in enumerate(room.seats) if st is not None]
    if not occupied:
        return
    winner = res.get("winner")
    deltas = res.get("deltas") or []
    active = g.active if isinstance(getattr(g, "active", None), (list, tuple)) else [True] * n

    # 1) 天降道具：不定局次后，全场共随机发放 1-2 个随机道具，获得者和道具种类都随机
    if room.item_drop_in is None:
        room.item_drop_in = random.randint(*ZJH_ITEM_DROP_EVERY)
    room.item_drop_in -= 1
    if room.item_drop_in <= 0:
        room.item_drop_in = random.randint(*ZJH_ITEM_DROP_EVERY)
        total = random.randint(*ZJH_ITEM_DROP_TOTAL)
        awards = {}
        for _ in range(total):
            i = random.choice(occupied)
            key = random.choice(ZJH_ITEM_KEYS)
            d = awards.setdefault(i, {})
            d[key] = d.get(key, 0) + 1
        for i, counts in awards.items():
            zjh_item_award(room, i, counts, "🎁 天降道具")

    # 2) 大赢家奖励：单局净赢达到 50000 分
    gain = 0
    if winner is not None and 0 <= winner < len(deltas):
        try:
            gain = int(deltas[winner])
        except (TypeError, ValueError):
            gain = 0
    if winner is not None and gain >= ZJH_ITEM_BIG_WIN_GAIN:
        zjh_item_award(room, winner, {random.choice(ZJH_ITEM_KEYS): 1},
                       "💰 大赢家奖励（单局净赢 %d 分）" % gain)

    # 3) 连胜奖励
    for i in occupied:
        if i == winner:
            room.win_streak[i] += 1
            if room.win_streak[i] % ZJH_ITEM_STREAK_WIN == 0:
                zjh_item_award(room, i, {random.choice(ZJH_ITEM_KEYS): 1},
                               "🔥 连胜奖励（%d 连胜）" % room.win_streak[i])
        else:
            room.win_streak[i] = 0


def zjh_item_award(room, seat, counts, reason):
    st = room.seats[seat] if 0 <= seat < len(room.seats) else None
    if st is None:
        return
    for k in ZJH_ITEM_KEYS:
        cnt = int(counts.get(k, 0))
        if cnt <= 0:
            continue
        room.items[seat][k] += cnt
        zjh_log(room, "%s：%s 获得「%s」×%d" % (reason, st.name, zjh.ITEM_NAMES[k], cnt))


def zjh_settle(room):
    g = room.game
    for i, st in enumerate(room.seats):
        if st is not None:
            st.score += g.result["deltas"][i]
            st.again = False
    winner = room.seats[g.result["winner"]]
    zjh_log(room, "本局结束：%s 赢得底池 %d 分（%s）" % (
        winner.name if winner is not None else "座位", g.result["pot"], g.result["reason"]))
    zjh_item_rewards(room, g)
    room.phase = "over"
    room.deadline = 0.0
    room.phase_dur = 0.0
    room.start_at = 0.0
    zjh_bust_zero(room)
    for i, st in enumerate(room.seats):
        if st is None:
            continue
        pl = zjh_players.get(st.cid)
        if not st.bot and (st.gone or pl is None or not pl.online):
            room.seats[i] = None
            if pl is not None and pl.room is room:
                pl.room = None
                pl.seat = -1
    zjh_dissolve_if_empty(room)


def zjh_has_human(room):
    return any(st is not None and not st.bot and not st.gone for st in room.seats)


def zjh_dissolve_if_empty(room):
    if zjh_has_human(room):
        return False
    if (room.code == "0000" and room.phase == "waiting" and room.game is None
            and not any(room.seats)):
        return False
    for st in room.seats:
        if st is not None:
            pl = zjh_players.get(st.cid)
            if pl is not None and pl.room is room:
                pl.room = None
                pl.seat = -1
    if room.code == "0000":
        room.seats = [None] * ZJH_MAX_SEATS
        room.game = None
        room.phase = "waiting"
        room.deadline = 0.0
        room.phase_dur = 0.0
        room.start_at = 0.0
        room.round = 0
        room.bot_seq = 0
        room.chat_log = []
        room.log = []
        room.compare_event = None
        room.compare_seq = 0
        room.items = [{"swap": 0, "peek": 0} for _ in range(ZJH_MAX_SEATS)]
        room.win_streak = [0] * ZJH_MAX_SEATS
        room.item_drop_in = None
    else:
        zjh_rooms.pop(room.code, None)
    return True


def zjh_leave(p):
    room = p.room
    if room is None:
        return
    i = p.seat
    st = room.seats[i] if 0 <= i < len(room.seats) else None
    p.room = None
    p.seat = -1
    if st is None or st.cid != p.cid:
        return
    if st.revive_pending:
        st.revive_pending = False
        zjh_ban_user(st.user or st.name, ZJH_BAN_SEC)
        zjh_log(room, "%s 选择离开房间，禁玩 10 分钟" % st.name)
    if room.phase == "playing":
        st.gone = True
        st.auto = True
        if room.game is not None and room.game.turn == i:
            zjh_arm(room)
    else:
        room.seats[i] = None
        room.start_at = 0.0
    if not zjh_dissolve_if_empty(room) and room.phase == "over":
        zjh_ready(room)


def zjh_join(p, code):
    room = zjh_rooms.get(code)
    if room is None:
        return "房间不存在"
    until = zjh_ban_until(p.user)
    if until > time.time():
        mins = max(1, int((until - time.time() + 59) // 60))
        return "禁玩中，%d 分钟内无法进入炸金花模式" % mins
    i = zjh_seat_of(room, p.cid)
    if i >= 0:
        st = room.seats[i]
        st.name = p.name
        st.user = p.user or st.user
        if not st.gone:
            return None
        if p.room is not None and p.room is not room:
            zjh_leave(p)
        old_auto = st.auto
        st.gone = False
        p.room = room
        p.seat = i
        zjh_sync_auto(room)
        for m in room.chat_log:
            zjh_send(p, m)
        g = room.game
        if (room.phase == "playing" and g is not None and g.turn == i and st.auto != old_auto):
            zjh_arm(room)
        return None
    if p.room is not None:
        zjh_leave(p)
    free = [i for i, st in enumerate(room.seats) if st is None]
    if not free:
        return "房间已满（最多 %d 人）" % len(room.seats)
    i = free[0]
    room.seats[i] = ZSeat(p.cid, p.name, room.initial_score, p.user)
    zjh_reset_seat_data(room, i)
    p.room = room
    p.seat = i
    for m in room.chat_log:
        zjh_send(p, m)
    zjh_ready(room)
    return None


def zjh_ready(room):
    occupied = [st for st in room.seats if st is not None]
    if room.phase == "waiting":
        if len(occupied) < 2:
            room.start_at = 0.0
        elif len(occupied) == len(room.seats) and not room.start_at:
            room.start_at = time.time() + ZJH_START_SEC
    elif room.phase == "over":
        if (len(occupied) >= 2
                and not any(s.revive_pending for s in occupied)
                and all(s.again or s.bot for s in occupied)):
            zjh_start(room)


def zjh_do_look(room, seat):
    g = room.game
    err = g.look(seat)
    if err:
        return err
    st = room.seats[seat]
    st.last = {"type": "look"}
    zjh_log(room, "%s 看牌" % st.name)
    return None


def zjh_do_call(room, seat):
    g = room.game
    err = g.call(seat)
    if err:
        return err
    st = room.seats[seat]
    st.last = dict(g.last)
    kind = "跟注" if g.last.get("seen") else "暗跟"
    zjh_log(room, "%s %s %d 分" % (st.name, kind, g.last.get("amount", 0)))
    if g.phase == "over":
        zjh_settle(room)
    else:
        zjh_arm(room)
    return None


def zjh_do_raise(room, seat, target=None):
    g = room.game
    err = g.raise_bet(seat, target)
    if err:
        return err
    st = room.seats[seat]
    st.last = dict(g.last)
    kind = "加注到" if g.last.get("seen") else "暗加到"
    zjh_log(room, "%s %s %d，下注 %d 分（当前注 %d）" % (
        st.name, kind, g.stake, g.last.get("amount", 0), g.stake))
    if g.phase == "over":
        zjh_settle(room)
    else:
        zjh_arm(room)
    return None


def zjh_do_compare(room, seat, target):
    g = room.game
    err = g.compare(seat, target)
    if err:
        return err
    st = room.seats[seat]
    last = dict(g.last)
    st.last = last
    target_st = room.seats[last["target"]] if 0 <= last.get("target", -1) < len(room.seats) else None
    winner = room.seats[last["winner"]]
    loser = room.seats[last["loser"]]
    if loser is not None:
        loser.last = {"type": "out", "text": "比牌出局"}
    dark = bool(last.get("dark"))
    room.compare_seq += 1
    room.compare_event = {
        "id": "%d-%d" % (int(time.time() * 1000), room.compare_seq),
        "initiator": seat,
        "target": last.get("target", -1),
        "winner": last["winner"],
        "loser": last["loser"],
        "winner_name": winner.name if winner is not None else "座位",
        "loser_name": loser.name if loser is not None else "座位",
        "dark": dark,
    }
    zjh_log(room, "%s %s %s 比牌，%s 胜出" % (
        st.name, "暗开" if dark else "与",
        target_st.name if target_st is not None else "对手",
        winner.name if winner is not None else "座位"))
    if g.phase == "over":
        zjh_settle(room)
    else:
        zjh_arm(room)
    return None


def zjh_do_item(room, seat, kind, target):
    g = room.game
    if kind == "peek":
        err = g.use_item_peek(seat, target)
        if err:
            return err
        st = room.seats[seat]
        st.last = dict(g.last)
        t_seat = g.last.get("target", -1)
        tst = room.seats[t_seat] if 0 <= t_seat < len(room.seats) else None
        zjh_log(room, "你使用道具「透视」，查看了 %s 的手牌：%s（仅自己可见）" % (
            tst.name if tst is not None else "对手", g.last.get("text", "")), to=seat)
        return None
    if kind == "self":
        tgt = seat
    else:
        tgt = target
    err = g.use_item(seat, tgt)
    if err:
        return err
    st = room.seats[seat]
    st.last = dict(g.last)
    t_seat = g.last.get("target", -1)
    if t_seat == seat:
        zjh_log(room, "你使用道具「换牌」，随机更换了自己的手牌并进入暗牌状态（仅自己可见）", to=seat)
    else:
        tst = room.seats[t_seat] if 0 <= t_seat < len(room.seats) else None
        zjh_log(room, "你使用道具「换牌」，随机更换了 %s 的手牌（仅自己可见）" % (
            tst.name if tst is not None else "对手"), to=seat)
    return None


def zjh_do_fold(room, seat):
    g = room.game
    err = g.fold(seat)
    if err:
        return err
    st = room.seats[seat]
    st.last = {"type": "fold", "text": "主动弃牌"}
    zjh_log(room, "%s 主动弃牌" % st.name)
    if g.phase == "over":
        zjh_settle(room)
    else:
        zjh_arm(room)
    return None


def zjh_auto(room):
    g = room.game
    if g is None or room.phase != "playing" or g.phase != "playing":
        return
    seat = g.turn
    st = room.seats[seat] if 0 <= seat < len(room.seats) else None
    if st is None:
        return
    if st.bot and g.items_enabled:
        pick = g.bot_item(seat)
        if pick is not None:
            zjh_do_item(room, seat, pick[0], pick[1])
            if pick[0] == "swap" and pick[1] == seat:
                # 电脑换完自己的牌后立刻看牌，本回合继续按新牌决策
                g.look(seat)
    was_seen = g.seen[seat]
    act, arg = g.bot_move(seat)
    if not was_seen and g.seen[seat]:
        st.last = {"type": "look"}
        zjh_log(room, "%s 看牌" % st.name)
    if act == "call":
        err = zjh_do_call(room, seat)
    elif act == "raise":
        err = zjh_do_raise(room, seat, arg)
    elif act == "compare":
        err = zjh_do_compare(room, seat, arg)
    else:
        err = zjh_do_fold(room, seat)
    if err and g.phase == "playing" and g.turn == seat:
        zjh_do_fold(room, seat)


def zjh_act_join(p, d):
    name = str(d.get("name", "")).strip()[:12]
    if name:
        p.name = name
    return zjh_join(p, str(d.get("room", "") or "0000").strip())


def zjh_act_create(p, d):
    until = zjh_ban_until(p.user)
    if until > time.time():
        mins = max(1, int((until - time.time() + 59) // 60))
        return "禁玩中，%d 分钟内无法进入炸金花模式" % mins
    nick = str(d.get("name", "")).strip()[:12]
    if nick:
        p.name = nick
    mode = str(d.get("mode", "") or "high").strip()
    if mode not in ZJH_MODES:
        return "模式无效，请重新选择"
    name = str(d.get("room_name", "")).strip()[:16] or ("%s的房间" % p.name)
    for _ in range(100):
        code = str(random.randint(1000, 9999))
        if code not in zjh_rooms:
            break
    else:
        return "房间号分配失败，请重试"
    zjh_rooms[code] = ZRoom(code, name, mode)
    return zjh_join(p, code)


def zjh_act_leave(p, d=None):
    zjh_leave(p)
    return None


def zjh_act_auto(p, d=None):
    room = p.room
    if room is None:
        return "你不在房间里"
    st = room.seats[p.seat] if 0 <= p.seat < len(room.seats) else None
    if st is None or st.bot:
        return "当前座位不支持托管"
    if st.gone:
        return "你已离开房间"
    if isinstance(d, dict) and d.get("enabled") is not None:
        new_val = bool(d.get("enabled"))
    else:
        new_val = not st.manual_auto
    if st.manual_auto == new_val:
        return None
    old_auto = st.auto
    st.manual_auto = new_val
    zjh_sync_auto(room)
    if (room.phase == "playing" and room.game is not None
            and room.game.turn == p.seat and st.auto != old_auto):
        zjh_arm(room)
    return None


def zjh_act_again(p, d=None):
    room = p.room
    if room is None or room.phase != "over":
        return "现在不能再来一局"
    st = room.seats[p.seat] if 0 <= p.seat < len(room.seats) else None
    if st is None:
        return "你已经不在座位上"
    if st.revive_pending:
        return "请先选择积分归零后的处理方式"
    st.again = True
    zjh_ready(room)
    return None


def zjh_act_revive(p, d=None):
    room = p.room
    if room is None:
        return "你不在房间里"
    st = room.seats[p.seat] if 0 <= p.seat < len(room.seats) else None
    if st is None or st.bot:
        return "当前不需要选择"
    pending = bool(st.revive_pending)
    can_loan = bool(
        room.mode == "item" and not pending and not st.gone
        and not st.revive_used and not st.revive_challenge)
    if not pending and not can_loan:
        return "当前不需要选择"
    choice = str((d or {}).get("choice", "")).strip()
    if choice == "leave":
        if not pending:
            return "天火三玄变不能选择离开房间"
        st.revive_pending = False
        st.again = False
        zjh_drop_human(room, p.seat, st, ZJH_BAN_SEC,
                       "%s 选择离开房间，禁玩 10 分钟" % st.name)
        if p.room is room:
            p.room = None
            p.seat = -1
        if not zjh_dissolve_if_empty(room) and room.phase == "over":
            zjh_ready(room)
        return None
    opt = next((o for o in ZJH_REVIVE_OPTIONS if o["id"] == choice), None)
    if opt is None:
        return "无效的选择"
    init = room.initial_score
    grant = int(init * opt["grant_ratio"])
    target = int(init * opt["target_ratio"])
    if pending:
        st.score = grant
    else:
        # 天火三玄变：直接在当前积分上增加，并让进行中的本局立刻可用
        st.score += grant
        g = room.game
        if g is not None and isinstance(g.scores, list) and p.seat < len(g.scores):
            g.scores[p.seat] += grant
    st.revive_used = True
    st.revive_pending = False
    st.again = False
    st.revive_challenge = {
        "option": choice, "name": opt["name"], "grant": grant, "target": target,
        "hands": ZJH_REVIVE_HANDS, "hands_left": ZJH_REVIVE_HANDS,
    }
    if pending:
        zjh_log(room, "%s 选择「%s」：领取 %d 分，限 %d 局内达到 %d 分，否则移出本场并禁玩 30 分钟" % (
            st.name, opt["name"], grant, ZJH_REVIVE_HANDS, target))
    else:
        zjh_log(room, "%s 发动天火三玄变「%s」：获得 %d 分，限 %d 局内达到 %d 分，否则移出本场并禁玩 30 分钟" % (
            st.name, opt["name"], grant, ZJH_REVIVE_HANDS, target))
    zjh_ready(room)
    return None


def zjh_act_start(p, d=None):
    room = p.room
    if room is None:
        return "你不在房间里"
    if room.phase != "waiting":
        return "现在不能开始游戏"
    occupied = sum(1 for st in room.seats if st is not None)
    if occupied < 2:
        return "至少需要 2 名玩家才能开始"
    if room.start_at:
        return None
    room.start_at = time.time() + ZJH_START_SEC
    return None


def zjh_act_add_bot(p, d=None):
    room = p.room
    if room is None:
        return "你不在房间里"
    if room.phase not in ("waiting", "over"):
        return "对局进行中，不能添加电脑"
    free = [i for i, st in enumerate(room.seats) if st is None]
    if not free:
        return "房间已满（最多 %d 人）" % len(room.seats)
    room.bot_seq += 1
    st = ZSeat("zbot-%d%04d" % (int(time.time() * 1000), random.randint(0, 9999)),
               "电脑%d" % room.bot_seq, room.initial_score)
    st.bot = True
    st.bot_mode = random.choice(zjh.BOT_MODE_KEYS)
    st.auto = True
    room.seats[free[0]] = st
    zjh_reset_seat_data(room, free[0])
    zjh_ready(room)
    return None


def zjh_act_remove_bot(p, d):
    room = p.room
    if room is None:
        return "你不在房间里"
    if room.phase not in ("waiting", "over"):
        return "对局进行中，不能移除电脑"
    try:
        i = int(d.get("seat", -1))
    except (TypeError, ValueError):
        i = -1
    st = room.seats[i] if 0 <= i < len(room.seats) else None
    if st is None or not st.bot:
        return "这个座位不是电脑"
    room.seats[i] = None
    if room.phase == "waiting":
        room.start_at = 0.0
    zjh_ready(room)
    return None


def zjh_act_turn_check(p):
    room = p.room
    if room is None or room.game is None or room.phase != "playing":
        return None, "现在不是对局阶段"
    if room.game.turn != p.seat:
        return None, "还没轮到你"
    if not room.game.alive[p.seat]:
        return None, "你已弃牌"
    return room, None


def zjh_act_look(p, d=None):
    room, err = zjh_act_turn_check(p)
    if err:
        return err
    return zjh_do_look(room, p.seat)


def zjh_act_call(p, d=None):
    room, err = zjh_act_turn_check(p)
    if err:
        return err
    return zjh_do_call(room, p.seat)


def zjh_act_raise(p, d):
    room, err = zjh_act_turn_check(p)
    if err:
        return err
    return zjh_do_raise(room, p.seat, d.get("stake"))


def zjh_act_compare(p, d):
    room, err = zjh_act_turn_check(p)
    if err:
        return err
    return zjh_do_compare(room, p.seat, d.get("target"))


def zjh_act_item(p, d):
    room, err = zjh_act_turn_check(p)
    if err:
        return err
    if room.mode != "item":
        return "只有道具赛模式可以使用道具"
    kind = str(d.get("kind", "swap")).strip() or "swap"
    if kind not in ("swap", "peek", "self", "other"):
        return "道具类型无效"
    return zjh_do_item(room, p.seat, kind, d.get("target"))


def zjh_act_fold(p, d=None):
    room, err = zjh_act_turn_check(p)
    if err:
        return err
    return zjh_do_fold(room, p.seat)


def zjh_bcast_chat(room, m):
    room.chat_log.append(m)
    del room.chat_log[:-60]
    for st in room.seats:
        if st is None or st.bot:
            continue
        pl = zjh_players.get(st.cid)
        if pl is not None:
            zjh_send(pl, m)


def zjh_act_chat(p, d):
    room = p.room
    text = str(d.get("text", "")).strip()[:100]
    if room is None or not text:
        return None
    m = {"type": "chat", "kind": "user", "cid": p.cid, "name": p.name, "text": text,
         "ts": int(time.time() * 1000)}
    zjh_bcast_chat(room, m)
    return None


def zjh_act_sticker(p, d):
    room = p.room
    name = os.path.basename(str(d.get("name", "")))
    if room is None or name not in sticker_list():
        return "表情不存在"
    m = {"type": "chat", "kind": "sticker", "cid": p.cid, "name": p.name,
         "url": sticker_url(name), "ts": int(time.time() * 1000)}
    zjh_bcast_chat(room, m)
    return None


ZJH_ACTIONS = {
    "zjh_join": zjh_act_join,
    "zjh_create": zjh_act_create,
    "zjh_leave": zjh_act_leave,
    "zjh_again": zjh_act_again,
    "zjh_revive": zjh_act_revive,
    "zjh_start": zjh_act_start,
    "zjh_add_bot": zjh_act_add_bot,
    "zjh_remove_bot": zjh_act_remove_bot,
    "zjh_auto": zjh_act_auto,
    "zjh_look": zjh_act_look,
    "zjh_call": zjh_act_call,
    "zjh_raise": zjh_act_raise,
    "zjh_compare": zjh_act_compare,
    "zjh_fold": zjh_act_fold,
    "zjh_item": zjh_act_item,
    "zjh_chat": zjh_act_chat,
    "zjh_sticker": zjh_act_sticker,
}


def zjh_dispatch(p, d):
    fn = ZJH_ACTIONS.get(d.get("type"))
    if fn is None:
        return "未知操作", None
    return fn(p, d), None


def zjh_ticker():
    while True:
        time.sleep(0.2)
        now = time.time()
        with LOCK:
            changed = False
            for room in list(zjh_rooms.values()):
                before = [st.auto if st is not None else None for st in room.seats]
                zjh_sync_auto(room)
                after = [st.auto if st is not None else None for st in room.seats]
                if before != after:
                    changed = True
                    g0 = room.game
                    cur = g0.turn if g0 is not None and 0 <= g0.turn < len(room.seats) else -1
                    if room.phase == "playing" and cur >= 0 and before[cur] != after[cur]:
                        zjh_arm(room)
                if room.phase == "waiting":
                    occupied = sum(1 for st in room.seats if st is not None)
                    if occupied >= 2 and room.start_at and now >= room.start_at:
                        zjh_start(room)
                        changed = True
                        continue
                    if occupied < 2:
                        room.start_at = 0.0
                if room.phase in ("waiting", "over"):
                    removed = False
                    for i, st in enumerate(room.seats):
                        if st is None or st.gone or st.bot:
                            continue
                        pl = zjh_players.get(st.cid)
                        if pl is None or (not pl.online and now - pl.last_seen > ZJH_OFFLINE_SEC):
                            if st.revive_pending:
                                st.revive_pending = False
                                zjh_ban_user(st.user or st.name, ZJH_BAN_SEC)
                                zjh_log(room, "%s 掉线离场，禁玩 10 分钟" % st.name)
                            room.seats[i] = None
                            room.start_at = 0.0
                            removed = True
                            if pl is not None and pl.room is room:
                                pl.room = None
                                pl.seat = -1
                            changed = True
                    if zjh_dissolve_if_empty(room):
                        continue
                    if removed and room.phase == "over":
                        zjh_ready(room)
                elif room.deadline and now >= room.deadline:
                    zjh_auto(room)
                    changed = True
            for p in list(zjh_players.values()):
                if not p.online and p.room is None and now - p.last_seen > OFFLINE_GRACE:
                    zjh_players.pop(p.cid, None)
            if changed:
                zjh_push()


# ---------------------------------------------------------------- HTTP
def _room_seat_names(room, pmap):
    names = []
    for st in getattr(room, "seats", []) or []:
        if st is None or getattr(st, "bot", False) or getattr(st, "gone", False):
            continue
        if st.name not in ALLOWED_USERS:
            continue
        pl = pmap.get(st.cid)
        if pl is not None and getattr(pl, "online", False):
            names.append(st.name)
    return names


def presence_snapshot():
    locs = {name: [] for name in ALLOWED_USERS}

    def add(module_id, module_name, pl):
        name = getattr(pl, "name", "")
        if name not in locs or not getattr(pl, "online", False):
            return
        room = getattr(pl, "room", None)
        code = getattr(room, "code", "") if room is not None else ""
        rname = getattr(room, "name", "") if room is not None else ""
        item = {"module_id": module_id, "module": module_name,
                "room_code": code, "room_name": rname or "大厅"}
        if item not in locs[name]:
            locs[name].append(item)

    for pl in list(players.values()):
        add("draw", "你画我猜", pl)
    for pl in list(ddz_players.values()):
        add("ddz", "斗地主", pl)
    for pl in list(zjh_players.values()):
        add("zjh", "xx工作台", pl)
    out = []
    for name in ALLOWED_USERS:
        items = locs[name]
        out.append({"name": name, "online": bool(items), "locations": items,
                    "text": name + ("在此" if items else "离线")})
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, body, ctype, code=200, cache="no-store", extra_headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200, extra_headers=None):
        self._send(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", code, extra_headers=extra_headers)

    def _redirect(self, location, extra_headers=None):
        body = b""
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _cookie(self, name):
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v.strip()
        return ""

    def _auth_user(self):
        return auth_user_from_token(self._cookie(AUTH_COOKIE))

    def _file(self, name, ctype="text/html; charset=utf-8"):
        try:
            with open(os.path.join(HERE, name), "rb") as f:
                self._send(f.read(), ctype)
        except FileNotFoundError:
            self._json({"error": "%s 缺失" % name}, 500)

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/login", "/login.html"):
            self._file("login.html")
            return
        if u.path == "/logout":
            self._redirect("/login", [("Set-Cookie", "%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax" % AUTH_COOKIE)])
            return
        if u.path == "/presence.js":
            self._file("presence.js", "application/javascript; charset=utf-8")
            return
        if u.path == "/bg.js":
            self._file("bg.js", "application/javascript; charset=utf-8")
            return
        if u.path == "/hand.png":
            self._file("hand.png", "image/png")
            return
        if self._auth_user() is None:
            if u.path in ("/", "/index.html", "/draw", "/draw.html", "/ddz", "/ddz.html",
                          "/zjh", "/zjh.html"):
                nxt = u.path + (("?" + u.query) if u.query else "")
                self._redirect("/login?next=" + quote(nxt, safe="/"))
            else:
                self._json({"error": "请先登录"}, 401)
            return
        if u.path in ("/", "/index.html"):
            self._file("index.html")
        elif u.path in ("/draw", "/draw.html"):
            self._file("draw.html")
        elif u.path in ("/ddz", "/ddz.html"):
            self._file("ddz.html")
        elif u.path in ("/zjh", "/zjh.html"):
            self._file("zjh.html")
        elif u.path.startswith("/bg/"):
            name = os.path.basename(unquote(u.path[len("/bg/"):]))
            if not re.fullmatch(r"bg[0-9]{1,2}\.jpg", name):
                self._json({"error": "not found"}, 404)
                return
            try:
                with open(os.path.join(BG_DIR, name), "rb") as f:
                    self._send(f.read(), "image/jpeg", cache="max-age=86400")
            except OSError:
                self._json({"error": "not found"}, 404)
        elif u.path == "/api/events":
            self._sse((parse_qs(u.query).get("cid") or [""])[0])
        elif u.path == "/api/ddz/events":
            self._ddz_sse((parse_qs(u.query).get("cid") or [""])[0])
        elif u.path == "/api/zjh/events":
            self._zjh_sse((parse_qs(u.query).get("cid") or [""])[0], self._auth_user())
        elif u.path == "/api/ddz/ai":
            self._json(ddz_ai.public_config())
        elif u.path == "/api/presence":
            with LOCK:
                data = {"ok": True, "users": presence_snapshot()}
            self._json(data)
        elif u.path == "/health":
            with LOCK:
                self._json({"ok": True, "players": len(players), "rooms": len(rooms),
                            "words": len(WORDS), "categories": len(CATEGORIES)})
        elif u.path == "/api/stickers":
            self._json({"stickers": [{"name": n, "url": sticker_url(n)}
                                     for n in sticker_list()]})
        elif u.path.startswith("/stickers/"):
            name = os.path.basename(unquote(u.path[len("/stickers/"):]))
            ctype = STICKER_EXT.get(os.path.splitext(name)[1].lower())
            if not ctype or name not in sticker_list():
                self._json({"error": "not found"}, 404)
                return
            try:
                with open(os.path.join(STICKER_DIR, name), "rb") as f:
                    self._send(f.read(), ctype, cache="max-age=3600")
            except OSError:
                self._json({"error": "not found"}, 404)
        else:
            self._json({"error": "not found"}, 404)

    def _sticker_upload(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > STICKER_MAX:
                raise ValueError
            data = self.rfile.read(n)
        except (ValueError, OSError):
            self._json({"ok": False, "error": "文件过大或请求格式错误"}, 400)
            return
        q = parse_qs(urlparse(self.path).query)
        filename = (q.get("name") or [""])[0]
        name, err = save_sticker(filename, data)
        if err:
            self._json({"ok": False, "error": err}, 400)
            return
        msg = {"type": "stickers", "stickers": [{"name": x, "url": sticker_url(x)} for x in sticker_list()]}
        with LOCK:
            for p in list(players.values()):
                send(p, msg)
            for p in list(ddz_players.values()):
                ddz_send(p, msg)
            for p in list(zjh_players.values()):
                zjh_send(p, msg)
        self._json({"ok": True, "name": name, "url": sticker_url(name)})

    def _ai_config_post(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 20000:
                raise ValueError
            d = json.loads(self.rfile.read(n).decode("utf-8"))
            if not isinstance(d, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            self._json({"ok": False, "error": "请求格式错误"}, 400)
            return
        try:
            ddz_ai.save_config(d)
        except ValueError as e:
            self._json({"ok": False, "error": str(e)}, 400)
            return
        with LOCK:
            ddz_push()
        self._json({"ok": True, "config": ddz_ai.public_config()})

    def _login_post(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 2000:
                raise ValueError
            d = json.loads(self.rfile.read(n).decode("utf-8"))
            if not isinstance(d, dict):
                raise ValueError
            name = str(d.get("name", "")).strip()
        except (ValueError, UnicodeDecodeError):
            self._json({"ok": False, "error": "请求格式错误"}, 400)
            return
        if name not in ALLOWED_USERS:
            self._json({"ok": False, "error": "你不是名单内人员，无法进入"}, 403)
            return
        cookie = "%s=%s; Path=/; HttpOnly; SameSite=Lax" % (AUTH_COOKIE, auth_token(name))
        self._json({"ok": True, "name": name}, extra_headers=[("Set-Cookie", cookie)])

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/login":
            self._login_post()
            return
        if path == "/api/logout":
            self._json({"ok": True}, extra_headers=[
                ("Set-Cookie", "%s=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax" % AUTH_COOKIE)])
            return
        if self._auth_user() is None:
            self._json({"error": "请先登录"}, 401)
            return
        if path == "/api/ddz/ai":
            self._ai_config_post()
            return
        if path == "/api/stickers/upload":
            self._sticker_upload()
            return
        if path not in ("/api/action", "/api/ddz/action", "/api/zjh/action"):
            self._json({"error": "not found"}, 404)
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > 500000:
                raise ValueError
            d = json.loads(self.rfile.read(n).decode("utf-8"))
            cid = str(d.get("cid", ""))
            if not cid or len(cid) > 64:
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            self._json({"error": "bad request"}, 400)
            return
        extra = None
        with LOCK:
            if path == "/api/ddz/action":
                p = ddz_players.get(cid)
                if p is None:
                    self._json({"error": "尚未连接，请刷新页面"}, 409)
                    return
                try:
                    err, extra = ddz_dispatch(p, d)
                except Exception as e:  # 单个玩家的坏请求不应影响其他人
                    err = "请求处理失败：%s" % e
                if err is None and d.get("type") != "ddz_hint":
                    ddz_push()
            elif path == "/api/zjh/action":
                p = zjh_players.get(cid)
                if p is None:
                    self._json({"error": "尚未连接，请刷新页面"}, 409)
                    return
                try:
                    err, extra = zjh_dispatch(p, d)
                except Exception as e:
                    err = "请求处理失败：%s" % e
                if err is None:
                    zjh_push()
            else:
                p = players.get(cid)
                if p is None:
                    self._json({"error": "尚未连接，请刷新页面"}, 409)
                    return
                try:
                    err = dispatch(p, d)
                except Exception as e:  # 单个玩家的坏请求不应影响其他人
                    err = "请求处理失败：%s" % e
        res = {"ok": err is None, "error": err}
        if extra:
            res.update(extra)
        self._json(res)

    def _sse(self, cid):
        if not cid or len(cid) > 64:
            self._json({"error": "bad cid"}, 400)
            return
        tok = uuid.uuid4().hex
        q = queue.Queue(maxsize=4000)   # 每个连接独立队列，避免旧连接抢走新连接的消息
        with LOCK:
            p = players.get(cid)
            if p is None:
                p = Player(cid)
                players[cid] = p
            p.q = q
            p.conn = tok
            p.online = True
            send(p, state_for(p))
            if p.room is not None:
                for m in p.room.chat_log:
                    send(p, chat_view(m, p.cid))
                send(p, {"type": "canvas_reset", "ops": p.room.ops})
        self._stream(p, q, tok)

    def _ddz_sse(self, cid):
        if not cid or len(cid) > 64:
            self._json({"error": "bad cid"}, 400)
            return
        tok = uuid.uuid4().hex
        q = queue.Queue(maxsize=4000)
        with LOCK:
            p = ddz_players.get(cid)
            if p is None:
                p = DPlayer(cid)
                ddz_players[cid] = p
            p.q = q
            p.conn = tok
            p.online = True
            if p.room is None:              # 掉线后回来：找回原座位
                for room in ddz_rooms.values():
                    i = ddz_seat_of(room, cid)
                    if i >= 0 and not room.seats[i].gone:
                        p.room = room
                        p.seat = i
                        break
            if p.room is not None:
                ddz_sync_auto(p.room)
            ddz_send(p, ddz_state_for(p))
            if p.room is not None:
                for m in p.room.chat_log:
                    ddz_send(p, m)
                for m in p.room.ai_log:
                    ddz_send(p, m)
            ddz_push()
        self._stream(p, q, tok, 3)

    def _zjh_sse(self, cid, auth_user=""):
        if not cid or len(cid) > 64:
            self._json({"error": "bad cid"}, 400)
            return
        tok = uuid.uuid4().hex
        q = queue.Queue(maxsize=4000)
        with LOCK:
            p = zjh_players.get(cid)
            if p is None:
                p = ZPlayer(cid)
                zjh_players[cid] = p
            if auth_user:
                p.user = auth_user
            p.q = q
            p.conn = tok
            p.online = True
            if p.room is None:
                for room in zjh_rooms.values():
                    i = zjh_seat_of(room, cid)
                    if i >= 0 and not room.seats[i].gone:
                        p.room = room
                        p.seat = i
                        break
            if p.room is not None:
                old_auto = (p.room.seats[p.seat].auto
                            if 0 <= p.seat < len(p.room.seats) and p.room.seats[p.seat] else None)
                zjh_sync_auto(p.room)
                st = p.room.seats[p.seat] if 0 <= p.seat < len(p.room.seats) else None
                if (p.room.phase == "playing" and p.room.game is not None
                        and p.room.game.turn == p.seat and st is not None and st.auto != old_auto):
                    zjh_arm(p.room)
            zjh_send(p, zjh_state_for(p))
            if p.room is not None:
                for m in p.room.chat_log:
                    zjh_send(p, m)
            zjh_push()
        self._stream(p, q, tok, 3)

    def _stream(self, p, q, tok, ping=12):
        """把队列里的消息写成 SSE，直到连接断开或被新连接顶替。"""
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                try:
                    msg = q.get(timeout=ping)
                except queue.Empty:
                    with LOCK:
                        if p.conn != tok:
                            break
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                self.wfile.write(b"data: " + json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with LOCK:
                if p.conn == tok:
                    p.conn = None
                    p.online = False
                    p.last_seen = time.time()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128
    allow_reuse_address = True


def lan_urls():
    urls = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 80))
        urls.append(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    for host in socket.gethostbyname_ex(socket.gethostname())[2]:
        if host not in urls and not host.startswith("127."):
            urls.append(host)
    return urls


if __name__ == "__main__":
    rooms["0000"] = Room("0000", "大厅")
    ddz_rooms["0000"] = DRoom("0000", "大厅")
    zjh_rooms["0000"] = ZRoom("0000", "大厅")
    threading.Thread(target=ticker, daemon=True).start()
    threading.Thread(target=sticker_watch, daemon=True).start()
    threading.Thread(target=ddz_ticker, daemon=True).start()
    threading.Thread(target=zjh_ticker, daemon=True).start()
    srv = Server(("0.0.0.0", PORT), Handler)
    print("你画我猜已启动，词库 %d 词 / %d 个分类" % (len(WORDS), len(CATEGORIES)))
    print("游戏选择页: http://127.0.0.1:%d/   （/draw 你画我猜，/ddz 斗地主，/zjh 炸金花）" % PORT)
    print("本机访问:   http://127.0.0.1:%d" % PORT)
    for ip in lan_urls():
        print("局域网访问: http://%s:%d" % (ip, PORT))
    print("按 Ctrl+C 停止")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
