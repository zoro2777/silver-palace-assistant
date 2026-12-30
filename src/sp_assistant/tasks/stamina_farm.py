"""Task: Farm stamina domains via 待办事项->历练 with pre-battle squad detection, true domain linkage, and 360° beacon homing."""

from __future__ import annotations

import re
import time

import cv2
import numpy as np

from sp_assistant.combat.auto_planner import detect_live_squad, synthesize_team_rotation
from sp_assistant.combat.engine import AutoBattleOperator
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.combat.schema import TeamRotationConfig
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.core.resolution import Point, Rect
from sp_assistant.core.vision import mask_uid_region
from sp_assistant.game.catalog import DomainEntry, GameCatalog
from sp_assistant.game.planner import PlannedDomainRun, build_stamina_plan


class StaminaFarmTask(Operation):
    TASK_ID = "stamina_farm"
    TASK_NAME = "体力刷本（角色培养/自定义 + 单双倍领奖）"

    # 1080p calibrated Stamina Refill modal coordinates (精力补充 2-step modal)
    REFILL_STABILIZER_ICON = Point(886, 455)
    REFILL_STABILIZER_QTY_RECT = Rect(824, 495, 948, 540)
    REFILL_DESC_RECT = Rect(740, 560, 1180, 620)
    REFILL_CANCEL_BTN = Point(789, 763)
    REFILL_CONFIRM_BTN = Point(1132, 763)
    REFILL_STEP2_CHECK_RECT = Rect(680, 450, 1240, 620)
    REFILL_STEP2_CANCEL_BTN = Point(789, 719)
    REFILL_STEP2_CONFIRM_BTN = Point(1132, 719)
    FORBIDDEN_CRYSTAL_KEYWORDS = ("晶体", "反应釜", "晶石")

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME, max_steps=200)
        game_data_dir = ctx.assets_dir / "game_data"
        self.catalog = GameCatalog(game_data_dir)
        self.combat_repo = CombatAssetRepository(game_data_dir)
        self.plan: list[PlannedDomainRun] = []
        self._plan_idx: int = 0
        self._completed_runs: int = 0
        self._prepared_rotation: TeamRotationConfig | None = None
        self._last_known_stamina: int | None = None

    def _read_current_stamina(self) -> tuple[int, int] | None:
        """Read live current/max stamina (e.g. 22/240) from the top-right bar (历练 / 领奖 / 结算页)."""
        if self.ctx.dry_run:
            return (240, 240)
        area = self.ctx.screen_registry.get_area("stamina_domains", "精力显示区域")
        safe = mask_uid_region(self.ctx.controller.capture())
        for rect in (area.rect, Rect(1420, 15, 1880, 110)):
            hits = self.ctx.vision.ocr_rect(safe, rect)
            joined = " ".join(t.replace(" ", "") for t, _, _ in hits)
            for m in re.finditer(r"(\d+)\s*/\s*(\d+)", joined):
                cur, cap = int(m.group(1)), int(m.group(2))
                if 0 <= cur <= 999 and 100 <= cap <= 999:
                    self._last_known_stamina = cur
                    return cur, cap
        return None

    @staticmethod
    def resolve_claim_multiplier(
        current_stamina: int | None,
        cost_1x: int,
        cost_2x: int,
        preferred_multiplier: int = 2,
        allow_stabilizer_refill: bool = False,
    ) -> int:
        """Choose 2x when stamina >= cost_2x (e.g. >=60), 1x when cost_1x <= stamina < cost_2x (30~59)."""
        if cost_2x <= cost_1x:
            return 1
        if current_stamina is None:
            return 2 if preferred_multiplier == 2 else 1
        if current_stamina >= cost_2x:
            return 2 if preferred_multiplier == 2 else 1
        if current_stamina >= cost_1x:
            return 1
        # Stamina < cost_1x: only keep 2x if stabilizer refill is enabled (+60 brings it >= 60)
        if allow_stabilizer_refill and preferred_multiplier == 2:
            return 2
        return 1

    @classmethod
    def is_safe_stabilizer_selection(cls, desc_text: str, qty_text: str = "") -> bool:
        """Strict anti-crystal guard: ONLY approve refill when description explicitly names 稳定剂 & NO crystal."""
        d = desc_text.strip()
        if not d:
            return False
        if any(bad in d for bad in cls.FORBIDDEN_CRYSTAL_KEYWORDS):
            return False
        if "稳定剂" not in d:
            return False
        if qty_text.strip():
            m = re.search(r"\d+", qty_text)
            if m and int(m.group(0)) <= 0:
                return False
        return True

    def _complete_open_stabilizer_refill_modal(self) -> bool:
        """Handle an ALREADY-OPEN 「精力补充」 modal using ONLY 稳定剂 (Triple Anti-Crystal Guard!).

        Used both from the stamina '+' button AND when clicking 「领取奖励」 in-domain pops up 精力补充.
        """
        cfg = self.ctx.profile.stamina
        if not getattr(cfg, "allow_stabilizer_refill", False):
            self.ctx.log("[体力] 🛑 弹出精力补充界面但未开启稳定剂补充，点击取消（严禁消耗反应釜晶体）")
            self.ctx.controller.click(self.REFILL_CANCEL_BTN)
            self.ctx.sleep(0.6)
            return False
        if self.ctx.dry_run:
            return True

        # Explicitly click left 稳定剂 icon (NEVER touch the right 反应釜晶体 icon!)
        self.ctx.controller.click(self.REFILL_STABILIZER_ICON)
        self.ctx.sleep(0.45)

        safe_modal = mask_uid_region(self.ctx.controller.capture())
        desc_txt = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_modal, self.REFILL_DESC_RECT))
        qty_txt = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_modal, self.REFILL_STABILIZER_QTY_RECT))

        if not self.is_safe_stabilizer_selection(desc_txt, qty_txt):
            self.ctx.log(
                f"[体力] 🛑 安全拦截：当前选中说明={desc_txt!r}、稳定剂数量={qty_txt!r}，"
                "未确认选中可用稳定剂（严禁使用反应釜晶体），取消补充！"
            )
            self.ctx.controller.click(self.REFILL_CANCEL_BTN)
            self.ctx.sleep(0.6)
            return False

        self.ctx.log(f"[体力] 已核验选中稳定剂（{desc_txt}，库存={qty_txt or '?'}），点击第 1 步确认")
        self.ctx.controller.click(self.REFILL_CONFIRM_BTN)
        self.ctx.sleep(1.0)

        # Step 2 modal (兑换次数：1 | 稳定剂 -> 精力): re-verify 稳定剂 & NO crystal before clicking step-2 确认!
        step2_img = mask_uid_region(self.ctx.controller.capture())
        step2_txt = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(step2_img, self.REFILL_STEP2_CHECK_RECT))
        if "兑换次数" in step2_txt or self.ctx.vision.find_text(step2_img, Rect(1060, 685, 1200, 755), "确认", lcs_threshold=0.6).found:
            if not self.is_safe_stabilizer_selection(step2_txt):
                self.ctx.log(
                    f"[体力] 🛑 二级确认安全拦截：弹窗内容={step2_txt!r}（严禁使用反应釜晶体），取消补充！"
                )
                self.ctx.controller.click(self.REFILL_STEP2_CANCEL_BTN)
                self.ctx.sleep(0.6)
                return False
            self.ctx.log(f"[体力] 二级弹窗核验通过（{step2_txt}），点击确认消耗 1 瓶稳定剂")
            self.ctx.controller.click(self.REFILL_STEP2_CONFIRM_BTN)
            self.ctx.sleep(1.2)

        # Dismiss any reward toast ("点击空白处关闭") or residual 精力补充 modal (use Cancel, NEVER Esc!)
        for _ in range(2):
            post_modal = mask_uid_region(self.ctx.controller.capture())
            if self.ctx.vision.find_text(post_modal, Rect(740, 820, 1180, 1020), "点击空白处关闭", lcs_threshold=0.6).found:
                self.ctx.controller.click(Point(960, 880))
                self.ctx.sleep(0.6)
                continue
            if self.ctx.vision.find_text(post_modal, Rect(440, 240, 740, 380), "精力补充", lcs_threshold=0.6).found:
                self.ctx.controller.click(self.REFILL_CANCEL_BTN)
                self.ctx.sleep(0.6)
                continue
            break

        if self._last_known_stamina is not None:
            self._last_known_stamina += 60
        return True

    def _is_refill_modal_open(self) -> bool:
        if self.ctx.dry_run:
            return False
        safe = mask_uid_region(self.ctx.controller.capture())
        hits = self.ctx.vision.ocr_rect(safe, Rect(440, 240, 840, 390))
        txt = " ".join(t for t, _, _ in hits)
        return "精力补充" in txt or "选择精力补充方式" in txt

    def _try_refill_with_stabilizer(self, needed_stamina: int) -> tuple[bool, int | None]:
        """Optionally refill stamina using ONLY 稳定剂 (Stabilizer). NEVER spends 反应釜晶体!"""
        cfg = self.ctx.profile.stamina
        if not getattr(cfg, "allow_stabilizer_refill", False):
            return False, self._last_known_stamina
        if self.ctx.dry_run:
            return True, max(needed_stamina, 60)

        before = self._read_current_stamina()
        before_cur = before[0] if before is not None else 0

        self.ctx.log("[体力] 精力不足且已开启「稳定剂补充」，打开精力补充弹窗（严格禁止消耗反应釜晶体）")
        self.ctx.click_area("stamina_domains", "精力补充加号按钮", wait_sec=1.0)

        if not self._complete_open_stabilizer_refill_modal():
            return False, before_cur

        after = self._read_current_stamina()
        after_cur = after[0] if after is not None else before_cur
        if after_cur > before_cur:
            self.ctx.log(f"[体力] ✅ 稳定剂补充成功：精力 {before_cur} → {after_cur}")
            return True, after_cur
        self.ctx.log(f"[体力] ⚠ 稳定剂补充未生效（精力仍为 {after_cur}），放弃补充")
        return False, after_cur

    @operation_node("生成体力刷本计划", is_start=True)
    def prepare_plan(self) -> NodeResult:
        cfg = self.ctx.profile.stamina
        if not cfg.enabled:
            return NodeResult.skipped("体力刷本任务未启用")
        self.plan = build_stamina_plan(cfg, self.catalog, self.combat_repo)
        if not self.plan:
            return NodeResult.skipped("当前无待执行的体力刷本目标")
        total_stamina = sum(p.total_stamina for p in self.plan)
        names = "、".join(f"{p.domain_name}×{p.runs}({p.reward_multiplier}x)" for p in self.plan)
        self.ctx.log(
            f"[体力] 模式={cfg.mode}，队列：[{names}]，预计消耗 {total_stamina} 精力，配队={cfg.team_id}"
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
    @operation_node("检查当前精力并决定是否跳过刷本")
    def check_stamina_before_farm(self) -> NodeResult:
        self.ctx.goto_screen("stamina_domains")
        self.ctx.sleep(0.6)

        first_item = self.plan[0]
        first_domain = self.catalog.get_domain(first_item.domain_id)
        min_cost = first_domain.stamina_cost_1x if first_domain else 30
        desired_cost = (
            first_domain.stamina_cost_2x
            if (first_domain and first_item.reward_multiplier == 2)
            else min_cost
        )

        stamina_info = self._read_current_stamina()
        if stamina_info is not None:
            cur_s, max_s = stamina_info
            self._last_known_stamina = cur_s
            self.ctx.log(
                f"[体力] 扫描当前精力：{cur_s}/{max_s}（首个目标最低需 {min_cost} 点，目标倍率需 {desired_cost} 点）"
            )
            if cur_s < min_cost:
                if getattr(self.ctx.profile.stamina, "allow_stabilizer_refill", False):
                    ok, new_cur = self._try_refill_with_stabilizer(desired_cost)
                    cur_s = new_cur if new_cur is not None else cur_s
                    if not ok or cur_s < min_cost:
                        self.ctx.goto_screen("main_menu")
                        return NodeResult.skipped(
                            f"当前精力 {cur_s}/{max_s} 不足（最低需 {min_cost} 点）且无可用稳定剂，跳过体力刷本"
                        )
                else:
                    self.ctx.log(
                        f"[体力] 当前精力 {cur_s}/{max_s} 不足（最低需 {min_cost} 点），且未开启稳定剂补充，跳过刷本"
                    )
                    self.ctx.goto_screen("main_menu")
                    return NodeResult.skipped(
                        f"当前精力 {cur_s}/{max_s} 不足（最低需 {min_cost} 点），跳过体力刷本任务"
                    )
        return NodeResult.ok(current_stamina=self._last_known_stamina)

    @node_from("检查当前精力并决定是否跳过刷本")
    @operation_node("战前识别当前出战配队并准备排轴")
    def prepare_combat_squad(self) -> NodeResult:
        cfg = self.ctx.profile.stamina
        if cfg.team_id == "auto":
            members = self.ctx.detected_squad
            if not members:
                members = detect_live_squad(self.ctx, self.combat_repo)
                self.ctx.detected_squad = members
            self._prepared_rotation = synthesize_team_rotation(members, self.combat_repo)
            self.ctx.log(f"[体力] 战前已备好自动排轴：{self._prepared_rotation.name}")
        else:
            self._prepared_rotation = self.combat_repo.get_team(cfg.team_id)
        return NodeResult.ok(team_name=self._prepared_rotation.name)

    @node_from("战前识别当前出战配队并准备排轴")
    @operation_node("进入待办事项·历练界面")
    def open_domains(self) -> NodeResult:
        self.ctx.goto_screen("stamina_domains")
        return NodeResult.ok()

    def _click_domain_go_button(self, domain: DomainEntry, mode: str) -> bool:
        """Locate the exact requested domain card (never blind row-1!) and click its 前往 button."""
        if self.ctx.dry_run:
            if domain.category_tab_area and mode == "custom":
                self.ctx.click_area("stamina_domains", domain.category_tab_area, wait_sec=0.4)
            self.ctx.click_area("stamina_domains", "培养目标首个前往按钮", wait_sec=0.6)
            return True

        list_area = self.ctx.screen_registry.get_area("stamina_domains", "副本卡片列表区")

        # 1. In character_growth mode, try matching the exact domain name inside 培养目标 first
        if mode == "character_growth":
            self.ctx.click_area("stamina_domains", "培养目标分类", wait_sec=0.9)
            if self._find_and_click_go_in_current_list(domain.screen_tab_text, list_area.rect, "vertical"):
                return True
            self.ctx.log(
                f"[体力] 培养目标页未直接显示「{domain.screen_tab_text}」，自动切换至分类「{domain.category_group}」查找"
            )

        # 2. Switch to the domain's exact category tab (e.g. 日常筹备 for 实战锻炼 / 动机分析 / 资金筹集)
        if domain.category_tab_area:
            self.ctx.click_area("stamina_domains", domain.category_tab_area, wait_sec=0.9)
        return self._find_and_click_go_in_current_list(
            domain.screen_tab_text, list_area.rect, domain.scroll_axis
        )

    def _find_and_click_go_in_current_list(
        self,
        target_text: str,
        list_rect: Rect,
        scroll_axis: str = "none",
    ) -> bool:
        """Find target_text inside list_rect and click its paired 前往 button."""
        max_scrolls = 0 if scroll_axis == "none" else (5 if scroll_axis == "horizontal" else 3)
        for attempt in range(max_scrolls + 1):
            frame = mask_uid_region(self.ctx.controller.capture())
            hits = self.ctx.vision.ocr_rect(frame, list_rect)

            title_rect: Rect | None = None
            for txt, _conf, rect in hits:
                if target_text in txt or txt in target_text and len(txt) >= 3:
                    title_rect = rect
                    break

            if title_rect is not None:
                # Look for the nearest "前往" button aligned with this domain card
                go_candidates = [
                    r for t, _c, r in hits if "前往" in t
                ]
                chosen_go: Point | None = None
                if scroll_axis == "horizontal":
                    # Horizontal cards: 前往 sits below the card title around same x column
                    col_matches = [
                        r for r in go_candidates
                        if abs(r.center.x - title_rect.center.x) <= 180 and r.center.y >= title_rect.y1
                    ]
                    if col_matches:
                        chosen_go = min(col_matches, key=lambda r: abs(r.center.x - title_rect.center.x)).center
                    else:
                        chosen_go = Point(min(1650, title_rect.x1 + 95), 838)
                else:
                    # Row cards (培养目标 / 日常筹备 / 潜质探索 / 手法积累 / 重案回顾):
                    # Try same-row 前往 (培养目标) first, then below-title 前往 (grid cards)
                    same_row = [
                        r for r in go_candidates
                        if abs(r.center.y - title_rect.center.y) <= 60 and r.center.x >= title_rect.x1
                    ]
                    if same_row:
                        chosen_go = min(same_row, key=lambda r: abs(r.center.y - title_rect.center.y)).center
                    else:
                        below_same_col = [
                            r for r in go_candidates
                            if 0 <= (r.center.y - title_rect.y2) <= 240
                            and abs(r.center.x - title_rect.center.x) <= 220
                        ]
                        if below_same_col:
                            chosen_go = min(
                                below_same_col,
                                key=lambda r: abs(r.center.x - title_rect.center.x) + (r.center.y - title_rect.y2),
                            ).center
                        else:
                            chosen_go = Point(min(1650, title_rect.center.x + 20), min(1000, title_rect.y2 + 115))

                self.ctx.log(f"[体力] 已定位副本「{target_text}」→ 点击前往 ({chosen_go.x}, {chosen_go.y})")
                self.ctx.controller.click(chosen_go)
                self.ctx.sleep(1.5)
                return True

            if attempt < max_scrolls:
                ticks = 10 if scroll_axis == "horizontal" else 4
                for _ in range(ticks):
                    self.ctx.controller.mouse_wheel(-360, pt=Point(1100, 560))
                    self.ctx.sleep(0.05)
                self.ctx.sleep(0.45)
        return False

    @node_from("进入待办事项·历练界面")
    @node_from("执行单个目标刷本", status="next_target")
    @operation_node("执行单个目标刷本")
    def run_next_target(self) -> NodeResult:
        if self._plan_idx >= len(self.plan):
            return NodeResult.ok("all_done", completed_runs=self._completed_runs)

        item = self.plan[self._plan_idx]
        self._plan_idx += 1
        cfg = self.ctx.profile.stamina
        allow_refill = getattr(cfg, "allow_stabilizer_refill", False)
        domain = self.catalog.get_domain(item.domain_id)
        if domain is None:
            self.ctx.log(f"[体力] 未知副本 ID：{item.domain_id}，跳过")
            return NodeResult.ok(
                "next_target" if self._plan_idx < len(self.plan) else "all_done",
                completed_runs=self._completed_runs,
            )

        # Re-check current stamina before entering this domain (may have been spent by an earlier target)
        st_check = self._read_current_stamina()
        if st_check is not None:
            cur_s, max_s = st_check
            self._last_known_stamina = cur_s
            if cur_s < domain.stamina_cost_1x:
                if allow_refill:
                    ok_ref, new_cur = self._try_refill_with_stabilizer(domain.stamina_cost_1x)
                    cur_s = new_cur if new_cur is not None else cur_s
                    if not ok_ref or cur_s < domain.stamina_cost_1x:
                        self.ctx.log(f"[体力] 当前精力 {cur_s}/{max_s} 不足，结束后续刷本")
                        return NodeResult.ok("all_done", completed_runs=self._completed_runs)
                else:
                    self.ctx.log(
                        f"[体力] 刷本前检测到当前精力 {cur_s}/{max_s} 不足（最低需 {domain.stamina_cost_1x}），结束刷本任务"
                    )
                    return NodeResult.ok("all_done", completed_runs=self._completed_runs)

        init_mult = self.resolve_claim_multiplier(
            self._last_known_stamina,
            domain.stamina_cost_1x,
            domain.stamina_cost_2x,
            item.reward_multiplier,
            allow_stabilizer_refill=allow_refill,
        )
        init_label = "双倍领取" if init_mult == 2 else "单倍领取"
        self.ctx.log(
            f"[体力] 开始刷取：{item.domain_name} ×{item.runs} 次"
            f"（当前精力≈{self._last_known_stamina} → 预计{init_label} | 原因：{item.reason}）"
        )

        if not self._click_domain_go_button(domain, cfg.mode):
            self.ctx.log(f"[体力] 未找到副本「{domain.screen_tab_text}」的前往按钮，跳过本目标")
            return NodeResult.ok(
                "next_target" if self._plan_idx < len(self.plan) else "all_done",
                completed_runs=self._completed_runs,
            )

        if not self.ctx.dry_run:
            # 1. Click 快速移动 on map sidebar -> wait teleport -> verify 进入历练 screen actually opens!
            self.ctx.click_area("stamina_domains", "大地图快速移动按钮", wait_sec=5.5)
            enter_btn_area = self.ctx.screen_registry.get_area("stamina_domains", "进入历练按钮")
            entered_prep = False
            for attempt in range(4):
                if self.ctx.should_stop():
                    break
                if attempt > 0:
                    self.ctx.controller.key_press("w", hold_sec=0.35)
                else:
                    self.ctx.controller.key_press("w", hold_sec=0.28)
                self.ctx.sleep(0.25)
                self.ctx.controller.key_press("f", hold_sec=0.08)
                self.ctx.sleep(1.5)
                chk = mask_uid_region(self.ctx.controller.capture())
                if self.ctx.vision.find_text(chk, enter_btn_area.rect, "进入历练", lcs_threshold=0.5).found:
                    entered_prep = True
                    break
            if not entered_prep:
                self.ctx.log("[体力] ⚠ 未能打开「进入历练」确认页，补点进入历练区域尝试进入")
            self.ctx.click_area("stamina_domains", "进入历练按钮", wait_sec=4.0)

        self.ctx.current_screen = "battle"
        battle_op = AutoBattleOperator(
            self.ctx,
            self.combat_repo,
            team_id=cfg.team_id,
            team_override=self._prepared_rotation,
        )

        for run_no in range(1, item.runs + 1):
            if self.ctx.should_stop():
                break
            self.ctx.log(f"[体力] 第 {run_no}/{item.runs} 轮战斗开始（排轴：{battle_op.team.name}）")
            if self.ctx.dry_run:
                summary = battle_op.simulate(max_seconds=6.0)
                self.ctx.log(
                    f"[体力][Dry-Run] 仿真完成：{summary.total_inputs} 次输入，{summary.loops_completed} 轮循环"
                )
                self.ctx.click_area("battle", "领奖交互提示", wait_sec=0.5)
                opened = True
            else:
                combat_t0 = time.perf_counter()
                last_check = [combat_t0]
                victory_streak = [0]

                def _is_victory(
                    t0: float = combat_t0,
                    lc: list[float] = last_check,
                    vs: list[int] = victory_streak,
                ) -> bool:
                    now = time.perf_counter()
                    # Never declare victory during the first 8s while entering the domain / spawning enemies
                    if now - t0 < 8.0 or now - lc[0] < 2.5:
                        return False
                    lc[0] = now
                    safe_frame = mask_uid_region(self.ctx.controller.capture())
                    # Zero-false-positive check: bottom-right exploration HUD (召唤马匹 / 功能轮盘 / 抓取 / 观察)
                    # ONLY reappears when open-world domain combat is 100% finished!
                    rh_hits = self.ctx.vision.ocr_rect(safe_frame, Rect(1700, 750, 1915, 1065))
                    rh_txt = " ".join(t for t, _, _ in rh_hits)
                    if any(k in rh_txt for k in ("召唤马匹", "功能轮盘", "抓取", "观察")):
                        vs[0] += 1
                        return vs[0] >= 2
                    vs[0] = 0
                    return False

                with self.ctx.controller.foreground_scope():
                    battle_op.run_live(
                        max_seconds=160.0,
                        is_victory_fn=_is_victory,
                        vision_interval_sec=0.28,
                    )
                    self.ctx.sleep(1.8)
                    opened = self._approach_and_open_reward_beacon()
                    if not opened:
                        self.ctx.log("[体力] ⚠ 首次靠近信标未打开领奖弹窗，后退微调后重试")
                        self.ctx.controller.key_press("s", hold_sec=0.45)
                        self.ctx.sleep(0.3)
                        opened = self._approach_and_open_reward_beacon()

            if not opened and not self.ctx.dry_run:
                self.ctx.log("[体力] ❌ 未能打开单/双倍领奖弹窗，跳过本轮领奖避免误点")
                self.ctx.current_screen = "world"
                break

            # Refresh live stamina right before claiming reward to pick 2x (>=60) vs 1x (30~59) accurately
            pre_claim_st = self._read_current_stamina()
            if pre_claim_st is not None:
                self._last_known_stamina = pre_claim_st[0]
            cur_before_claim = self._last_known_stamina
            eff_mult = self.resolve_claim_multiplier(
                cur_before_claim,
                domain.stamina_cost_1x,
                domain.stamina_cost_2x,
                item.reward_multiplier,
                allow_stabilizer_refill=allow_refill,
            )
            eff_claim_area = "双倍领奖按钮" if eff_mult == 2 else "单倍领奖按钮"
            eff_mult_label = "双倍领取" if eff_mult == 2 else "单倍领取"
            self.ctx.log(
                f"[体力] 战后领奖前精力={cur_before_claim}（单倍={domain.stamina_cost_1x} / 双倍={domain.stamina_cost_2x}）"
                f"→ 选择 {eff_mult_label}"
            )

            claimed_ok, actual_mult = self._claim_reward_and_verify(
                eff_mult, eff_claim_area, eff_mult_label, domain
            )
            rem_stamina = self._last_known_stamina
            if claimed_ok:
                self._completed_runs += 1
                spent = domain.stamina_cost_2x if actual_mult == 2 else domain.stamina_cost_1x
                if self._last_known_stamina is not None:
                    self._last_known_stamina = max(0, self._last_known_stamina - spent)
                # Refresh remaining stamina from settlement screen HUD if visible
                live_rem = self._read_current_stamina()
                if live_rem is not None:
                    self._last_known_stamina = live_rem[0]
                rem_stamina = self._last_known_stamina
                self.ctx.log(f"[体力] 本轮领奖完成（实际 {actual_mult}x，战后剩余精力={rem_stamina}）")

            if claimed_ok:
                need_min = domain.stamina_cost_1x
                stamina_exhausted = (
                    not self.ctx.dry_run
                    and rem_stamina is not None
                    and rem_stamina < need_min
                    and not allow_refill
                )

                # If stamina < required minimum and stabilizer refill is OFF -> exit domain & finish immediately!
                if stamina_exhausted:
                    self.ctx.log(
                        f"[体力] 战后剩余精力 {rem_stamina} 不足（需至少 {need_min} 点）且未开启稳定剂补充，"
                        "点击「退出历练」结束刷本任务"
                    )
                    self.ctx.click_area("stamina_domains", "退出副本按钮", wait_sec=2.5)
                    self.ctx.current_screen = "world"
                    return NodeResult.ok("all_done", completed_runs=self._completed_runs)

                if run_no < item.runs:
                    # Click 再来一次; if low-stamina warning pops up: confirm when stabilizer ON, cancel+exit when OFF!
                    self.ctx.click_area("stamina_domains", "再次挑战按钮", wait_sec=1.3)
                    if not self.ctx.dry_run:
                        popup_frame = mask_uid_region(self.ctx.controller.capture())
                        pop_hits = self.ctx.vision.ocr_rect(popup_frame, Rect(460, 260, 1460, 840))
                        pop_txt = " ".join(t for t, _, _ in pop_hits)
                        if any(k in pop_txt for k in ("精力不足", "体力不足", "不足以领取")):
                            if allow_refill:
                                confirm_hit = self.ctx.vision.find_text(
                                    popup_frame, Rect(950, 560, 1340, 830), "确认", lcs_threshold=0.6
                                )
                                self.ctx.log("[体力] 检测到「精力不足」继续挑战提示，已开启稳定剂补充 → 点击确认进入战斗")
                                if confirm_hit.found and confirm_hit.center:
                                    self.ctx.controller.click(confirm_hit.center)
                                else:
                                    self.ctx.controller.click(Point(1132, 719))
                                self.ctx.sleep(2.6)
                            else:
                                cancel_hit = self.ctx.vision.find_text(
                                    popup_frame, Rect(600, 560, 960, 830), "取消", lcs_threshold=0.6
                                )
                                self.ctx.log("[体力] 检测到「精力不足」提示且未开启稳定剂补充 → 取消并退出历练")
                                if cancel_hit.found and cancel_hit.center:
                                    self.ctx.controller.click(cancel_hit.center)
                                else:
                                    self.ctx.controller.click(Point(789, 719))
                                self.ctx.sleep(0.9)
                                self.ctx.click_area("stamina_domains", "退出副本按钮", wait_sec=2.5)
                                self.ctx.current_screen = "world"
                                return NodeResult.ok("all_done", completed_runs=self._completed_runs)
                        else:
                            self.ctx.sleep(2.2)
                else:
                    self.ctx.click_area("stamina_domains", "退出副本按钮", wait_sec=2.5)
                    self.ctx.current_screen = "world"
            else:
                self.ctx.current_screen = "world"
                break

        if self._plan_idx < len(self.plan):
            next_item = self.plan[self._plan_idx]
            next_domain = self.catalog.get_domain(next_item.domain_id)
            next_min = next_domain.stamina_cost_1x if next_domain else 30
            if (
                not self.ctx.dry_run
                and not allow_refill
                and self._last_known_stamina is not None
                and self._last_known_stamina < next_min
            ):
                self.ctx.log(
                    f"[体力] 当前剩余精力 {self._last_known_stamina} 不足下一目标需求 ({next_min})，直接结束刷本"
                )
                return NodeResult.ok("all_done", completed_runs=self._completed_runs)
            self.ctx.goto_screen("stamina_domains")
            return NodeResult.ok("next_target", completed_runs=self._completed_runs)
        return NodeResult.ok("all_done", completed_runs=self._completed_runs)

    def _is_reward_modal_open(self) -> bool:
        """Verify the 领取奖励 (消耗x30 / 消耗x60 / 放弃奖励) popup is genuinely open."""
        if self.ctx.dry_run:
            return True
        safe = mask_uid_region(self.ctx.controller.capture())
        hits = self.ctx.vision.ocr_rect(safe, Rect(440, 250, 1280, 810))
        txt = " ".join(t for t, _, _ in hits)
        return any(k in txt for k in ("消耗x30", "消耗x60", "获取奖励", "获取2倍", "放弃奖励"))

    def _is_settlement_screen_open(self) -> bool:
        """Verify 历练成功 / 退出历练 / 再来一次 settlement screen appeared after claiming."""
        if self.ctx.dry_run:
            return True
        safe = mask_uid_region(self.ctx.controller.capture())
        hits_top = self.ctx.vision.ocr_rect(safe, Rect(800, 180, 1120, 310))
        hits_bot = self.ctx.vision.ocr_rect(safe, Rect(580, 940, 1340, 1040))
        txt = " ".join(t for t, _, _ in (*hits_top, *hits_bot))
        return any(k in txt for k in ("历练成功", "退出历练", "再来一次"))

    def _claim_reward_and_verify(
        self,
        multiplier: int,
        claim_area: str,
        mult_label: str,
        domain: DomainEntry | None = None,
    ) -> tuple[bool, int]:
        """Claim 1x/2x reward; if 精力补充 pops up in-domain & stabilizer refill is enabled, safely refill & re-claim."""
        self.ctx.log(f"[体力] 自动领取奖励：{mult_label}")
        self.ctx.click_area("stamina_domains", claim_area, wait_sec=0.55)
        self.ctx.click_area("stamina_domains", "确认领取奖励按钮", wait_sec=1.6)
        if self.ctx.dry_run:
            return True, multiplier

        # Handle in-domain 「精力补充」 modal if stamina was insufficient for the selected 1x/2x claim!
        if self._is_refill_modal_open():
            if getattr(self.ctx.profile.stamina, "allow_stabilizer_refill", False):
                self.ctx.log("[体力] 领奖时弹出「精力补充」界面，执行稳定剂安全补充（严禁反应釜晶体）")
                if self._complete_open_stabilizer_refill_modal():
                    self.ctx.sleep(0.8)
                    # Re-click reward claim now that stamina is refilled!
                    if self._is_reward_modal_open():
                        self.ctx.click_area("stamina_domains", claim_area, wait_sec=0.45)
                        self.ctx.click_area("stamina_domains", "确认领取奖励按钮", wait_sec=2.0)
                else:
                    self.ctx.log("[体力] 稳定剂不可用，放弃本轮领奖")
                    return False, multiplier
            else:
                # Stabilizer refill is OFF: cancel refill modal immediately (NEVER touch crystal!)
                self.ctx.log("[体力] 领奖时弹出「精力补充」且未开启稳定剂补充，取消弹窗")
                self.ctx.controller.click(self.REFILL_CANCEL_BTN)
                self.ctx.sleep(0.7)

        if self._is_settlement_screen_open():
            self.ctx.log(f"[体力] ✅ 已核验成功领取奖励（{mult_label}，历练成功界面已弹出）")
            return True, multiplier

        # Dismiss any celebratory overlay (e.g. 声望等级提升 / 点击空白处关闭) that may cover 历练成功
        if not self._is_reward_modal_open():
            self.ctx.controller.click(Point(960, 880))
            self.ctx.sleep(0.9)
            if self._is_settlement_screen_open():
                self.ctx.log(f"[体力] ✅ 已关闭升级提示并核验成功领取奖励（{mult_label}）")
                return True, multiplier

        # If 2x failed (e.g. stamina between 30 and 59 with stabilizer OFF), gracefully fall back to 1x
        if multiplier == 2 and self._is_reward_modal_open():
            self.ctx.log("[体力] 双倍领取未生效（可能精力不足 60），尝试自动降级为单倍领取")
            self.ctx.click_area("stamina_domains", "单倍领奖按钮", wait_sec=0.55)
            self.ctx.click_area("stamina_domains", "确认领取奖励按钮", wait_sec=1.8)
            if self._is_refill_modal_open():
                if getattr(self.ctx.profile.stamina, "allow_stabilizer_refill", False):
                    if self._complete_open_stabilizer_refill_modal() and self._is_reward_modal_open():
                        self.ctx.click_area("stamina_domains", "单倍领奖按钮", wait_sec=0.45)
                        self.ctx.click_area("stamina_domains", "确认领取奖励按钮", wait_sec=2.0)
                else:
                    self.ctx.controller.click(self.REFILL_CANCEL_BTN)
                    self.ctx.sleep(0.6)
            if self._is_settlement_screen_open():
                self.ctx.log("[体力] ✅ 已降级并成功领取单倍奖励")
                return True, 1

        self.ctx.log("[体力] ⚠ 未检测到「历练成功」结算界面，领奖可能未成功")
        return False, multiplier

    def _try_press_f_and_verify_modal(self) -> bool:
        """Press F and confirm the 领取奖励 modal actually opens (retrying with small backstep if overshot)."""
        self.ctx.controller.key_press("f", hold_sec=0.12)
        self.ctx.sleep(1.3)
        if self._is_reward_modal_open():
            return True
        # Retry F once in case of brief input drop during movement deceleration
        self.ctx.controller.key_press("f", hold_sec=0.12)
        self.ctx.sleep(1.2)
        if self._is_reward_modal_open():
            return True
        # If we stepped slightly past the interact radius, step back gently and press F
        self.ctx.controller.key_press("s", hold_sec=0.28)
        self.ctx.sleep(0.25)
        self.ctx.controller.key_press("f", hold_sec=0.12)
        self.ctx.sleep(1.3)
        return self._is_reward_modal_open()

    def _find_reward_beacon_center(self, safe_img: np.ndarray) -> tuple[Point | None, float]:
        """Locate the post-battle reward beacon universally (scales template OR glowing cyan-white ∞ beacon)."""
        search_roi = Rect(60, 80, 1860, 720)
        tmpl = self.ctx.vision.match_template(
            safe_img, "reward_beacon_scales.png", rect=search_roi, threshold=0.72
        )
        if tmpl.found and tmpl.center is not None:
            return tmpl.center, tmpl.score

        # Universal HSV detector for the glowing blue-lavender/white ∞ reward beacon across ALL 26 domains
        sub = safe_img[150:660, 120:1800]
        if sub.size == 0:
            return None, 0.0
        hsv = cv2.cvtColor(sub, cv2.COLOR_BGR2HSV)
        # Distinct bright cyan-violet / periwinkle glow of the floating infinity ribbon & pillar
        glow = cv2.inRange(hsv, np.array([98, 55, 185]), np.array([142, 235, 255]))
        kernel = np.ones((7, 7), np.uint8)
        glow = cv2.morphologyEx(glow, cv2.MORPH_CLOSE, kernel)
        num_labels, _labels, stats, centroids = cv2.connectedComponentsWithStats(glow)
        best_pt: Point | None = None
        best_area = 0
        for idx in range(1, num_labels):
            area = int(stats[idx, cv2.CC_STAT_AREA])
            w = int(stats[idx, cv2.CC_STAT_WIDTH])
            h = int(stats[idx, cv2.CC_STAT_HEIGHT])
            if 180 <= area <= 45000 and 18 <= w <= 420 and 18 <= h <= 360:
                if area > best_area:
                    best_area = area
                    cx = int(centroids[idx][0]) + 120
                    cy = int(centroids[idx][1]) + 150
                    best_pt = Point(cx, cy)
        if best_pt is not None:
            return best_pt, min(0.95, 0.65 + best_area / 20000.0)
        return None, 0.0

    def _approach_and_open_reward_beacon(self) -> bool:
        """BetterGI-style 3-stage homing:
        1) Rotate camera IN PLACE (360°) to locate & roughly face the reward beacon.
        2) Strafe left/right (A/D) to physically align the beacon to dead-center.
        3) Walk straight forward (W), press F, and verify the reward modal opens.
        """
        prompt_area = self.ctx.screen_registry.get_area("battle", "领奖交互提示")

        def _has_prompt(safe_img) -> bool:
            hits = self.ctx.vision.ocr_rect(safe_img, prompt_area.rect)
            txt = " ".join(t for t, _, _ in hits)
            return any(k in txt for k in ("领取", "奖励"))

        def _center_camera_in_place(tol_px: int = 95, max_turns: int = 5) -> tuple[Point | None, float]:
            """Rotate camera IN PLACE (fast HSV only, zero OCR!) to face the beacon."""
            last_pt: Point | None = None
            last_score = 0.0
            for _ in range(max_turns):
                if self.ctx.should_stop():
                    return None, 0.0
                safe_img = mask_uid_region(self.ctx.controller.capture())
                b_pt, b_score = self._find_reward_beacon_center(safe_img)
                if b_pt is None:
                    return last_pt, last_score
                last_pt, last_score = b_pt, b_score
                err_x = b_pt.x - 960
                if abs(err_x) <= tol_px:
                    return b_pt, b_score
                turn_dx = max(-1500, min(1500, int(err_x * 2.6)))
                self.ctx.controller.move_mouse_relative(dx=turn_dx, dy=0, steps=6)
                self.ctx.sleep(0.14)
            return last_pt, last_score

        def _strafe_center_beacon(tol_px: int = 60, max_steps: int = 3) -> tuple[Point | None, float]:
            """BetterGI-style lateral A/D alignment (fast HSV, zero OCR!), falling back to 1 camera nudge if needed."""
            last_pt: Point | None = None
            last_score = 0.0
            prev_abs_err: int | None = None
            for _ in range(max_steps):
                if self.ctx.should_stop():
                    return None, 0.0
                safe_img = mask_uid_region(self.ctx.controller.capture())
                b_pt, b_score = self._find_reward_beacon_center(safe_img)
                if b_pt is None:
                    return last_pt, last_score
                last_pt, last_score = b_pt, b_score
                err_x = b_pt.x - 960
                if abs(err_x) <= tol_px:
                    return b_pt, b_score
                if abs(err_x) > 220 or (prev_abs_err is not None and abs(err_x) >= prev_abs_err - 10):
                    # Camera finish if target is too far off or strafe saturated
                    return _center_camera_in_place(tol_px=65, max_turns=3)
                prev_abs_err = abs(err_x)
                strafe_key = "d" if err_x > 0 else "a"
                hold = max(0.18, min(0.36, abs(err_x) / 520.0))
                self.ctx.controller.key_press(strafe_key, hold_sec=hold)
                self.ctx.sleep(0.14)
            return last_pt, last_score

        def _scan_360_in_place() -> tuple[Point | None, float, bool]:
            """Pure in-place 360° camera sweep (ZERO movement) -> camera face -> A/D strafe center."""
            for sweep in range(11):
                if self.ctx.should_stop():
                    return None, 0.0, False
                safe_img = mask_uid_region(self.ctx.controller.capture())
                b_pt, b_score = self._find_reward_beacon_center(safe_img)
                if b_pt is not None:
                    self.ctx.log(
                        f"[体力] 原地旋转第 {sweep} 步锁定领奖信标 (x={b_pt.x}, y={b_pt.y}, score={b_score:.2f})"
                    )
                    pt1, sc1 = _center_camera_in_place(tol_px=100, max_turns=5)
                    if pt1 is None:
                        return None, 0.0, False
                    pt2, sc2 = _strafe_center_beacon(tol_px=60, max_steps=3)
                    return (pt2 or pt1), (sc2 or sc1), False
                if sweep == 0 and _has_prompt(safe_img):
                    return Point(960, 540), 1.0, True
                if sweep < 10:
                    self.ctx.controller.move_mouse_relative(dx=1850, dy=0, steps=10)
                    self.ctx.sleep(0.20)
            return None, 0.0, False

        if self._is_reward_modal_open():
            return True

        # Stage 1 & 2: Rotate IN PLACE -> A/D lateral alignment onto beacon centerline
        b_pt, b_score, at_prompt = _scan_360_in_place()
        if at_prompt:
            self.ctx.log("[体力] 领奖信标已在身前，按 F 打开单/双倍领奖面板")
            if self._try_press_f_and_verify_modal():
                return True
        if b_pt is None:
            self.ctx.controller.move_mouse_relative(dx=0, dy=180, steps=5)
            self.ctx.sleep(0.18)
            b_pt, b_score, at_prompt = _scan_360_in_place()
            if at_prompt and self._try_press_f_and_verify_modal():
                return True

        if b_pt is None:
            self.ctx.log("[体力] ⚠ 原地 360° 未锁定领奖信标，尝试原地按 F")
            return self._try_press_f_and_verify_modal()

        self.ctx.log(f"[体力] 已通过镜头+左右平移对齐领奖信标正中 (x={b_pt.x}, y={b_pt.y})，开始直走靠近")

        # Stage 3: Walk strictly straight (W); check F prompt right after centering & shorten stride near beacon
        walked_steps = 0
        rescan_budget = 2
        for _step in range(22):
            if self.ctx.should_stop():
                return False
            safe = mask_uid_region(self.ctx.controller.capture())
            if _has_prompt(safe):
                self.ctx.log("[体力] 检测到「领取奖励」提示，停止前进并按 F 打开领奖面板")
                if self._try_press_f_and_verify_modal():
                    return True

            cur_pt, _cur_score = self._find_reward_beacon_center(safe)
            if cur_pt is not None:
                err_x = cur_pt.x - 960
                if abs(err_x) > 85:
                    _strafe_center_beacon(tol_px=60, max_steps=2)
                    # Re-check F prompt immediately after strafing before taking any W step
                    if _has_prompt(mask_uid_region(self.ctx.controller.capture())):
                        self.ctx.log("[体力] 平移对齐后检测到「领取奖励」提示，立即按 F 打开领奖面板")
                        if self._try_press_f_and_verify_modal():
                            return True
                if cur_pt.y < 260:
                    step_hold = 0.38
                elif cur_pt.y < 340:
                    step_hold = 0.22
                else:
                    step_hold = 0.14
                self.ctx.controller.key_press("w", hold_sec=step_hold)
                walked_steps += 1
                self.ctx.sleep(0.06)
                continue

            if walked_steps >= 2:
                if self._try_press_f_and_verify_modal():
                    return True
            if rescan_budget > 0:
                rescan_budget -= 1
                self.ctx.log("[体力] 信标离开视野，停步并原地重新扫描对齐")
                re_pt, _re_sc, re_prompt = _scan_360_in_place()
                if re_prompt and self._try_press_f_and_verify_modal():
                    return True
                if re_pt is not None:
                    continue
            break

        return self._try_press_f_and_verify_modal()

    @node_from("执行单个目标刷本", status="all_done")
    @operation_node("返回主菜单")
    def finish(self) -> NodeResult:
        self.ctx.goto_screen("main_menu")
        return NodeResult.ok(f"体力刷本完成，共完成 {self._completed_runs} 轮", completed_runs=self._completed_runs)
