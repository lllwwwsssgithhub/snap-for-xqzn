# -*- coding: utf-8 -*-
"""炸金花纯规则引擎（2-10 人，零依赖，可单测）。"""
import random
from functools import lru_cache

SUITS = ("♠", "♥", "♣", "♦")
RANK_NAMES = {2: "2", 3: "3", 4: "4", 5: "5", 6: "6", 7: "7", 8: "8",
              9: "9", 10: "10", 11: "J", 12: "Q", 13: "K", 14: "A"}
TYPE_NAMES = {5: "豹子", 4: "同花顺", 3: "同花", 2: "顺子", 1: "对子", 0: "散牌"}
ANTE = 1
START_STAKE = 1
RAISE_LEVELS = (2, 4, 8, 16, 32)
RAISE_MAX = 10000
BOT_STYLES = {
    "tight": {"look": 1.12, "call_lo": 1.08, "raise_lo": 1.25, "bluff": 0.04,
              "blind_raise": 0.8, "blind_call": 0.75, "dark_compare": 0.8},
    "balanced": {"look": 1.0, "call_lo": 0.96, "raise_lo": 1.0, "bluff": 0.07,
                 "blind_raise": 1.0, "blind_call": 1.0, "dark_compare": 1.0},
    "loose": {"look": 0.92, "call_lo": 0.84, "raise_lo": 1.1, "bluff": 0.06,
              "blind_raise": 0.9, "blind_call": 1.25, "dark_compare": 0.9},
    "aggressive": {"look": 0.95, "call_lo": 0.9, "raise_lo": 0.82, "bluff": 0.13,
                   "blind_raise": 1.45, "blind_call": 1.05, "dark_compare": 1.5},
}
# 三种电脑模式：强随机化 / 弱随机化-激进 / 弱随机化-保守
BOT_MODES = {
    "wild": {
        "name": "强随机",
        "style": {"look": 1.0, "call_lo": 0.92, "raise_lo": 0.95, "bluff": 0.20,
                  "blind_raise": 1.35, "blind_call": 1.2, "dark_compare": 1.5},
        "noise": (0.50, 1.50),
        "chaos": 0.55,
        "compare_heads": 0.65,
        "compare_multi": 0.65,
        "late_compare": 0.45,
    },
    "aggro": {
        "name": "弱随机·激进",
        "style": {"look": 0.9, "call_lo": 0.76, "raise_lo": 0.70, "bluff": 0.18,
                  "blind_raise": 1.65, "blind_call": 1.1, "dark_compare": 1.8},
        "noise": (0.94, 1.06),
        "chaos": 0.05,
        "compare_heads": 0.85,
        "compare_multi": 0.75,
        "late_compare": 0.65,
    },
    "tight": {
        "name": "弱随机·保守",
        "style": {"look": 1.15, "call_lo": 1.28, "raise_lo": 1.45, "bluff": 0.015,
                  "blind_raise": 0.5, "blind_call": 0.58, "dark_compare": 0.35},
        "noise": (0.94, 1.06),
        "chaos": 0.02,
        "compare_heads": 0.30,
        "compare_multi": 0.15,
        "late_compare": 0.12,
    },
}
BOT_MODE_KEYS = ("wild", "aggro", "tight")
DEFAULT_BOT_PROFILE = {
    "style": BOT_STYLES["balanced"],
    "noise": (0.92, 1.08),
    "chaos": 0.04,
    "compare_heads": 0.45,
    "compare_multi": 0.45,
    "late_compare": 0.25,
}
# 道具赛专属道具：偷天换日（换自己的牌）/ 移花接木（换对手的牌）
ITEM_NAMES = {"self": "偷天换日", "other": "移花接木"}
ITEM_LIMIT = 1  # 每名玩家每局每种道具的可用次数


def rank_of(c):
    return c // 4 + 2


def suit_of(c):
    return c % 4


def card_text(c):
    return SUITS[suit_of(c)] + RANK_NAMES[rank_of(c)]


