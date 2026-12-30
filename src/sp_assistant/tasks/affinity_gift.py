"""Task: Auto-send affinity gifts via 同谋->侧写->赠礼.

Live mechanics:
- Walks characters in their current sorted order on 同谋·侧写 (via 'E'), skipping max-affinity characters.
- Enters each character's office gift panel and reads:
  - Bottom-right character daily quota: e.g. '3/3 (+0)' (skips immediately when '0/3').
  - Account daily remaining quota: '今日可赠送：X' (stops task immediately when X == 0).
- Selects up to min(char_remaining, daily_remaining, gifts_per_character=3) gifts across the
  bottom-left gift slots, automatically spilling over from Slot 1 -> Slot 2 -> Slot 3...
  when an earlier gift runs out of stock.
- Supports configurable `daily_character_limit` (default 4 characters/day).
- Optional `auto_buy_when_empty` is OFF by default (experimental).
"""

from __future__ import annotations

import re
import time

import cv2
import numpy as np

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.combat.schema import CharacterProfile
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.core.resolution import Point, Rect
from sp_assistant.core.vision import lcs_ratio, mask_uid_region
from sp_assistant.game.catalog import GameCatalog
from sp_assistant.game.gift_planner import (
    FORBIDDEN_HARBOR_KEYWORDS,
    HARBOR_GIFT_CATALOG,
    MODAL_PLUS_BTN_1080P,
    MODAL_QTY_ROI_1080P,
    CharacterGiftPlan,
    build_gift_execution_plan,
    parse_modal_exchange_qty,
    parse_ratio_preset,
    parse_shop_coin_balance,
    resolve_character_favorites,
)


