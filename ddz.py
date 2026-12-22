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
    """最长的「每个牌点恰好 need 张」连续区间（最高到 A）；不足 size 返回 None。"""
    ranks = sorted(r for r in cnt if r <= MAX_SEQ_RANK and cnt[r] == need)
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
    """估算打完这副牌最少还要几手（贪心近似），用来衡量出牌后的手牌形状。"""
    cnt = Counter(rank_of(c) for c in hand)
    plays = 0
    if cnt.get(16) and cnt.get(17):
        plays += 1
        cnt[16] -= 1
        cnt[17] -= 1
    for r in [r for r in cnt if cnt[r] == 4]:
        plays += 1
        cnt[r] = 0
    cnt = {r: v for r, v in cnt.items() if v > 0}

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

    take(3, 2)                      # 飞机
    take(2, 3)                      # 连对
    take(1, 5)                      # 顺子

    singles = sum(1 for v in cnt.values() if v == 1)
    pairs = sum(1 for v in cnt.values() if v == 2)
    triples = sum(1 for v in cnt.values() if v >= 3)
    wing_pair = min(triples, pairs)                                  # 三带一对
    wing_single = min(triples - wing_pair, singles)                  # 三带一
    return plays + triples + (pairs - wing_pair) + (singles - wing_single)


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
        score += 12.0                       # 对手只剩 1 张还送单张
    score -= 0.05 * len(cards)              # 同代价时偏好一次多出
    return score


def veto(hand, cards, ctx=None):
    """明显自伤的一手：返回原因字符串；可以出则返回 None。"""
    ctx = ctx or {}
    if classify(cards) is None:
        return "不是合法牌型"
    used = set(cards)
    finish = all(c in used for c in hand)   # 这一手能直接走完
    if ctx.get("partner_led") and not finish:
        return "不压队友的牌"
    if splits_bomb(hand, cards) and not finish and not ctx.get("urgent"):
        return "不为小利拆炸弹"
    return None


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
        self.landlord = None
        self.base = 0
        self.bombs = 0
        self.last = None
        self.passes = 0
        self.plays = [0, 0, 0]          # 每人出牌的次数
        self.cards_played = [0, 0, 0]   # 每人已出的张数
        self.result = None
        self.deals += 1

    def bid(self, seat, score):
        if self.phase != "bidding":
            return "现在不是叫分阶段"
        if seat != self.turn:
            return "还没轮到你叫分"
        if score not in (0, 1, 2, 3):
            return "叫分只能是 0（不叫）或 1/2/3"
        if score and score <= self.highest:
            return "叫分必须高于当前最高分"
        self.bid_log.append({"seat": seat, "score": score})
        self.bids_done += 1
        if score > self.highest:
            self.highest = score
            self.highest_seat = seat
        if score == 3:
            self._set_landlord(seat, 3)
            return None
        if self.bids_done >= 3:
            if self.highest_seat < 0:
                self.redeals += 1
                if self.redeals > MAX_REDEALS:   # 一直没人叫：强制让首家当地主，底分 1
                    self._set_landlord(self.first_bidder, 1)
                    return None
                self.deal()                      # 三人都不叫：重新发牌
                return None
            self._set_landlord(self.highest_seat, self.highest)
            return None
        self.turn = (seat + 1) % 3
        return None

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
        if landlord is None:
            foes, partner_led = [], False
        elif seat == landlord:
            foes, partner_led = [s for s in range(3) if s != seat], False
        else:
            foes = [landlord]
            partner_led = (last_seat is not None and last_seat != seat
                           and last_seat != landlord)
        min_foe = min((counts[s] for s in foes), default=99)
        return {
            "seat": seat, "landlord": landlord, "counts": counts,
            "last_seat": last_seat, "last": self.last["hand"] if self.last else None,
            "partner_led": partner_led, "min_foe": min_foe,
            "urgent": min_foe <= 2,             # 可以拆炸弹/不惜代价
            "pressure": min_foe <= 4,           # 该用炸、不该主动让牌
            "danger_single": min_foe <= 1,      # 对手只剩 1 张：别送单张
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
        """托管/超时用的动作：叫分阶段不叫，出牌阶段按 evaluate 选最优的一手。"""
        if self.phase == "bidding":
            return ("bid", 0)
        mv = self.choose_move(seat)
        if mv is not None:
            return ("play", mv)
        return ("pass", None)

    def bot_bid(self, seat):
        """电脑叫分：按王、2、炸弹、A 的数量估手牌强度，够强才叫，且必须高于当前最高分。"""
        cnt = Counter(rank_of(c) for c in self.hands[seat])
        strength = (3 * cnt.get(17, 0) + 2 * cnt.get(16, 0) + 1.5 * cnt.get(15, 0)
                    + 3 * sum(1 for n in cnt.values() if n == 4) + 0.5 * cnt.get(14, 0))
        want = 3 if strength >= 8 else (2 if strength >= 6 else (1 if strength >= 4.5 else 0))
        return want if want > self.highest else 0

    def bot_move(self, seat):
        """电脑玩家的动作：按手牌强度叫分，出牌按 evaluate 选最优的一手。"""
        if self.phase == "bidding":
            return ("bid", self.bot_bid(seat))
        return self.auto_move(seat)

    # ---- 结算
    def _finish(self, winner):
        landlord = self.landlord
        farmers = [s for s in range(3) if s != landlord]
        landlord_wins = winner == landlord
        spring = landlord_wins and all(self.cards_played[s] == 0 for s in farmers)
        antispring = (not landlord_wins) and self.plays[landlord] == 1
        unit = self.base * (2 ** self.bombs) * (2 if (spring or antispring) else 1)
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
            "bombs": self.bombs,
            "spring": "spring" if spring else ("antispring" if antispring else ""),
            "unit": unit, "deltas": deltas,
        }
        self.phase = "over"
        self.turn = -1