def classify(cards):
    """返回牌型信息：type/name/key/text；非法输入返回 None。"""
    if not isinstance(cards, (list, tuple)) or len(cards) != 3:
        return None
    if len(set(cards)) != 3 or any(not isinstance(c, int) or c < 0 or c > 51 for c in cards):
        return None
    ranks = sorted((rank_of(c) for c in cards), reverse=True)
    suits = [suit_of(c) for c in cards]
    flush = suits[0] == suits[1] == suits[2]
    distinct = len(set(ranks)) == 3
    straight = distinct and (ranks[0] - ranks[2] == 2 or set(ranks) == {2, 3, 14})
    high = 3 if set(ranks) == {2, 3, 14} else ranks[0]
    if flush and straight:
        t, name, key_ranks = 4, "同花顺", (high,)
        text = "同花顺 " + ("A 2 3" if high == 3 and 14 in ranks else " ".join(RANK_NAMES[r] for r in ranks))
    elif ranks[0] == ranks[1] == ranks[2]:
        t, name, key_ranks = 5, "豹子", (ranks[0],)
        text = "豹子 " + RANK_NAMES[ranks[0]]
    elif flush:
        t, name, key_ranks = 3, "同花", tuple(ranks)
        text = "同花 " + " ".join(RANK_NAMES[r] for r in ranks)
    elif straight:
        t, name, key_ranks = 2, "顺子", (high,)
        text = "顺子 " + ("A 2 3" if high == 3 and 14 in ranks else " ".join(RANK_NAMES[r] for r in ranks))
    elif ranks[0] == ranks[1] or ranks[1] == ranks[2]:
        pair = ranks[0] if ranks[0] == ranks[1] else ranks[1]
        kicker = ranks[2] if ranks[0] == ranks[1] else ranks[0]
        t, name, key_ranks = 1, "对子", (pair, kicker)
        text = "对子 " + RANK_NAMES[pair]
    else:
        t, name, key_ranks = 0, "散牌", tuple(ranks)
        text = "散牌 " + " ".join(RANK_NAMES[r] for r in ranks)
    ordered = sorted(cards, key=lambda c: (-rank_of(c), suit_of(c)))
    suits_key = tuple(3 - suit_of(c) for c in ordered)
    return {"type": t, "name": name, "key": (t, key_ranks, suits_key), "text": text}


@lru_cache(maxsize=22100)
def _hand_key(cards):
    """三张牌排序元组的牌型比较键（缓存，供胜率模拟快速比较）。"""
    return classify(cards)["key"]


def compare(a, b):
    """返回 1 表示 a 大，-1 表示 b 大，0 表示完全相同。"""
    ka, kb = classify(a)["key"], classify(b)["key"]
    return (ka > kb) - (ka < kb)


def strength(cards):
    """启发式牌力分，0~120 左右，用于电脑决策。"""
    info = classify(cards)
    t = info["type"]
    ranks = sorted((rank_of(c) for c in cards), reverse=True)
    if t == 5:
        return 105 + ranks[0]
    if t == 4:
        high = 3 if set(ranks) == {2, 3, 14} else ranks[0]
        return 90 + high * 0.4
    if t == 3:
        return 70 + ranks[0] * 0.8 + ranks[1] * 0.2 + ranks[2] * 0.05
    if t == 2:
        high = 3 if set(ranks) == {2, 3, 14} else ranks[0]
        return 58 + high * 0.4
    if t == 1:
        pair = ranks[0]
        kicker = ranks[2]
        return 32 + pair * 1.3 + kicker * 0.3
    return 4 + ranks[0] * 1.5 + ranks[1] * 0.45 + ranks[2] * 0.1


