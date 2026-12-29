"""Task: Claim daily Agenda (待办事项·城中漫游), Mail (邮件), and Battle Pass (侦探行令)."""

from __future__ import annotations

from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.core.resolution import Point
from sp_assistant.core.vision import mask_uid_region


class DailyClaimsTask(Operation):
    TASK_ID = "daily_claims"
    TASK_NAME = "领取活跃度 / 邮件 / 大月卡"

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME)
        self._claimed: list[str] = []

    def _claim_visible_agenda_buttons(self) -> int:
        btn_zone = self.ctx.screen_registry.get_area("agenda_daily", "每日任务领取按钮区")
        count = 0
        for _ in range(5):
            if self.ctx.should_stop():
                break
            hit = self.ctx.vision.find_text(
                mask_uid_region(self.ctx.controller.capture()),
                btn_zone.rect,
                "领取",
                lcs_threshold=0.8,
            )
            if not hit.found or hit.center is None:
                break
            self.ctx.controller.click(hit.center)
            self.ctx.sleep(0.55)
            count += 1
        return count

    @operation_node("领取城中漫游活跃度", is_start=True)
    def claim_agenda(self) -> NodeResult:
        cfg = self.ctx.profile.daily_claims
        if not cfg.enabled:
            return NodeResult.skipped("红点领取任务未启用")
        if cfg.claim_agenda_activity:
            self.ctx.goto_screen("agenda_daily")
            self.ctx.log("[日常领取] 扫描并领取城中漫游每日任务与 20/40/60/80/100 活跃度宝箱")
            if self.ctx.dry_run:
                self.ctx.click_area("agenda_daily", "每日任务领取按钮区", wait_sec=0.4)
            else:
                claimed_top = self._claim_visible_agenda_buttons()
                # Scroll down once to catch any lower claimable daily quests
                for _ in range(5):
                    self.ctx.controller.mouse_wheel(-360, pt=Point(1000, 560))
                    self.ctx.sleep(0.05)
                self.ctx.sleep(0.35)
                claimed_bot = self._claim_visible_agenda_buttons()
                if claimed_top + claimed_bot > 0:
                    self.ctx.log(f"[日常领取] 已领取 {claimed_top + claimed_bot} 项每日任务活跃度")
                # Click all 5 vertical milestone chests (20 -> 100) and dismiss reward popups
                for chest_area in (
                    "活跃度20宝箱",
                    "活跃度40宝箱",
                    "活跃度60宝箱",
                    "活跃度80宝箱",
                    "活跃度100宝箱",
                ):
                    if self.ctx.should_stop():
                        break
                    self.ctx.click_area("agenda_daily", chest_area, wait_sec=0.45)
                    self.ctx.click_area("agenda_daily", "空白处关闭弹窗", wait_sec=0.25)
            self._claimed.append("agenda_daily")
        return NodeResult.ok()

    @node_from("领取城中漫游活跃度")
    @operation_node("领取全部邮件")
    def claim_mail(self) -> NodeResult:
        cfg = self.ctx.profile.daily_claims
        if cfg.claim_mail:
            self.ctx.goto_screen("mail")
            self.ctx.log("[日常领取] 点击「领取全部」一键领取邮件附件")
            self.ctx.click_area("mail", "一键领取全部邮件", wait_sec=0.7)
            self.ctx.click_area("mail", "空白处关闭弹窗", wait_sec=0.4)
            self._claimed.append("mail")
        return NodeResult.ok()

    @node_from("领取全部邮件")
    @operation_node("领取侦探行令（大月卡）经验与奖励")
    def claim_battle_pass(self) -> NodeResult:
        cfg = self.ctx.profile.daily_claims
        if cfg.claim_battle_pass:
            self.ctx.goto_screen("battle_pass")
            self.ctx.log("[日常领取] 侦探行令：按 E 切至「纪事」任务页一键收取经验")
            self.ctx.click_area("battle_pass", "切换纪事任务页快捷键", wait_sec=0.9)
            for tab in ("当日纪事页签", "本周纪事页签", "本期纪事页签"):
                self.ctx.click_area("battle_pass", tab, wait_sec=0.4)
                self.ctx.click_area("battle_pass", "一键收取按钮", wait_sec=0.6)
                self.ctx.click_area("battle_pass", "空白处关闭弹窗", wait_sec=0.35)
            self.ctx.log("[日常领取] 侦探行令：按 Q 切回「行录」奖励页一键收取等级奖励")
            self.ctx.click_area("battle_pass", "切换行录奖励页快捷键", wait_sec=0.9)
            self.ctx.click_area("battle_pass", "一键收取按钮", wait_sec=0.65)
            self.ctx.click_area("battle_pass", "空白处关闭弹窗", wait_sec=0.4)
            self._claimed.append("battle_pass")
        return NodeResult.ok()

    @node_from("领取侦探行令（大月卡）经验与奖励")
    @operation_node("返回主菜单")
    def finish(self) -> NodeResult:
        self.ctx.goto_screen("main_menu")
        return NodeResult.ok(f"已完成领取：{', '.join(self._claimed) or '无'}", claimed=self._claimed)
