"""Task: Claim real-estate/property passive income (城市地产) and handle assistant completions."""

from __future__ import annotations

from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node


class PropertyIncomeTask(Operation):
    TASK_ID = "property_income"
    TASK_NAME = "房产收租与派驻"

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME)

    @operation_node("进入城市地产界面", is_start=True)
    def goto_property(self) -> NodeResult:
        cfg = self.ctx.profile.property_income
        if not cfg.enabled:
            return NodeResult.skipped("房产任务未启用")
        self.ctx.goto_screen("property")
        return NodeResult.ok()

    @node_from("进入城市地产界面")
    @operation_node("一键领取地产租金与古董币收益")
    def claim_income(self) -> NodeResult:
        cfg = self.ctx.profile.property_income
        if cfg.claim_income:
            self.ctx.log("[城市地产] 点击左上收益卡片领取租金与古董币")
            self.ctx.click_area("property", "一键收取收益", wait_sec=0.8)
            self.ctx.click_area("property", "空白处确认关闭弹窗", wait_sec=0.4)
        return NodeResult.ok(claimed_income=cfg.claim_income)

    @node_from("一键领取地产租金与古董币收益")
    @operation_node("检查并领取协助完成奖励")
    def reassign_assistants(self) -> NodeResult:
        cfg = self.ctx.profile.property_income
        if cfg.reassign_assistants:
            has_assist = True
            if not self.ctx.dry_run:
                hint = self.ctx.screen_registry.get_area("property", "协助完成提示文字")
                res = self.ctx.vision.find_text(
                    self.ctx.controller.capture(), hint.rect, hint.text, lcs_threshold=0.5
                )
                has_assist = res.found
            if has_assist:
                self.ctx.log("[城市地产] 检测到协助完成提醒，点击右上角领取协助奖励")
                self.ctx.click_area("property", "协助完成领奖入口", wait_sec=0.8)
                self.ctx.click_area("property", "空白处确认关闭弹窗", wait_sec=0.4)
            else:
                self.ctx.log("[城市地产] 当前无待领取的协助完成提醒")
        return NodeResult.ok(reassigned=cfg.reassign_assistants)

    @node_from("检查并领取协助完成奖励")
    @operation_node("返回主菜单")
    def back_menu(self) -> NodeResult:
        self.ctx.goto_screen("main_menu")
        return NodeResult.ok("城市地产收租与协助处理完成")
