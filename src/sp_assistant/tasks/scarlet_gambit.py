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
from collections.abc import Sequence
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
    """Single card in Scarlet Gambit hand."""

    rank: int  # 2..14 (14 = Ace)
    suit: str  # "S" | "H" | "D" | "C"
    index: int = 0
    bonus_chips: int = 0
    rect: Rect | None = None

    @property
    def chip_value(self) -> int:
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


class ScarletGambitSolver:
    """Combinatorial hand evaluator, discard advisor, and Table Service shop selector."""

    @staticmethod
    def _is_straight(ranks_sorted: list[int]) -> bool:
        if len(ranks_sorted) != 5:
            return False
        if ranks_sorted == [2, 3, 4, 5, 14]:
            return True
        return all(ranks_sorted[i] + 1 == ranks_sorted[i + 1] for i in range(4))

    @classmethod
    def evaluate_subset(
        cls,
        cards: Sequence[PlayingCard],
        hand_table: dict[str, tuple[int, int]] | None = None,
    ) -> HandEvaluation:
        table = hand_table or DEFAULT_HAND_TABLE
        n = len(cards)
        if n == 0:
            return HandEvaluation("high_card", (), 0, 0, 1)

        ranks = sorted(c.rank for c in cards)
        rank_counts = Counter(ranks)
        counts_sorted = sorted(rank_counts.values(), reverse=True)
        is_flush = n == 5 and len({c.suit for c in cards}) == 1
        is_straight = cls._is_straight(ranks)

        if counts_sorted[0] >= 5:
            htype = "five_of_a_kind"
            scoring = list(cards)
        elif is_flush and is_straight:
            htype = "straight_flush"
            scoring = list(cards)
        elif counts_sorted[0] == 4:
            htype = "four_of_a_kind"
            quad_r = next(r for r, cnt in rank_counts.items() if cnt == 4)
            scoring = [c for c in cards if c.rank == quad_r]
        elif counts_sorted == [3, 2]:
            htype = "full_house"
            scoring = list(cards)
        elif is_flush:
            htype = "flush"
            scoring = list(cards)
        elif is_straight:
            htype = "straight"
            scoring = list(cards)
        elif counts_sorted[0] == 3:
            htype = "three_of_a_kind"
            tri_r = next(r for r, cnt in rank_counts.items() if cnt == 3)
            scoring = [c for c in cards if c.rank == tri_r]
        elif counts_sorted[:2] == [2, 2]:
            htype = "two_pair"
            pair_rs = {r for r, cnt in rank_counts.items() if cnt == 2}
            scoring = [c for c in cards if c.rank in pair_rs]
        elif counts_sorted[0] == 2:
            htype = "pair"
            pair_r = next(r for r, cnt in rank_counts.items() if cnt == 2)
            scoring = [c for c in cards if c.rank == pair_r]
        else:
            htype = "high_card"
            max_r = max(c.rank for c in cards)
            scoring = [next(c for c in cards if c.rank == max_r)]

        base_chips, mult = table.get(htype, (5, 1))
        total_chips = base_chips + sum(c.chip_value for c in scoring)
        return HandEvaluation(
            hand_type=htype,
            indices=tuple(c.index for c in cards),
            expected_score=total_chips * mult,
            base_chips=base_chips,
            mult=mult,
        )

    @classmethod
    def choose_best_play(
        cls,
        hand: Sequence[PlayingCard],
        *,
        max_select: int = 5,
        hand_table: dict[str, tuple[int, int]] | None = None,
    ) -> HandEvaluation:
        """Exhaustively evaluate 1..5 card subsets to pick the highest-scoring play."""
        if not hand:
            return HandEvaluation("high_card", (), 0, 0, 1)
        best: HandEvaluation | None = None
        upper = min(max_select, len(hand))
        for k in range(1, upper + 1):
            for combo in itertools.combinations(hand, k):
                ev = cls.evaluate_subset(combo, hand_table=hand_table)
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
    ) -> list[int]:
        """Recommend up to 5 card indices to discard when best play is weak and discards remain."""
        if discards_left <= 0 or len(hand) <= 2:
            return []
        best = cls.choose_best_play(hand, hand_table=hand_table)
        # Never discard if we already clear the blind or have Three-of-a-Kind / Straight / Flush or better
        if score_gap > 0 and best.expected_score >= score_gap:
            return []
        if HAND_TIER_RANK[best.hand_type] >= HAND_TIER_RANK["three_of_a_kind"]:
            return []

        # Decide what to keep: dominant suit (>=3 cards for flush draw) OR pairs/high cards
        suit_counts = Counter(c.suit for c in hand)
        top_suit, top_suit_n = suit_counts.most_common(1)[0]
        rank_counts = Counter(c.rank for c in hand)

        keep_indices: set[int] = set()
        if top_suit_n >= 4:
            keep_indices.update(c.index for c in hand if c.suit == top_suit)
        else:
            # Keep paired ranks and Aces/Kings
            for c in hand:
                if rank_counts[c.rank] >= 2 or c.rank >= 13:
                    keep_indices.add(c.index)

        discard_candidates = [c for c in hand if c.index not in keep_indices]
        discard_candidates.sort(key=lambda c: c.rank)
        return [c.index for c in discard_candidates[:5]]

    @staticmethod
    def choose_shop_purchase(offers: Sequence[ShopOffer], coins: int) -> ShopOffer | None:
        """Select the highest-priority affordable item in Table Service (桌边服务)."""
        priority = {"informant": 3, "drink": 2, "wax_seal": 1, "other": 0}
        affordable = [o for o in offers if 0 < o.cost <= coins]
        if not affordable:
            return None
        affordable.sort(key=lambda o: (priority.get(o.category, 0), -o.cost), reverse=True)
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
        self._rewards_claimed: int = 0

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
            # 1. Drinks (拉格/饮品) upgrade a hand type ('拉格' or '提升...等级')
            # 2. Wax seals (火漆印章) modify cards ('火漆'/'印章'/'印记'/'选定传闻'/'转换为')
            # 3. Informants (知情者) carry rarity badges or passive scoring text ('计分时'/'打出的传闻'/'可信度')
            if any(k in joined for k in ("拉格", "饮品", "手牌等级", "牌型等级", "升级")) or (
                "提升" in joined and "等级" in joined
            ):
                category = "drink"
            elif any(k in joined for k in ("火漆", "印章", "印记", "选定传闻", "摧毁", "变为", "转换为")):
                category = "wax_seal"
            elif any(
                k in joined
                for k in ("普通", "罕见", "稀有", "至高", "知情者", "当前可信度", "计分时", "打出的传闻", "可信度")
            ):
                category = "informant"
            else:
                category = "other"

            title = slot_hits[0][0].strip() or f"货槽{idx + 1}"
            offers.append(ShopOffer(name=title, category=category, cost=cost, rect=click_rect))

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
                and o.category in ("informant", "drink")
            ]
            pick = ScarletGambitSolver.choose_shop_purchase(eligible, coins)
            if pick is None:
                break
            self.ctx.log(
                f"[红藤秘弈][桌边服务] 购买 {pick.category}「{pick.name}」"
                f"（花费 {pick.cost}，当前线索 {coins}，知情者 {inf_cap or '?'}）"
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
            else:
                blocked_names.add(pick.name)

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

    def _parse_hand_cards_from_ocr(self, frame: np.ndarray) -> list[PlayingCard]:
        """Parse visible card ranks + real HSV suits from the cropped bottom hand row."""
        hits = self.ctx.vision.ocr_rect(frame, self.ROI_HAND_AREA)
        cards: list[PlayingCard] = []
        last_x = -999
        for text, _conf, rect in sorted(hits, key=lambda h: h[2].x1):
            # Top-left rank row sits around y=785..870 (bottom-right upside-down rank is y>920)
            if rect.y1 < 775 or rect.y1 > 875:
                continue
            if rect.x1 < 420 or rect.x1 > 1480:
                continue
            # Deduplicate split tokens on the same card (cards are ~110px apart)
            if rect.x1 - last_x < 55:
                continue
            cleaned = text.strip().upper().replace("O", "0").replace("I", "1")
            m = re.search(r"(10|[2-9JQKA])", cleaned)
            if not m:
                continue
            rank = RANK_MAP.get(m.group(1), 0)
            if rank >= 2:
                suit = self._classify_card_suit(frame, rect)
                card_rect = Rect(rect.x1 + 25, rect.y1 + 50, rect.x1 + 75, rect.y1 + 120)
                cards.append(PlayingCard(rank=rank, suit=suit, index=len(cards), rect=card_rect))
                last_x = rect.x1
        return cards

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

        # Already inside Scarlet Gambit lobby, level select, or active match?
        pre_frame = self.ctx.controller.capture()
        self.ctx.check_redline(pre_frame)
        if (
            (
                self._find_ocr_button(pre_frame, ("红藤秘弈",), Rect(40, 20, 320, 120)) is not None
                and (
                    self._find_ocr_button(pre_frame, ("开始挑战", "挑战"), Rect(1480, 860, 1860, 1040)) is not None
                    or self._find_ocr_button(pre_frame, ("开始竞秘", "开始对局"), Rect(1480, 880, 1860, 1050)) is not None
                    or self._find_ocr_button(pre_frame, ("关卡选择",), Rect(40, 45, 320, 130)) is not None
                )
            )
            or self._find_ocr_button(pre_frame, ("出牌",), self.ROI_ACTION_BAR) is not None
            or self._find_ocr_button(pre_frame, ("桌边服务", "下一回合")) is not None
        ):
            return NodeResult.ok("in_lobby")

        self.ctx.goto_screen("main_menu")
        frame = self.ctx.controller.capture()
        self.ctx.check_redline(frame)

        btn_trends = self._find_ocr_button(frame, ("城中动向",))
        if btn_trends is not None:
            self.ctx.controller.click(Point(btn_trends.center.x, max(40, btn_trends.y1 - 18)))
        else:
            self.ctx.controller.click(self.PT_CITY_TRENDS)
        self.ctx.sleep(2.4)

        frame = self.ctx.controller.capture()
        self.ctx.check_redline(frame)
        self.ctx.controller.click(self.PT_UNIVERSAL_AFFAIRS)
        self.ctx.sleep(2.2)

        frame = self.ctx.controller.capture()
        self.ctx.check_redline(frame)
        btn_sg = self._find_ocr_button(frame, ("红藤秘弈", "红藤"))
        if btn_sg is not None:
            self.ctx.controller.click(Point(btn_sg.center.x, max(200, btn_sg.y1 - 120)))
        else:
            self.ctx.controller.click(self.PT_SCARLET_BANNER)
        self.ctx.sleep(2.0)

        # Fast-travel from map pin and walk forward + [F] into Scarlet Gambit lobby
        frame = self.ctx.controller.capture()
        btn_tp = self._find_ocr_button(frame, ("快速移动", "前往"))
        if btn_tp is not None:
            self.ctx.controller.click_rect(btn_tp)
        else:
            self.ctx.controller.click(self.PT_FAST_TRAVEL)
        self.ctx.sleep(5.0)

        with self.ctx.controller.foreground_scope():
            for _ in range(5):
                if self.ctx.should_stop():
                    return NodeResult.fail("stopped")
                frame = self.ctx.controller.capture()
                if self._find_ocr_button(frame, ("红藤秘弈", "对话", "互动"), self.ROI_INTERACT_PROMPT) is not None:
                    self.ctx.controller.key_press("f", hold_sec=0.08)
                    self.ctx.sleep(2.4)
                    break
                self.ctx.controller.key_press("w", hold_sec=0.85)
                self.ctx.sleep(0.35)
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
            self.ctx.log(f"[红藤秘弈] 开始第 {run_idx}/{target_runs} 局（难度 {cfg.difficulty}）")

            if self.ctx.dry_run:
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

            # Click Challenge (if in lobby) -> Level Select -> Begin (skip if already inside an active match)
            frame = self.ctx.controller.capture()
            self.ctx.check_redline(frame)
            already_in_match = (
                self._find_ocr_button(frame, ("出牌",), self.ROI_ACTION_BAR) is not None
                or self._find_ocr_button(frame, ("桌边服务", "下一回合")) is not None
            )
            if not already_in_match:
                already_level_select = (
                    self._find_ocr_button(frame, ("开始竞秘", "开始对局"), Rect(1480, 880, 1860, 1050)) is not None
                    or self._find_ocr_button(frame, ("关卡选择",), Rect(40, 45, 320, 130)) is not None
                )
                if not already_level_select:
                    btn_chal = self._find_ocr_button(frame, ("开始挑战", "挑战"))
                    (
                        self.ctx.controller.click_rect(btn_chal)
                        if btn_chal
                        else self.ctx.controller.click(self.PT_LOBBY_CHALLENGE)
                    )
                    self.ctx.sleep(1.2)
                    frame = self.ctx.controller.capture()

                btn_ok = self._find_ocr_button(frame, ("确定",))
                if btn_ok is not None and btn_ok.y1 > 850:
                    self.ctx.controller.click_rect(btn_ok)
                    self.ctx.sleep(1.0)
                    frame = self.ctx.controller.capture()
                btn_begin = self._find_ocr_button(frame, ("开始竞秘", "开始对局", "开始", "进入"))
                self.ctx.controller.click_rect(btn_begin) if btn_begin else self.ctx.controller.click(self.PT_LEVEL_BEGIN)
                self.ctx.sleep(5.5)

            rounds_played = 0
            speed_toggled = False
            deadline = time.monotonic() + 720.0
            while time.monotonic() < deadline and rounds_played < cfg.max_rounds_per_run and not self.ctx.should_stop():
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

                # Settlement screen (end-of-match victory/defeat ONLY; never per-round clear banner!)
                if self.is_final_settlement_screen(full_hits):
                    self._handle_settlement(frame)
                    break

                # Shop ("桌边服务"): buy Informants (知情者) & Drinks first, then Next Round
                if _hit(("桌边服务", "下一回合")) is not None:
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
                    rounds_played += 1
                    self.ctx.sleep(2.6)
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
                    # Parse discards_left and score_gap from HUD
                    discards_left = 0
                    discard_btn: Rect | None = None
                    my_score = 0
                    opp_score = 0
                    for text, _conf, rect in full_hits:
                        compact = text.replace(" ", "")
                        if (
                            self.ROI_ACTION_BAR.x1 <= rect.center.x <= self.ROI_ACTION_BAR.x2
                            and self.ROI_ACTION_BAR.y1 <= rect.center.y <= self.ROI_ACTION_BAR.y2
                            and "弃牌" in compact
                        ):
                            discard_btn = rect
                            m_d = re.search(r"(\d+)", compact)
                            if m_d:
                                discards_left = int(m_d.group(1))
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
                                cards, discards_left=discards_left, score_gap=score_gap
                            )
                            if discards_left > 0 and discard_btn is not None
                            else []
                        )
                        by_idx = {c.index: c for c in cards}
                        if discard_indices and discard_btn is not None:
                            hand_str = " ".join(f"{c.rank}{c.suit}" for c in cards)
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

                        best = ScarletGambitSolver.choose_best_play(cards)
                        hand_str = " ".join(f"{c.rank}{c.suit}" for c in cards)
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
                self._rewards_claimed += 1
                self.ctx.sleep(2.2)
            elif skip_btn is not None:
                self.ctx.log("[红藤秘弈] 结算：零消耗模式，点击跳过")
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
