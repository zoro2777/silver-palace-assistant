"""Scarlet Gambit (红藤秘弈) poker-roguelike minigame automation & combinatorial hand solver.

Runs entirely in 2D background mode (no cursor theft). Includes a fast <2ms pure-Python
combinatorial hand evaluator, discard optimizer, and shop purchase heuristic.
Default zero-cost safe settlement: `claim_rewards=False` selects `跳过并退出` (0 空闲行程).
"""

from __future__ import annotations

import itertools
import re
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import cv2
import numpy as np

from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.core.resolution import Point, Rect

# Base (chips, mult) for standard Scarlet Gambit / Balatro-style poker hand tiers
DEFAULT_HAND_TABLE: dict[str, tuple[int, int]] = {
    "five_of_a_kind": (120, 12),
    "straight_flush": (100, 8),
    "four_of_a_kind": (60, 7),
    "full_house": (40, 4),
    "flush": (35, 4),
    "straight": (30, 4),
    "three_of_a_kind": (30, 3),
    "two_pair": (20, 2),
    "pair": (10, 2),
    "high_card": (5, 1),
}

HAND_TIER_RANK: dict[str, int] = {
    "high_card": 0,
    "pair": 1,
    "two_pair": 2,
    "three_of_a_kind": 3,
    "straight": 4,
    "flush": 5,
    "full_house": 6,
    "four_of_a_kind": 7,
    "straight_flush": 8,
    "five_of_a_kind": 9,
}

RANK_MAP: dict[str, int] = {
    "2": 2, "3": 3, "4": 4, "5": 5, "6": 6, "7": 7, "8": 8, "9": 9,
    "10": 10, "T": 10, "J": 11, "Q": 12, "K": 13, "A": 14,
}


@dataclass(frozen=True)
class PlayingCard:
    """Single card in Scarlet Gambit hand (supports rankless/suitless Chaos Stone cards)."""

    rank: int  # 2..14 (14 = Ace); 0 for Chaos (混沌印记) card
    suit: str  # "S" | "H" | "D" | "C" | "X" (Chaos)
    index: int = 0
    bonus_chips: int = 0
    rect: Rect | None = None
    is_chaos: bool = False

    @property
    def chip_value(self) -> int:
        if self.is_chaos or self.rank <= 0:
            return self.bonus_chips
        if self.rank == 14:
            return 11 + self.bonus_chips
        if self.rank >= 10:
            return 10 + self.bonus_chips
        return self.rank + self.bonus_chips


@dataclass(frozen=True)
class HandEvaluation:
    hand_type: str
    indices: tuple[int, ...]
    expected_score: int
    base_chips: int
    mult: int


@dataclass(frozen=True)
class ShopOffer:
    name: str
    category: str  # "informant" | "drink" | "wax_seal" | "other"
    cost: int
    rect: Rect
    description: str = ""


@dataclass(frozen=True)
class InformantBonus:
    """Parsed passive/conditional scoring bonus from a purchased Informant (知情者)."""

    name: str
    description: str = ""
    flat_chips: int = 0
    flat_mult: int = 0
    x_mult: float = 1.0
    hand_types: tuple[str, ...] = ()  # empty => applies to all hands
    suit: str | None = None  # "H" | "D" | "C" | "S" if per-suit trigger
    extra_non_scoring_chips: int = 0  # e.g. 弃子之冠: +20 chips per non-scoring card played
    reserve_discards: int = 0  # e.g. 苦修: preserve >= 3 discards at round end


@dataclass(frozen=True)
class WaxSealItem:
    """Tracked consumable Wax Seal (火漆印章) purchased in Table Service."""

    name: str
    description: str = ""
    mode: str = "enhance"  # "enhance" | "suit_convert" | "skip"
    target_suit: str | None = None
    max_targets: int = 1


class RunBuildState:
    """Tracks live run-scoped Drink hand upgrades, Informant synergies, and Wax Seal inventory."""

    # Map Chinese Scarlet Gambit hand-type names to canonical poker hand keys
    _CN_HAND_MAP: tuple[tuple[tuple[str, ...], str], ...] = (
        (("五条", "五月", "五同"), "five_of_a_kind"),
        (("同花顺", "族中秘闻", "顺花"), "straight_flush"),
        (("四条", "四象", "四同"), "four_of_a_kind"),
        (("三二互证", "满堂红", "葫芦"), "full_house"),
        (("同花", "四家族", "家族", "同族"), "flush"),
        (("顺子", "连贯", "秩序"), "straight"),
        (("三条", "三同", "三连", "三花"), "three_of_a_kind"),
        (("双发", "两对"), "two_pair"),
        (("成对", "对子"), "pair"),
        (("孤牌", "孤独", "高牌", "单张"), "high_card"),
    )

    def __init__(self) -> None:
        self.hand_table: dict[str, tuple[int, int]] = dict(DEFAULT_HAND_TABLE)
        self.informants: list[InformantBonus] = []
        self.wax_seals: list[WaxSealItem] = []

    def reset(self) -> None:
        self.hand_table = dict(DEFAULT_HAND_TABLE)
        self.informants.clear()
        self.wax_seals.clear()

    @classmethod
    def detect_hand_type_from_text(cls, text: str) -> str | None:
        for keywords, htype in cls._CN_HAND_MAP:
            if any(k in text for k in keywords):
                return htype
        return None

    @staticmethod
    def detect_suit_from_text(text: str) -> str | None:
        if any(k in text for k in ("蔷薇", "玫瑰", "红花", "红心", "红桃")):
            return "H"
        if any(k in text for k in ("月牙", "弯月", "月亮", "新月", "金月", "方块")):
            return "D"
        if any(k in text for k in ("羽毛", "孔雀", "翠羽", "羽", "梅花")):
            return "C"
        if any(k in text for k in ("雪花", "霜雪", "冰雪", "雪", "星", "六芒", "蓝星", "黑桃")):
            return "S"
        return None

    def apply_drink_upgrade(self, name: str, description: str) -> str | None:
        """Apply a purchased Drink (拉格) upgrade directly into live hand_table."""
        combined = f"{name} {description}"
        htype = self.detect_hand_type_from_text(description) or self.detect_hand_type_from_text(name)
        if htype is None:
            return None
        m_chips = re.search(r"\+?(\d+)\s*传闻", combined)
        m_mult = re.search(r"\+?(\d+)\s*可信度", combined)
        d_chips = int(m_chips.group(1)) if m_chips else 15
        d_mult = int(m_mult.group(1)) if m_mult else 2
        cur_chips, cur_mult = self.hand_table.get(htype, (10, 2))
        self.hand_table[htype] = (cur_chips + d_chips, cur_mult + d_mult)
        return htype

    def apply_informant(self, name: str, description: str) -> InformantBonus:
        """Parse and record an Informant's hand-type, suit, filler, or discard synergies."""
        desc = description or ""
        hand_types: list[str] = []
        if any(k in desc for k in ("成对", "对子")):
            hand_types.extend(("pair", "two_pair", "three_of_a_kind", "full_house", "four_of_a_kind", "five_of_a_kind"))
        if any(k in desc for k in ("双发", "两对")):
            hand_types.extend(("two_pair", "full_house"))
        if any(k in desc for k in ("三条", "三同", "三连")):
            hand_types.extend(("three_of_a_kind", "full_house", "four_of_a_kind", "five_of_a_kind"))
        if any(k in desc for k in ("顺子", "连贯", "秩序")):
            hand_types.extend(("straight", "straight_flush"))
        if any(k in desc for k in ("同花", "家族", "同族")):
            hand_types.extend(("flush", "straight_flush"))
        if any(k in desc for k in ("三二互证", "满堂红")):
            hand_types.append("full_house")
        if any(k in desc for k in ("孤牌", "高牌")):
            hand_types.append("high_card")
        dedup_htypes = tuple(dict.fromkeys(hand_types))

        suit = self.detect_suit_from_text(desc)
        extra_non_scoring = 0
        if "不计分" in desc:
            m_ex = re.search(r"\+?(\d+)\s*传闻", desc)
            extra_non_scoring = int(m_ex.group(1)) if m_ex else 20

        reserve_discards = 0
        m_res = re.search(r"剩余弃牌[^\d]*(\d+)", desc)
        if m_res:
            reserve_discards = int(m_res.group(1))

        x_mult = 1.0
        m_xm = re.search(r"[xX×]\s*(\d+(?:\.\d+)?)\s*可信度", desc)
        if m_xm:
            val = float(m_xm.group(1))
            x_mult = val if val >= 1.0 else (1.0 + val)

        flat_mult = 0
        m_fm = re.search(r"\+(\d+)\s*可信度", desc)
        if m_fm:
            flat_mult = int(m_fm.group(1))

        flat_chips = 0
        if not extra_non_scoring:
            m_fc = re.search(r"\+(\d+)\s*传闻", desc)
            if m_fc:
                flat_chips = int(m_fc.group(1))

        bonus = InformantBonus(
            name=name,
            description=desc,
            flat_chips=flat_chips,
            flat_mult=flat_mult,
            x_mult=x_mult,
            hand_types=dedup_htypes,
            suit=suit,
            extra_non_scoring_chips=extra_non_scoring,
            reserve_discards=reserve_discards,
        )
        self.informants.append(bonus)
        return bonus

    def record_wax_seal(self, name: str, description: str) -> WaxSealItem:
        """Record a purchased Wax Seal so the match loop can apply beneficial ones automatically."""
        desc = description or ""
        combined = f"{name} {desc}"
        if any(k in combined for k in ("摧毁", "移除", "删除", "衰变")):
            item = WaxSealItem(name=name, description=desc, mode="skip", max_targets=0)
        elif "转换" in desc and self.detect_suit_from_text(desc) is not None:
            m_n = re.search(r"(\d+)\s*张", desc)
            max_t = min(3, max(1, int(m_n.group(1)))) if m_n else 3
            item = WaxSealItem(
                name=name,
                description=desc,
                mode="suit_convert",
                target_suit=self.detect_suit_from_text(desc),
                max_targets=max_t,
            )
        else:
            m_n = re.search(r"(\d+)\s*张", desc)
            max_t = min(2, max(1, int(m_n.group(1)))) if m_n else 1
            item = WaxSealItem(name=name, description=desc, mode="enhance", max_targets=max_t)
        self.wax_seals.append(item)
        return item

    @property
    def preferred_hand_types(self) -> set[str]:
        out: set[str] = set()
        for inf in self.informants:
            out.update(inf.hand_types)
        return out

    @property
    def preferred_suits(self) -> set[str]:
        return {inf.suit for inf in self.informants if inf.suit is not None}

    @property
    def reserve_discards(self) -> int:
        return max((inf.reserve_discards for inf in self.informants), default=0)


