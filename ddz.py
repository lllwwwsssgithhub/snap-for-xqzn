# -*- coding: utf-8 -*-
"""斗地主 · 纯规则引擎（不碰网络，可单独测试）

牌用 0..53 的整数表示：
    0..51  → 牌点 3..15（3..10, J, Q, K, A, 2），id // 4 + 3 = 牌点，id % 4 = 花色
    52     → 小王（牌点 16）
    53     → 大王（牌点 17）
花色只用于显示：0 黑桃 1 红桃 2 梅花 3 方片。
"""
import random
from collections import Counter
from itertools import combinations_with_replacement

SUITS = "♠♥♣♦"
RANK_TEXT = {3: "3", 4: "4", 5: "5", 6: "6", 7: "7", 8: "8", 9: "9", 10: "10",
             11: "J", 12: "Q", 13: "K", 14: "A", 15: "2", 16: "小王", 17: "大王"}
MAX_SEQ_RANK = 14          # 顺子/连对/飞机最高到 A，不含 2 和王
MAX_REDEALS = 3            # 连续这么多次都不叫后强制指定地主，避免无限重发


def rank_of(cid):
    if cid == 52:
        return 16
    if cid == 53:
        return 17
    return cid // 4 + 3


def suit_of(cid):
    return -1 if cid >= 52 else cid % 4


def card_text(cid):
    r = rank_of(cid)
    return RANK_TEXT[r] if r >= 16 else SUITS[suit_of(cid)] + RANK_TEXT[r]


def deck():
    return list(range(54))


def is_consec(sorted_ranks):
    return all(b == a + 1 for a, b in zip(sorted_ranks, sorted_ranks[1:]))


# ---------------------------------------------------------------- 牌型识别
def _hand(kind, main, length):
    return {"type": kind, "main": main, "len": length}


def _pick_body(cnt, k):
    """找出 k 个连续的、恰好 3 张的牌点（最高到 A），取顶张最大的一组。"""
    best = None
    for top in range(MAX_SEQ_RANK, k + 1, -1):        # 顶张最低是 3 + k - 1
        body = list(range(top - k + 1, top + 1))
        if all(cnt.get(r, 0) == 3 for r in body):
            best = body
            break
    return best


def classify(cards):
    """返回 {'type','main','len'}；不是合法牌型时返回 None。"""
    cards = list(cards)
    n = len(cards)
    if n == 0 or len(set(cards)) != n:
        return None
    ranks = [rank_of(c) for c in cards]
    cnt = Counter(ranks)
    if n == 2 and set(ranks) == {16, 17}:
        return _hand("rocket", 17, 2)
    if n == 4 and len(cnt) == 1:
        return _hand("bomb", ranks[0], 4)
    if n == 1:
        return _hand("single", ranks[0], 1)
    if n == 2:
        return _hand("pair", ranks[0], 2) if len(cnt) == 1 else None
    if n == 3:
        return _hand("triple", ranks[0], 3) if len(cnt) == 1 else None
    if n == 4:
        if sorted(cnt.values()) == [1, 3]:
            return _hand("triple_single", [r for r, v in cnt.items() if v == 3][0], 4)
        return None
    if n == 5 and sorted(cnt.values()) == [2, 3]:
        return _hand("triple_pair", [r for r, v in cnt.items() if v == 3][0], 5)

    top = max(ranks)
    if len(cnt) == n and n >= 5 and top <= MAX_SEQ_RANK and is_consec(sorted(ranks)):
        return _hand("straight", top, n)
    if n >= 6 and n % 2 == 0 and top <= MAX_SEQ_RANK and all(v == 2 for v in cnt.values()) \
            and is_consec(sorted(cnt)):
        return _hand("pair_straight", top, n)
    if n >= 6 and n % 3 == 0 and top <= MAX_SEQ_RANK and all(v == 3 for v in cnt.values()) \
            and is_consec(sorted(cnt)):
        return _hand("plane", top, n)

    if n >= 8 and n % 4 == 0:
        k = n // 4
        body = _pick_body(cnt, k)
        if body:
            rest = [r for r in cnt if r not in body]
            if sum(cnt[r] for r in rest) == k and not (16 in rest and 17 in rest):
                return _hand("plane_single", body[-1], n)
    if n >= 10 and n % 5 == 0:
        k = n // 5
        body = _pick_body(cnt, k)
        if body:
            rest = [r for r in cnt if r not in body]
            if len(rest) == k and all(cnt[r] == 2 for r in rest):
                return _hand("plane_pair", body[-1], n)

    if n == 6 and 4 in cnt.values():
        body = [r for r, v in cnt.items() if v == 4][0]
        rest = [r for r in cnt if r != body]
        if not (16 in rest and 17 in rest):      # 四带二单不能同时带双王
            return _hand("four_two_single", body, 6)
    if n == 8 and sorted(cnt.values()) == [2, 2, 4]:
        body = [r for r, v in cnt.items() if v == 4][0]
        return _hand("four_two_pair", body, 8)
    return None


