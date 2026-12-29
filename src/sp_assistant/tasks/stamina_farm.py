"""Task: Farm stamina domains by character growth goal or custom targets with 1x/2x rewards."""

from __future__ import annotations

from sp_assistant.combat.engine import AutoBattleOperator
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.game.catalog import GameCatalog
from sp_assistant.game.planner import PlannedDomainRun, build_stamina_plan


class StaminaFarmTask(Operation):
    TASK_ID = "stamina_farm"
    TASK_NAME = "体力刷本（角色培养/自定义 + 单双倍领奖）"

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME, max_steps=200)
        game_data_dir = ctx.assets_dir / "game_data"
        self.catalog = GameCatalog(game_data_dir)
        self.combat_repo = CombatAssetRepository(game_data_dir)
        self.plan: list[PlannedDomainRun] = []
        self._plan_idx: int = 0
        self._completed_runs: int = 0

    @operation_node("生成体力刷本计划", is_start=True)
    def prepare_plan(self) -> NodeResult:
        cfg = self.ctx.profile.stamina
        if not cfg.enabled:
            return NodeResult.skipped("体力刷本任务未启用")
        self.plan = build_stamina_plan(cfg, self.catalog, self.combat_repo)
        if not self.plan:
            return NodeResult.skipped("当前无待执行的体力刷本目标")
        total_stamina = sum(p.total_stamina for p in self.plan)
        self.ctx.log(
            f"[体力] 模式={cfg.mode}，共规划 {len(self.plan)} 个目标，预计消耗 {total_stamina} 体力，配队={cfg.team_id}"
        )
        return NodeResult.ok(
            planned_targets=[
                {
                    "domain_id": p.domain_id,
                    "domain_name": p.domain_name,
                    "runs": p.runs,
                    "multiplier": p.reward_multiplier,
                    "reason": p.reason,
                }
                for p in self.plan
            ]
        )

    @node_from("生成体力刷本计划")
    @operation_node("进入体力副本列表")
    def open_domains(self) -> NodeResult:
        self.ctx.goto_screen("stamina_domains")
        return NodeResult.ok()

    @node_from("进入体力副本列表")
    @node_from("执行单个目标刷本", status="next_target")
    @operation_node("执行单个目标刷本")
    def run_next_target(self) -> NodeResult:
        if self._plan_idx >= len(self.plan):
            return NodeResult.ok("all_done", completed_runs=self._completed_runs)

        item = self.plan[self._plan_idx]
        self._plan_idx += 1
        cfg = self.ctx.profile.stamina
        mult_label = "双倍领取" if item.reward_multiplier == 2 else "单倍领取"
        claim_area = "双倍领奖按钮" if item.reward_multiplier == 2 else "单倍领奖按钮"

        self.ctx.log(
            f"[体力] 开始刷取：{item.domain_name} ×{item.runs} 次（{mult_label} | 原因：{item.reason}）"
        )

        # Locate target tab via OCR when live, otherwise click default list area
        if not self.ctx.dry_run:
            domain = self.catalog.get_domain(item.domain_id)
            if domain and domain.screen_tab_text:
                list_area = self.ctx.screen_registry.get_area("stamina_domains", "副本分类列表区域")
                hit = self.ctx.vision.find_text(
                    self.ctx.controller.capture(), list_area.rect, domain.screen_tab_text
                )
                if hit.found and hit.center:
                    self.ctx.controller.click(hit.center)
                    self.ctx.sleep(0.4)

        self.ctx.click_area("stamina_domains", "传送并挑战按钮", wait_sec=1.0)
        self.ctx.current_screen = "battle"

        battle_op = AutoBattleOperator(self.ctx, self.combat_repo, team_id=cfg.team_id)

        for run_no in range(1, item.runs + 1):
            if self.ctx.should_stop():
                break
            self.ctx.log(f"[体力] 第 {run_no}/{item.runs} 轮战斗开始（配队：{cfg.team_id}）")
            if self.ctx.dry_run:
                summary = battle_op.simulate(max_seconds=6.0)
                self.ctx.log(
                    f"[体力][Dry-Run] 仿真完成：{summary.total_inputs} 次输入，{summary.loops_completed} 轮循环"
                )
            else:
                def _is_victory() -> bool:
                    area = self.ctx.screen_registry.get_area("battle", "战斗胜利结算标题")
                    res = self.ctx.vision.find_text(self.ctx.controller.capture(), area.rect, area.text)
                    return res.found

                battle_op.run_live(max_seconds=120.0, is_victory_fn=_is_victory)

            # Interact to open reward popup and claim 1x or 2x reward
            self.ctx.click_area("battle", "领奖交互提示", wait_sec=0.5)
            self.ctx.log(f"[体力] 自动领取奖励：{mult_label}")
            self.ctx.click_area("stamina_domains", claim_area, wait_sec=0.6)
            self._completed_runs += 1

            if run_no < item.runs:
                self.ctx.click_area("stamina_domains", "再次挑战按钮", wait_sec=0.8)
            else:
                self.ctx.click_area("stamina_domains", "退出副本按钮", wait_sec=0.8)
                self.ctx.current_screen = "world"

        if self._plan_idx < len(self.plan):
            self.ctx.goto_screen("stamina_domains")
            return NodeResult.ok("next_target", completed_runs=self._completed_runs)
        return NodeResult.ok("all_done", completed_runs=self._completed_runs)

    @node_from("执行单个目标刷本", status="all_done")
    @operation_node("返回大世界")
    def finish(self) -> NodeResult:
        self.ctx.goto_screen("world")
        return NodeResult.ok(f"体力刷本完成，共完成 {self._completed_runs} 轮", completed_runs=self._completed_runs)