class Game:
    def __init__(self, rng=None, first=None, players=3, active=None, bot_modes=None, base=1, scores=None, items=False, items_init=None):
        self.rng = rng or random.Random()
        self.base = max(1, int(base or 1))
        self.ante = self.base
        self.stake = START_STAKE * self.base
        self.raise_levels = tuple(v * self.base for v in RAISE_LEVELS)
        n = max(2, min(10, int(players)))
        self.n = n
        if scores is None:
            self.scores = None
        else:
            sc = [max(0, int(x)) for x in list(scores)[:n]]
            sc += [0] * (n - len(sc))
            self.scores = sc
        if active is None:
            act = [True] * n
        else:
            act = [bool(x) for x in list(active)[:n]]
            act += [False] * (n - len(act))
        self.active = act
        deck = list(range(52))
        self.rng.shuffle(deck)
        self.hands = [sorted(deck[i * 3:i * 3 + 3]) for i in range(n)]
        self.items_enabled = bool(items)
        if self.items_enabled and isinstance(items_init, list) and len(items_init) >= n:
            # 与房间共享同一份道具库存（跨局保留，房间结算时也会追加发放）
            self.items_left = items_init
        else:
            self.items_left = [{"self": ITEM_LIMIT, "other": ITEM_LIMIT} for _ in range(n)]
        self.seen = [False] * n
        self.alive = list(act)
        self.folded = [False] * n
        self.pot = 0
        self.spent = [0] * n
        seats = [i for i in range(n) if act[i]]
        if not seats:
            raise ValueError("至少需要 2 名玩家")
        self.turn = first if first in seats else self.rng.choice(seats)
        self.started_n = len(seats)
        bm = list(bot_modes or [])
        bm = (bm + [None] * n)[:n]
        self.bot_modes = [m if m in BOT_MODES else None for m in bm]
        self.styles = [
            BOT_MODES[m]["style"] if m else BOT_STYLES["balanced"]
            for m in self.bot_modes
        ]
        self.last_raise = None
        self.phase = "playing"
        self.turn_count = 0
        self.last = None
        self.result = None
        for i in range(n):
            if act[i]:
                pay = self.ante
                if self.scores is not None:
                    pay = min(pay, self.scores[i])
                self._pay(i, pay)

    def _pay(self, seat, amount):
        self.spent[seat] += amount
        self.pot += amount

    def alive_seats(self):
        return [i for i in range(self.n) if self.alive[i]]

    def round_no(self):
        """当前行动轮次：所有开局玩家都行动过一次后进入第 2 轮。"""
        return self.turn_count // max(1, self.started_n) + 1

    def call_cost(self, seat, stake=None):
        """暗跟 = 当前注；看牌后明跟 = 当前注 × 2。"""
        stake = self.stake if stake is None else stake
        return stake * 2 if self.seen[seat] else stake

    def available(self, seat):
        """当前手牌中该玩家剩余可下注积分；未传入初始积分时返回 None（不限制）。"""
        if self.scores is None:
            return None
        if not (0 <= seat < self.n):
            return 0
        return max(0, self.scores[seat] - self.spent[seat])

    def can_afford(self, seat, cost):
        av = self.available(seat)
        return av is None or int(cost) <= av

    def max_raise_for(self, seat):
        """当前玩家最多能把暗注抬到多少：暗牌成本=新暗注，看牌成本=新暗注×2。"""
        av = self.available(seat)
        if av is None:
            return RAISE_MAX * self.base
        return av // 2 if self.seen[seat] else av

    def affordable_raises(self, seat):
        mul = 2 if self.seen[seat] else 1
        return [v for v in self.raise_levels
                if v > self.stake and self.can_afford(seat, v * mul)]

    def next_raise(self, seat=None):
        if seat is not None:
            xs = self.affordable_raises(seat)
            return xs[0] if xs else None
        for v in self.raise_levels:
            if v > self.stake:
                return v
        return None

    def _can_act(self, seat):
        if self.phase != "playing":
            return "本局已结束"
        if not (0 <= seat < self.n) or not self.alive[seat]:
            return "你已弃牌"
        if self.turn != seat:
            return "还没轮到你"
        return None

    def _advance(self, seat):
        i = (seat + 1) % self.n
        for _ in range(self.n):
            if self.alive[i]:
                self.turn = i
                return i
            i = (i + 1) % self.n
        return -1

    def _after_turn(self, seat):
        self.turn_count += 1
        self._advance(seat)

    def look(self, seat):
        err = self._can_act(seat)
        if err:
            return err
        if self.seen[seat]:
            return "你已经看过牌了"
        self.seen[seat] = True
        self.last = {"seat": seat, "type": "look"}
        return None

    def call(self, seat):
        err = self._can_act(seat)
        if err:
            return err
        cost = self.call_cost(seat)
        if not self.can_afford(seat, cost):
            return "下注不能超过自己已有积分（剩余 %d 分）" % (self.available(seat) or 0)
        self._pay(seat, cost)
        self.last = {"seat": seat, "type": "call", "amount": cost, "seen": self.seen[seat]}
        self._after_turn(seat)
        return None

    def raise_bet(self, seat, target=None):
        err = self._can_act(seat)
        if err:
            return err
        if target is None:
            target = self.next_raise()
        try:
            target = int(target)
        except (TypeError, ValueError):
            return "加注额无效"
        if target <= self.stake:
            return "加注必须高于当前暗注 %d 分" % self.stake
        if target <= 0:
            return "加注额无效"
        cost = target * (2 if self.seen[seat] else 1)
        if self.scores is None:
            if target > RAISE_MAX * self.base:
                return "当前暗注最高 %d 分" % (RAISE_MAX * self.base)
        elif not self.can_afford(seat, cost):
            return "下注不能超过自己已有积分（剩余 %d 分，本次加注需 %d 分）" % (
                self.available(seat) or 0, cost)
        self.stake = target
        self._pay(seat, cost)
        self.last = {"seat": seat, "type": "raise", "amount": cost, "stake": target,
                     "seen": self.seen[seat]}
        self.last_raise = {"seat": seat, "stake": target, "seen": self.seen[seat]}
        self._after_turn(seat)
        return None

    def fold(self, seat):
        err = self._can_act(seat)
        if err:
            return err
        self.alive[seat] = False
        self.folded[seat] = True
        self.last = {"seat": seat, "type": "fold"}
        alive = self.alive_seats()
        if len(alive) == 1:
            self._settle(alive[0], "对手弃牌")
        else:
            self._after_turn(seat)
        return None

    def compare(self, seat, target):
        err = self._can_act(seat)
        if err:
            return err
        if not self.seen[seat] and self.round_no() < 3:
            return "前两轮不能暗开，第三轮起才可以"
        try:
            target = int(target)
        except (TypeError, ValueError):
            return "比牌对象无效"
        if not (0 <= target < self.n) or target == seat:
            return "比牌对象无效"
        if not self.alive[target]:
            return "对方已弃牌"
        if not self.seen[target] and len(self.alive_seats()) > 2:
            return "不能比未看牌玩家，只剩两人时才可开暗牌"
        cost = self.stake * 2
        if not self.can_afford(seat, cost):
            return "下注不能超过自己已有积分（剩余 %d 分，本次比牌需 %d 分）" % (
                self.available(seat) or 0, cost)
        self._pay(seat, cost)
        dark = not self.seen[seat]
        winner, loser = (seat, target) if compare(self.hands[seat], self.hands[target]) > 0 else (target, seat)
        self.alive[loser] = False
        self.folded[loser] = True
        self.last = {"seat": seat, "type": "compare", "target": target,
                     "winner": winner, "loser": loser, "amount": cost, "dark": dark}
        alive = self.alive_seats()
        if len(alive) == 1:
            self._settle(alive[0], "比牌")
        else:
            self._after_turn(seat)
        return None

    def item_pool(self):
        """当前可选的牌池：场上所有玩家手牌之外的牌。"""
        used = set()
        for h in self.hands:
            used.update(h)
        return [c for c in range(52) if c not in used]

    def items_left_for(self, seat):
        if not self.items_enabled or not (0 <= seat < self.n):
            return {"self": 0, "other": 0}
        return dict(self.items_left[seat])

    def _item_check(self, seat, kind):
        err = self._can_act(seat)
        if err:
            return err
        if not self.items_enabled:
            return "只有道具赛模式可以使用道具"
        if kind in self.items_left[seat] and self.items_left[seat][kind] <= 0:
            return "「%s」本局已用完" % ITEM_NAMES[kind]
        return None

    def _parse_item_cards(self, cards):
        if not isinstance(cards, (list, tuple)) or len(cards) != 3:
            return None, "请选择 3 张牌"
        try:
            cs = [int(c) for c in cards]
        except (TypeError, ValueError):
            return None, "牌面无效"
        if len(set(cs)) != 3 or any(c < 0 or c > 51 for c in cs):
            return None, "请选择 3 张不同的牌"
        pool = set(self.item_pool())
        if any(c not in pool for c in cs):
            return None, "所选牌已被场上玩家持有，请重新选择"
        return cs, None

    def use_item_self(self, seat, cards=None):
        """偷天换日：从牌池随机抽 3 张牌替换自己的手牌（使用后视为已看牌）。"""
        err = self._item_check(seat, "self")
        if err:
            return err
        pool = self.item_pool()
        if len(pool) < 3:
            return "牌池剩余牌不足 3 张"
        cs = self.rng.sample(pool, 3)
        self.hands[seat] = sorted(cs)
        self.seen[seat] = True
        self.items_left[seat]["self"] -= 1
        self.last = {"seat": seat, "type": "item_self", "name": ITEM_NAMES["self"]}
        return None

    def use_item_other(self, seat, target, cards):
        """移花接木：用牌池中的 3 张牌替换一名未弃牌对手的手牌。"""
        err = self._item_check(seat, "other")
        if err:
            return err
        try:
            target = int(target)
        except (TypeError, ValueError):
            return "目标玩家无效"
        if not (0 <= target < self.n) or target == seat:
            return "目标玩家无效"
        if not self.alive[target]:
            return "对方已弃牌"
        cs, err = self._parse_item_cards(cards)
        if err:
            return err
        self.hands[target] = sorted(cs)
        self.items_left[seat]["other"] -= 1
        self.last = {"seat": seat, "type": "item_other", "target": target, "name": ITEM_NAMES["other"]}
        return None

    def _showdown(self, reason):
        alive = self.alive_seats()
        if not alive:
            return
        winner = max(alive, key=lambda i: classify(self.hands[i])["key"])
        self._settle(winner, reason)

    def _settle(self, winner, reason):
        if self.phase == "over":
            return
        self.phase = "over"
        self.winner = winner
        self.result = {
            "winner": winner,
            "pot": self.pot,
            "reason": reason,
            "deltas": [(self.pot if i == winner else 0) - self.spent[i] for i in range(self.n)],
            "hands": [list(h) for h in self.hands],
            "types": [classify(h)["text"] for h in self.hands],
            "active": list(self.active),
        }

    def estimate_win(self, seat, opponents, trials=100):
        """已知自己手牌时，模拟对手为未知随机手牌的胜率。

        只使用自己的牌、剩余牌堆和对手人数，不读取其他玩家真实手牌。
        """
        hand = tuple(sorted(self.hands[seat]))
        hero = _hand_key(hand)
        deck = [c for c in range(52) if c not in hand]
        k = max(1, min(9, int(opponents)))
        wins = 0
        for _ in range(trials):
            cards = self.rng.sample(deck, 3 * k)
            beat_all = True
            for j in range(k):
                opp = tuple(sorted(cards[j * 3:j * 3 + 3]))
                if _hand_key(opp) >= hero:
                    beat_all = False
                    break
            if beat_all:
                wins += 1
        return wins / trials if trials else 0.0

    def bot_move(self, seat):
        """电脑/超时自动决策，返回 (action, arg)。不会返回 look，看牌后直接行动。"""
        err = self._can_act(seat)
        if err:
            return ("fold", None)
        alive_n = len(self.alive_seats())
        others = [i for i in range(self.n) if self.alive[i] and i != seat]
        if not others:
            return ("fold", None)
        legal_targets = others if alive_n <= 2 else [i for i in others if self.seen[i]]
        target = self.rng.choice(legal_targets) if legal_targets else None
        stake = self.stake
        unit = self.base
        su = stake / unit
        rnd = self.round_no()
        mode_key = self.bot_modes[seat] if seat < len(self.bot_modes) else None
        profile = BOT_MODES.get(mode_key, DEFAULT_BOT_PROFILE)
        style = profile["style"]
        noise_lo, noise_hi = profile["noise"]
        wild = profile["chaos"] >= 0.3
        if not self.can_afford(seat, self.call_cost(seat)):
            # 积分不足以下注：看牌后只能弃牌
            self.seen[seat] = True
            return ("fold", None)
        if not self.can_afford(seat, stake * 2):
            target = None
        agg = self.last_raise
        blind_pressure = bool(
            agg and agg["seat"] != seat and self.alive[agg["seat"]]
            and not agg["seen"] and agg["stake"] >= 4 * unit
        )
        # 高注且仍有对手未看牌：对方底牌只是随机牌，不能按强牌吓退自己
        dark_high = stake >= 16 * unit and any(not self.seen[i] for i in others)
        dark_pressure = blind_pressure or dark_high
        if not self.seen[seat] and wild and self.rng.random() < profile["chaos"] * 0.6:
            # 强随机模式：暗牌阶段也可能随机选择看牌/跟注/加注/比牌
            nxt = self.next_raise(seat)
            opts = ["call", "look"]
            if nxt and stake <= 8 * unit:
                opts.append("raise")
            if rnd >= 3 and target is not None and stake <= 8 * unit:
                opts.append("compare")
            pick = self.rng.choice(opts)
            if pick == "look":
                self.seen[seat] = True
            elif pick == "raise":
                return ("raise", nxt)
            elif pick == "compare":
                return ("compare", target)
            else:
                return ("call", None)
        if not self.seen[seat]:
            # 暗牌阶段不能读取牌力：只根据公开信息（注额、轮次、人数）和随机风格行动
            nxt = self.next_raise(seat)
            if dark_pressure:
                # 面对暗牌高注：混合暗再加、暗跟和看牌，避免被高注轻易诈走
                r = self.rng.random()
                bluff_raise = (0.10 if stake <= 8 * unit else 0.06) * style["blind_raise"]
                if nxt and r < bluff_raise:
                    return ("raise", nxt)
                defend_call = (0.34 if alive_n <= 4 else 0.22) * style["blind_call"]
                if stake >= 16 * unit:
                    defend_call *= 0.55
                if dark_high:
                    # 高注对手未看牌时，暗跟的底池赔率通常不差，提高继续意愿
                    defend_call = max(defend_call, (0.34 if alive_n <= 4 else 0.24) * style["blind_call"])
                if r < bluff_raise + defend_call:
                    return ("call", None)
                if dark_high:
                    # 高注面对暗牌不直接盲弃：先看牌，再按明牌胜率决定跟或弃
                    self.seen[seat] = True
                else:
                    # 弃牌前必须先看牌
                    self.seen[seat] = True
            else:
                if su <= 2:
                    look_p = 0.03 + (rnd - 1) * 0.03
                else:
                    look_p = min(0.75, 0.06 + su * 0.06 + (rnd - 1) * 0.06)
                look_p *= style["look"]
                if wild:
                    look_p *= self.rng.uniform(0.5, 1.6)
                if self.rng.random() < look_p:
                    self.seen[seat] = True
                else:
                    r = self.rng.random()
                    compare_p = 0.04 * style["dark_compare"] if rnd >= 3 and stake <= 8 * unit and target is not None else 0
                    if r < compare_p:
                        return ("compare", target)
                    raise_p = (0.16 if su <= 2 else (0.08 if su <= 8 else 0.03)) * style["blind_raise"]
                    if nxt and stake <= 8 * unit and r < compare_p + raise_p:
                        return ("raise", nxt)
                    call_p = (0.86 if su <= 1 else 0.74 if su <= 2 else 0.46 if su <= 4 else 0.28 if su <= 8 else 0.12) * style["blind_call"]
                    if r < compare_p + raise_p + min(0.92, call_p):
                        return ("call", None)
                    # 弃牌前必须先看牌
                    self.seen[seat] = True
        # 已看牌：根据对手人数和自己的牌模拟胜率，再按底池赔率决策
        opp_n = max(1, alive_n - 1)
        p_win = self.estimate_win(seat, opp_n)
        p_one = p_win if opp_n == 1 else self.estimate_win(seat, 1)
        cost = self.call_cost(seat)
        pot_odds = cost / max(1, self.pot + cost)
        req = pot_odds * style["call_lo"]
        avail = self.affordable_raises(seat)
        edge = p_win * alive_n
        if dark_pressure:
            # 面对未看牌对手的高注时放宽抓诈唬范围，避免“高注必弃”
            req *= 0.78
            if p_one >= 0.42 and self.rng.random() < 0.32 * style["blind_call"]:
                return ("call", None)
        # 跟注阈值随机浮动：强随机模式波动大，弱随机模式小幅浮动
        req *= self.rng.uniform(noise_lo, noise_hi)
        if wild and self.rng.random() < profile["chaos"]:
            # 强随机模式：按合法动作随机选择，制造高不确定性
            choices = ["call", "call"]
            if avail:
                choices += ["raise", "raise"]
            if target is not None:
                choices.append("compare")
            choices.append("fold")
            pick = self.rng.choice(choices)
            if pick == "raise":
                return ("raise", self.rng.choice(avail))
            if pick == "compare":
                return ("compare", target)
            if pick == "fold":
                return ("fold", None)
            return ("call", None)
        # 两人局胜率过半时可考虑比牌；多人局只在牌力明显领先时低概率清人
        if target is not None and opp_n == 1 and self.stake >= 2 * unit and p_win >= 0.55 and (p_win >= 0.76 or self.rng.random() < profile["compare_heads"]):
            return ("compare", target)
        if target is not None and opp_n > 1 and p_win >= 0.45 and p_one >= 0.78 and self.rng.random() < profile["compare_multi"]:
            return ("compare", target)
        # 轮数不设上限，久局主动比牌打破一直跟注的僵局
        if target is not None and self.round_no() >= 6 and self.rng.random() < profile["late_compare"]:
            return ("compare", target)
        # 偶尔用小牌/中等牌诈唬加注，避免“加注必是大牌”的规律
        bluff_p = style["bluff"] * (0.5 if self.stake >= 8 * unit else 1.0)
        if avail and self.stake <= 8 * unit and p_one >= 0.35 and self.rng.random() < bluff_p:
            return ("raise", avail[0])
        # 胜率明显高于平均且满足底池赔率时加注；牌越强档位越高
        if avail and self.stake <= 16 * unit and edge >= 1.65 * style["raise_lo"] and p_win >= req * 1.2:
            idx = 0
            if p_one >= 0.88 and len(avail) > 1:
                idx = 1
            if p_one >= 0.95 and len(avail) > 2:
                idx = 2
            if mode_key == "aggro" and p_one >= 0.68 and len(avail) > 1:
                idx = min(len(avail) - 1, idx + 1)
            return ("raise", avail[idx])
        # 胜率达到随机化后的底池赔率要求则跟注
        if p_win >= req:
            return ("call", None)
        # 小注时偶尔用边缘牌便宜跟注，避免过度弃牌
        if self.stake <= 2 * unit and p_win >= 0.14:
            return ("call", None)
        return ("fold", None)