def beats(a, b):
    """a 能否压过 b；b 为 None 表示首出（任意合法牌型都行）。"""
    if a is None:
        return False
    if b is None:
        return True
    if a["type"] == "rocket":
        return b["type"] != "rocket"
    if b["type"] == "rocket":
        return False
    if a["type"] == "bomb":
        return a["main"] > b["main"] if b["type"] == "bomb" else True
    if b["type"] == "bomb":
        return False
    return a["type"] == b["type"] and a["len"] == b["len"] and a["main"] > b["main"]


# ---------------------------------------------------------------- 提示生成
def _kicker_ways(cnt, exclude, k):
    """从 exclude 之外的牌点里取 k 张，列出所有取法（按牌点计数）。"""
    ranks = sorted(r for r in cnt if r not in exclude)
    out = []

    def rec(i, left, cur):
        if left == 0:
            out.append(dict(cur))
            return
        if i >= len(ranks):
            return
        r = ranks[i]
        for m in range(min(cnt[r], left), -1, -1):
            if m:
                cur[r] = m
            rec(i + 1, left - m, cur)
            if m:
                del cur[r]

    rec(0, k, {})
    return out


def _breaks_bomb(bomb_ranks, has_rocket, cards):
    """这手牌是否拆了炸弹或拆了双王（整炸不算拆）。"""
    used = Counter(rank_of(c) for c in cards)
    for r, m in used.items():
        if r in bomb_ranks and m < 4:
            return True
    if has_rocket and (16 in used) != (17 in used):
        return True
    return False


def splits_bomb(hand, cards):
    """按手牌判断：出这手牌会不会拆散炸弹/王炸。"""
    cnt = Counter(rank_of(c) for c in hand)
    return _breaks_bomb({r for r, v in cnt.items() if v == 4},
                        16 in cnt and 17 in cnt, cards)


