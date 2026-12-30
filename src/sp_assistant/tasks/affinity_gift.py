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

import cv2
import numpy as np

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.core.resolution import Point, Rect
from sp_assistant.core.vision import mask_uid_region
from sp_assistant.game.catalog import GameCatalog


class AffinityGiftTask(Operation):
    TASK_ID = "affinity_gift"
    TASK_NAME = "自动送礼（按顺序送未满好感角色）"

    # Bottom-left gift card row centers at 1080p (spacing ~96px)
    GIFT_SLOT_Y = 892
    GIFT_SLOT_XS: tuple[int, ...] = (108, 204, 300, 396, 492, 588, 684, 780)
    GIFT_SEND_BTN = Point(1765, 995)

    def __init__(
        self,
        ctx: SPContext,
        stock_overrides: dict[str, int] | None = None,
    ) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME, max_steps=200)
        game_data_dir = ctx.assets_dir / "game_data"
        self.catalog = GameCatalog(game_data_dir)
        self.combat_repo = CombatAssetRepository(game_data_dir)
        self._stock_overrides: dict[str, int] = dict(stock_overrides or {})
        self.budget_spent: int = 0
        self.gifts_sent: dict[str, int] = {}
        self.gifts_bought: dict[str, int] = {}
        self.characters_gifted: int = 0
        self.daily_remaining: int | None = None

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

    @operation_node("进入同谋侧写界面", is_start=True)
    def goto_acquaintances(self) -> NodeResult:
        cfg = self.ctx.profile.affinity_gift
        if not cfg.enabled:
            return NodeResult.skipped("自动送礼任务未启用")
        if cfg.daily_character_limit <= 0:
            return NodeResult.skipped("每日送礼角色人数上限为 0，跳过送礼")
        self.ctx.goto_screen("acquaintances")
        return NodeResult.ok()

    def _enter_office_gift_panel(self) -> bool:
        """Click 赠礼 -> 确认 -> wait office load -> scroll to 对话 + F -> click 赠送礼物."""
        self.ctx.click_area("acquaintances", "赠礼按钮", wait_sec=0.8)
        self.ctx.click_area("acquaintances", "返回事务所赠礼确认按钮", wait_sec=2.0)
        if self.ctx.dry_run:
            return True
        prompt_rect = Rect(960, 460, 1220, 660)
        for _ in range(18):
            if self.ctx.should_stop():
                return False
            hits = self.ctx.vision.ocr_rect(mask_uid_region(self.ctx.controller.capture()), prompt_rect)
            txt = " ".join(t for t, _, _ in hits)
            if "对话" in txt or "互动" in txt:
                break
            self.ctx.sleep(0.75)
        # Scroll down once from 互动 to 对话, then press F
        self.ctx.controller.mouse_wheel(-120, pt=Point(1080, 560))
        self.ctx.sleep(0.4)
        self.ctx.controller.key_press("f", hold_sec=0.08)
        self.ctx.sleep(2.2)
        # Find 「赠送礼物」 button on right dialogue menu
        safe_dlg = mask_uid_region(self.ctx.controller.capture())
        gift_opt = self.ctx.vision.find_text(safe_dlg, Rect(1280, 420, 1740, 740), "赠送礼物", lcs_threshold=0.6)
        if gift_opt.found and gift_opt.center:
            self.ctx.controller.click(gift_opt.center)
        else:
            self.ctx.click_area("acquaintances", "对话赠送礼物选项", wait_sec=0.2)
        self.ctx.sleep(1.8)
        return True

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
        """Deterministic offline dry-run preserving budget-cap & target simulation tests."""
        cfg = self.ctx.profile.affinity_gift
        for target in cfg.targets[: cfg.daily_character_limit]:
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
        return NodeResult.ok(
            gifts_sent=self.gifts_sent,
            gifts_bought=self.gifts_bought,
            budget_spent=self.budget_spent,
            characters_gifted=self.characters_gifted,
        )

    @node_from("进入同谋侧写界面")
    @operation_node("按顺序向未满好感角色送礼")
    def process_targets(self) -> NodeResult:
        if self.ctx.dry_run:
            return self._process_targets_dry_run()

        cfg = self.ctx.profile.affinity_gift
        max_chars = max(1, int(getattr(cfg, "daily_character_limit", 4)))
        per_char_cap = max(1, int(getattr(cfg, "gifts_per_character", 3)))
        char_index = 0
        first_char_name: str | None = None
        max_inspect = 16

        self.ctx.log(
            f"[送礼] 开始按当前列表顺序赠送未满好感角色（目标人数：{max_chars} 人，每人最多 {per_char_cap} 礼，"
            f"缺货自动购礼={'开启' if cfg.auto_buy_when_empty else '关闭'}）"
        )

        while char_index < max_inspect:
            if self.ctx.should_stop():
                break
            if self.characters_gifted >= max_chars:
                self.ctx.log(f"[送礼] ✅ 已完成设定赠送人数上限 ({self.characters_gifted}/{max_chars} 人)，结束送礼")
                break
            if self.daily_remaining is not None and self.daily_remaining <= 0:
                self.ctx.log("[送礼] ✅ 今日可赠送次数已用完（0），结束送礼")
                break

            if self.ctx.current_screen != "acquaintances":
                self.ctx.goto_screen("acquaintances")
                self.ctx.sleep(0.8)

            # Deterministic index stepping from Slot 0 using 'E' (avoids OCR-typo re-visits!)
            if char_index > 0:
                for _ in range(char_index):
                    self.ctx.controller.key_press("e", hold_sec=0.06)
                    self.ctx.sleep(0.38)
                self.ctx.sleep(0.35)

            safe_p = mask_uid_region(self.ctx.controller.capture())
            picked_name, is_maxed = self._read_profile_char_and_max(safe_p)
            if char_index == 0:
                first_char_name = picked_name
            elif first_char_name and picked_name == first_char_name:
                self.ctx.log("[送礼] 已循环回到首位角色，列表遍历完成，结束送礼")
                break

            cur_idx = char_index
            char_index += 1

            if is_maxed:
                self.ctx.log(f"[送礼] 跳过第 {cur_idx + 1} 位「{picked_name}」：好感度已满，顺延下一位")
                continue

            self.ctx.log(f"[送礼] 选中第 {cur_idx + 1} 位角色「{picked_name}」，进入事务所赠礼界面")
            if not self._enter_office_gift_panel():
                break

            safe_g = mask_uid_region(self.ctx.controller.capture())
            char_rem, char_cap, _sel, daily_rem = self._read_gift_ui_status(safe_g)
            if daily_rem is not None:
                self.daily_remaining = daily_rem
            self.ctx.log(
                f"[送礼] 「{picked_name}」今日可接受：{char_rem if char_rem is not None else '?'}/{char_cap}，"
                f"今日可赠送剩余：{self.daily_remaining if self.daily_remaining is not None else '?'}"
            )

            # 1. Account daily quota exhausted -> stop entire task immediately!
            if self.daily_remaining is not None and self.daily_remaining <= 0:
                self.ctx.log("[送礼] ✅ 今日可赠送次数为 0，退出并结束送礼任务")
                self._exit_office_gift_panel()
                break

            # 2. This character already received all 3 gifts today (0/3) -> skip to next character!
            if char_rem is not None and char_rem <= 0:
                self.ctx.log(f"[送礼] 跳过「{picked_name}」：今日送礼次数已满 (0/{char_cap})，继续下一位角色")
                self._exit_office_gift_panel()
                continue

            # 3. Compute exact gifts needed for this character & select across slots (1st -> 2nd -> 3rd...)
            need_qty = min(
                char_rem if char_rem is not None else per_char_cap,
                self.daily_remaining if self.daily_remaining is not None else per_char_cap,
                per_char_cap,
            )
            selected, any_stock = self._select_gifts_across_slots(need_qty)

            if selected == 0 and any_stock:
                # Inventory still has gifts, so this character cannot accept more today (e.g. dimmed 0/3) -> skip!
                self.ctx.log(f"[送礼] 背包有礼但无法选中，判定「{picked_name}」今日已无受礼次数，跳过继续下一位")
                self._exit_office_gift_panel()
                continue

            # Optional auto-buy ONLY if user explicitly enabled auto_buy_when_empty AND inventory truly empty
            if selected == 0 and not any_stock and cfg.auto_buy_when_empty:
                fallback_gift = cfg.targets[0].gift_id if cfg.targets else "silver_pocket_watch"
                self._exit_office_gift_panel()
                bought = self._buy_gift_from_shop(fallback_gift, need_qty)
                if bought > 0:
                    char_index = cur_idx
                    continue
                self.ctx.log("[送礼] 礼物库存为空且未能购入，结束送礼")
                break

            if selected <= 0:
                self.ctx.log(f"[送礼] 背包可用礼物不足（未开启自动购礼），跳过「{picked_name}」并结束送礼")
                self._exit_office_gift_panel()
                break

            # 4. Click 赠送 and update remaining daily count!
            self.ctx.log(f"[送礼] 向「{picked_name}」赠送 {selected} 件礼物")
            self.ctx.controller.click(self.GIFT_SEND_BTN)
            self.ctx.sleep(1.8)
            # Dismiss any affinity level-up banner via neutral area tap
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

        return NodeResult.ok(
            gifts_sent=self.gifts_sent,
            gifts_bought=self.gifts_bought,
            budget_spent=self.budget_spent,
            characters_gifted=self.characters_gifted,
            daily_remaining=self.daily_remaining,
        )

    @node_from("按顺序向未满好感角色送礼")
    @operation_node("返回主菜单")
    def finish(self) -> NodeResult:
        self.ctx.goto_screen("main_menu")
        total_sent = sum(self.gifts_sent.values())
        total_bought = sum(self.gifts_bought.values())
        return NodeResult.ok(
            f"自动送礼完成：共向 {self.characters_gifted} 位角色送出 {total_sent} 件礼物"
            + (f"，自动补购 {total_bought} 件（花费 {self.budget_spent}）" if total_bought else ""),
            gifts_sent=self.gifts_sent,
            gifts_bought=self.gifts_bought,
            budget_spent=self.budget_spent,
            characters_gifted=self.characters_gifted,
            daily_remaining=self.daily_remaining,
        )
