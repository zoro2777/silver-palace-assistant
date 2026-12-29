"""Task: Claim daily Agenda (城中漫游活跃度), Mail (邮件), and Battle Pass (大月卡)."""

from __future__ import annotations

from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node


class DailyClaimsTask(Operation):
    TASK_ID = "daily_claims"
    TASK_NAME = "领取活跃度 / 邮件 / 大月卡"

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME)
        self._claimed: list[str] = []

    @operation_node("领取城中漫游活跃度", is_start=True)
    def claim_agenda(self) -> NodeResult:
        cfg = self.ctx.profile.daily_claims
        if not cfg.enabled:
            return NodeResult.skipped("红点领取任务未启用")
        if cfg.claim_agenda_activity:
            self.ctx.goto_screen("agenda_daily")
            self.ctx.log("[日常领取] 一键领取城中漫游 100 步活跃度与里程碑奖励")
            self.ctx.click_area("agenda_daily", "一键领取活跃度", wait_sec=0.5)
            self._claimed.append("agenda_daily")
        return NodeResult.ok()

    @node_from("领取城中漫游活跃度")
    @operation_node("领取全部邮件")
    def claim_mail(self) -> NodeResult:
        cfg = self.ctx.profile.daily_claims
        if cfg.claim_mail:
            self.ctx.goto_screen("mail")
            self.ctx.log("[日常领取] 一键领取全部邮件附件")
            self.ctx.click_area("mail", "一键领取全部邮件", wait_sec=0.5)
            self.ctx.click_area("mail", "确认弹窗", wait_sec=0.3)
            self._claimed.append("mail")
        return NodeResult.ok()

    @node_from("领取全部邮件")
    @operation_node("领取大月卡经验与奖励")
    def claim_battle_pass(self) -> NodeResult:
        cfg = self.ctx.profile.daily_claims
        if cfg.claim_battle_pass:
            self.ctx.goto_screen("battle_pass")
            self.ctx.log("[日常领取] 领取大月卡（纪行）任务经验与等级奖励")
            self.ctx.click_area("battle_pass", "任务页签", wait_sec=0.35)
            self.ctx.click_area("battle_pass", "一键领取经验或奖励", wait_sec=0.45)
            self.ctx.click_area("battle_pass", "奖励页签", wait_sec=0.35)
            self.ctx.click_area("battle_pass", "一键领取经验或奖励", wait_sec=0.45)
            self._claimed.append("battle_pass")
        return NodeResult.ok()

    @node_from("领取大月卡经验与奖励")
    @operation_node("返回大世界")
    def finish(self) -> NodeResult:
        self.ctx.goto_screen("world")
        return NodeResult.ok(f"已完成领取：{', '.join(self._claimed) or '无'}", claimed=self._claimed)
