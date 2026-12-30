"""Task: Claim real-estate/property passive income (城市地产) with real OCR claim verification."""

from __future__ import annotations

import re

from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.core.resolution import Rect
from sp_assistant.core.vision import mask_uid_region


class PropertyIncomeTask(Operation):
    TASK_ID = "property_income"
    TASK_NAME = "房产收租与派驻"

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME)
        self._claim_summary: str = ""

    def _wait_for_property_loaded(self) -> bool:
        if self.ctx.dry_run:
            return True
        title_area = self.ctx.screen_registry.get_area("property", "房产界面标题")
        for _ in range(14):
            if self.ctx.should_stop():
                return False
            frame = mask_uid_region(self.ctx.controller.capture())
            if self.ctx.vision.find_text(frame, title_area.rect, "城市地产", lcs_threshold=0.7).found:
                return True
            self.ctx.sleep(0.6)
        return False

    def _read_claim_card(self) -> tuple[bool, bool, str]:
        """Return (is_claimable, on_cooldown, display_text) from top-left income card."""
        if self.ctx.dry_run:
            return True, False, "20,000 / 500"
        frame = mask_uid_region(self.ctx.controller.capture())
        hits = self.ctx.vision.ocr_rect(frame, Rect(20, 90, 460, 225))
        joined = " ".join(t for t, _, _ in hits)
        on_cd = ("后可领取" in joined) or ("后可领" in joined)
        claimable = ("当前可领取" in joined) and not on_cd
        nums = [
            t for t, _, r in hits
            if 130 <= r.center.y <= 178 and re.fullmatch(r"[\d,]+", t.strip())
        ]
        summary = " / ".join(nums) if nums else joined[:30]
        return claimable, on_cd, summary

    @operation_node("进入城市地产界面", is_start=True)
    def goto_property(self) -> NodeResult:
        cfg = self.ctx.profile.property_income
        if not cfg.enabled:
            return NodeResult.skipped("房产任务未启用")
        self.ctx.goto_screen("property")
        if not self._wait_for_property_loaded():
            self.ctx.log("[城市地产] 等待地产界面加载超时，尝试继续检测")
        return NodeResult.ok()

    @node_from("进入城市地产界面")
    @operation_node("一键领取地产租金与古董币收益")
    def claim_income(self) -> NodeResult:
        cfg = self.ctx.profile.property_income
        claimed_verified = False
        if cfg.claim_income:
            claimable, on_cd, before_txt = self._read_claim_card()
            if on_cd and not self.ctx.dry_run:
                self._claim_summary = f"收益冷却中（{before_txt}）"
                self.ctx.log(f"[城市地产] ℹ {self._claim_summary}，无需重复领取")
            else:
                self.ctx.log(f"[城市地产] 检测到可领取收益（{before_txt}），点击左上角一键收取")
                self.ctx.click_area("property", "一键收取收益", wait_sec=1.3)
                self.ctx.click_area("property", "空白处确认关闭弹窗", wait_sec=0.6)
                if self.ctx.dry_run:
                    claimed_verified = True
                    self._claim_summary = "演练模式已模拟领取地产收益"
                else:
                    _after_claimable, after_cd, after_txt = self._read_claim_card()
                    if after_cd or after_txt == "0" or after_txt != before_txt:
                        claimed_verified = True
                        self._claim_summary = f"领取成功（领取前 {before_txt} → 领取后 {after_txt}）"
                        self.ctx.log(f"[城市地产] ✅ {self._claim_summary}")
                    else:
                        # Retry click once on the exact gold badge if first click missed
                        self.ctx.click_area("property", "一键收取收益", wait_sec=1.2)
                        self.ctx.click_area("property", "空白处确认关闭弹窗", wait_sec=0.5)
                        _, after_cd2, after_txt2 = self._read_claim_card()
                        claimed_verified = after_cd2 or after_txt2 == "0" or after_txt2 != before_txt
                        self._claim_summary = (
                            f"领取成功（领取前 {before_txt} → 领取后 {after_txt2}）"
                            if claimed_verified
                            else f"已点击收取（当前状态：{after_txt2}）"
                        )
                        self.ctx.log(f"[城市地产] {'✅' if claimed_verified else '⚠'} {self._claim_summary}")
        return NodeResult.ok(claimed_income=cfg.claim_income, verified=claimed_verified)

    @node_from("一键领取地产租金与古董币收益")
    @operation_node("检查并领取协助完成奖励")
    def reassign_assistants(self) -> NodeResult:
        cfg = self.ctx.profile.property_income
        if cfg.reassign_assistants:
            has_assist = True
            if not self.ctx.dry_run:
                hint = self.ctx.screen_registry.get_area("property", "协助完成提示文字")
                res = self.ctx.vision.find_text(
                    mask_uid_region(self.ctx.controller.capture()),
                    hint.rect,
                    hint.text,
                    lcs_threshold=0.5,
                )
                has_assist = res.found
            if has_assist:
                self.ctx.log("[城市地产] 检测到协助完成提醒，点击右上角领取协助奖励")
                self.ctx.click_area("property", "协助完成领奖入口", wait_sec=1.2)
                self.ctx.click_area("property", "空白处确认关闭弹窗", wait_sec=0.5)
            else:
                self.ctx.log("[城市地产] 当前无待领取的协助完成提醒")
        return NodeResult.ok(reassigned=cfg.reassign_assistants)

    @node_from("检查并领取协助完成奖励")
    @operation_node("返回主菜单")
    def back_menu(self) -> NodeResult:
        self.ctx.goto_screen("main_menu")
        msg = f"城市地产处理完成：{self._claim_summary}" if self._claim_summary else "城市地产收租与协助处理完成"
        return NodeResult.ok(msg)