class AffinityGiftTask(Operation):
    TASK_ID = "affinity_gift"
    TASK_NAME = "自动送礼与银城漫步"

    # Bottom-left gift card row centers at 1080p (spacing ~96px)
    GIFT_SLOT_Y = 892
    GIFT_SLOT_XS: tuple[int, ...] = (108, 204, 300, 396, 492, 588, 684, 780)
    GIFT_SEND_BTN = Point(1765, 995)

    # Calibrated 1080p Silver City Stroll (银城漫步) points
    STROLL_ENTRY_BTN = Point(1654, 961)
    STROLL_CONFIRM_BTN = Point(1725, 990)
    STROLL_SKIP_ICON = Point(1842, 77)
    STROLL_SKIP_CONFIRM_BTN = Point(1256, 845)

    def __init__(
        self,
        ctx: SPContext,
        stock_overrides: dict[str, int] | None = None,
    ) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME, max_steps=260)
        game_data_dir = ctx.assets_dir / "game_data"
        self.catalog = GameCatalog(game_data_dir)
        self.combat_repo = CombatAssetRepository(game_data_dir)
        self._stock_overrides: dict[str, int] = dict(stock_overrides or {})
        self.budget_spent: int = 0
        self.gifts_sent: dict[str, int] = {}
        self.gifts_bought: dict[str, int] = {}
        self.characters_gifted: int = 0
        self.daily_remaining: int | None = None
        self.strolls_completed: int = 0
        self.stroll_characters: list[str] = []
        self._stroll_quota_exhausted: bool = False
        self._last_focused_idx: int = 0

    @staticmethod
    def parse_char_quota_and_selected(text: str) -> tuple[int | None, int, int]:
        """Parse '3/3 (+0)', '0/3 (+0)', or '3/3 (+2)' -> (char_remaining, char_cap, selected_count)."""
        cleaned = text.replace(" ", "")
        m_q = re.search(r"(\d+)/(\d+)", cleaned)
        rem = int(m_q.group(1)) if m_q else None
        cap = int(m_q.group(2)) if m_q else 3
        m_sel = re.search(r"\(\+(\d+)\)", cleaned)
        sel = int(m_sel.group(1)) if m_sel else 0
        return rem, cap, sel

    @staticmethod
    def parse_daily_remaining(text: str) -> int | None:
        """Parse '今日可赠送：6' -> 6 (guards against OCR double-digit glitches like '33' > 12)."""
        cleaned = text.replace(" ", "")
        m = re.search(r"今日可赠送[:：]?(\d+)", cleaned) or re.search(r"可赠送[:：]?(\d+)", cleaned)
        if not m:
            return None
        val = int(m.group(1))
        if val > 12:
            # Guard against OCR artifact doubling a single digit (e.g. '33' -> 3)
            s = m.group(1)
            if len(s) == 2 and s[0] == s[1]:
                return int(s[0])
            return None
        return val

    @staticmethod
    def is_affinity_maxed_text(text: str) -> bool:
        """Return True if the 侧写默契等级 block clearly indicates max affinity."""
        t = text.upper().replace(" ", "")
        if any(k in t for k in ("MAX", "满级", "已满")):
            return True
        return False

    @staticmethod
    def parse_stroll_remaining(text: str) -> int | None:
        """Parse '今日剩余次数 1/2' or '0/2' -> remaining int (0..2), or None if digit unreadable."""
        cleaned = text.replace(" ", "")
        m = re.search(r"(\d+)\s*/\s*2", cleaned)
        if m:
            val = int(m.group(1))
            if 0 <= val <= 2:
                return val
        return None

    @staticmethod
    def matches_character_name(ocr_name: str, profile: CharacterProfile) -> bool:
        """Return True if the OCR-read character name on 同谋·侧写 matches the target CharacterProfile."""
        raw = re.sub(r"[\s·•\-_()（）]", "", ocr_name).strip()
        if not raw:
            return False
        candidates: list[str] = []
        for source in (profile.name, profile.title_alias):
            if not source:
                continue
            full = re.sub(r"[\s·•\-_()（）]", "", source)
            if full:
                candidates.append(full)
            for part in re.split(r"[·•/\s()（）]+", source):
                p = part.strip()
                if len(p) >= 2:
                    candidates.append(p)
        for cand in candidates:
            if cand == raw or cand in raw or raw in cand:
                return True
            if len(raw) >= 2 and len(cand) >= 2 and lcs_ratio(raw, cand) >= 0.66:
                return True
        return False

    def _read_profile_char_and_max(self, safe_img: np.ndarray) -> tuple[str, bool]:
        """Read currently focused character name & whether affinity is maxed on 同谋·侧写."""
        name_area = self.ctx.screen_registry.get_area("acquaintances", "当前角色名区域")
        lv_area = self.ctx.screen_registry.get_area("acquaintances", "侧写默契等级区")
        name_hits = self.ctx.vision.ocr_rect(safe_img, name_area.rect)
        char_name = " ".join(t.strip() for t, _, _ in name_hits if t.strip())
        if not char_name:
            # Fallback to top-left subtitle under 侧写
            sub_hits = self.ctx.vision.ocr_rect(safe_img, Rect(95, 58, 280, 102))
            char_name = " ".join(t.strip() for t, _, _ in sub_hits if t.strip())
        lv_hits = self.ctx.vision.ocr_rect(safe_img, lv_area.rect)
        lv_txt = " ".join(t for t, _, _ in lv_hits)
        return char_name or "未知角色", self.is_affinity_maxed_text(lv_txt)

    def _read_gift_ui_status(self, safe_img: np.ndarray) -> tuple[int | None, int, int, int | None]:
        """Read (char_remaining, char_cap, selected_count, daily_remaining) inside the Gift UI."""
        char_area = self.ctx.screen_registry.get_area("acquaintances", "赠送界面今日可接受区")
        daily_area = self.ctx.screen_registry.get_area("acquaintances", "赠送界面今日可赠送区")
        char_txt = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_img, char_area.rect))
        daily_txt = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_img, daily_area.rect))
        rem, cap, sel = self.parse_char_quota_and_selected(char_txt)
        daily_rem = self.parse_daily_remaining(daily_txt)
        return rem, cap, sel, daily_rem

    def _is_gift_slot_owned(self, safe_img: np.ndarray, slot_x: int) -> bool:
        """Check whether a bottom-left gift slot icon is bright/owned rather than empty/dimmed."""
        y = self.GIFT_SLOT_Y
        patch = safe_img[y - 26 : y + 26, slot_x - 26 : slot_x + 26]
        if patch.size == 0:
            return False
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        return float(hsv[:, :, 2].mean()) >= 72.0

    @staticmethod
    def parse_gift_slot_badge(text: str) -> tuple[int, int | None]:
        """Parse a gift slot bottom badge: '2/3' -> (2, 3), '2|15' -> (2, 15), '22' -> (0, 22), '' -> (0, None)."""
        cleaned = text.replace(" ", "")
        # Tolerate OCR reading '/' as '|', 'l', 'I', or '\'
        m_pair = re.search(r"(\d+)[/|\\lI](\d+)", cleaned)
        if m_pair:
            return int(m_pair.group(1)), int(m_pair.group(2))
        m_single = re.search(r"(\d+)", cleaned)
        if m_single:
            return 0, int(m_single.group(1))
        return 0, None

    def _read_gift_slot_badge(self, safe_img: np.ndarray, slot_x: int) -> tuple[int, int | None]:
        badge_rect = Rect(max(0, slot_x - 46), 890, min(1919, slot_x + 50), 940)
        txt = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_img, badge_rect))
        return self.parse_gift_slot_badge(txt)

    def _select_gifts_across_slots(self, need_qty: int) -> tuple[int, bool]:
        """Select up to `need_qty` gifts across bottom-left slots, spilling Slot 1 -> Slot 2 -> ... when depleted.

        Checks EACH slot's stock count and keeps clicking that slot multiple times until EITHER
        `total_selected == need_qty` OR that slot's stock is exhausted, cross-verifying with BOTH
        the slot's `selected/stock` badge AND the right-side global `(+N)` counter so OCR noise on
        a single slot badge never stops clicking prematurely.
        """
        init_frame = mask_uid_region(self.ctx.controller.capture())
        _r0, _c0, init_global_sel, _d0 = self._read_gift_ui_status(init_frame)
        total_selected = max(0, init_global_sel)
        any_slot_has_stock = False

        for slot_idx, sx in enumerate(self.GIFT_SLOT_XS):
            if self.ctx.should_stop() or total_selected >= need_qty:
                break
            safe = mask_uid_region(self.ctx.controller.capture())
            prev_slot_sel, slot_stock = self._read_gift_slot_badge(safe, sx)
            if slot_stock is not None and slot_stock > 0:
                any_slot_has_stock = True
            if slot_stock is not None and slot_stock <= prev_slot_sel:
                continue

            remaining_need = need_qty - total_selected
            if slot_stock is not None:
                avail_in_slot = max(0, slot_stock - prev_slot_sel)
                planned_taps = min(remaining_need, avail_in_slot)
                self.ctx.log(
                    f"[送礼] 查看第 {slot_idx + 1} 格礼物：库存={slot_stock}（已选={prev_slot_sel}），"
                    f"仍需 {remaining_need} 件 → 计划点击 {planned_taps} 次"
                )
            else:
                planned_taps = remaining_need

            slot_taps_added = 0
            stalled_retries = 0
            max_attempts = planned_taps + 2

            for _attempt in range(max_attempts):
                if self.ctx.should_stop() or total_selected >= need_qty:
                    break
                if slot_stock is not None and prev_slot_sel >= slot_stock:
                    break
                if slot_taps_added >= planned_taps and slot_stock is not None and prev_slot_sel >= slot_stock:
                    break

                self.ctx.controller.click(Point(sx, self.GIFT_SLOT_Y))
                self.ctx.sleep(0.32)
                after = mask_uid_region(self.ctx.controller.capture())
                new_slot_sel, new_slot_stock = self._read_gift_slot_badge(after, sx)
                _cr, _cc, new_global_sel, _dr = self._read_gift_ui_status(after)

                if new_slot_stock is not None and new_slot_stock > 0:
                    if slot_stock is None or new_slot_sel > 0:
                        slot_stock = new_slot_stock
                    any_slot_has_stock = True

                delta_slot = max(0, new_slot_sel - prev_slot_sel)
                delta_global = max(0, new_global_sel - total_selected)
                delta = max(delta_slot, delta_global)

                if delta > 0:
                    stalled_retries = 0
                    total_selected = max(new_global_sel, total_selected + delta_slot)
                    prev_slot_sel = max(new_slot_sel, prev_slot_sel + delta)
                    slot_taps_added += delta
                    any_slot_has_stock = True

                    if slot_stock is not None and prev_slot_sel >= slot_stock:
                        if total_selected < need_qty:
                            self.ctx.log(
                                f"[送礼] 第 {slot_idx + 1} 格礼物已达库存上限 ({prev_slot_sel}/{slot_stock})，"
                                f"当前已选 {total_selected}/{need_qty}，顺延选择下一格礼物"
                            )
                        break
                    # Otherwise keep clicking this same slot until total_selected == need_qty or stock exhausted!
                else:
                    # If slot clearly still has stock (e.g. first click only focused the card), retry once!
                    if (
                        stalled_retries < 1
                        and slot_stock is not None
                        and prev_slot_sel < slot_stock
                        and total_selected < need_qty
                    ):
                        stalled_retries += 1
                        continue
                    if total_selected < need_qty:
                        self.ctx.log(
                            f"[送礼] 第 {slot_idx + 1} 格礼物无法继续累加（当前已选 {total_selected}/{need_qty}），顺延下一格"
                        )
                    break
        return total_selected, any_slot_has_stock

    def _read_gift_stock(self, gift_id: str) -> int:
        if gift_id in self._stock_overrides:
            return self._stock_overrides[gift_id]
        if self.ctx.dry_run:
            return 0
        area = self.ctx.screen_registry.get_area("acquaintances", "礼物库存数字区域")
        hits = self.ctx.vision.ocr_rect(mask_uid_region(self.ctx.controller.capture()), area.rect)
        for text, _conf, _rect in hits:
            m = re.search(r"(\d+)", text)
            if m:
                return int(m.group(1))
        return 0

    def _buy_gift_from_shop(self, gift_id: str, missing_qty: int) -> int:
        cfg = self.ctx.profile.affinity_gift
        gift = self.catalog.get_gift(gift_id)
        if gift is None or missing_qty <= 0:
            return 0
        remaining_budget = max(0, cfg.daily_budget_cap - self.budget_spent)
        affordable = remaining_budget // max(1, gift.unit_price)
        buy_qty = min(missing_qty, affordable)
        if buy_qty <= 0:
            self.ctx.log(
                f"[送礼] 自动购礼跳过：{gift.name} 单价 {gift.unit_price}，剩余预算 {remaining_budget} 不足"
            )
            return 0

        self.ctx.log(
            f"[送礼] 礼物 {gift.name} 库存不足，前往「银河商港 → 礼物」自动购买 ×{buy_qty}（预计花费 {buy_qty * gift.unit_price} 古董币）"
        )
        self.ctx.goto_screen("gift_shop")
        self.ctx.click_area("gift_shop", "礼物页签", wait_sec=0.8)

        if not self.ctx.dry_run:
            shelf = self.ctx.screen_registry.get_area("gift_shop", "商品货架区")
            hit = self.ctx.vision.find_text(
                mask_uid_region(self.ctx.controller.capture()), shelf.rect, gift.name, lcs_threshold=0.6
            )
            if hit.found and hit.center:
                self.ctx.controller.click(hit.center)
                self.ctx.sleep(0.8)
            else:
                self.ctx.log(f"[送礼] 未在银河商港礼物页找到商品：{gift.name}")
                return 0
        else:
            self.ctx.click_area("gift_shop", "商品货架区", wait_sec=0.2)

        for _ in range(max(0, buy_qty - 1)):
            self.ctx.click_area("gift_shop", "数量加号按钮", wait_sec=0.2)
        self.ctx.click_area("gift_shop", "确认购买按钮", wait_sec=0.6)

        cost = buy_qty * gift.unit_price
        self.budget_spent += cost
        self.gifts_bought[gift_id] = self.gifts_bought.get(gift_id, 0) + buy_qty
        if gift_id in self._stock_overrides:
            self._stock_overrides[gift_id] += buy_qty
        return buy_qty

    def _buy_harbor_gifts_batch(self, shopping_list: dict[str, int]) -> dict[str, int]:
        """Batch-buy verified favorite gifts in 银河商港 → 礼物 with reserve & modal safety checks.

        Adapted from YXHXianYu/MaaSP's 3-phase Harbor purchase workflow:
        1. Navigate ESC -> 银河商港 -> 礼物 tab (OCR verified + RedlineGuard checked).
        2. Read live silver coin balance and enforce BOTH `min_coin_reserve` and `daily_budget_cap`.
        3. Click each gift via OCR name match with calibrated 9x2 1080p grid fallback.
        4. Verify modal shows '礼物' tag, ZERO forbidden currency words, and displayed qty <= target.
        """
        purchased: dict[str, int] = {}
        if not shopping_list:
            return purchased
        cfg = self.ctx.profile.affinity_gift
        min_reserve = max(0, int(getattr(cfg, "min_coin_reserve", 50000)))

        self.ctx.goto_screen("main_menu")
        frame = mask_uid_region(self.ctx.controller.capture())
        self.ctx.check_redline(frame)

        # Click 银河商港 on ESC menu
        menu_hits = self.ctx.vision.ocr_text(frame)
        shop_rect = next((r for t, _, r in menu_hits if "银河商港" in t), None)
        if shop_rect is not None:
            self.ctx.controller.click(Point(shop_rect.center.x, max(40, shop_rect.y1 - 18)))
        else:
            self.ctx.goto_screen("gift_shop")
        self.ctx.sleep(2.2)

        # Confirm 银河商港 and click top '礼物' tab
        shop_frame = mask_uid_region(self.ctx.controller.capture())
        self.ctx.check_redline(shop_frame)
        shop_hits = self.ctx.vision.ocr_text(shop_frame)
        if not any("银河商港" in t or "内幕交换" in t or t.strip() == "礼物" for t, _, _ in shop_hits):
            self.ctx.log("[送礼][商港] 未能确认进入银河商港，安全撤离")
            self.ctx.controller.key_press("esc")
            self.ctx.sleep(1.0)
            return purchased

        gift_tab = next((r for t, _, r in shop_hits if t.strip() == "礼物" and r.y1 <= 200), None)
        if gift_tab is not None:
            self.ctx.controller.click_rect(gift_tab)
        else:
            self.ctx.click_area("gift_shop", "礼物页签", wait_sec=0.3)
        self.ctx.sleep(1.3)

        shelf_frame = mask_uid_region(self.ctx.controller.capture())
        shelf_hits = self.ctx.vision.ocr_text(shelf_frame)
        balance = parse_shop_coin_balance(shelf_hits)
        self.ctx.log(
            f"[送礼][商港] 进入银河商港「礼物」页：银币余额={balance}，保留下限={min_reserve}，待购={shopping_list}"
        )

        for gift_key, want_qty in shopping_list.items():
            if self.ctx.should_stop() or want_qty <= 0:
                break
            item = HARBOR_GIFT_CATALOG.get(gift_key)
            if item is None:
                continue

            qty = int(want_qty)
            remaining_budget = max(0, cfg.daily_budget_cap - self.budget_spent)
            qty = min(qty, remaining_budget // item.price)
            if balance is not None:
                spendable = max(0, balance - min_reserve)
                qty = min(qty, spendable // item.price)
            if qty <= 0:
                self.ctx.log(
                    f"[送礼][商港] 跳过购买 {item.name}（预算剩余 {remaining_budget} / 银币 {balance} / 保底 {min_reserve}）"
                )
                continue

            # Click gift card via OCR name match or calibrated 9x2 grid center
            name_rect = next(
                (r for t, _, r in shelf_hits if item.name[:4] in t and 360 <= r.y1 <= 840),
                None,
            )
            if name_rect is not None:
                self.ctx.controller.click(Point(name_rect.center.x, max(120, name_rect.y1 - 110)))
            else:
                self.ctx.controller.click(item.shop_center_1080p)
            self.ctx.sleep(1.1)

            modal_frame = mask_uid_region(self.ctx.controller.capture())
            modal_hits = self.ctx.vision.ocr_text(modal_frame)
            modal_texts = [t for t, _, _ in modal_hits]
            has_gift_tag = any(t.strip() == "礼物" for t in modal_texts)
            has_forbidden = any(k in t for t in modal_texts for k in FORBIDDEN_HARBOR_KEYWORDS)
            confirm_rect = next((r for t, _, r in modal_hits if t.strip() == "确认" and r.y1 >= 680), None)
            if not has_gift_tag or has_forbidden or confirm_rect is None:
                self.ctx.log(
                    f"[送礼][商港] 🛡 弹窗校验未通过（gift={has_gift_tag}, forbidden={has_forbidden}），取消购买 {item.name}"
                )
                self.ctx.controller.key_press("esc")
                self.ctx.sleep(0.9)
                continue

            for _ in range(max(0, qty - 1)):
                self.ctx.controller.click(MODAL_PLUS_BTN_1080P)
                self.ctx.sleep(0.18)

            qty_hits = self.ctx.vision.ocr_rect(mask_uid_region(self.ctx.controller.capture()), MODAL_QTY_ROI_1080P)
            shown_qty = parse_modal_exchange_qty(qty_hits)
            if shown_qty is not None and shown_qty > qty:
                self.ctx.log(
                    f"[送礼][商港] 🛡 弹窗数量({shown_qty})超过目标({qty})，取消购买 {item.name}"
                )
                self.ctx.controller.key_press("esc")
                self.ctx.sleep(0.9)
                continue

            self.ctx.controller.click_rect(confirm_rect)
            self.ctx.sleep(1.2)
            # Dismiss '获得物品' popup
            self.ctx.controller.click(Point(960, 960))
            self.ctx.sleep(0.8)

            cost = qty * item.price
            self.budget_spent += cost
            if balance is not None:
                balance = max(0, balance - cost)
            purchased[gift_key] = purchased.get(gift_key, 0) + qty
            self.gifts_bought[gift_key] = self.gifts_bought.get(gift_key, 0) + qty
            self.ctx.log(f"[送礼][商港] ✅ 已购入 {item.name} ×{qty}（花费 {cost} 银币）")

        self.ctx.controller.key_press("esc")
        self.ctx.sleep(1.2)
        return purchased

    @operation_node("进入同谋侧写界面", is_start=True)
    def goto_acquaintances(self) -> NodeResult:
        cfg = self.ctx.profile.affinity_gift
        if not cfg.enabled:
            return NodeResult.skipped("自动送礼与银城漫步任务未启用")
        stroll_on = bool(getattr(cfg, "enable_silver_city_stroll", True)) and int(
            getattr(cfg, "daily_stroll_limit", 2)
        ) > 0
        if cfg.daily_character_limit <= 0 and not stroll_on:
            return NodeResult.skipped("每日送礼人数上限为 0 且未开启银城漫步，跳过任务")
        self.ctx.goto_screen("acquaintances")
        return NodeResult.ok()

    def _read_stroll_remaining_from_prep(self, safe_img: np.ndarray) -> int | None:
        """Read remaining Silver City Stroll count (0/2, 1/2, 2/2) using 3x upscaled crop."""
        crop = safe_img[905:960, 1580:1900]
        if crop.size == 0:
            return None
        crop3x = cv2.resize(crop, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_CUBIC)
        hits = self.ctx.vision.ocr_rect(crop3x, Rect(0, 0, crop3x.shape[1], crop3x.shape[0]))
        joined = " ".join(t for t, _, _ in hits)
        val = self.parse_stroll_remaining(joined)
        if val is not None:
            return val
        # Also try binarized grayscale for styled red/dim '0' digit
        gray = cv2.cvtColor(crop3x, cv2.COLOR_BGR2GRAY)
        _, thresh = cv2.threshold(gray, 110, 255, cv2.THRESH_BINARY)
        thresh_bgr = cv2.cvtColor(thresh, cv2.COLOR_GRAY2BGR)
        hits2 = self.ctx.vision.ocr_rect(thresh_bgr, Rect(0, 0, thresh_bgr.shape[1], thresh_bgr.shape[0]))
        return self.parse_stroll_remaining(" ".join(t for t, _, _ in hits2))

    def _is_on_stroll_prep_screen(self, safe_img: np.ndarray) -> bool:
        title_area = self.ctx.screen_registry.get_area("acquaintances", "银城漫步标题")
        return self.ctx.vision.find_text(safe_img, title_area.rect, "银城漫步", lcs_threshold=0.6).found

    def _is_open_world_hud_visible(self, safe_img: np.ndarray) -> bool:
        hits = self.ctx.vision.ocr_rect(safe_img, Rect(1700, 860, 1915, 1065))
        txt = " ".join(t for t, _, _ in hits)
        return any(k in txt for k in ("抓取", "观察", "功能轮盘", "召唤马匹"))

    def _run_silver_city_stroll_for_current_char(self, char_name: str) -> tuple[bool, bool]:
        """Run one Silver City Stroll (银城漫步) for the currently focused character on 同谋·侧写.

        Returns `(completed, quota_exhausted)`.
        """
        if self.ctx.dry_run:
            self.ctx.click_area("acquaintances", "银城漫步按钮", wait_sec=0.3)
            self.ctx.click_area("acquaintances", "银城漫步确认按钮", wait_sec=0.3)
            self.ctx.click_area("acquaintances", "漫步右上角跳过图标", wait_sec=0.2)
            self.ctx.click_area("acquaintances", "漫步跳过剧情确认按钮", wait_sec=0.2)
            return True, False

        self.ctx.log(f"[漫步] 为「{char_name}」打开右下角「银城漫步」")
        self.ctx.click_area("acquaintances", "银城漫步按钮", wait_sec=1.8)

        prep_img = mask_uid_region(self.ctx.controller.capture())
        if not self._is_on_stroll_prep_screen(prep_img):
            self.ctx.log(f"[漫步] 「{char_name}」未进入银城漫步界面（可能尚未解锁或暂不可用），跳过")
            return False, False

        rem = self._read_stroll_remaining_from_prep(prep_img)
        if rem is not None:
            self.ctx.log(f"[漫步] 检测到今日银城漫步剩余次数：{rem}/2")
            if rem <= 0:
                self.ctx.log("[漫步] ✅ 今日银城漫步次数已用尽 (0/2)，退出漫步准备界面")
                self.ctx.controller.key_press("esc")
                self.ctx.sleep(1.0)
                return False, True

        # Click 确认 to depart on the Silver City Stroll
        self.ctx.click_area("acquaintances", "银城漫步确认按钮", wait_sec=2.2)
        after_confirm = mask_uid_region(self.ctx.controller.capture())
        if self._is_on_stroll_prep_screen(after_confirm):
            # Still on prep screen after clicking 确认 -> daily quota (0/2) exhausted!
            self.ctx.log("[漫步] 点击确认后仍停留在银城漫步准备页，判定今日次数已用尽 (0/2)，按 Esc 退出")
            self.ctx.controller.key_press("esc")
            self.ctx.sleep(1.0)
            return False, True

        # Wait for loading screen to finish and dialogue scene to begin, then skip cleanly until open-world HUD returns
        self.ctx.log(f"[漫步] 已进入「{char_name}」银城漫步，等待加载并点击右上角跳过剧情")
        self.ctx.sleep(3.5)

        t0 = time.perf_counter()
        skip_confirm_area = self.ctx.screen_registry.get_area("acquaintances", "漫步跳过剧情确认按钮")
        skip_gift_area = self.ctx.screen_registry.get_area("acquaintances", "漫步跳过赠礼选项")

        while time.perf_counter() - t0 < 48.0:
            if self.ctx.should_stop():
                return False, False

            frame = mask_uid_region(self.ctx.controller.capture())
            if self._is_open_world_hud_visible(frame):
                self.ctx.current_screen = "world"
                self.ctx.log(f"[漫步] ✅ 「{char_name}」银城漫步已完成并返回大世界")
                return True, False

            # Check if we returned directly to 同谋·侧写
            if self.ctx.vision.find_text(frame, Rect(610, 240, 760, 310), "默契等级", lcs_threshold=0.7).found:
                self.ctx.current_screen = "acquaintances"
                self.ctx.log(f"[漫步] ✅ 「{char_name}」银城漫步已完成并返回同谋界面")
                return True, False

            # 1. If 跳过剧情 confirmation modal is open -> click 跳过剧情
            skip_hit = self.ctx.vision.find_text(frame, skip_confirm_area.rect, "跳过剧情", lcs_threshold=0.6)
            if skip_hit.found:
                self.ctx.log("[漫步] 检测到「跳过剧情」确认弹窗，点击确认跳过")
                self.ctx.controller.click(skip_hit.center or self.STROLL_SKIP_CONFIRM_BTN)
                self.ctx.sleep(2.4)
                continue

            # 2. If mid-stroll optional 「[F] 跳过赠礼环节」 prompt appears -> press F!
            gift_skip_hit = self.ctx.vision.find_text(frame, skip_gift_area.rect, "跳过赠礼", lcs_threshold=0.55)
            if gift_skip_hit.found:
                self.ctx.log("[漫步] 检测到「[F] 跳过赠礼环节」，按 F 跳过进入漫步结语")
                self.ctx.controller.key_press("f", hold_sec=0.10)
                self.ctx.sleep(2.4)
                continue

            # 3. Still on loading screen? Wait briefly
            load_hits = self.ctx.vision.ocr_rect(frame, Rect(1680, 650, 1880, 725))
            if any("silver" in t.lower() for t, _, _ in load_hits):
                self.ctx.sleep(1.5)
                continue

            # 4. Try top-right Skip icon (▶|) to trigger 跳过剧情 modal; otherwise advance dialogue line
            self.ctx.controller.click(self.STROLL_SKIP_ICON)
            self.ctx.sleep(1.1)
            chk = mask_uid_region(self.ctx.controller.capture())
            skip_hit2 = self.ctx.vision.find_text(chk, skip_confirm_area.rect, "跳过剧情", lcs_threshold=0.6)
            if skip_hit2.found:
                self.ctx.log("[漫步] 点击右上角跳过图标 → 确认「跳过剧情」")
                self.ctx.controller.click(skip_hit2.center or self.STROLL_SKIP_CONFIRM_BTN)
                self.ctx.sleep(2.4)
            else:
                # Advance single closing line / epilogue screen
                self.ctx.controller.click(Point(960, 540))
                self.ctx.sleep(1.3)

        self.ctx.current_screen = "world"
        self.ctx.log(f"[漫步] ⚠ 「{char_name}」银城漫步等待结束超时，尝试返回继续后续流程")
        return True, False

    def _has_office_interact_prompt(self, safe_img: np.ndarray | None = None) -> bool:
        """Check whether the office [F] 对话 / 互动 prompt is visible in front of the NPC."""
        img = safe_img if safe_img is not None else mask_uid_region(self.ctx.controller.capture())
        hits = self.ctx.vision.ocr_rect(img, Rect(960, 440, 1460, 680))
        txt = " ".join(t for t, _, _ in hits)
        return ("对话" in txt) or ("互动" in txt)

    def _approach_office_around_sand_table(self, char_name: str = "") -> bool:
        """Walk around the central office sand table when teleport lands across it from the NPC."""
        if self._has_office_interact_prompt():
            return True
        self.ctx.log(
            f"[送礼] 传送落地后未见「对话/互动」提示（可能与「{char_name or '目标角色'}」隔着事务所沙盘桌），开始自动绕桌接近..."
        )
        # Verified east-aisle sand-table detour (adapted from YXHXianYu/MaaSP, MIT License)
        detour_steps: tuple[tuple[str, float], ...] = (
            ("w", 0.50),
            ("d", 1.05),
            ("w", 0.95),
            ("w", 0.90),
            ("a", 0.85),
            ("a", 0.85),
            ("a", 0.85),
            ("s", 0.50),
        )
        with self.ctx.controller.foreground_scope():
            for idx, (key, dur) in enumerate(detour_steps, start=1):
                if self.ctx.should_stop():
                    return False
                self.ctx.controller.key_press(key, hold_sec=dur)
                self.ctx.sleep(0.30)
                if self._has_office_interact_prompt():
                    self.ctx.log(
                        f"[送礼] ✅ 绕过事务所沙盘桌成功（第 {idx} 步 {key.upper()}），已出现「对话/互动」提示"
                    )
                    return True
        self.ctx.log(f"[送礼] ⚠ 绕桌完成后仍未检测到「{char_name or '目标角色'}」的对话提示")
        return False

    def _enter_office_gift_panel(self, char_name: str = "") -> bool:
        """Click 赠礼 -> detect quest occupation -> confirm teleport -> bypass sand table -> open 赠送礼物."""
        self.ctx.click_area("acquaintances", "赠礼按钮", wait_sec=1.0)
        if self.ctx.dry_run:
            self.ctx.click_area("acquaintances", "返回事务所赠礼确认按钮", wait_sec=0.3)
            return True

        # 1. Verify teleport confirmation popup vs quest-occupation toast
        pop_img = mask_uid_region(self.ctx.controller.capture())
        pop_hits = self.ctx.vision.ocr_rect(pop_img, Rect(540, 345, 1380, 735))
        confirm_rect = next((r for t, _, r in pop_hits if t.strip() == "确认"), None)
        if confirm_rect is not None:
            self.ctx.controller.click_rect(confirm_rect)
            self.ctx.sleep(1.8)
        else:
            toast_hits = self.ctx.vision.ocr_rect(pop_img, Rect(480, 86, 1440, 240))
            toast_text = " ".join(t for t, _, _ in toast_hits).strip()
            if any(k in toast_text for k in ("任务占用", "已被任务", "取消任务")):
                self.ctx.log(
                    f"[送礼] ⚠ 「{char_name or '当前角色'}」当前被游戏任务占用（{toast_text}），安全跳过该角色"
                )
            else:
                self.ctx.log(
                    f"[送礼] ⚠ 点击「赠礼」后未弹出返回事务所确认框（提示：{toast_text or '无'}），跳过该角色"
                )
            return False

        # 2. Wait up to ~12s for office load (either 对话/互动 prompt or stable open-world HUD)
        world_ticks = 0
        prompt_ready = False
        for _ in range(20):
            if self.ctx.should_stop():
                return False
            safe_img = mask_uid_region(self.ctx.controller.capture())
            if self._has_office_interact_prompt(safe_img):
                prompt_ready = True
                break
            if self._is_open_world_hud_visible(safe_img):
                world_ticks += 1
                if world_ticks >= 3:
                    break
            self.ctx.sleep(0.6)

        # 3. If NPC is across the office sand table, automatically detour around it
        if not prompt_ready:
            prompt_ready = self._approach_office_around_sand_table(char_name)
            if not prompt_ready:
                self.ctx.current_screen = "world"
                return False

        # 4. Reliably open 对话 -> 赠送礼物 (recovering if [F] lands on 互动动作 instead of 对话)
        for attempt in range(4):
            if self.ctx.should_stop():
                return False
            if attempt == 0:
                self.ctx.controller.mouse_wheel(-120, pt=Point(1080, 560))
                self.ctx.sleep(0.35)
            self.ctx.controller.key_press("f", hold_sec=0.08)
            self.ctx.sleep(2.0)

            safe_dlg = mask_uid_region(self.ctx.controller.capture())
            dlg_hits = self.ctx.vision.ocr_text(safe_dlg)
            dlg_texts = [t for t, _, _ in dlg_hits]

            # Already inside 赠送礼物 panel
            if any("赠送礼物" in t and r.y1 < 120 for t, _, r in dlg_hits):
                return True

            # Landed in dialogue menu -> click 赠送礼物
            gift_opt = next((r for t, _, r in dlg_hits if "赠送礼物" in t and r.x1 >= 1200), None)
            if gift_opt is not None:
                self.ctx.controller.click_rect(gift_opt)
                self.ctx.sleep(1.8)
                return True

            # Accidentally opened 互动动作 / 同行 -> Esc + scroll down to 对话 + retry
            if any("互动动作" in t or "同行" in t for t in dlg_texts):
                self.ctx.log(f"[送礼] F 焦点落在「互动」(第 {attempt + 1} 次)，ESC 后滚轮切到「对话」重试...")
                self.ctx.controller.key_press("esc")
                self.ctx.sleep(1.0)
                self.ctx.controller.mouse_wheel(-120, pt=Point(1080, 560))
                self.ctx.sleep(0.45)
                continue

            # Unexpected dialogue menu without 赠送礼物 -> click 离开 if visible
            leave_opt = next((r for t, _, r in dlg_hits if t.strip() == "离开" and r.x1 >= 1200), None)
            if leave_opt is not None:
                self.ctx.controller.click_rect(leave_opt)
                self.ctx.sleep(1.0)
            self.ctx.controller.mouse_wheel(-120, pt=Point(1080, 560))
            self.ctx.sleep(0.45)

        return False

    def _exit_office_gift_panel(self) -> None:
        if self.ctx.dry_run:
            return
        self.ctx.controller.key_press("esc")
        self.ctx.sleep(1.0)
        safe_dlg = mask_uid_region(self.ctx.controller.capture())
        leave_opt = self.ctx.vision.find_text(safe_dlg, Rect(1280, 560, 1740, 820), "离开", lcs_threshold=0.6)
        if leave_opt.found and leave_opt.center:
            self.ctx.controller.click(leave_opt.center)
        else:
            self.ctx.click_area("acquaintances", "对话离开选项", wait_sec=0.2)
        self.ctx.sleep(1.4)
        self.ctx.current_screen = "world"

    def _process_targets_dry_run(self) -> NodeResult:
        """Deterministic offline dry-run preserving budget-cap, stroll & priority-character simulation tests."""
        cfg = self.ctx.profile.affinity_gift
        ordered_targets = list(cfg.targets)
        if getattr(cfg, "enable_priority_character", False) and getattr(cfg, "priority_character_id", ""):
            prio_id = cfg.priority_character_id
            ordered_targets.sort(key=lambda t: (0 if t.character_id == prio_id else 1))

        stroll_on = bool(getattr(cfg, "enable_silver_city_stroll", True))
        max_strolls = max(0, min(2, int(getattr(cfg, "daily_stroll_limit", 2)))) if stroll_on else 0

        for target in ordered_targets[: cfg.daily_character_limit]:
            if self.ctx.should_stop():
                break
            if not target.enabled or target.daily_count <= 0:
                continue
            if self.ctx.current_screen != "acquaintances":
                self.ctx.goto_screen("acquaintances")
            if not self._enter_office_gift_panel():
                break
            stock = self._read_gift_stock(target.gift_id)
            missing = max(0, target.daily_count - stock)
            if missing > 0 and cfg.auto_buy_when_empty:
                self._exit_office_gift_panel()
                bought = self._buy_gift_from_shop(target.gift_id, missing)
                stock += bought
                self.ctx.goto_screen("acquaintances")
                if not self._enter_office_gift_panel():
                    break
            send_qty = min(target.daily_count, stock)
            if send_qty <= 0:
                self._exit_office_gift_panel()
                continue
            for _ in range(send_qty):
                self.ctx.click_area("acquaintances", "礼物选择区域", wait_sec=0.2)
            self.ctx.click_area("acquaintances", "赠送按钮", wait_sec=0.4)
            self._exit_office_gift_panel()
            self.gifts_sent[target.character_id] = self.gifts_sent.get(target.character_id, 0) + send_qty
            self.characters_gifted += 1
            if target.gift_id in self._stock_overrides:
                self._stock_overrides[target.gift_id] = max(0, self._stock_overrides[target.gift_id] - send_qty)

            if self.strolls_completed < max_strolls:
                self.ctx.goto_screen("acquaintances")
                ok_s, _ = self._run_silver_city_stroll_for_current_char(target.character_id)
                if ok_s:
                    self.strolls_completed += 1
                    self.stroll_characters.append(target.character_id)

        return NodeResult.ok(
            gifts_sent=self.gifts_sent,
            gifts_bought=self.gifts_bought,
            budget_spent=self.budget_spent,
            characters_gifted=self.characters_gifted,
            strolls_completed=self.strolls_completed,
            stroll_characters=self.stroll_characters,
        )

    def _focus_character_at_index(self, char_index: int) -> tuple[str, bool]:
        """Navigate to 同谋·侧写 and advance 'E' accurately from Slot 0 or current cursor."""
        reentered = False
        if self.ctx.current_screen != "acquaintances":
            self.ctx.goto_screen("acquaintances")
            self.ctx.sleep(0.9)
            self._last_focused_idx = 0
            reentered = True
        steps = char_index if reentered else max(0, char_index - self._last_focused_idx)
        if steps > 0:
            step_wait = 0.55 if getattr(self.ctx.controller, "use_background_messages", False) else 0.40
            for _ in range(steps):
                self.ctx.controller.key_press("e", hold_sec=0.07)
                self.ctx.sleep(step_wait)
            self.ctx.sleep(0.40)
        self._last_focused_idx = char_index
        safe_p = mask_uid_region(self.ctx.controller.capture())
        return self._read_profile_char_and_max(safe_p)

    def _gift_current_character(
        self,
        picked_name: str,
        cur_idx: int,
        per_char_cap: int,
        max_chars: int,
    ) -> tuple[bool, bool, bool]:
        """Enter office gift UI for currently focused character and send up to 3 gifts.

        Returns `(gifted_ok, stop_all_gifting, retry_same_char_after_buy)`.
        """
        cfg = self.ctx.profile.affinity_gift
        self.ctx.log(f"[送礼] 选中第 {cur_idx + 1} 位角色「{picked_name}」，进入事务所赠礼界面")
        if not self._enter_office_gift_panel(picked_name):
            return False, False, False

        safe_g = mask_uid_region(self.ctx.controller.capture())
        char_rem, char_cap, _sel, daily_rem = self._read_gift_ui_status(safe_g)
        if daily_rem is not None:
            self.daily_remaining = daily_rem
        self.ctx.log(
            f"[送礼] 「{picked_name}」今日可接受：{char_rem if char_rem is not None else '?'}/{char_cap}，"
            f"今日可赠送剩余：{self.daily_remaining if self.daily_remaining is not None else '?'}"
        )

        # 1. Account daily quota exhausted -> stop gifting immediately!
        if self.daily_remaining is not None and self.daily_remaining <= 0:
            self.ctx.log("[送礼] ✅ 今日可赠送次数为 0，退出赠礼界面")
            self._exit_office_gift_panel()
            return False, True, False

        # 2. This character already received all 3 gifts today (0/3) -> skip gifting for this character
        if char_rem is not None and char_rem <= 0:
            self.ctx.log(f"[送礼] 跳过「{picked_name}」送礼：今日送礼次数已满 (0/{char_cap})")
            self._exit_office_gift_panel()
            return False, False, False

        # 3. Compute exact gifts needed & select across slots (1st -> 2nd -> 3rd...)
        need_qty = min(
            char_rem if char_rem is not None else per_char_cap,
            self.daily_remaining if self.daily_remaining is not None else per_char_cap,
            per_char_cap,
        )
        selected, any_stock = self._select_gifts_across_slots(need_qty)

        if selected == 0 and any_stock:
            self.ctx.log(f"[送礼] 背包有礼但无法选中，判定「{picked_name}」今日已无受礼次数，跳过送礼")
            self._exit_office_gift_panel()
            return False, False, False

        # Optional Harbor batch auto-buy ONLY if user opted into auto_buy_purple / auto_buy_gold / auto_buy_when_empty
        allow_buy_purple = bool(getattr(cfg, "auto_buy_purple", False) or cfg.auto_buy_when_empty)
        allow_buy_gold = bool(getattr(cfg, "auto_buy_gold", False))
        if selected == 0 and not any_stock and (allow_buy_purple or allow_buy_gold):
            self._exit_office_gift_panel()
            g_cnt, p_cnt = parse_ratio_preset(getattr(cfg, "gift_ratio_preset", "P3G0"))
            favs = resolve_character_favorites(picked_name)
            if favs is not None:
                plan = build_gift_execution_plan(
                    [
                        CharacterGiftPlan(
                            character=favs.name,
                            gold_count=g_cnt,
                            purple_count=p_cnt,
                            auto_buy_gold=allow_buy_gold,
                            auto_buy_purple=allow_buy_purple,
                        )
                    ],
                    inventory={},
                    max_per_char=need_qty,
                    max_per_day=need_qty,
                )
                bought_map = self._buy_harbor_gifts_batch(plan.shopping_list)
                if sum(bought_map.values()) > 0:
                    return False, False, True
            else:
                fallback_gift = cfg.targets[0].gift_id if cfg.targets else "silver_pocket_watch"
                if self._buy_gift_from_shop(fallback_gift, need_qty) > 0:
                    return False, False, True
            self.ctx.log("[送礼] 礼物库存为空且未能购入，结束送礼环节")
            return False, True, False

        if selected <= 0:
            self.ctx.log("[送礼] 背包可用礼物不足（未开启自动购礼），结束送礼环节")
            self._exit_office_gift_panel()
            return False, True, False

        # 4. Click 赠送 and update remaining daily count!
        self.ctx.log(f"[送礼] 向「{picked_name}」赠送 {selected} 件礼物")
        self.ctx.controller.click(self.GIFT_SEND_BTN)
        self.ctx.sleep(1.8)
        self.ctx.controller.click(Point(960, 880))
        self.ctx.sleep(0.6)

        after_send = mask_uid_region(self.ctx.controller.capture())
        _r2, _c2, _s2, updated_daily = self._read_gift_ui_status(after_send)
        if updated_daily is not None:
            self.daily_remaining = updated_daily
        elif self.daily_remaining is not None:
            self.daily_remaining = max(0, self.daily_remaining - selected)

        self.gifts_sent[picked_name] = self.gifts_sent.get(picked_name, 0) + selected
        self.characters_gifted += 1
        self.ctx.log(
            f"[送礼] ✅ 「{picked_name}」送礼完成（×{selected} | 已送 {self.characters_gifted}/{max_chars} 人"
            f" | 更新今日可赠送剩余：{self.daily_remaining}）"
        )
        self._exit_office_gift_panel()
        return True, False, False

    def _find_priority_character_index(
        self,
        target_profile: CharacterProfile,
        max_scan: int = 24,
    ) -> tuple[int | None, str, bool]:
        """Scan 同谋·侧写 from Slot 0 via 'E' to locate the user's priority character."""
        if self.ctx.current_screen != "acquaintances":
            self.ctx.goto_screen("acquaintances")
            self.ctx.sleep(0.8)
        first_name: str | None = None
        for idx in range(max_scan):
            if self.ctx.should_stop():
                break
            if idx > 0:
                self.ctx.controller.key_press("e", hold_sec=0.06)
                self.ctx.sleep(0.40)
            safe_p = mask_uid_region(self.ctx.controller.capture())
            picked_name, is_maxed = self._read_profile_char_and_max(safe_p)
            if idx == 0:
                first_name = picked_name
            elif first_name and picked_name == first_name:
                break
            if self.matches_character_name(picked_name, target_profile):
                self.ctx.log(f"[送礼] ✅ 已定位优先目标角色「{picked_name}」（列表第 {idx + 1} 位）")
                return idx, picked_name, is_maxed
        self.ctx.log(f"[送礼] ⚠ 未在同谋列表中找到优先角色「{target_profile.name}」，将按默认顺序执行")
        return None, "", False

    @node_from("进入同谋侧写界面")
    @operation_node("按顺序向未满好感角色送礼与银城漫步")
    def process_targets(self) -> NodeResult:
        if self.ctx.dry_run:
            return self._process_targets_dry_run()

        cfg = self.ctx.profile.affinity_gift
        max_chars = max(0, int(getattr(cfg, "daily_character_limit", 4)))
        per_char_cap = max(1, int(getattr(cfg, "gifts_per_character", 3)))
        stroll_enabled = bool(getattr(cfg, "enable_silver_city_stroll", True))
        max_strolls = max(0, min(2, int(getattr(cfg, "daily_stroll_limit", 2)))) if stroll_enabled else 0
        prio_enabled = bool(getattr(cfg, "enable_priority_character", False))
        prio_char_id = str(getattr(cfg, "priority_character_id", "") or "").strip()

        gifting_done = max_chars <= 0

        def _need_more_gifts() -> bool:
            if gifting_done or self.characters_gifted >= max_chars:
                return False
            if self.daily_remaining is not None and self.daily_remaining <= 0:
                return False
            return True

        def _need_more_strolls() -> bool:
            return stroll_enabled and not self._stroll_quota_exhausted and self.strolls_completed < max_strolls

        self.ctx.log(
            f"[送礼] 开始执行好感日常（送礼上限：{max_chars} 人×{per_char_cap} 礼 | "
            f"银城漫步：{'开启，上限 ' + str(max_strolls) + ' 次' if stroll_enabled else '关闭'} | "
            f"优先对象：{prio_char_id if (prio_enabled and prio_char_id) else '未启用'} | "
            f"缺货自动购礼={'开启' if cfg.auto_buy_when_empty else '关闭'}）"
        )

        handled_indices: set[int] = set()

        # --- Phase 1: Optional Priority Character FIRST (gift + Silver City Stroll) ---
        if prio_enabled and prio_char_id and (_need_more_gifts() or _need_more_strolls()):
            prio_prof = self.combat_repo.get_character(prio_char_id)
            if prio_prof is not None:
                self.ctx.log(f"[送礼] 已启用优先目标角色「{prio_prof.name}」，优先定位并执行送礼与银城漫步")
                prio_idx, prio_name, prio_maxed = self._find_priority_character_index(prio_prof)
                if prio_idx is not None:
                    handled_indices.add(prio_idx)
                    if prio_maxed:
                        self.ctx.log(f"[送礼] 优先角色「{prio_name}」好感度已满，仍将按需检查银城漫步")
                    elif _need_more_gifts():
                        _ok, stop_g, retry_buy = self._gift_current_character(
                            prio_name, prio_idx, per_char_cap, max_chars
                        )
                        if retry_buy:
                            prio_name, _ = self._focus_character_at_index(prio_idx)
                            _ok, stop_g, _ = self._gift_current_character(
                                prio_name, prio_idx, per_char_cap, max_chars
                            )
                        if stop_g:
                            gifting_done = True

                    if _need_more_strolls() and not self.ctx.should_stop():
                        if self.ctx.current_screen != "acquaintances":
                            self._focus_character_at_index(prio_idx)
                        stroll_ok, exhausted = self._run_silver_city_stroll_for_current_char(prio_name)
                        if exhausted:
                            self._stroll_quota_exhausted = True
                        elif stroll_ok:
                            self.strolls_completed += 1
                            self.stroll_characters.append(prio_name)
            else:
                self.ctx.log(f"[送礼] ⚠ 未找到优先角色档案：{prio_char_id}，按默认顺序执行")

        # --- Phase 2: Default Sorted Order for remaining gifts & remaining Silver City Strolls ---
        char_index = 0
        first_char_name: str | None = None
        max_inspect = 16

        unknown_streak = 0
        while char_index < max_inspect:
            if self.ctx.should_stop():
                break
            if not _need_more_gifts() and not _need_more_strolls():
                self.ctx.log(
                    f"[送礼] ✅ 好感日常全部达标（已送礼 {self.characters_gifted}/{max_chars} 人，"
                    f"银城漫步 {self.strolls_completed}/{max_strolls} 次），结束任务"
                )
                break

            cur_idx = char_index
            char_index += 1
            if cur_idx in handled_indices:
                continue

            picked_name, is_maxed = self._focus_character_at_index(cur_idx)
            if picked_name == "未知角色" or len(picked_name) <= 1:
                unknown_streak += 1
                self.ctx.log(f"[送礼] ⚠ 未识别到同谋角色名（'{picked_name}'），尝试重新回到同谋·侧写 ({unknown_streak}/2)")
                self.ctx.goto_screen("main_menu")
                self.ctx.goto_screen("acquaintances")
                picked_name, is_maxed = self._focus_character_at_index(cur_idx)
                if picked_name == "未知角色" or len(picked_name) <= 1:
                    if unknown_streak >= 2:
                        self.ctx.log("[送礼] ⚠ 连续未能进入同谋·侧写界面，安全结束好感日常")
                        break
                    continue
            unknown_streak = 0
            if cur_idx == 0:
                first_char_name = picked_name
            elif first_char_name and picked_name == first_char_name:
                self.ctx.log("[送礼] 已循环回到首位角色，列表遍历完成，结束任务")
                break

            if is_maxed:
                self.ctx.log(f"[送礼] 跳过第 {cur_idx + 1} 位「{picked_name}」：好感度已满，顺延下一位")
                continue

            # 1) Gift this character if gifting still needed
            if _need_more_gifts():
                _gifted_ok, stop_g, retry_buy = self._gift_current_character(
                    picked_name, cur_idx, per_char_cap, max_chars
                )
                if retry_buy:
                    char_index = cur_idx
                    continue
                if stop_g:
                    gifting_done = True

            # 2) Silver City Stroll for this character if stroll quota still available
            if _need_more_strolls() and not self.ctx.should_stop():
                if self.ctx.current_screen != "acquaintances":
                    self._focus_character_at_index(cur_idx)
                stroll_ok, exhausted = self._run_silver_city_stroll_for_current_char(picked_name)
                if exhausted:
                    self._stroll_quota_exhausted = True
                elif stroll_ok:
                    self.strolls_completed += 1
                    self.stroll_characters.append(picked_name)

        return NodeResult.ok(
            gifts_sent=self.gifts_sent,
            gifts_bought=self.gifts_bought,
            budget_spent=self.budget_spent,
            characters_gifted=self.characters_gifted,
            daily_remaining=self.daily_remaining,
            strolls_completed=self.strolls_completed,
            stroll_characters=self.stroll_characters,
        )

    @node_from("按顺序向未满好感角色送礼与银城漫步")
    @operation_node("返回主菜单")
    def finish(self) -> NodeResult:
        self.ctx.goto_screen("main_menu")
        total_sent = sum(self.gifts_sent.values())
        total_bought = sum(self.gifts_bought.values())
        parts = [f"向 {self.characters_gifted} 位角色送出 {total_sent} 件礼物"]
        if self.strolls_completed:
            parts.append(f"完成 {self.strolls_completed} 次银城漫步（{'、'.join(self.stroll_characters)}）")
        if total_bought:
            parts.append(f"自动补购 {total_bought} 件（花费 {self.budget_spent}）")
        return NodeResult.ok(
            f"同谋好感日常完成：{'，'.join(parts)}",
            gifts_sent=self.gifts_sent,
            gifts_bought=self.gifts_bought,
            budget_spent=self.budget_spent,
            characters_gifted=self.characters_gifted,
            daily_remaining=self.daily_remaining,
            strolls_completed=self.strolls_completed,
            stroll_characters=self.stroll_characters,
        )