def find_moves(hand, last=None):
    """列出能出的所有牌。

    last 为 None 表示首出，否则必须压过 last（{'type','main','len'}）。
    返回按「不拆炸弹、优先小牌、炸弹排最后」排序的列表，每手是升序的牌 id 列表。
    """
    by = {}
    for c in sorted(hand):
        by.setdefault(rank_of(c), []).append(c)
    cnt = {r: len(v) for r, v in by.items()}
    found = {}

    def add(pick):
        ids = []
        for r, m in pick.items():
            if m > cnt.get(r, 0):
                return
            ids.extend(by[r][:m])
        if not ids:
            return
        key = tuple(sorted(ids))
        if key in found:
            return
        h = classify(key)
        if h is not None and beats(h, last):
            found[key] = h

    def sub_runs(ranks, need):
        """ranks 里所有长度 >= need 的连续牌点区间。"""
        runs = []
        i = 0
        while i < len(ranks):
            j = i
            while j + 1 < len(ranks) and ranks[j + 1] == ranks[j] + 1:
                j += 1
            run = ranks[i:j + 1]
            for a in range(len(run)):
                for b in range(a + need, len(run) + 1):
                    runs.append(run[a:b])
            i = j + 1
        return runs

    def seq_runs(need):
        """所有长度 >= need 的连续牌点区间（最高到 A）。"""
        return sub_runs(sorted(r for r in cnt if r <= MAX_SEQ_RANK), need)

    triples = sorted(r for r in cnt if cnt[r] >= 3)
    if triples:
        for r in triples:
            add({r: 3})
            for s in cnt:
                if s != r:
                    add({r: 3, s: 1})
            for s in cnt:
                if s != r and cnt[s] >= 2:
                    add({r: 3, s: 2})
        for body in sub_runs([r for r in triples if r <= MAX_SEQ_RANK], 2):
            j = len(body)
            add({r: 3 for r in body})
            for way in _kicker_ways(cnt, body, j):
                pick = {r: 3 for r in body}
                pick.update(way)
                add(pick)
            pairs = [r for r in cnt if r not in body and cnt[r] >= 2]
            for combo in combinations_with_replacement(pairs, j):
                pick = {r: 3 for r in body}
                for r in combo:
                    pick[r] = pick.get(r, 0) + 2
                add(pick)
    for r in cnt:
        add({r: 1})
        if cnt[r] >= 2:
            add({r: 2})
        if cnt[r] == 4:
            add({r: 4})
            for way in _kicker_ways(cnt, [r], 2):
                if not (way.get(16) and way.get(17)):
                    pick = {r: 4}
                    pick.update(way)
                    add(pick)
            others = [s for s in cnt if s != r and cnt[s] >= 2]
            for a, b in combinations_with_replacement(others, 2):
                add({r: 4, a: 2, b: 2})
    for run in seq_runs(5):
        add({r: 1 for r in run})
    for run in seq_runs(3):
        if all(cnt[r] >= 2 for r in run):
            add({r: 2 for r in run})
    if 16 in cnt and 17 in cnt:
        add({16: 1, 17: 1})

    bomb_ranks = {r for r in cnt if cnt[r] == 4}
    has_rocket = 16 in cnt and 17 in cnt

    def key(item):
        ids, h = item
        return (1 if _breaks_bomb(bomb_ranks, has_rocket, ids) else 0,
                1 if h["type"] in ("bomb", "rocket") else 0,
                h["main"], h["len"], ids)

    return [list(ids) for ids, _ in sorted(found.items(), key=key)]


# ---------------------------------------------------------------- 策略评估
_CONTROL_COST = {14: 1.0, 15: 7.0, 16: 10.0, 17: 12.0}   # A / 2 / 小王 / 大王


def _longest_run(cnt, need, size):
    """最长的每点都至少有 need 张的连续区间（最高到 A）；不足 size 返回 None。"""
    ranks = sorted(r for r in cnt if r <= MAX_SEQ_RANK and cnt[r] >= need)
    best = None
    i = 0
    while i < len(ranks):
        j = i
        while j + 1 < len(ranks) and ranks[j + 1] == ranks[j] + 1:
            j += 1
        run = ranks[i:j + 1]
        if len(run) >= size and (best is None or len(run) > len(best)):
            best = run
        i = j + 1
    return best


def min_plays(hand):
    """估算打完这副牌最少还要几手（贪心拆牌 + 翅膀吸收），用来衡量出牌后的手牌形状。"""
    cnt = Counter(rank_of(c) for c in hand)
    if cnt.get(16) and cnt.get(17):
        cnt[16] -= 1
        cnt[17] -= 1
        cnt = {r: v for r, v in cnt.items() if v > 0}
        rocket = 1
    else:
        rocket = 0
    # 两种贪心：允许炸弹/飞机拆进顺子，或先保留炸弹，取更小值
    return rocket + min(_min_plays_core(cnt, False), _min_plays_core(cnt, True))


