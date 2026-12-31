"""Task: Claim daily Agenda (待办事项·城中漫游), Mail (邮件), and Battle Pass (侦探行令)."""

from __future__ import annotations

from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.core.resolution import Point, Rect
from sp_assistant.core.vision import mask_uid_region
from sp_assistant.game.daily_planner import claim_agenda_milestone_chests


class DailyClaimsTask(Operation):
    TASK_ID = "daily_claims"
    TASK_NAME = "领取活跃度 / 邮件 / 大月卡"

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME)
        self._claimed: list[str] = []

    def _is_on_bp_tasks_tab(self) -> bool:
        frame = mask_uid_region(self.ctx.controller.capture())
        return (
            self.ctx.vision.find_text(frame, Rect(90, 380, 320, 740), "当日纪事", lcs_threshold=0.6).found
            or self.ctx.vision.find_text(frame, Rect(90, 380, 320, 740), "本周纪事", lcs_threshold=0.6).found
        )

    def _switch_bp_tab(self, area_name: str, expect_tasks_tab: bool) -> bool:
        """Switch Battle Pass between 行录 (rewards) and 纪事 (tasks) with closed-loop verification."""
        if self.ctx.dry_run:
            self.ctx.click_area("battle_pass", area_name, wait_sec=0.9)
            return True
        area = self.ctx.screen_registry.get_area("battle_pass", area_name)
        for attempt in range(1, 4):
            if self.ctx.should_stop():
                return False
            if self._is_on_bp_tasks_tab() == expect_tasks_tab:
                return True
            use_bg = bool(getattr(self.ctx.controller, "use_background_messages", False))
            if attempt == 1 and not use_bg and area.key_shortcut:
                self.ctx.controller.key_press(area.key_shortcut)
            elif attempt <= 2:
                self.ctx.controller.click_rect(area.rect)
            else:
                with self.ctx.controller.foreground_scope():
                    if area.key_shortcut:
                        self.ctx.controller.key_press(area.key_shortcut)
                    else:
                        self.ctx.controller.click_rect(area.rect)
            self.ctx.sleep(0.9)
            if self._is_on_bp_tasks_tab() == expect_tasks_tab:
                return True
            self.ctx.log(f"[日常领取] 侦探行令切换「{area_name}」未生效，重试 ({attempt}/3)...")
        return self._is_on_bp_tasks_tab() == expect_tasks_tab

    def _click_claim_button_if_visible(self, screen_key: str, area_name: str, keywords: tuple[str, ...]) -> bool:
        """Locate claim button dynamically via OCR (fallback to calibrated rect) and dismiss reward modal."""
        if self.ctx.dry_run:
            self.ctx.click_area(screen_key, area_name, wait_sec=0.6)
            self.ctx.click_area(screen_key, "空白处关闭弹窗", wait_sec=0.35)
            return True
        area = self.ctx.screen_registry.get_area(screen_key, area_name)
        frame = mask_uid_region(self.ctx.controller.capture())
        search_roi = Rect(
            max(0, area.rect.x1 - 60),
            max(0, area.rect.y1 - 40),
            min(1920, area.rect.x2 + 60),
            min(1080, area.rect.y2 + 40),
        )
        clicked = False
        for kw in keywords:
            hit = self.ctx.vision.find_text(frame, search_roi, kw, lcs_threshold=0.6)
            if hit.found and hit.center is not None:
                self.ctx.controller.click(hit.center)
                clicked = True
                break
        if not clicked:
            self.ctx.controller.click_rect(area.rect)
        self.ctx.sleep(0.75)
        # Dismiss reward toast if present
        post = mask_uid_region(self.ctx.controller.capture())
        if self.ctx.vision.find_text(post, Rect(680, 820, 1240, 1020), "点击空白处关闭", lcs_threshold=0.55).found:
            self.ctx.click_area(screen_key, "空白处关闭弹窗", wait_sec=0.4)
        return clicked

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
                # Click all 5 vertical milestone gift boxes (100 -> 20) at calibrated left icon coordinates
                claim_agenda_milestone_chests(self.ctx)
            self._claimed.append("agenda_daily")
        return NodeResult.ok()

    @node_from("领取城中漫游活跃度")
    @operation_node("领取全部邮件")
    def claim_mail(self) -> NodeResult:
        cfg = self.ctx.profile.daily_claims
        if cfg.claim_mail:
            self.ctx.goto_screen("mail")
            self.ctx.log("[日常领取] 点击「领取全部」一键领取邮件附件")
            self._click_claim_button_if_visible("mail", "一键领取全部邮件", ("领取全部", "一键领取"))
            self._claimed.append("mail")
        return NodeResult.ok()

    @node_from("领取全部邮件")
    @operation_node("领取侦探行令（大月卡）经验与奖励")
    def claim_battle_pass(self) -> NodeResult:
        cfg = self.ctx.profile.daily_claims
        if cfg.claim_battle_pass:
            self.ctx.goto_screen("battle_pass")
            self.ctx.log("[日常领取] 侦探行令：切至「纪事」任务页一键收取经验（含校验重试）")
            if self._switch_bp_tab("切换纪事任务页快捷键", expect_tasks_tab=True):
                for tab in ("当日纪事页签", "本周纪事页签", "本期纪事页签"):
                    self.ctx.click_area("battle_pass", tab, wait_sec=0.45)
                    self._click_claim_button_if_visible("battle_pass", "一键收取按钮", ("一键收取", "领取"))
            self.ctx.log("[日常领取] 侦探行令：切回「行录」奖励页一键收取等级奖励（含校验重试）")
            if self._switch_bp_tab("切换行录奖励页快捷键", expect_tasks_tab=False):
                self._click_claim_button_if_visible("battle_pass", "一键收取按钮", ("一键收取", "一键领取", "领取"))
            self._claimed.append("battle_pass")
        return NodeResult.ok()

    @node_from("领取侦探行令（大月卡）经验与奖励")
    @operation_node("返回主菜单")
    def finish(self) -> NodeResult:
        self.ctx.goto_screen("main_menu")
        return NodeResult.ok(f"已完成领取：{', '.join(self._claimed) or '无'}", claimed=self._claimed)
