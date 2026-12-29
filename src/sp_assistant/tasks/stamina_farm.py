"""Task: Farm stamina domains via 待办事项->历练 (培养目标 or custom tabs) with 1x/2x rewards."""

from __future__ import annotations

import re
import time

from sp_assistant.combat.engine import AutoBattleOperator
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.core.resolution import Point
from sp_assistant.core.vision import mask_uid_region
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
            f"[体力] 模式={cfg.mode}，共规划 {len(self.plan)} 个目标，预计消耗 {total_stamina} 精力，配队={cfg.team_id}"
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
    @operation_node("进入待办事项·历练界面")
    def open_domains(self) -> NodeResult:
        self.ctx.goto_screen("stamina_domains")
        return NodeResult.ok()

    @node_from("进入待办事项·历练界面")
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

        domain = self.catalog.get_domain(item.domain_id)
        if cfg.mode == "character_growth" and not self.ctx.dry_run:
            # Prefer the game's built-in 培养目标 tracker when available
            self.ctx.click_area("stamina_domains", "培养目标分类", wait_sec=0.8)
            self.ctx.click_area("stamina_domains", "培养目标首个前往按钮", wait_sec=1.5)
        else:
            if domain and domain.category_tab_area:
                self.ctx.click_area("stamina_domains", domain.category_tab_area, wait_sec=0.8)
            if not self.ctx.dry_run and domain and domain.screen_tab_text:
                list_area = self.ctx.screen_registry.get_area("stamina_domains", "副本卡片列表区")
                hit = self._find_domain_with_scroll(
                    domain.screen_tab_text, list_area.rect, scroll_axis=domain.scroll_axis
                )
                if hit is not None and hit.rect:
                    # Horizontal gear cards have their "前往" button at y~838; grid cards sit ~115px below title
                    if domain.scroll_axis == "horizontal":
                        go_pt = Point(min(1650, hit.rect.x1 + 95), 838)
                    else:
                        go_pt = Point(hit.rect.center.x + 20, min(1000, hit.rect.y2 + 115))
                    self.ctx.controller.click(go_pt)
                    self.ctx.sleep(1.5)
                else:
                    self.ctx.log(f"[体力] 未在当前分类找到副本「{domain.screen_tab_text}」，跳过本目标")
                    return NodeResult.ok(
                        "next_target" if self._plan_idx < len(self.plan) else "all_done",
                        completed_runs=self._completed_runs,
                    )
            else:
                self.ctx.click_area("stamina_domains", "培养目标首个前往按钮", wait_sec=1.0)

        if not self.ctx.dry_run:
            # 1. Click 快速移动 on map sidebar -> wait teleport -> 0.25s W + F -> click 进入历练
            self.ctx.click_area("stamina_domains", "大地图快速移动按钮", wait_sec=5.5)
            self.ctx.controller.key_press("w", hold_sec=0.25)
            self.ctx.sleep(0.25)
            self.ctx.controller.key_press("f", hold_sec=0.08)
            self.ctx.sleep(1.4)
            self.ctx.click_area("stamina_domains", "进入历练按钮", wait_sec=3.5)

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
                last_check = [0.0]
                misses = [0]

                def _is_victory(lc: list[float] = last_check, ms: list[int] = misses) -> bool:
                    now = time.perf_counter()
                    if now - lc[0] < 3.5:
                        return False
                    lc[0] = now
                    self.ctx.controller.key_press("w", hold_sec=0.25)
                    safe_frame = mask_uid_region(self.ctx.controller.capture())
                    obj_area = self.ctx.screen_registry.get_area("battle", "战斗目标进度区")
                    timer_area = self.ctx.screen_registry.get_area("battle", "战斗倒计时区")
                    obj_txt = " ".join(
                        t for t, _, _ in self.ctx.vision.ocr_rect(safe_frame, obj_area.rect)
                    )
                    timer_txt = " ".join(
                        t for t, _, _ in self.ctx.vision.ocr_rect(safe_frame, timer_area.rect)
                    )
                    in_combat = ("击败所有" in obj_txt) or bool(re.search(r"\d{2}:\d{2}", timer_txt))
                    if in_combat:
                        ms[0] = 0
                        return False
                    ms[0] += 1
                    return ms[0] >= 2

                battle_op.run_live(max_seconds=150.0, is_victory_fn=_is_victory)
                self.ctx.sleep(1.5)
                self._approach_and_open_reward_beacon()

            if self.ctx.dry_run:
                self.ctx.click_area("battle", "领奖交互提示", wait_sec=0.5)

            self.ctx.log(f"[体力] 自动领取奖励：{mult_label}")
            self.ctx.click_area("stamina_domains", claim_area, wait_sec=0.5)
            self.ctx.click_area("stamina_domains", "确认领取奖励按钮", wait_sec=2.0)
            self._completed_runs += 1

            if run_no < item.runs:
                self.ctx.click_area("stamina_domains", "再次挑战按钮", wait_sec=3.0)
            else:
                self.ctx.click_area("stamina_domains", "退出副本按钮", wait_sec=2.5)
                self.ctx.current_screen = "world"

        if self._plan_idx < len(self.plan):
            self.ctx.goto_screen("stamina_domains")
            return NodeResult.ok("next_target", completed_runs=self._completed_runs)
        return NodeResult.ok("all_done", completed_runs=self._completed_runs)

    def _approach_and_open_reward_beacon(self) -> bool:
        """Visually steer toward the post-battle scales reward beacon and press F."""
        prompt_area = self.ctx.screen_registry.get_area("battle", "领奖交互提示")
        for step in range(14):
            if self.ctx.should_stop():
                return False
            frame = self.ctx.controller.capture()
            safe = mask_uid_region(frame)
            hits = self.ctx.vision.ocr_rect(safe, prompt_area.rect)
            prompt_txt = " ".join(t for t, _, _ in hits)
            if any(k in prompt_txt for k in ("领取", "奖励", "开启", "交互", "互动")):
                self.ctx.log("[体力] 已到达领奖信标，按 F 打开单/双倍领奖面板")
                self.ctx.controller.key_press("f", hold_sec=0.08)
                self.ctx.sleep(1.5)
                return True

            # Use calibrated scales icon template to steer horizontally toward beacon
            beacon = self.ctx.vision.match_template(
                safe, "reward_beacon_scales.png", threshold=0.55
            )
            if beacon.found and beacon.center is not None:
                dx = beacon.center.x - 960
                if dx < -110:
                    self.ctx.controller.key_press("a", hold_sec=0.32)
                elif dx > 110:
                    self.ctx.controller.key_press("d", hold_sec=0.32)
            elif step < 3:
                self.ctx.controller.key_press("a", hold_sec=0.3)
            self.ctx.controller.key_press("w", hold_sec=0.45)
            self.ctx.sleep(0.25)

        self.ctx.controller.key_press("f", hold_sec=0.08)
        self.ctx.sleep(1.5)
        return False

    def _find_domain_with_scroll(self, target_text: str, list_rect, scroll_axis: str = "none"):
        """Locate a domain title inside 历练, scrolling vertically or horizontally if needed."""
        max_scrolls = 0 if scroll_axis == "none" else (5 if scroll_axis == "horizontal" else 3)
        for attempt in range(max_scrolls + 1):
            hit = self.ctx.vision.find_text(
                self.ctx.controller.capture(), list_rect, target_text, lcs_threshold=0.6
            )
            if hit.found:
                return hit
            if attempt < max_scrolls:
                ticks = 10 if scroll_axis == "horizontal" else 4
                for _ in range(ticks):
                    self.ctx.controller.mouse_wheel(-360, pt=Point(1100, 560))
                    self.ctx.sleep(0.05)
                self.ctx.sleep(0.45)
        return None

    @node_from("执行单个目标刷本", status="all_done")
    @operation_node("返回主菜单")
    def finish(self) -> NodeResult:
        self.ctx.goto_screen("main_menu")
        return NodeResult.ok(f"体力刷本完成，共完成 {self._completed_runs} 轮", completed_runs=self._completed_runs)