class ScarletGambitSolver:
    """Combinatorial hand evaluator, straight/flush discard advisor, and synergy-aware shop selector."""

    @staticmethod
    def _is_straight(ranks_sorted: list[int]) -> bool:
        if len(ranks_sorted) != 5:
            return False
        if ranks_sorted == [2, 3, 4, 5, 14]:
            return True
        return all(ranks_sorted[i] + 1 == ranks_sorted[i + 1] for i in range(4))

    @staticmethod
    def _find_best_4card_straight_draw(
        hand: Sequence[PlayingCard],
        preferred_suits: set[str] | None = None,
    ) -> tuple[bool, set[int]]:
        """Find best 4-card straight draw in hand. Returns (is_open_ended, keep_indices)."""
        pref = preferred_suits or set()
        # Pick 1 representative card per distinct rank (preferring preferred_suits)
        by_rank: dict[int, PlayingCard] = {}
        for c in hand:
            prev = by_rank.get(c.rank)
            if prev is None or (c.suit in pref and prev.suit not in pref):
                by_rank[c.rank] = c

        # Include Ace as low (1) for A-2-3-4 / A-2-3-5 draws
        entries: list[tuple[int, PlayingCard]] = sorted(by_rank.items(), key=lambda x: x[0])
        if 14 in by_rank:
            entries.insert(0, (1, by_rank[14]))

        if len(entries) < 4:
            return False, set()

        best_open: tuple[int, set[int]] | None = None
        best_gutshot: tuple[int, set[int]] | None = None
        for i in range(len(entries) - 3):
            window = entries[i : i + 4]
            lo, hi = window[0][0], window[-1][0]
            span = hi - lo
            ids = {c.index for _, c in window}
            if len(ids) != 4:
                continue
            rank_sum = sum(r for r, _ in window)
            if span == 3 and lo >= 2 and hi <= 13:
                # True open-ended straight draw (8 outs, e.g. 5-6-7-8)
                if best_open is None or rank_sum > best_open[0]:
                    best_open = (rank_sum, ids)
            elif span <= 4:
                # Gutshot or A-low/A-high straight draw (4 outs, e.g. 6-7-9-10, A-2-3-4, J-Q-K-A)
                if best_gutshot is None or rank_sum > best_gutshot[0]:
                    best_gutshot = (rank_sum, ids)

        if best_open is not None:
            return True, best_open[1]
        if best_gutshot is not None:
            return False, best_gutshot[1]
        return False, set()

    @classmethod
    def evaluate_subset(
        cls,
        cards: Sequence[PlayingCard],
        hand_table: dict[str, tuple[int, int]] | None = None,
        build_state: RunBuildState | None = None,
    ) -> HandEvaluation:
        table = hand_table or (build_state.hand_table if build_state is not None else DEFAULT_HAND_TABLE)
        n = len(cards)
        if n == 0:
            return HandEvaluation("high_card", (), 0, 0, 1)

        # Chaos (混沌印记 / Stone) cards have no rank or suit, never form hand tiers,
        # but ALWAYS score (+50 chips each) whenever played!
        chaos_cards = [c for c in cards if c.is_chaos or c.rank <= 0]
        normal_cards = [c for c in cards if not (c.is_chaos or c.rank <= 0)]

        if not normal_cards:
            htype = "high_card"
            scoring = list(chaos_cards)
        else:
            nn = len(normal_cards)
            ranks = sorted(c.rank for c in normal_cards)
            rank_counts = Counter(ranks)
            counts_sorted = sorted(rank_counts.values(), reverse=True)
            is_flush = nn == 5 and len({c.suit for c in normal_cards}) == 1
            is_straight = cls._is_straight(ranks)

            if counts_sorted[0] >= 5:
                htype = "five_of_a_kind"
                scoring = list(normal_cards)
            elif is_flush and is_straight:
                htype = "straight_flush"
                scoring = list(normal_cards)
            elif counts_sorted[0] == 4:
                htype = "four_of_a_kind"
                quad_r = next(r for r, cnt in rank_counts.items() if cnt == 4)
                scoring = [c for c in normal_cards if c.rank == quad_r]
            elif counts_sorted == [3, 2]:
                htype = "full_house"
                scoring = list(normal_cards)
            elif is_flush:
                htype = "flush"
                scoring = list(normal_cards)
            elif is_straight:
                htype = "straight"
                scoring = list(normal_cards)
            elif counts_sorted[0] == 3:
                htype = "three_of_a_kind"
                tri_r = next(r for r, cnt in rank_counts.items() if cnt == 3)
                scoring = [c for c in normal_cards if c.rank == tri_r]
            elif counts_sorted[:2] == [2, 2]:
                htype = "two_pair"
                pair_rs = {r for r, cnt in rank_counts.items() if cnt == 2}
                scoring = [c for c in normal_cards if c.rank in pair_rs]
            elif counts_sorted[0] == 2:
                htype = "pair"
                pair_r = next(r for r, cnt in rank_counts.items() if cnt == 2)
                scoring = [c for c in normal_cards if c.rank == pair_r]
            else:
                htype = "high_card"
                max_r = max(c.rank for c in normal_cards)
                scoring = [next(c for c in normal_cards if c.rank == max_r)]
            scoring.extend(chaos_cards)

        base_chips, mult = table.get(htype, (5, 1))
        total_chips = base_chips + sum(c.chip_value for c in scoring)
        total_mult = float(mult)

        if build_state is not None and build_state.informants:
            non_scoring_count = max(0, n - len(scoring))
            for inf in build_state.informants:
                if inf.hand_types and htype not in inf.hand_types:
                    continue
                if inf.suit is not None:
                    matched_cards = sum(1 for c in scoring if c.suit == inf.suit)
                    if matched_cards <= 0:
                        continue
                    total_chips += inf.flat_chips * matched_cards
                    total_mult += inf.flat_mult * matched_cards
                else:
                    total_chips += inf.flat_chips
                    total_mult += inf.flat_mult
                if inf.extra_non_scoring_chips > 0 and non_scoring_count > 0:
                    total_chips += inf.extra_non_scoring_chips * non_scoring_count
                if inf.x_mult > 1.0:
                    total_mult *= inf.x_mult

        return HandEvaluation(
            hand_type=htype,
            indices=tuple(c.index for c in cards),
            expected_score=int(round(total_chips * total_mult)),
            base_chips=base_chips,
            mult=int(round(total_mult)),
        )

    @classmethod
    def choose_best_play(
        cls,
        hand: Sequence[PlayingCard],
        *,
        max_select: int = 5,
        hand_table: dict[str, tuple[int, int]] | None = None,
        build_state: RunBuildState | None = None,
    ) -> HandEvaluation:
        """Exhaustively evaluate 1..5 card subsets to pick the highest-scoring play."""
        if not hand:
            return HandEvaluation("high_card", (), 0, 0, 1)
        best: HandEvaluation | None = None
        upper = min(max_select, len(hand))
        for k in range(1, upper + 1):
            for combo in itertools.combinations(hand, k):
                ev = cls.evaluate_subset(combo, hand_table=hand_table, build_state=build_state)
                if best is None or (ev.expected_score, HAND_TIER_RANK[ev.hand_type], -len(ev.indices)) > (
                    best.expected_score,
                    HAND_TIER_RANK[best.hand_type],
                    -len(best.indices),
                ):
                    best = ev
        assert best is not None
        return best

    @classmethod
    def choose_discard_indices(
        cls,
        hand: Sequence[PlayingCard],
        *,
        discards_left: int,
        score_gap: int = 0,
        hand_table: dict[str, tuple[int, int]] | None = None,
        build_state: RunBuildState | None = None,
        hands_left: int = 4,
    ) -> list[int]:
        """Recommend up to 5 card indices to discard (Flush, Open-Ended/Gutshot Straight, Full House draws)."""
        if discards_left <= 0 or len(hand) <= 2:
            return []
        best = cls.choose_best_play(hand, hand_table=hand_table, build_state=build_state)
        # Never discard if we already clear the blind
        if score_gap > 0 and best.expected_score >= score_gap:
            return []
        # Preserve discards for scaling informants (e.g. 苦修 requires >=3 discards remaining)
        reserve = build_state.reserve_discards if build_state is not None else 0
        if (
            reserve > 0
            and discards_left <= reserve
            and hands_left >= 2
            and (score_gap <= 0 or best.expected_score * hands_left >= score_gap)
        ):
            return []
        if HAND_TIER_RANK[best.hand_type] >= HAND_TIER_RANK["three_of_a_kind"]:
            return []

        pref_suits = build_state.preferred_suits if build_state is not None else set()
        normal_hand = [c for c in hand if not (c.is_chaos or c.rank <= 0)]
        if not normal_hand:
            return []
        suit_counts = Counter(c.suit for c in normal_hand)
        top_suit, top_suit_n = suit_counts.most_common(1)[0]
        rank_counts = Counter(c.rank for c in normal_hand)
        counts_sorted = sorted(rank_counts.values(), reverse=True)
        is_open_straight, straight_keep = cls._find_best_4card_straight_draw(normal_hand, pref_suits)

        keep_indices: set[int] = set()
        if top_suit_n >= 4:
            # 1. 4-card Flush draw (9 outs)
            keep_indices.update(c.index for c in normal_hand if c.suit == top_suit)
        elif is_open_straight and straight_keep:
            # 2. 4-card Open-Ended Straight draw (8 outs, e.g. 5-6-7-8)
            keep_indices.update(straight_keep)
        elif counts_sorted[:2] == [2, 2]:
            # 3. Two Pair -> Full House draw (keep both pairs + Chaos cards, discard remaining junk)
            keep_indices.update(c.index for c in normal_hand if rank_counts[c.rank] >= 2)
            keep_indices.update(c.index for c in hand if c.is_chaos)
        elif straight_keep and best.hand_type == "high_card":
            # 4. 4-card Gutshot / A-high-low Straight draw (4 outs) when holding only High Card
            keep_indices.update(straight_keep)
        else:
            # 5. Keep pairs, Chaos (+50 chip) cards, preferred-suit 3-flush draws, and Aces/Kings
            keep_indices.update(c.index for c in hand if c.is_chaos)
            if pref_suits and top_suit in pref_suits and top_suit_n >= 3 and best.hand_type == "high_card":
                keep_indices.update(c.index for c in normal_hand if c.suit == top_suit)
            else:
                for c in normal_hand:
                    if rank_counts[c.rank] >= 2 or c.rank >= 13:
                        keep_indices.add(c.index)

        discard_candidates = [c for c in hand if c.index not in keep_indices]
        discard_candidates.sort(key=lambda c: c.rank)
        return [c.index for c in discard_candidates[:5]]

    @staticmethod
    def choose_shop_purchase(
        offers: Sequence[ShopOffer],
        coins: int,
        build_state: RunBuildState | None = None,
    ) -> ShopOffer | None:
        """Select the highest-value affordable item in Table Service (Informant > Drink > Wax Seal + build synergy)."""
        base_priority = {"informant": 300, "drink": 200, "wax_seal": 100, "other": 0}
        affordable = [o for o in offers if 0 < o.cost <= coins]
        if not affordable:
            return None

        pref_htypes = build_state.preferred_hand_types if build_state is not None else set()
        pref_suits = build_state.preferred_suits if build_state is not None else set()

        def _score(o: ShopOffer) -> tuple[int, int]:
            score = base_priority.get(o.category, 0)
            desc = f"{o.name} {o.description}"
            if o.category == "informant":
                if re.search(r"[xX×]\s*\d", desc):
                    score += 60  # Multiplicative xMult scales best in late rounds
                elif "+可信度" in desc or re.search(r"\+\d+\s*可信度", desc):
                    score += 25
                ht = RunBuildState.detect_hand_type_from_text(desc)
                if ht and ht in pref_htypes:
                    score += 35
                st = RunBuildState.detect_suit_from_text(desc)
                if st and st in pref_suits:
                    score += 30
            elif o.category == "drink":
                ht = RunBuildState.detect_hand_type_from_text(desc)
                if ht and ht in pref_htypes:
                    score += 45
                elif ht in ("flush", "full_house", "straight", "pair"):
                    score += 15
            elif o.category == "wax_seal":
                if any(k in desc for k in ("摧毁", "移除", "衰变")):
                    score -= 50
                elif any(k in desc for k in ("印记", "转换", "升格", "增强", "结晶")):
                    score += 25
            return (score, -o.cost)

        affordable.sort(key=_score, reverse=True)
        return affordable[0]