def _min_plays_core(cnt0, reserve_quads):
    cnt = dict(cnt0)
    plays = 0
    locked = 0

    quads = 0
    if reserve_quads:
        for r in [r for r in cnt if cnt[r] == 4]:
            quads += 1
            del cnt[r]

    # 飞机骨架（记录长度，翅膀稍后吸收）；用 4 张里的 3 张当骨架时，
    # 多出的那张不能拿去当同一手牌的翅膀，单独算一手。
    planes = []
    while True:
        run = _longest_run(cnt, 3, 2)
        if not run:
            break
        plays += 1
        planes.append(len(run))
        for r in run:
            cnt[r] -= 3
            if cnt[r] == 0:
                del cnt[r]
            else:
                locked += 1
                del cnt[r]

    def take(need, size):
        nonlocal plays
        while True:
            run = _longest_run(cnt, need, size)
            if not run:
                return
            plays += 1
            for r in run:
                cnt[r] -= need
                if cnt[r] == 0:
                    del cnt[r]

    take(2, 3)                      # 连对
    take(1, 5)                      # 顺子

    singles = sum(1 for v in cnt.values() if v == 1)
    pairs = sum(1 for v in cnt.values() if v == 2)
    triples = sum(1 for v in cnt.values() if v == 3)
    quads += sum(1 for v in cnt.values() if v == 4)

    # 飞机带翅膀：优先把剩下的对子/单张吸收掉（拆对子凑奇数翅膀不省手数）
    for k in sorted(planes, reverse=True):
        pair_save = k if pairs >= k else 0
        s_used = min(singles, k)
        rem = k - s_used
        p_full = min(pairs, rem // 2)
        need_extra = rem - 2 * p_full
        can_break = bool(need_extra) and pairs - p_full >= 1
        single_ok = need_extra == 0 or (need_extra == 1 and can_break)
        single_save = (s_used + p_full) if single_ok else -1
        if pair_save >= single_save and pair_save > 0:
            pairs -= k
        elif single_save > 0:
            singles -= s_used
            pairs -= p_full
            if need_extra and can_break:
                pairs -= 1
                singles += 1
        # 两种都不够翅膀则裸打飞机

    # 四带二：每个炸弹最多带走两对或两张单牌
    plays += quads
    for _ in range(quads):
        if pairs >= 2:
            pairs -= 2
        elif singles >= 2:
            singles -= 2
        elif pairs >= 1:
            pairs -= 1          # 带走一对（或单牌+拆对子一张，都会剩一张单牌）
        # 否则裸炸

    # 三带一 / 三带一对
    plays += triples
    for _ in range(triples):
        if pairs > 0:
            pairs -= 1
        elif singles > 0:
            singles -= 1

    return plays + locked + singles + pairs


def evaluate(hand, cards, ctx=None):
    """给一手牌打分，分数越小越优先。

    只看自己这侧：出完后的剩余手数、消耗的控制牌、是否拆炸弹/王炸；
    一次出完直接返回最低分。ctx 由 Game.strategy_ctx() 给出。
    """
    ctx = ctx or {}
    used = set(cards)
    left = [c for c in hand if c not in used]
    if not left:
        return -1000.0
    h = classify(cards)
    if h is None:
        return 1e9
    urgent = bool(ctx.get("urgent"))
    pressure = bool(ctx.get("pressure"))
    rank0 = rank_of(cards[0])
    score = 10.0 * min_plays(left)
    score += sum(_CONTROL_COST.get(rank_of(c), 0.0) for c in cards)
    if h["type"] in ("bomb", "rocket"):
        score += 8.0 if pressure else 40.0
    if h["type"] in ("four_two_single", "four_two_pair"):
        # 拿炸弹当四带二用，等于白丢一个炸
        score += 4.0 if pressure else 28.0
    if splits_bomb(hand, cards):
        score += 4.0 if urgent else 25.0
    if ctx.get("danger_single") and h["type"] == "single":
        # 对手只剩 1 张：别送小单张，2/王 可以抢
        score += 12.0 if rank0 <= 13 else (6.0 if rank0 == 14 else (3.0 if rank0 == 15 else 0.0))
    if ctx.get("must_block") and h["type"] == "single":
        score += max(0.0, 15 - rank0) * 1.2     # 卡在队友和地主之间：尽量用大单张挡
    if ctx.get("danger_pair") and h["type"] == "pair":
        score += 8.0                           # 对手剩 2 张：别领出对子送走
    if ctx.get("feed_partner") and h["type"] == "single":
        score -= 6.0 + 0.4 * (15 - rank0)      # 队友只剩 1 张：领小单张喂牌
    score -= 0.05 * len(cards)              # 同代价时偏好一次多出
    return score


def veto(hand, cards, ctx=None):
    """明显自伤的一手：返回原因字符串；可以出则返回 None。"""
    ctx = ctx or {}
    if classify(cards) is None:
        return "不是合法牌型"
    used = set(cards)
    finish = all(c in used for c in hand)   # 这一手能直接走完
    if ctx.get("partner_led") and not finish and not ctx.get("must_block"):
        return "不压队友的牌"
    if splits_bomb(hand, cards) and not finish and not ctx.get("urgent"):
        return "不为小利拆炸弹"
    return None


def bid_score(hand):
    """叫分强度（参考 RLCard 的 get_landlord_score）：王炸 8；大王 4/小王 3；炸弹 6；每个 2 加 2、A 加 1。"""
    cnt = Counter(rank_of(c) for c in hand)
    big, small = cnt.get(17, 0), cnt.get(16, 0)
    score = 0
    if big and small:
        score += 8
        big -= 1
        small -= 1
    score += 4 * big + 3 * small
    score += 2 * cnt.get(15, 0) + cnt.get(14, 0)
    score += 6 * sum(1 for n in cnt.values() if n == 4)
    return score


def bid_want(hand, highest):
    """根据叫分强度决定叫几分：4/5/6 分对应叫 1/2/3 分，且必须高于当前最高分。"""
    score = bid_score(hand)
    want = 3 if score >= 6 else (2 if score >= 5 else (1 if score >= 4 else 0))
    return want if want > highest else 0


def should_pass(hand, cards, ctx=None):
    """有牌能压，但这手牌代价过高时，选择「要不起」而不是硬压。"""
    ctx = ctx or {}
    if ctx.get("pressure"):                 # 对手快走完了：必须抢
        return False
    used = set(cards)
    if all(c in used for c in hand):        # 能一把走完就先走完
        return False
    h = classify(cards)
    if h is None:
        return True
    if h["type"] in ("bomb", "rocket", "four_two_single", "four_two_pair"):
        return True                         # 只有炸能压，先留着
    if splits_bomb(hand, cards):
        return True                         # 拆炸换牌权不划算
    if max(_CONTROL_COST.get(rank_of(c), 0.0) for c in cards) < 7:
        return False                        # 没动用 2 / 王
    target = ctx.get("last")
    if target is not None and target["main"] > 13:
        return False                        # 对手出的是 A/2/王级别，压得值
    return min_plays([c for c in hand if c not in used]) >= 2


# ---------------------------------------------------------------- 一局游戏
class Game:
    """三个座位 0/1/2，按 0→1→2→0 轮转。phase: bidding / playing / over。"""

    def __init__(self, rng=None):
        self.rng = rng or random.Random()
        self.deals = 0
        self.redeals = 0
        self.deal()

    # ---- 发牌与叫分
    def deal(self):
        cards = deck()
        self.rng.shuffle(cards)
        self.hands = [sorted(cards[i * 17:(i + 1) * 17]) for i in range(3)]
        self.bottom = sorted(cards[51:])
        self.phase = "bidding"
        self.turn = self.rng.randrange(3)
        self.first_bidder = self.turn
        self.bids_done = 0
        self.highest = 0
        self.highest_seat = -1
        self.bid_log = []
        self.bid_stage = "call"     # call 叫地主 / rob 抢地主
        self.call_seat = -1         # 第一个叫地主的人
        self.holder = -1            # 当前地主候选
        self.robs = 0               # 抢地主次数（每次 ×2）
        self.rob_mult = 1
        self.rob_queue = []         # 抢地主阶段待表态队列
        self.rebid_done = False     # 首叫人是否已经用过抢回机会
        self.pass_seats = set()     # 已经说过不叫、失去抢地主机会的人
        self.landlord = None
        self.base = 0
        self.bombs = 0
        self.last = None
        self.passes = 0
        self.plays = [0, 0, 0]          # 每人出牌的次数
        self.cards_played = [0, 0, 0]   # 每人已出的张数
        self.history = []               # 出牌历史：[{"seat": s, "cards": [...]}] 或 [{"seat": s, "pass": True}]
        self.result = None
        self.ming_mult = 1              # 明牌倍数（全场最大），结算时参与倍率
        self.deals += 1

    def bid(self, seat, action):
        """叫地主 / 抢地主：action 为 call/pass/rob/norob（兼容旧版 0-3 分）。"""
        if self.phase != "bidding":
            return "现在不是叫地主阶段"
        if seat != self.turn:
            return "还没轮到你"
        if isinstance(action, int):
            action = "call" if action > 0 else "pass"
        if self.bid_stage == "call":
            if action not in ("call", "pass"):
                return "现在请选择叫地主或不叫"
            self.bid_log.append({"seat": seat, "act": action})
            if action == "call":
                self.call_seat = seat
                self._start_rob(seat)
                return None
            self.pass_seats.add(seat)
            if len(self.bid_log) >= 3:      # 三家都不叫：重新发牌
                self.redeals += 1
                if self.redeals > MAX_REDEALS:
                    self.robs = 0
                    self.rob_mult = 1
                    self._set_landlord(self.first_bidder, 3)
                    return None
                self.deal()
                return None
            self.turn = (seat + 1) % 3
            return None
        # 抢地主阶段
        if action not in ("rob", "norob"):
            return "现在请选择抢地主或不抢"
        self.bid_log.append({"seat": seat, "act": action})
        if action == "rob":
            self.robs += 1
            self.holder = seat
        self._next_rob()
        return None

    def _start_rob(self, seat):
        self.bid_stage = "rob"
        self.holder = seat
        self.robs = 0
        self.rebid_done = False
        self.rob_queue = []
        for k in (1, 2):
            s = (seat + k) % 3
            if s != seat and s not in self.pass_seats:
                self.rob_queue.append(s)
        self._next_rob()

    def _next_rob(self):
        if self.rob_queue:
            self.turn = self.rob_queue.pop(0)
            return
        # 有人抢过，且首叫人还没抢回来：给一次抢回机会
        if self.robs > 0 and not self.rebid_done and self.call_seat >= 0 \
                and self.holder != self.call_seat:
            self.rebid_done = True
            self.turn = self.call_seat
            return
        self._finish_bid()

    def _finish_bid(self):
        self.rob_mult = 2 ** self.robs
        self._set_landlord(self.holder, 3)

    def _set_landlord(self, seat, base):
        self.landlord = seat
        self.base = base
        self.hands[seat] = sorted(self.hands[seat] + self.bottom)
        self.phase = "playing"
        self.turn = seat
        self.last = None
        self.passes = 0

    # ---- 出牌
    def target(self, seat):
        """需要压过的上一手；首出（自己出的牌别人都接不上）时为 None。"""
        if self.last is None or self.last["seat"] == seat:
            return None
        return self.last["hand"]

    def moves(self, seat):
        return find_moves(self.hands[seat], self.target(seat))

    def strategy_ctx(self, seat):
        """规则 AI 评估用的局面信息（只含公开信息，不暴露别家手牌）。"""
        counts = [len(h) for h in self.hands]
        last_seat = self.last["seat"] if self.last else None
        landlord = self.landlord
        partner = None
        if landlord is None:
            foes, partner_led = [], False
        elif seat == landlord:
            foes, partner_led = [s for s in range(3) if s != seat], False
        else:
            foes = [landlord]
            partner = next(s for s in range(3) if s != seat and s != landlord)
            partner_led = (last_seat is not None and last_seat != seat
                           and last_seat == partner)
        min_foe = min((counts[s] for s in foes), default=99)
        partner_count = counts[partner] if partner is not None else None
        lead = self.last is None or self.last["seat"] == seat
        must_block = bool(partner_led and (seat + 1) % 3 == landlord and min_foe <= 1)
        return {
            "seat": seat, "landlord": landlord, "counts": counts,
            "last_seat": last_seat, "last": self.last["hand"] if self.last else None,
            "partner_led": partner_led, "partner_count": partner_count,
            "min_foe": min_foe,
            "urgent": min_foe <= 2,             # 可以拆炸弹/不惜代价
            "pressure": min_foe <= 4,           # 该用炸、不该主动让牌
            "danger_single": min_foe <= 1,      # 对手只剩 1 张：别送单张
            "must_block": must_block,           # 队友出牌后、地主只剩 1 张：必须挡住
            "danger_pair": min_foe == 2 and lead,   # 对手剩 2 张时别领对子
            "feed_partner": partner_count == 1 and lead,   # 队友只剩 1 张：喂小单张
        }

    def choose_move(self, seat):
        """规则 AI：在通过策略否决的出牌里选代价最小的一手；该过牌时返回 None。"""
        moves = self.moves(seat)
        if not moves:
            return None
        hand = self.hands[seat]
        ctx = self.strategy_ctx(seat)
        keep = [mv for mv in moves if veto(hand, mv, ctx) is None]
        if not keep:
            if self.target(seat) is not None:
                return None             # 全被否决（例如队友出的牌）：直接过
            keep = moves
        best = min(keep, key=lambda mv: evaluate(hand, mv, ctx))
        if self.target(seat) is not None and should_pass(hand, best, ctx):
            return None                 # 有牌但代价过高：要不起
        return best

    def play(self, seat, cards):
        if self.phase != "playing":
            return "现在不是出牌阶段"
        if seat != self.turn:
            return "还没轮到你出牌"
        hand = self.hands[seat]
        owned = set(hand)
        ids = []
        for c in cards:
            if not isinstance(c, int) or c not in owned or c in ids:
                return "牌不在你的手里"
            ids.append(c)
        if not ids:
            return "请选择要出的牌"
        h = classify(ids)
        if h is None:
            return "不是合法的牌型"
        tgt = self.target(seat)
        if tgt is not None and not beats(h, tgt):
            return "压不过上一手牌"
        ids = sorted(ids)
        used = set(ids)
        self.hands[seat] = [c for c in hand if c not in used]
        self.plays[seat] += 1
        self.cards_played[seat] += len(ids)
        if h["type"] in ("bomb", "rocket"):
            self.bombs += 1
        self.last = {"seat": seat, "cards": ids, "hand": h}
        self.history.append({"seat": seat, "cards": ids})
        self.passes = 0
        if not self.hands[seat]:
            self._finish(seat)
            return None
        self.turn = (seat + 1) % 3
        return None

    def pass_turn(self, seat):
        if self.phase != "playing":
            return "现在不是出牌阶段"
        if seat != self.turn:
            return "还没轮到你"
        if self.target(seat) is None:
            return "首出不能不出"
        self.history.append({"seat": seat, "pass": True})
        self.passes += 1
        if self.passes >= 2:
            lead = self.last["seat"]
            self.last = None
            self.passes = 0
            self.turn = lead
        else:
            self.turn = (seat + 1) % 3
        return None

    def auto_move(self, seat):
        """托管/超时用的动作：叫地主/抢地主阶段都放弃，出牌阶段按 evaluate 选最优的一手。"""
        if self.phase == "bidding":
            return ("bid", "pass" if self.bid_stage == "call" else "norob")
        mv = self.choose_move(seat)
        if mv is not None:
            return ("play", mv)
        return ("pass", None)

    def bot_bid(self, seat):
        """电脑叫地主：手牌够强就叫。"""
        return bid_score(self.hands[seat]) >= 4

    def bot_move(self, seat):
        """电脑玩家的动作：叫地主/抢地主按手牌强度，出牌按 evaluate 选最优的一手。"""
        if self.phase == "bidding":
            strong = bid_score(self.hands[seat])
            if self.bid_stage == "call":
                return ("bid", "call" if strong >= 4 else "pass")
            return ("bid", "rob" if strong >= 5 else "norob")
        return self.auto_move(seat)

    # ---- 结算
    def _finish(self, winner):
        landlord = self.landlord
        farmers = [s for s in range(3) if s != landlord]
        landlord_wins = winner == landlord
        spring = landlord_wins and all(self.cards_played[s] == 0 for s in farmers)
        antispring = (not landlord_wins) and self.plays[landlord] == 1
        # 倍率 M：底分（B），炸弹/王炸每个 ×2，春天/反春天 ×2，明牌倍数，抢地主次数 ×2，全部相乘（无上限）
        ming = max(1, int(getattr(self, "ming_mult", 1) or 1))
        rob = max(1, int(getattr(self, "rob_mult", 1) or 1))
        mult = (2 ** self.bombs) * (2 if (spring or antispring) else 1) * ming * rob
        unit = self.base * mult          # 一份积分 S = B × M
        deltas = [0, 0, 0]
        if landlord_wins:
            deltas[landlord] = 2 * unit
            for s in farmers:
                deltas[s] = -unit
        else:
            deltas[landlord] = -2 * unit
            for s in farmers:
                deltas[s] = unit
        self.result = {
            "winner": "landlord" if landlord_wins else "farmer",
            "winner_seat": winner, "landlord": landlord, "base": self.base,
            "bombs": self.bombs, "bomb_mult": 2 ** self.bombs,
            "mult": mult, "ming_mult": ming, "rob_mult": rob, "robs": self.robs,
            "spring": "spring" if spring else ("antispring" if antispring else ""),
            "unit": unit, "deltas": deltas,
        }
        self.phase = "over"
        self.turn = -1
