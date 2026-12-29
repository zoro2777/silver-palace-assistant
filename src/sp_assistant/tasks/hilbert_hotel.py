"""Task: Weekly Roguelite 'Hilbert Hotel' (待办事项·希尔伯特旅馆, weekly cap 3000)."""

from __future__ import annotations

import re

from sp_assistant.combat.engine import AutoBattleOperator
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node


class HilbertHotelTask(Operation):
    TASK_ID = "hilbert_hotel"
    TASK_NAME = "周常·希尔伯特旅馆"

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME, max_steps=160)
        self.combat_repo = CombatAssetRepository(ctx.assets_dir / "game_data")
        self._runs_done: int = 0

    def _read_weekly_points(self) -> tuple[int, int] | None:
        if self.ctx.dry_run:
            return (0, self.ctx.profile.hilbert_hotel.target_weekly_points)
        area = self.ctx.screen_registry.get_area("hilbert_hotel", "每周积分显示区")
        hits = self.ctx.vision.ocr_rect(self.ctx.controller.capture(), area.rect)
        for text, _conf, _rect in hits:
            m = re.search(r"(\d+)\s*/\s*(\d+)", text)
            if m:
                return int(m.group(1)), int(m.group(2))
        return None

    @operation_node("进入希尔伯特旅馆页签", is_start=True)
    def goto_hotel(self) -> NodeResult:
        cfg = self.ctx.profile.hilbert_hotel
        if not cfg.enabled:
            return NodeResult.skipped("希尔伯特旅馆周常未启用")
        self.ctx.goto_screen("hilbert_hotel")
        pts = self._read_weekly_points()
        if pts is not None:
            cur_pts, cap_pts = pts
            self.ctx.log(f"[旅馆] 当前每周积分：{cur_pts}/{cap_pts}（目标：{cfg.target_weekly_points}）")
            if cur_pts >= min(cap_pts, cfg.target_weekly_points):
                return NodeResult.skipped(f"本周积分已满 ({cur_pts}/{cap_pts})，跳过旅馆")
        return NodeResult.ok()

    @node_from("进入希尔伯特旅馆页签")
    @operation_node("执行旅馆周常轮次")
    def run_hotel_cycles(self) -> NodeResult:
        cfg = self.ctx.profile.hilbert_hotel
        battle_op = AutoBattleOperator(self.ctx, self.combat_repo, team_id=cfg.team_id)
        rooms_per_run = 3 if cfg.strategy == "floor1_speedrun" else 8

        self.ctx.log(
            f"[旅馆] 策略={cfg.strategy}，最多执行 {cfg.max_runs} 轮（每轮约 {rooms_per_run} 间房），配队={cfg.team_id}"
        )
        self.ctx.click_area("hilbert_hotel", "旅馆玩法入口卡片", wait_sec=1.5)

        for run_idx in range(1, cfg.max_runs + 1):
            if self.ctx.should_stop():
                break
            self.ctx.log(f"[旅馆] 第 {run_idx}/{cfg.max_runs} 轮入住开始")
            self.ctx.click_area("hilbert_hotel", "开始或继续探索按钮", wait_sec=0.6)
            self.ctx.click_area("hilbert_hotel", "编队确认出发按钮", wait_sec=0.8)

            for room_idx in range(1, rooms_per_run + 1):
                if self.ctx.should_stop():
                    break
                self.ctx.log(f"[旅馆] 清理第 {room_idx}/{rooms_per_run} 房间")
                self.ctx.click_area("hilbert_hotel", "房间节点1", wait_sec=0.5)
                if self.ctx.dry_run:
                    battle_op.simulate(max_seconds=4.0)
                else:
                    def _is_room_clear() -> bool:
                        area = self.ctx.screen_registry.get_area("hilbert_hotel", "确认选择催化剂")
                        res = self.ctx.vision.find_text(self.ctx.controller.capture(), area.rect, area.text)
                        return res.found

                    battle_op.run_live(max_seconds=90.0, is_victory_fn=_is_room_clear)

                self._pick_preferred_catalyst(cfg.preferred_catalysts)
                self.ctx.click_area("hilbert_hotel", "确认选择催化剂", wait_sec=0.5)

            if cfg.strategy == "floor1_speedrun":
                self.ctx.log("[旅馆] 第一层通关完成，执行快速结算退出以刷取周常积分与会员印章")
                self.ctx.click_area("hilbert_hotel", "快速结算退房按钮", wait_sec=0.6)
            self._runs_done += 1

        return NodeResult.ok(runs_done=self._runs_done, strategy=cfg.strategy)

    def _pick_preferred_catalyst(self, keywords: list[str]) -> None:
        if self.ctx.dry_run:
            return
        area = self.ctx.screen_registry.get_area("hilbert_hotel", "祝福催化剂选项区")
        frame = self.ctx.controller.capture()
        for kw in keywords:
            hit = self.ctx.vision.find_text(frame, area.rect, kw, lcs_threshold=0.5)
            if hit.found and hit.center:
                self.ctx.log(f"[旅馆] 命中偏好催化剂关键词：{kw}")
                self.ctx.controller.click(hit.center)
                self.ctx.sleep(0.25)
                return
        self.ctx.controller.click(area.rect.center)
        self.ctx.sleep(0.25)

    @node_from("执行旅馆周常轮次")
    @operation_node("领取旅馆周常积分奖励")
    def claim_weekly_points(self) -> NodeResult:
        self.ctx.log("[旅馆] 点击积分兑换入口核对周常积分奖励")
        self.ctx.click_area("hilbert_hotel", "积分兑换入口", wait_sec=0.6)
        self.ctx.goto_screen("main_menu")
        return NodeResult.ok(
            f"希尔伯特旅馆完成 {self._runs_done} 轮",
            runs_done=self._runs_done,
        )