class ScarletGambitTask(Operation):
    """Automated Scarlet Gambit (红藤秘弈) card roguelike runner (2D background compatible)."""

    TASK_ID = "scarlet_gambit"
    TASK_NAME = "红藤秘弈（小游戏）"

    # 1920x1080 live-calibrated coordinates
    PT_CITY_TRENDS = Point(450, 580)
    PT_UNIVERSAL_AFFAIRS = Point(960, 330)
    PT_SCARLET_BANNER = Point(788, 649)
    PT_FAST_TRAVEL = Point(1618, 990)
    PT_LOBBY_CHALLENGE = Point(1681, 948)
    PT_LEVEL_BEGIN = Point(1668, 990)
    PT_LOBBY_EXIT = Point(1845, 63)
    PT_ROUND_CONTINUE = Point(960, 540)

    ROI_HAND_AREA = Rect(360, 740, 1560, 1020)
    ROI_ACTION_BAR = Rect(560, 640, 1360, 740)
    ROI_REFILL_MODAL = Rect(560, 280, 1360, 780)
    ROI_INTERACT_PROMPT = Rect(940, 460, 1340, 680)

    # 1920x1080 Table Service (桌边服务) 2x2 dynamic shop slots (1.5x of 1280x720 layout)
    SHOP_COINS_ROI = Rect(345, 25, 485, 95)
    SHOP_INFORMANT_CAP_ROI = Rect(215, 115, 455, 290)
    SHOP_WAX_CAP_ROI = Rect(1500, 390, 1710, 470)
    BOARD_WAX_CAP_ROI = Rect(1490, 310, 1720, 385)
    BOARD_WAX_USE_ROI = Rect(1450, 320, 1800, 480)
    BOARD_WAX_DESC_ROI = Rect(1240, 330, 1590, 530)
    ROI_WAX_MODAL_HAND = Rect(360, 710, 1560, 950)
    ROI_WAX_MODAL_PROMPT = Rect(640, 580, 1280, 680)
    ROI_WAX_MODAL_CONFIRM = Rect(1080, 940, 1340, 1040)
    ROI_WAX_MODAL_CANCEL = Rect(600, 940, 820, 1040)
    PT_BOARD_WAX_SINGLE = Point(1610, 260)
    BOARD_WAX_DOUBLE_PTS: tuple[Point, ...] = (Point(1555, 260), Point(1665, 260))
    SHOP_SLOTS: tuple[tuple[Rect, Point], ...] = (
        (Rect(442, 285, 945, 503), Point(860, 479)),
        (Rect(982, 285, 1485, 503), Point(1401, 479)),
        (Rect(442, 507, 945, 725), Point(860, 699)),
        (Rect(982, 507, 1485, 725), Point(1401, 699)),
    )
    PT_SHOP_NEXT_ROUND = Point(1202, 971)

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME)
        self._runs_completed: int = 0
        self._hands_played: int = 0
        self._items_bought: int = 0
        self._wax_seals_used: int = 0
        self._rewards_claimed: int = 0
        self._build = RunBuildState()

    @classmethod
    def parse_table_service_state(
        cls,
        full_hits: list[tuple[str, float, Rect]],
    ) -> tuple[int | None, tuple[int, int] | None, list[ShopOffer]]:
        """Parse (coins, (informants_used, informants_max), shop_offers) from Table Service OCR hits."""
        coins: int | None = None
        for text, _conf, rect in full_hits:
            if (
                cls.SHOP_COINS_ROI.x1 <= rect.center.x <= cls.SHOP_COINS_ROI.x2
                and cls.SHOP_COINS_ROI.y1 <= rect.center.y <= cls.SHOP_COINS_ROI.y2
            ):
                m = re.search(r"(\d{1,4})", text)
                if m:
                    coins = int(m.group(1))
                    break

        inf_cap: tuple[int, int] | None = None
        for text, _conf, rect in full_hits:
            if (
                cls.SHOP_INFORMANT_CAP_ROI.x1 <= rect.center.x <= cls.SHOP_INFORMANT_CAP_ROI.x2
                and cls.SHOP_INFORMANT_CAP_ROI.y1 <= rect.center.y <= cls.SHOP_INFORMANT_CAP_ROI.y2
            ):
                m = re.search(r"(\d+)\s*/\s*(\d+)", text)
                if m:
                    inf_cap = (int(m.group(1)), int(m.group(2)))
                    break

        offers: list[ShopOffer] = []
        for idx, (slot_rect, default_buy_pt) in enumerate(cls.SHOP_SLOTS):
            slot_hits = [
                (t, c, r)
                for t, c, r in full_hits
                if slot_rect.x1 <= r.center.x <= slot_rect.x2
                and slot_rect.y1 <= r.center.y <= slot_rect.y2
            ]
            if not slot_hits:
                continue
            joined = " ".join(t for t, _, _ in slot_hits)
            if "暂无道具" in joined or "Noitems" in joined.replace(" ", ""):
                continue

            # Find purchase button rect (prefer OCR '购买' inside slot, else calibrated bottom-right button)
            buy_rect = next((r for t, _, r in slot_hits if "购买" in t or "Purchase" in t), None)
            click_rect = (
                buy_rect
                if buy_rect is not None
                else Rect(default_buy_pt.x - 40, default_buy_pt.y - 18, default_buy_pt.x + 40, default_buy_pt.y + 18)
            )

            # Parse item cost from bottom strip of slot (handles '4|购买', '值3|购买', '31购买', '831'+'购买')
            cost_candidates: list[tuple[int, int]] = []
            for t, _, r in slot_hits:
                if r.center.y >= slot_rect.y2 - 75:
                    compact_t = t.replace(" ", "")
                    m_pipe = re.search(r"(\d{1,2})[|｜/I]购买", compact_t)
                    if m_pipe and 1 <= int(m_pipe.group(1)) <= 30:
                        cost_candidates.append((r.center.x + 200, int(m_pipe.group(1))))
                        continue
                    # OCR often reads '|' right before '购买' as '1' -> e.g. '31购买' for cost 3
                    m_bar1 = re.search(r"(\d)1购买", compact_t)
                    if m_bar1 and 1 <= int(m_bar1.group(1)) <= 9:
                        cost_candidates.append((r.center.x + 150, int(m_bar1.group(1))))
                        continue
                    # OCR sometimes reads coin icon + digit + '|' as '831' next to '购买'
                    m_coin = re.fullmatch(r"[890](\d{1,2})1", compact_t)
                    if m_coin and 1 <= int(m_coin.group(1)) <= 30:
                        cost_candidates.append((r.center.x + 100, int(m_coin.group(1))))
                        continue
                    for m in re.finditer(r"(?<!\d)(\d{1,2})(?!\d)", compact_t):
                        v = int(m.group(1))
                        if 1 <= v <= 30:
                            cost_candidates.append((r.center.x, v))
            if not cost_candidates:
                continue
            # Prefer explicit '|购买' matches and rightmost price badges near the Purchase button
            cost_candidates.sort(key=lambda item: -item[0])
            cost = cost_candidates[0][1]

            # Classify category strictly:
            # Strip Difficulty VI '宿命' modifier ('无法卖出或摧毁') so Eternal Informants aren't misread as wax_seal!
            cleaned_joined = joined.replace("无法卖出或摧毁", "").replace("无法卖出", "")
            # 1. Drinks (拉格/饮品) upgrade a hand type ('拉格' or '提升...等级')
            # 2. Wax seals (火漆印章) modify selected cards ('火漆'/'印章'/'印记'/'选定传闻'/'转换为')
            # 3. Informants (知情者) carry rarity badges or passive scoring text ('计分时'/'打出的传闻'/'可信度')
            if any(k in cleaned_joined for k in ("拉格", "饮品", "手牌等级", "牌型等级", "升级")) or (
                "提升" in cleaned_joined and "等级" in cleaned_joined
            ):
                category = "drink"
            elif any(k in cleaned_joined for k in ("火漆", "印章", "印记", "选定传闻", "转换为")) or (
                "选定" in cleaned_joined and any(k in cleaned_joined for k in ("摧毁", "变为", "降低", "提升"))
            ):
                category = "wax_seal"
            elif any(
                k in cleaned_joined
                for k in (
                    "普通",
                    "罕见",
                    "稀有",
                    "至高",
                    "知情者",
                    "当前可信度",
                    "计分时",
                    "打出的传闻",
                    "可信度",
                    "宿命",
                )
            ):
                category = "informant"
            else:
                category = "other"

            title = slot_hits[0][0].strip() or f"货槽{idx + 1}"
            offers.append(
                ShopOffer(name=title, category=category, cost=cost, rect=click_rect, description=joined)
            )

        return coins, inf_cap, offers

    @classmethod
    def _parse_wax_cap(cls, full_hits: list[tuple[str, float, Rect]]) -> tuple[int, int] | None:
        for text, _conf, rect in full_hits:
            if (
                cls.SHOP_WAX_CAP_ROI.x1 <= rect.center.x <= cls.SHOP_WAX_CAP_ROI.x2
                and cls.SHOP_WAX_CAP_ROI.y1 <= rect.center.y <= cls.SHOP_WAX_CAP_ROI.y2
            ):
                m = re.search(r"(\d+)\s*/\s*(\d+)", text)
                if m:
                    return (int(m.group(1)), int(m.group(2)))
        return None

    def _run_table_service_shopping(self, initial_hits: list[tuple[str, float, Rect]]) -> None:
        """Buy affordable Informants (知情者) & Drinks in 桌边服务 before advancing to next round."""
        hits = initial_hits
        blocked_names: set[str] = set()
        for _ in range(5):
            if self.ctx.should_stop():
                break
            coins, inf_cap, offers = self.parse_table_service_state(hits)
            wax_cap = self._parse_wax_cap(hits)
            if coins is None or coins <= 0 or not offers:
                break
            informants_full = inf_cap is not None and inf_cap[0] >= inf_cap[1]
            wax_full = wax_cap is not None and wax_cap[0] >= wax_cap[1]
            eligible = [
                o
                for o in offers
                if o.name not in blocked_names
                and not (informants_full and o.category == "informant")
                and not (wax_full and o.category == "wax_seal")
                and not (
                    o.category == "wax_seal"
                    and any(k in f"{o.name} {o.description}" for k in ("衰变", "摧毁", "移除", "删除"))
                )
                and o.category in ("informant", "drink", "wax_seal")
            ]
            pick = ScarletGambitSolver.choose_shop_purchase(eligible, coins, build_state=self._build)
            if pick is None:
                break
            self.ctx.log(
                f"[红藤秘弈][桌边服务] 购买 {pick.category}「{pick.name}」"
                f"（花费 {pick.cost}，当前线索 {coins}，知情者 {inf_cap or '?'}，火漆 {wax_cap or '?'}）"
            )
            self.ctx.controller.click_rect(pick.rect)
            # Drink purchase plays a ~3s hand-upgrade animation hiding the shop UI
            self.ctx.sleep(3.2 if pick.category == "drink" else 1.2)
            frame = self.ctx.controller.capture()
            hits = self.ctx.vision.ocr_text(frame)
            self.ctx.check_redline(frame, ocr_hits=hits)
            new_coins, _, _ = self.parse_table_service_state(hits)
            if new_coins is not None and new_coins < coins:
                self._items_bought += 1
                if pick.category == "drink":
                    ht = self._build.apply_drink_upgrade(pick.name, pick.description)
                    if ht:
                        chips, mult = self._build.hand_table[ht]
                        self.ctx.log(f"[红藤秘弈][构筑] 牌型 {ht} 升级 -> {chips}×{mult}")
                elif pick.category == "informant":
                    self._build.apply_informant(pick.name, pick.description)
                elif pick.category == "wax_seal":
                    self._build.record_wax_seal(pick.name, pick.description)
            else:
                blocked_names.add(pick.name)

    @staticmethod
    def parse_displayed_difficulty(full_hits: list[tuple[str, float, Rect]]) -> int | None:
        """Parse displayed stage difficulty (e.g. '难度II', '难度3') on Level Select screen."""
        roman = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8}
        for text, _conf, rect in full_hits:
            if not (1320 <= rect.center.x <= 1720 and 90 <= rect.center.y <= 230):
                continue
            compact = text.replace(" ", "").upper()
            m = re.search(r"难度([IVX]+|\d+)", compact)
            if not m:
                continue
            token = m.group(1)
            if token.isdigit():
                return int(token)
            if token in roman:
                return roman[token]
        return None

    @classmethod
    def is_in_active_match(cls, full_hits: list[tuple[str, float, Rect]]) -> bool:
        """Return True if the frame is already inside an active Scarlet Gambit match or transition banner."""
        # Lobby or Level Select (e.g. Difficulty VI room modifier text mentioning '桌边服务' / '红藤尽头') is NOT in-match!
        if cls.is_in_scarlet_lobby_or_select(full_hits):
            return False
        for text, _conf, rect in full_hits:
            compact = text.replace(" ", "")
            if (
                cls.ROI_ACTION_BAR.x1 <= rect.center.x <= cls.ROI_ACTION_BAR.x2
                and cls.ROI_ACTION_BAR.y1 <= rect.center.y <= cls.ROI_ACTION_BAR.y2
                and "出牌" in compact
            ):
                return True
            if 360 <= rect.center.x <= 660 and 195 <= rect.center.y <= 295 and "桌边服务" in compact:
                return True
            if 1020 <= rect.center.x <= 1380 and 910 <= rect.center.y <= 1020 and "下一回合" in compact:
                return True
            if any(k in compact for k in ("回合开始", "剩余出牌次数", "点击空白处继续")):
                return True
            if "红藤尽头" in compact and rect.center.y >= 850:
                return True
        return cls.is_final_settlement_screen(full_hits)

    @classmethod
    def is_in_scarlet_lobby_or_select(cls, full_hits: list[tuple[str, float, Rect]]) -> bool:
        """Return True if the frame is on Scarlet Gambit lobby or level-select (including saved-run resume)."""
        has_header = any(
            40 <= r.center.x <= 320 and 20 <= r.center.y <= 120 and "红藤秘弈" in t.replace(" ", "")
            for t, _, r in full_hits
        )
        if not has_header:
            return False
        for text, _conf, rect in full_hits:
            compact = text.replace(" ", "")
            if (
                1480 <= rect.center.x <= 1860
                and 860 <= rect.center.y <= 1050
                and any(
                    k in compact
                    for k in ("继续挑战", "开始挑战", "挑战", "继续竞秘", "继续对局", "开始竞秘", "开始对局")
                )
            ):
                return True
            if 40 <= rect.center.x <= 320 and 45 <= rect.center.y <= 130 and "关卡选择" in compact:
                return True
        return False

    @classmethod
    def is_final_settlement_screen(cls, full_hits: list[tuple[str, float, Rect]]) -> bool:
        """Return True ONLY for end-of-match settlement screens (never for per-round victory banners).

        Per-round clear banners also display '竞秘成功', alongside '剩余出牌次数' / '胜利奖励' / '点击空白处继续'.
        Final match settlement displays bottom-bar buttons ('跳过'/'领取奖励'/'退出'/'重新挑战') or '竞秘失败'/'获得道具'.
        """
        compacts = [(t.replace(" ", ""), r) for t, _, r in full_hits]
        if any(
            any(k in c for k in ("点击空白处继续", "剩余出牌次数", "胜利奖励", "桌边服务", "下一回合"))
            for c, _ in compacts
        ):
            return False

        bottom_bar = Rect(400, 860, 1600, 1050)
        has_bottom_settlement_btn = any(
            bottom_bar.x1 <= r.center.x <= bottom_bar.x2
            and bottom_bar.y1 <= r.center.y <= bottom_bar.y2
            and any(k in c for k in ("跳过并退出", "跳过", "领取奖励", "返回大厅", "退出", "重新挑战"))
            for c, r in compacts
        )
        if has_bottom_settlement_btn:
            return True
        if any(any(k in c for k in ("竞秘失败", "无可领取")) for c, _ in compacts):
            return True
        has_victory = any("竞秘成功" in c or "竞秘胜利" in c for c, _ in compacts)
        has_loot = any("获得道具" in c for c, _ in compacts)
        return has_victory and has_loot
    def _find_ocr_button(self, frame: np.ndarray, keywords: tuple[str, ...], roi: Rect | None = None) -> Rect | None:
        hits = self.ctx.vision.ocr_rect(frame, roi) if roi is not None else self.ctx.vision.ocr_text(frame)
        for text, _conf, rect in hits:
            compact = text.replace(" ", "")
            if any(k in compact for k in keywords):
                return rect
        return None

    @staticmethod
    def _classify_card_suit(frame: np.ndarray, rank_rect: Rect) -> str:
        """Classify Scarlet Gambit's 4 color-coded suits from the card's center emblem HSV hue.

        Calibrated on 1920x1080:
        - Red Rose (H):      H in [0..12] or [160..179] (median ~178)
        - Gold Crescent (D): H in [13..45]              (median ~21)
        - Teal Feather (C):  H in [55..95]              (median ~82)
        - Navy Star (S):     H in [96..145]             (median ~110)
        """
        h, w = frame.shape[:2]
        y1 = max(0, min(h - 1, rank_rect.y1 + 42))
        y2 = max(y1 + 1, min(h, rank_rect.y1 + 122))
        x1 = max(0, min(w - 1, rank_rect.x1 + 12))
        x2 = max(x1 + 1, min(w, rank_rect.x1 + 95))
        patch = frame[y1:y2, x1:x2]
        if patch.size == 0:
            return "S"
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        mask = (hsv[:, :, 1] >= 45) & (hsv[:, :, 2] >= 35) & (hsv[:, :, 2] <= 235)
        h_vals = hsv[:, :, 0][mask]
        if h_vals.size < 12:
            # Fallback to small pip directly under top-left rank
            py1 = max(0, min(h - 1, rank_rect.y2 + 4))
            py2 = max(py1 + 1, min(h, rank_rect.y2 + 24))
            px1 = max(0, min(w - 1, rank_rect.x1 - 2))
            px2 = max(px1 + 1, min(w, rank_rect.x2 + 2))
            pip = frame[py1:py2, px1:px2]
            if pip.size == 0:
                return "S"
            hsv_p = cv2.cvtColor(pip, cv2.COLOR_BGR2HSV)
            mp = (hsv_p[:, :, 1] >= 45) & (hsv_p[:, :, 2] >= 35) & (hsv_p[:, :, 2] <= 235)
            h_vals = hsv_p[:, :, 0][mp]
            if h_vals.size == 0:
                return "S"

        # Vote across the 4 disjoint hue buckets (handles red wrapping around 0/179)
        votes = {
            "H": int(((h_vals <= 12) | (h_vals >= 155)).sum()),
            "D": int(((h_vals >= 13) & (h_vals <= 48)).sum()),
            "C": int(((h_vals >= 49) & (h_vals <= 95)).sum()),
            "S": int(((h_vals >= 96) & (h_vals <= 154)).sum()),
        }
        return max(votes, key=lambda s: votes[s])

    @staticmethod
    def _is_chaos_card_patch(frame: np.ndarray, slot_x: int, slot_y: int) -> bool:
        """Detect monochrome marbled Chaos Seal (混沌印记) card in a missing 110px hand slot.

        Calibrated on live 1920x1080 screenshot:
        - Chaos card: S_mean ~0.0 (<=16), V_mean ~102 (55..175), gray_std ~31.7 (>=15), white_frac ~0.02 (<=0.32)
        - Normal white card: V_mean >195, white_frac >0.65
        - Empty green table felt: S_mean >40
        """
        h, w = frame.shape[:2]
        y1 = max(0, min(h - 1, slot_y + 20))
        y2 = max(y1 + 1, min(h, slot_y + 135))
        x1 = max(0, min(w - 1, slot_x + 12))
        x2 = max(x1 + 1, min(w, slot_x + 92))
        patch = frame[y1:y2, x1:x2]
        if patch.size < 400:
            return False
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        s_mean = float(hsv[:, :, 1].mean())
        v_mean = float(hsv[:, :, 2].mean())
        gray_std = float(gray.std())
        white_frac = float((hsv[:, :, 2] > 200).mean())
        return s_mean <= 16.0 and 55.0 <= v_mean <= 175.0 and gray_std >= 15.0 and white_frac <= 0.32

    def _parse_hand_cards_from_ocr(
        self,
        frame: np.ndarray,
        *,
        roi: Rect | None = None,
        y_min: int = 775,
        y_max: int = 875,
    ) -> list[PlayingCard]:
        """Parse visible card ranks + real HSV suits + rankless Chaos (混沌印记) cards in the hand row."""
        hits = self.ctx.vision.ocr_rect(frame, roi or self.ROI_HAND_AREA)
        parsed: list[tuple[int, int, PlayingCard]] = []  # (x1, y1, card)
        hand_total_hint = 0
        last_x = -999
        for text, _conf, rect in sorted(hits, key=lambda h: h[2].x1):
            compact_t = text.replace(" ", "")
            if rect.y1 >= 975 and "/" in compact_t:
                m_cnt = re.search(r"(\d+)\s*/\s*(\d+)", compact_t)
                if m_cnt:
                    hand_total_hint = int(m_cnt.group(1))
                continue
            # Top-left rank row sits around y=785..870 on board (or y=735..820 in Wax Seal modal)
            if rect.y1 < y_min or rect.y1 > y_max:
                continue
            if rect.x1 < 420 or rect.x1 > 1480:
                continue
            # Deduplicate split tokens on the same card (cards are ~110px apart)
            if rect.x1 - last_x < 55:
                continue
            raw = text.strip().upper()
            cleaned = raw.replace("O", "0").replace("I", "1")
            m = re.search(r"(10|[2-9JQKA])", cleaned)
            if m:
                rank = RANK_MAP.get(m.group(1), 0)
            elif raw in ("I", "L", "|", "1"):
                # OCR occasionally reads narrow 'J' as 'I' or '1' (no rank '1' exists in poker)
                rank = 11
            else:
                rank = 0
            if rank >= 2:
                suit = self._classify_card_suit(frame, rect)
                card_rect = Rect(rect.x1 + 25, rect.y1 + 50, rect.x1 + 75, rect.y1 + 120)
                parsed.append((rect.x1, rect.y1, PlayingCard(rank=rank, suit=suit, index=0, rect=card_rect)))
                last_x = rect.x1

        # Fill missing ~110px card slots containing monochrome marbled Chaos (混沌印记) Stone cards
        if parsed:
            pitch = 110
            base_y = int(np.median([y for _, y, _ in parsed]))
            candidate_xs: list[int] = []
            # 1. Interior gaps between recognized cards
            for i in range(len(parsed) - 1):
                dx = parsed[i + 1][0] - parsed[i][0]
                missing = round(dx / pitch) - 1
                if 1 <= missing <= 4:
                    step = dx / (missing + 1)
                    for k in range(1, missing + 1):
                        candidate_xs.append(int(round(parsed[i][0] + k * step)))
            # 2. Left/right boundary slots when hand_total_hint exceeds parsed + interior gaps
            if hand_total_hint > len(parsed) + len(candidate_xs):
                first_x = parsed[0][0]
                last_px = parsed[-1][0]
                for step_k in (1, 2):
                    lx = first_x - step_k * pitch
                    rx = last_px + step_k * pitch
                    if 450 <= lx <= 1450:
                        candidate_xs.append(lx)
                    if 450 <= rx <= 1450:
                        candidate_xs.append(rx)

            for cx in sorted(set(candidate_xs)):
                if any(abs(cx - px) < 55 for px, _, _ in parsed):
                    continue
                if self._is_chaos_card_patch(frame, cx, base_y):
                    c_rect = Rect(cx + 25, base_y + 50, cx + 75, base_y + 120)
                    parsed.append(
                        (
                            cx,
                            base_y,
                            PlayingCard(rank=0, suit="X", index=0, bonus_chips=50, rect=c_rect, is_chaos=True),
                        )
                    )

        parsed.sort(key=lambda item: item[0])
        cards: list[PlayingCard] = []
        for idx, (_x, _y, c) in enumerate(parsed):
            cards.append(
                PlayingCard(
                    rank=c.rank,
                    suit=c.suit,
                    index=idx,
                    bonus_chips=c.bonus_chips,
                    rect=c.rect,
                    is_chaos=c.is_chaos,
                )
            )
        return cards

    @classmethod
    def _parse_board_wax_cap(cls, full_hits: list[tuple[str, float, Rect]]) -> tuple[int, int] | None:
        for text, _conf, rect in full_hits:
            if (
                cls.BOARD_WAX_CAP_ROI.x1 <= rect.center.x <= cls.BOARD_WAX_CAP_ROI.x2
                and cls.BOARD_WAX_CAP_ROI.y1 <= rect.center.y <= cls.BOARD_WAX_CAP_ROI.y2
            ):
                m = re.search(r"(\d+)\s*/\s*(\d+)", text)
                if m:
                    return (int(m.group(1)), int(m.group(2)))
        return None

    def _try_use_wax_seals(
        self,
        full_hits: list[tuple[str, float, Rect]],
        skipped_wax_names: set[str],
    ) -> bool:
        """Automatically apply beneficial Wax Seals (火漆印章) in the top-right tray before playing."""
        wax_cap = self._parse_board_wax_cap(full_hits)
        if wax_cap is None or wax_cap[0] <= 0:
            return False

        slot_pts = (self.PT_BOARD_WAX_SINGLE,) if wax_cap[0] == 1 else self.BOARD_WAX_DOUBLE_PTS
        for pt in slot_pts:
            if self.ctx.should_stop():
                return False
            self.ctx.controller.click(pt)
            self.ctx.sleep(0.55)
            f_tip = self.ctx.controller.capture()
            use_btn = self._find_ocr_button(f_tip, ("使用",), self.BOARD_WAX_USE_ROI)
            if use_btn is None:
                continue

            desc_hits = self.ctx.vision.ocr_rect(f_tip, self.BOARD_WAX_DESC_ROI)
            seal_name = desc_hits[0][0].strip() if desc_hits else "火漆印章"
            desc_text = " ".join(t for t, _, _ in desc_hits)
            if seal_name in skipped_wax_names:
                self.ctx.controller.click(Point(960, 480))
                self.ctx.sleep(0.3)
                continue

            # Never auto-trigger purely destructive/downgrade seals (摧毁/移除/衰变)
            if any(k in desc_text for k in ("摧毁", "移除", "删除", "衰变")):
                self.ctx.log(f"[红藤秘弈][火漆] 跳过负面/摧毁型印章「{seal_name}」")
                skipped_wax_names.add(seal_name)
                self.ctx.controller.click(Point(960, 480))
                self.ctx.sleep(0.3)
                continue

            self.ctx.log(f"[红藤秘弈][火漆] 使用「{seal_name}」（{desc_text[:28]}）")
            self.ctx.controller.click_rect(use_btn)
            self.ctx.sleep(0.85)
            f_modal = self.ctx.controller.capture()
            confirm_btn = self._find_ocr_button(f_modal, ("确认", "确定"), self.ROI_WAX_MODAL_CONFIRM)
            cancel_btn = self._find_ocr_button(f_modal, ("取消",), self.ROI_WAX_MODAL_CANCEL)
            if confirm_btn is not None:
                prompt_text = " ".join(
                    t for t, _, _ in self.ctx.vision.ocr_rect(f_modal, self.ROI_WAX_MODAL_PROMPT)
                )
                combined_desc = f"{desc_text} {prompt_text}"
                m_cnt = re.search(r"(\d+)\s*张", combined_desc)
                max_targets = min(3, max(1, int(m_cnt.group(1)))) if m_cnt else 1
                target_suit = (
                    RunBuildState.detect_suit_from_text(combined_desc) if "转换" in combined_desc else None
                )
                modal_cards = self._parse_hand_cards_from_ocr(
                    f_modal, roi=self.ROI_WAX_MODAL_HAND, y_min=730, y_max=825
                )
                if not modal_cards:
                    if cancel_btn is not None:
                        self.ctx.controller.click_rect(cancel_btn)
                        self.ctx.sleep(0.5)
                    skipped_wax_names.add(seal_name)
                    continue

                non_chaos_modal = [c for c in modal_cards if not c.is_chaos]
                pool = non_chaos_modal or modal_cards
                if target_suit is not None:
                    # Suit-conversion seal: convert highest-rank off-suit cards into target_suit for Flush
                    candidates = [c for c in pool if c.suit != target_suit]
                    candidates.sort(key=lambda c: c.rank, reverse=True)
                    chosen = candidates[:max_targets] or pool[:1]
                elif any(k in combined_desc for k in ("混沌", "无点数", "嬗变", "蛰伏", "留在手牌", "熄迹")):
                    # Chaos (erases rank/suit -> +50 Stone) & Dormant (held-in-hand x1.5) belong on LOWEST ranks!
                    chosen = sorted(pool, key=lambda c: c.rank)[:max_targets]
                else:
                    # Standard enhancement seals (升格/结晶/+chips/+mult): apply to highest-rank cards
                    chosen = sorted(pool, key=lambda c: c.rank, reverse=True)[:max_targets]

                for c in chosen:
                    if c.rect is not None:
                        self.ctx.controller.click_rect(c.rect)
                        self.ctx.sleep(0.18)
                self.ctx.controller.click_rect(confirm_btn)
                self._wax_seals_used += 1
                self.ctx.sleep(2.6)
                return True

            # Instant seal with no modal
            self._wax_seals_used += 1
            self.ctx.sleep(1.5)
            return True

        return False

    @staticmethod
    def _hits_have(
        hits: list[tuple[str, float, Rect]],
        keywords: tuple[str, ...],
        roi: Rect | None = None,
    ) -> Rect | None:
        for text, _conf, rect in hits:
            if roi is not None and not (
                roi.x1 <= rect.center.x <= roi.x2 and roi.y1 <= rect.center.y <= roi.y2
            ):
                continue
            compact = text.replace(" ", "")
            if any(k in compact for k in keywords):
                return rect
        return None

    def _click_and_verify_transition(
        self,
        step_name: str,
        find_target: Callable[[list[tuple[str, float, Rect]]], Point | Rect | None],
        verify_arrived: Callable[[list[tuple[str, float, Rect]]], bool],
        *,
        max_attempts: int = 4,
        wait_sec: float = 2.0,
    ) -> bool:
        """Click a navigation/start button and verify the destination UI actually appeared (auto-retry + FG fallback)."""
        frame = self.ctx.controller.capture()
        hits = self.ctx.vision.ocr_text(frame)
        self.ctx.check_redline(frame, ocr_hits=hits)
        if verify_arrived(hits):
            return True

        for attempt in range(1, max_attempts + 1):
            if self.ctx.should_stop():
                return False
            target = find_target(hits)
            if target is None:
                self.ctx.sleep(0.8)
                frame = self.ctx.controller.capture()
                hits = self.ctx.vision.ocr_text(frame)
                if verify_arrived(hits):
                    return True
                continue

            # On attempts >= 3, briefly acquire foreground_scope in case a specific UE5 screen ignores BG clicks
            if attempt >= 3 and getattr(self.ctx.controller, "background_2d", False):
                with self.ctx.controller.foreground_scope():
                    if isinstance(target, Rect):
                        self.ctx.controller.click_rect(target)
                    else:
                        self.ctx.controller.click(target)
            else:
                if isinstance(target, Rect):
                    self.ctx.controller.click_rect(target)
                else:
                    self.ctx.controller.click(target)

            self.ctx.sleep(wait_sec)
            frame = self.ctx.controller.capture()
            hits = self.ctx.vision.ocr_text(frame)
            self.ctx.check_redline(frame, ocr_hits=hits)
            if verify_arrived(hits):
                self.ctx.log(f"[红藤秘弈] 已进入「{step_name}」")
                return True
            self.ctx.log(f"[红藤秘弈] 点击「{step_name}」后页面未跳转，重试 ({attempt}/{max_attempts})...")
        return False

    @operation_node(name="进入红藤秘弈大厅", is_start=True)
    def enter_scarlet_lobby(self) -> NodeResult:
        cfg = self.ctx.profile.scarlet_gambit
        if not cfg.enabled:
            return NodeResult.ok("skip", skipped=True)

        if self.ctx.dry_run:
            self.ctx.log(
                f"[红藤秘弈][Dry-Run] 后台2D路由进入红藤秘弈（难度 {cfg.difficulty}，局数 {cfg.target_runs}，"
                f"领奖：{cfg.claim_rewards}）"
            )
            self.ctx.goto_screen("main_menu")
            self.ctx.controller.click(self.PT_CITY_TRENDS)
            self.ctx.controller.click(self.PT_UNIVERSAL_AFFAIRS)
            self.ctx.controller.click(self.PT_SCARLET_BANNER)
            return NodeResult.ok("in_lobby")

        # Already inside Scarlet Gambit lobby, level select, saved-run resume, or active match?
        pre_frame = self.ctx.controller.capture()
        pre_hits = self.ctx.vision.ocr_text(pre_frame)
        self.ctx.check_redline(pre_frame, ocr_hits=pre_hits)
        if self.is_in_active_match(pre_hits) or self.is_in_scarlet_lobby_or_select(pre_hits):
            return NodeResult.ok("in_lobby")

        # Allow resuming directly from 城中动向 / 万能事务 / 地图快速移动 without needlessly backing out to main_menu
        in_universal_banners = (
            self._hits_have(pre_hits, ("红藤秘弈", "咖啡工坊", "皇家骑术")) is not None
            and self._hits_have(pre_hits, ("万能事务", "城中动向")) is not None
        )
        in_city_trends = self._hits_have(pre_hits, ("万能事务", "城中动向")) is not None
        in_fast_travel = self._hits_have(pre_hits, ("快速移动", "前往")) is not None

        if not (in_universal_banners or in_city_trends or in_fast_travel):
            self.ctx.goto_screen("main_menu")
            # Step 1: 主菜单 -> 城中动向
            if not self._click_and_verify_transition(
                "城中动向",
                lambda h: (
                    Point(btn.center.x, max(40, btn.y1 - 18))
                    if (btn := self._hits_have(h, ("城中动向",))) is not None
                    else self.PT_CITY_TRENDS
                ),
                lambda h: (
                    self._hits_have(h, ("万能事务", "城中动向")) is not None
                    and self._hits_have(h, ("同谋", "邮件", "待办事项")) is None
                ),
                max_attempts=4,
                wait_sec=2.0,
            ):
                return NodeResult.fail("failed_enter_city_trends")

        if not (in_universal_banners or in_fast_travel):
            # Step 2: 城中动向 -> 万能事务
            if not self._click_and_verify_transition(
                "万能事务",
                lambda h: self._hits_have(h, ("万能事务",)) or self.PT_UNIVERSAL_AFFAIRS,
                lambda h: self._hits_have(h, ("红藤秘弈", "咖啡工坊", "皇家骑术")) is not None,
                max_attempts=4,
                wait_sec=2.0,
            ):
                return NodeResult.fail("failed_enter_universal_affairs")

        if not in_fast_travel:
            # Step 3: 万能事务 -> 红藤秘弈（弹出地图传送点）
            if not self._click_and_verify_transition(
                "红藤秘弈地图传送",
                lambda h: (
                    Point(btn.center.x, max(200, btn.y1 - 120))
                    if (btn := self._hits_have(h, ("红藤秘弈", "红藤"))) is not None
                    else self.PT_SCARLET_BANNER
                ),
                lambda h: (
                    self._hits_have(h, ("快速移动", "前往")) is not None
                    or self.is_in_scarlet_lobby_or_select(h)
                ),
                max_attempts=4,
                wait_sec=2.0,
            ):
                return NodeResult.fail("failed_open_scarlet_map_pin")

        # Step 4: 地图快速移动 -> 传送至 NPC 附近
        post_pin_hits = self.ctx.vision.ocr_text(self.ctx.controller.capture())
        if not self.is_in_scarlet_lobby_or_select(post_pin_hits):
            if not self._click_and_verify_transition(
                "快速移动",
                lambda h: self._hits_have(h, ("快速移动", "前往")) or self.PT_FAST_TRAVEL,
                lambda h: self._hits_have(h, ("快速移动", "前往")) is None,
                max_attempts=4,
                wait_sec=2.2,
            ):
                return NodeResult.fail("failed_fast_travel_scarlet")
            self.ctx.sleep(4.2)

            with self.ctx.controller.foreground_scope():
                for _ in range(6):
                    if self.ctx.should_stop():
                        return NodeResult.fail("stopped")
                    frame = self.ctx.controller.capture()
                    hits = self.ctx.vision.ocr_text(frame)
                    if self.is_in_scarlet_lobby_or_select(hits) or self.is_in_active_match(hits):
                        break
                    if self._hits_have(hits, ("红藤秘弈", "对话", "互动"), self.ROI_INTERACT_PROMPT) is not None:
                        self.ctx.controller.key_press("f", hold_sec=0.08)
                        self.ctx.sleep(2.4)
                        post_f = self.ctx.vision.ocr_text(self.ctx.controller.capture())
                        if self.is_in_scarlet_lobby_or_select(post_f) or self.is_in_active_match(post_f):
                            break
                    self.ctx.controller.key_press("w", hold_sec=0.85)
                    self.ctx.sleep(0.35)

        final_hits = self.ctx.vision.ocr_text(self.ctx.controller.capture())
        if not (self.is_in_scarlet_lobby_or_select(final_hits) or self.is_in_active_match(final_hits)):
            self.ctx.log("[红藤秘弈] ❌ 未能确认进入红藤秘弈大厅，中止以免卡死")
            return NodeResult.fail("failed_enter_scarlet_lobby")
        return NodeResult.ok("in_lobby")

    @node_from(from_name="进入红藤秘弈大厅", status="in_lobby")
    @operation_node(name="自动选牌构筑与结算")
    def play_scarlet_runs(self) -> NodeResult:
        cfg = self.ctx.profile.scarlet_gambit
        target_runs = max(1, int(cfg.target_runs))

        for run_idx in range(1, target_runs + 1):
            if self.ctx.should_stop():
                break
            self.ctx.wait_if_paused()
            self._build.reset()

            if self.ctx.dry_run:
                self.ctx.log(f"[红藤秘弈] 开始第 {run_idx}/{target_runs} 局")
                sample_hand = [
                    PlayingCard(14, "S", 0),
                    PlayingCard(14, "H", 1),
                    PlayingCard(13, "S", 2),
                    PlayingCard(13, "H", 3),
                    PlayingCard(14, "D", 4),
                    PlayingCard(5, "C", 5),
                ]
                decision = ScarletGambitSolver.choose_best_play(sample_hand)
                self.ctx.log(
                    f"[红藤秘弈][Dry-Run] 求解最佳牌型：{decision.hand_type}，预估得分 {decision.expected_score}"
                )
                self._hands_played += 1
                self._runs_completed += 1
                if cfg.claim_rewards:
                    self._rewards_claimed += 1
                continue

            # Click Challenge/Resume (if in lobby) -> Level Select -> Begin/Resume with transition verification!
            frame = self.ctx.controller.capture()
            init_hits = self.ctx.vision.ocr_text(frame)
            self.ctx.check_redline(frame, ocr_hits=init_hits)
            already_in_match = self.is_in_active_match(init_hits)
            if already_in_match:
                self.ctx.log(f"[红藤秘弈] 第 {run_idx}/{target_runs} 局：检测到进行中的对局/回合界面，直接无缝接管")

            def _is_level_select(h: list[tuple[str, float, Rect]]) -> bool:
                return (
                    self._hits_have(h, ("继续竞秘", "继续对局", "开始竞秘", "开始对局"), Rect(1480, 880, 1860, 1050))
                    is not None
                    or self._hits_have(h, ("关卡选择",), Rect(40, 45, 320, 130)) is not None
                )

            if not already_in_match and not _is_level_select(init_hits):
                if not self._click_and_verify_transition(
                    "红藤秘弈·挑战",
                    lambda h: (
                        self._hits_have(h, ("继续挑战",))
                        or self._hits_have(h, ("开始挑战", "挑战"), Rect(1480, 860, 1860, 1040))
                        or self.PT_LOBBY_CHALLENGE
                    ),
                    lambda h: _is_level_select(h) or self.is_in_active_match(h),
                    max_attempts=4,
                    wait_sec=1.8,
                ):
                    self.ctx.log("[红藤秘弈] ❌ 点击大厅「挑战」多次未跳转，跳过本局")
                    break
                init_hits = self.ctx.vision.ocr_text(self.ctx.controller.capture())
                if self.is_in_active_match(init_hits):
                    already_in_match = True

            if not already_in_match:
                # Dismiss optional bottom tutorial '确定' overlay on level select
                frame = self.ctx.controller.capture()
                btn_ok = self._find_ocr_button(frame, ("确定",), Rect(700, 850, 1220, 1050))
                if btn_ok is not None:
                    self.ctx.controller.click_rect(btn_ok)
                    self.ctx.sleep(1.0)
                self.ctx.log(f"[红藤秘弈] 开始第 {run_idx}/{target_runs} 局")
                if not self._click_and_verify_transition(
                    "开始竞秘",
                    lambda h: (
                        self._hits_have(h, ("继续竞秘", "继续对局", "开始竞秘", "开始对局"), Rect(1480, 880, 1860, 1050))
                        or self.PT_LEVEL_BEGIN
                    ),
                    lambda h: not _is_level_select(h) and (self.is_in_active_match(h) or not self.is_in_scarlet_lobby_or_select(h)),
                    max_attempts=4,
                    wait_sec=3.5,
                ):
                    self.ctx.log("[红藤秘弈] ❌ 点击「开始竞秘」多次未进入牌局，跳过本局")
                    break
                self.ctx.sleep(2.0)

            rounds_played = 0
            effective_max_rounds = max(20, int(cfg.max_rounds_per_run))
            speed_toggled = False
            skipped_wax_names: set[str] = set()
            deadline = time.monotonic() + 1800.0
            settled = False
            while (
                time.monotonic() < deadline
                and rounds_played < effective_max_rounds
                and not self.ctx.should_stop()
            ):
                self.ctx.wait_if_paused()
                frame = self.ctx.controller.capture()
                # Single full-frame OCR per tick (5x faster than repeated OCR calls!)
                full_hits = self.ctx.vision.ocr_text(frame)
                self.ctx.check_redline(frame, ocr_hits=full_hits)

                def _hit(
                    keywords: tuple[str, ...],
                    roi: Rect | None = None,
                    hits: list[tuple[str, float, Rect]] = full_hits,
                ) -> Rect | None:
                    for text, _conf, rect in hits:
                        if roi is not None and not (
                            rect.center.x >= roi.x1
                            and rect.center.x <= roi.x2
                            and rect.center.y >= roi.y1
                            and rect.center.y <= roi.y2
                        ):
                            continue
                        compact = text.replace(" ", "")
                        if any(k in compact for k in keywords):
                            return rect
                    return None

                # Refill guard for 空闲行程
                refill_txt = " ".join(
                    t for t, _, r in full_hits
                    if self.ROI_REFILL_MODAL.x1 <= r.center.x <= self.ROI_REFILL_MODAL.x2
                    and self.ROI_REFILL_MODAL.y1 <= r.center.y <= self.ROI_REFILL_MODAL.y2
                )
                if any(k in refill_txt for k in ("空闲行程不足", "补充空闲行程")):
                    if not cfg.allow_schedule_refill:
                        self.ctx.log("[红藤秘弈] 🛡 触发空闲行程零消耗护栏，取消并退出")
                        self.ctx.controller.key_press("esc")
                        self.ctx.sleep(0.8)
                        break

                # Self-healing inside main loop: if still on lobby or level-select screen, click to enter instead of stalling
                if self.is_in_scarlet_lobby_or_select(full_hits):
                    btn_start = (
                        _hit(("继续竞秘", "继续对局", "开始竞秘", "开始对局"), Rect(1480, 880, 1860, 1050))
                        or _hit(("继续挑战", "开始挑战", "挑战"), Rect(1480, 860, 1860, 1040))
                    )
                    if btn_start is not None:
                        self.ctx.log("[红藤秘弈] 检测到仍停留在开始/关卡界面，自动补点进入对局")
                        self.ctx.controller.click_rect(btn_start)
                        self.ctx.sleep(2.4)
                        continue

                # Post-final-round Endless Mode choice ('结算' vs '红藤尽头'): click '结算' to finish cleanly
                settle_choice_btn = _hit(("结算",), Rect(450, 880, 930, 1045))
                if (
                    settle_choice_btn is not None
                    and _hit(("红藤尽头", "尽头", "无尽"), Rect(940, 880, 1500, 1045)) is not None
                ):
                    self.ctx.log("[红藤秘弈] 已通关常规最终回合，点击「结算」（不进入无尽「红藤尽头」）")
                    self.ctx.controller.click_rect(settle_choice_btn)
                    self.ctx.sleep(2.4)
                    continue

                # Settlement screen (end-of-match victory/defeat ONLY; never per-round clear banner!)
                if self.is_final_settlement_screen(full_hits):
                    self._handle_settlement(frame)
                    settled = True
                    break

                # Shop ("桌边服务"): buy Informants (知情者) & Drinks & Wax Seals first, then Next Round
                if (
                    _hit(("桌边服务",), Rect(360, 195, 660, 295)) is not None
                    or _hit(("下一回合",), Rect(1020, 910, 1380, 1020)) is not None
                ):
                    self._run_table_service_shopping(full_hits)
                    post_shop_hits = self.ctx.vision.ocr_text(self.ctx.controller.capture())
                    next_round = next(
                        (r for t, _, r in post_shop_hits if any(k in t.replace(" ", "") for k in ("下一回合", "继续"))),
                        None,
                    )
                    if next_round is not None:
                        self.ctx.controller.click_rect(next_round)
                    else:
                        self.ctx.controller.click(self.PT_SHOP_NEXT_ROUND)
                    skipped_wax_names.clear()
                    self.ctx.sleep(2.6)
                    # Only increment rounds_played when 桌边服务 actually exited (avoid double-counting retries!)
                    verify_hits = self.ctx.vision.ocr_text(self.ctx.controller.capture())
                    still_in_shop = any(
                        "桌边服务" in t.replace(" ", "") or "下一回合" in t.replace(" ", "")
                        for t, _, _ in verify_hits
                    )
                    if not still_in_shop:
                        rounds_played += 1
                    continue

                # Round start / tutorial confirm
                confirm_btn = _hit(("确定", "确认", "知道了", "点击继续", "点击任意处继续", "点击空白处继续"))
                if confirm_btn is not None:
                    self.ctx.controller.click_rect(confirm_btn)
                    self.ctx.sleep(0.9)
                    continue

                # Toggle 1.0x -> 2.0x speed once when match starts
                if not speed_toggled:
                    spd = _hit(("1.0x", "L0x", "1.0X", "L0", "1.0"), Rect(150, 20, 270, 95))
                    if spd is not None:
                        self.ctx.controller.click_rect(spd)
                        speed_toggled = True
                        self.ctx.sleep(0.3)

                # Active match board: use dedicated cropped hand OCR + real HSV suit detection
                play_btn = _hit(("出牌",), self.ROI_ACTION_BAR)
                if play_btn is not None:
                    # Parse discards_left, hands_left, and score_gap from HUD
                    discards_left = 0
                    hands_left = 4
                    discard_btn: Rect | None = None
                    my_score = 0
                    opp_score = 0
                    for text, _conf, rect in full_hits:
                        compact = text.replace(" ", "")
                        if (
                            self.ROI_ACTION_BAR.x1 <= rect.center.x <= self.ROI_ACTION_BAR.x2
                            and self.ROI_ACTION_BAR.y1 <= rect.center.y <= self.ROI_ACTION_BAR.y2
                        ):
                            if "弃牌" in compact:
                                discard_btn = rect
                                m_d = re.search(r"(\d+)", compact)
                                if m_d:
                                    discards_left = int(m_d.group(1))
                            elif "出牌" in compact:
                                m_h = re.search(r"(\d+)", compact)
                                if m_h:
                                    hands_left = int(m_h.group(1))
                        elif "我方" in compact:
                            m_s = re.search(r"(\d+)", compact)
                            if m_s:
                                my_score = int(m_s.group(1))
                        elif "对方" in compact:
                            m_s = re.search(r"(\d+)", compact)
                            if m_s:
                                opp_score = int(m_s.group(1))

                    # If round target is already met, wait for round-clear animation instead of wasting cards
                    if opp_score > 0 and my_score >= opp_score:
                        self.ctx.sleep(1.2)
                        continue

                    # Apply any beneficial Wax Seal (火漆印章) before deciding discards / plays
                    if self._try_use_wax_seals(full_hits, skipped_wax_names):
                        continue

                    # If any hand card is already pre-selected/raised (y1 in 730..775), click 重置 first
                    raised_hits = [
                        r
                        for t, _, r in full_hits
                        if 460 <= r.x1 <= 1450 and 730 <= r.y1 <= 775 and re.search(r"(10|[2-9JQKAI])", t.upper())
                    ]
                    if raised_hits:
                        reset_btn = _hit(("重置",), Rect(280, 760, 420, 860))
                        if reset_btn is not None:
                            self.ctx.controller.click_rect(reset_btn)
                            self.ctx.sleep(0.45)
                            continue

                    score_gap = max(0, opp_score - my_score)
                    cards = self._parse_hand_cards_from_ocr(frame)
                    # Wait briefly if cards are still sliding in mid-deal animation
                    if len(cards) < 6:
                        self.ctx.sleep(1.0)
                        frame2 = self.ctx.controller.capture()
                        if self._find_ocr_button(frame2, ("出牌",), self.ROI_ACTION_BAR) is None:
                            continue
                        cards2 = self._parse_hand_cards_from_ocr(frame2)
                        if len(cards2) >= len(cards):
                            frame = frame2
                            cards = cards2

                    if cards:
                        discard_indices = (
                            ScarletGambitSolver.choose_discard_indices(
                                cards,
                                discards_left=discards_left,
                                score_gap=score_gap,
                                build_state=self._build,
                                hands_left=hands_left,
                            )
                            if discards_left > 0 and discard_btn is not None
                            else []
                        )
                        by_idx = {c.index: c for c in cards}
                        if discard_indices and discard_btn is not None:
                            hand_str = " ".join("混沌" if c.is_chaos else f"{c.rank}{c.suit}" for c in cards)
                            self.ctx.log(
                                f"[红藤秘弈] 手牌[{hand_str}]，差值 {score_gap}，弃牌 {len(discard_indices)} 张（余 {discards_left} 次）"
                            )
                            for ci in discard_indices:
                                card = by_idx.get(ci)
                                if card and card.rect is not None:
                                    self.ctx.controller.click_rect(card.rect)
                                    self.ctx.sleep(0.16)
                            self.ctx.controller.click_rect(discard_btn)
                            self.ctx.sleep(2.2)
                            continue

                        best = ScarletGambitSolver.choose_best_play(cards, build_state=self._build)
                        hand_str = " ".join("混沌" if c.is_chaos else f"{c.rank}{c.suit}" for c in cards)
                        self.ctx.log(
                            f"[红藤秘弈] 手牌[{hand_str}] -> 出牌 {best.hand_type} (预估 {best.expected_score})，共 {len(best.indices)} 张"
                        )
                        for ci in best.indices:
                            card = by_idx.get(ci)
                            if card and card.rect is not None:
                                self.ctx.controller.click_rect(card.rect)
                                self.ctx.sleep(0.16)
                        self.ctx.controller.click_rect(play_btn)
                        self._hands_played += 1
                        self.ctx.sleep(3.5)
                    else:
                        self.ctx.controller.click(Point(680, 860))
                        self.ctx.sleep(0.20)
                        self.ctx.controller.click_rect(play_btn)
                        self._hands_played += 1
                        self.ctx.sleep(3.5)
                    continue

                # Click center to advance round banners
                self.ctx.controller.click(self.PT_ROUND_CONTINUE)
                self.ctx.sleep(1.2)

            if not settled and not self.ctx.should_stop():
                reason = "超时(30分钟)" if time.monotonic() >= deadline else f"达到回合上限({rounds_played}/{effective_max_rounds})"
                self.ctx.log(f"[红藤秘弈] ⚠️ 对局主循环退出（原因：{reason}），尝试检查结算页")
                end_frame = self.ctx.controller.capture()
                end_hits = self.ctx.vision.ocr_text(end_frame)
                end_settle_btn = next(
                    (
                        r
                        for t, _, r in end_hits
                        if 450 <= r.center.x <= 930
                        and 880 <= r.center.y <= 1045
                        and "结算" in t.replace(" ", "")
                    ),
                    None,
                )
                if end_settle_btn is not None:
                    self.ctx.controller.click_rect(end_settle_btn)
                    self.ctx.sleep(2.4)
                    end_frame = self.ctx.controller.capture()
                    end_hits = self.ctx.vision.ocr_text(end_frame)
                if self.is_final_settlement_screen(end_hits):
                    self._handle_settlement(end_frame)

            self._runs_completed += 1

        return NodeResult.ok("finished")

    def _handle_settlement(self, frame: np.ndarray) -> None:
        """Two-step settlement: (1) 跳过 or 领取奖励 -> (2) 退出 back to Scarlet Gambit lobby."""
        cfg = self.ctx.profile.scarlet_gambit
        bottom_bar = Rect(400, 860, 1600, 1050)
        no_reward = self._find_ocr_button(frame, ("无可领取",)) is not None
        claim_btn = self._find_ocr_button(frame, ("领取奖励",), bottom_bar)
        skip_btn = self._find_ocr_button(frame, ("跳过并退出", "跳过"), bottom_bar)

        # Step 1: Reward choice screen (跳过 vs 领取奖励)
        if claim_btn is not None or skip_btn is not None:
            if cfg.claim_rewards and not no_reward and claim_btn is not None:
                self.ctx.log("[红藤秘弈] 结算：点击领取奖励")
                self.ctx.controller.click_rect(claim_btn)
                self.ctx.sleep(2.2)
                frame = self.ctx.controller.capture()
                # If 空闲行程不足 popped up and refill is disabled, cancel and fall back to 跳过
                refill_hits = self.ctx.vision.ocr_rect(frame, self.ROI_REFILL_MODAL)
                refill_txt = " ".join(t for t, _, _ in refill_hits)
                if any(k in refill_txt for k in ("空闲行程不足", "补充空闲行程")) and not cfg.allow_schedule_refill:
                    self.ctx.log("[红藤秘弈] 🛡 空闲行程不足且未开启自动补充，取消补充并跳过领奖")
                    self.ctx.controller.key_press("esc")
                    self.ctx.sleep(1.0)
                    frame = self.ctx.controller.capture()
                    fallback_skip = self._find_ocr_button(frame, ("跳过并退出", "跳过"), bottom_bar)
                    if fallback_skip is not None:
                        self.ctx.controller.click_rect(fallback_skip)
                        self.ctx.sleep(1.8)
                        frame = self.ctx.controller.capture()
                else:
                    self._rewards_claimed += 1
            elif skip_btn is not None:
                self.ctx.log("[红藤秘弈] 结算：未勾选领奖，点击跳过")
                self.ctx.controller.click_rect(skip_btn)
                self.ctx.sleep(1.8)
                frame = self.ctx.controller.capture()

        # Step 2: Final summary screen (退出 vs 重新挑战)
        exit_btn = self._find_ocr_button(frame, ("返回大厅", "退出"), bottom_bar)
        if exit_btn is not None:
            self.ctx.controller.click_rect(exit_btn)
            self.ctx.sleep(2.0)
        elif self._find_ocr_button(frame, ("竞秘成功", "竞秘失败", "重新挑战")) is not None:
            self.ctx.controller.key_press("esc")
            self.ctx.sleep(1.5)

    @node_from(from_name="进入红藤秘弈大厅", status="skip")
    @node_from(from_name="自动选牌构筑与结算", status="finished")
    @operation_node(name="退出红藤秘弈并返回主菜单")
    def exit_scarlet_gambit(self) -> NodeResult:
        cfg = self.ctx.profile.scarlet_gambit
        if not cfg.enabled:
            return NodeResult.ok("done", skipped=True, runs=0)
        if not self.ctx.dry_run:
            self.ctx.controller.click(self.PT_LOBBY_EXIT)
            self.ctx.sleep(1.5)
        self.ctx.goto_screen("main_menu")
        return NodeResult.ok(
            "done",
            runs_completed=self._runs_completed,
            hands_played=self._hands_played,
            items_bought=self._items_bought,
            rewards_claimed=self._rewards_claimed,
        )
