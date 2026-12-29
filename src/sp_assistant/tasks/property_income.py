"""Task: Claim real-estate/property passive income and reassign idle assistants."""

from __future__ import annotations

from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node


class PropertyIncomeTask(Operation):
    TASK_ID = "property_income"
    TASK_NAME = "房产收租与派驻"

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME)

    @operation_node("进入房产界面", is_start=True)
    def goto_property(self) -> NodeResult:
        cfg = self.ctx.profile.property_income
        if not cfg.enabled:
            return NodeResult.skipped("房产任务未启用")
        self.ctx.goto_screen("property")
        return NodeResult.ok()

    @node_from("进入房产界面")
    @operation_node("一键领取地产收益")
    def claim_income(self) -> NodeResult:
        cfg = self.ctx.profile.property_income
        if cfg.claim_income:
            self.ctx.log("[房产] 点击一键领取租金与古董币收益")
            self.ctx.click_area("property", "一键收取收益", wait_sec=0.5)
            self.ctx.click_area("property", "确认弹窗", wait_sec=0.3)
        return NodeResult.ok(claimed_income=cfg.claim_income)

    @node_from("一键领取地产收益")
    @operation_node("检查并一键补派驻")
    def reassign_assistants(self) -> NodeResult:
        cfg = self.ctx.profile.property_income
        if cfg.reassign_assistants:
            self.ctx.log("[房产] 切换派驻管理页并执行一键补派驻")
            self.ctx.click_area("property", "派驻管理页签", wait_sec=0.4)
            self.ctx.click_area("property", "一键派驻", wait_sec=0.4)
            self.ctx.click_area("property", "确认弹窗", wait_sec=0.3)
        return NodeResult.ok(reassigned=cfg.reassign_assistants)

    @node_from("检查并一键补派驻")
    @operation_node("返回大世界")
    def back_world(self) -> NodeResult:
        self.ctx.goto_screen("world")
        return NodeResult.ok("房产收租与派驻完成")
