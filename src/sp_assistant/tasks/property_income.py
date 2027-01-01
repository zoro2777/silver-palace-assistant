"""Task: Claim real-estate/property passive income (城市地产) with real OCR claim verification."""

from __future__ import annotations

import re

from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.core.resolution import Point, Rect
from sp_assistant.core.vision import mask_uid_region


class PropertyIncomeTask(Operation):
    TASK_ID = "property_income"
    TASK_NAME = "房产收租与派驻"

    ASSIST_CLAIM_KEYWORDS = ("一键领取", "键领取", "全部领取", "领取全部", "领取奖励")
    ASSIST_DISPATCH_KEYWORDS = ("一键协助", "键协助", "再次协助", "一键派遣")

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME)
        self._claim_summary: str = ""
        self._assist_summary: str = ""

    @staticmethod
    def is_assist_quota_full(status_text: str) -> bool:
        """Return True if 协助总览 top-right status indicates all assist slots are full (e.g. 已达到协助上限：3/3)."""
        cleaned = status_text.replace(" ", "")
        if "已达到协助上限" in cleaned or "协助上限" in cleaned:
            m = re.search(r"(\d+)/(\d+)", cleaned)
            if m:
                return int(m.group(1)) >= int(m.group(2)) and int(m.group(2)) > 0
            return True
        return False

    def _is_on_assist_overview(self, safe_frame) -> bool:
        title_area = self.ctx.screen_registry.get_area("property", "协助总览标题")
        return self.ctx.vision.find_text(safe_frame, title_area.rect, "协助总览", lcs_threshold=0.6).found

    def _is_on_assist_report(self, safe_frame) -> bool:
        """Detect the '协助报告' popup modal opened when clicking top-right '协助完成，可领取奖励'."""
        report_rect = Rect(820, 190, 1100, 290)
        if self.ctx.vision.find_text(safe_frame, report_rect, "协助报告", lcs_threshold=0.6).found:
            return True
        if not self._is_on_assist_overview(safe_frame):
            bar_area = self.ctx.screen_registry.get_area("property", "协助底部操作栏")
            hits = self.ctx.vision.ocr_rect(safe_frame, bar_area.rect)
            joined = " ".join(t.replace(" ", "") for t, _, _ in hits)
            if "关闭" in joined and any(k in joined for k in self.ASSIST_DISPATCH_KEYWORDS):
                return True
        return False

    def _click_point_with_retry_bg_fg(self, pt: Point, attempt: int) -> None:
        if attempt >= 2 and getattr(self.ctx.controller, "background_2d", False):
            with self.ctx.controller.foreground_scope():
                self.ctx.controller.click(pt)
        else:
            self.ctx.controller.click(pt)

    def _find_button_in_bottom_bar(self, safe_frame, keywords: tuple[str, ...]) -> tuple[str, Point] | None:
        """Dynamically locate a bottom-bar button by OCR text (NEVER clicks '召回')."""
        bar_area = self.ctx.screen_registry.get_area("property", "协助底部操作栏")
        hits = self.ctx.vision.ocr_rect(safe_frame, bar_area.rect)
        for kw in keywords:
            for txt, _conf, rect in hits:
                t = txt.replace(" ", "")
                if "召回" in t:
                    continue
                if kw in t:
                    return kw, rect.center
        # Fallback fuzzy LCS match inside the bottom bar
        for kw in keywords:
            res = self.ctx.vision.find_text(safe_frame, bar_area.rect, kw, lcs_threshold=0.6)
            if res.found and res.center is not None and "召回" not in (res.text or ""):
                return kw, res.center
        return None

    def _dismiss_reward_toast_if_present(self) -> bool:
        """Dismiss '点击空白处关闭' / reward modal without touching action buttons."""
        frame = mask_uid_region(self.ctx.controller.capture())
        if self.ctx.vision.find_text(frame, Rect(700, 820, 1220, 1020), "点击空白处关闭", lcs_threshold=0.55).found:
            self.ctx.controller.click(Point(960, 880))
            self.ctx.sleep(0.7)
            return True
        return False

    def _wait_for_property_loaded(self) -> bool:
        if self.ctx.dry_run:
            return True
        title_area = self.ctx.screen_registry.get_area("property", "房产界面标题")
        for _ in range(14):
            if self.ctx.should_stop():
                return False
            frame = mask_uid_region(self.ctx.controller.capture())
            if self._is_on_assist_report(frame):
                return True
            if self.ctx.vision.find_text(frame, title_area.rect, "城市地产", lcs_threshold=0.7).found:
                # If game was already left on 协助总览 sub-screen, press Esc once to return to 城市地产 main view
                if self._is_on_assist_overview(frame):
                    self.ctx.controller.key_press("esc")
                    self.ctx.sleep(0.9)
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
    @operation_node("检查并领取协助奖励 + 一键协助")
    def reassign_assistants(self) -> NodeResult:
        cfg = self.ctx.profile.property_income
        if not cfg.reassign_assistants:
            return NodeResult.ok(reassigned=False)

        if self.ctx.dry_run:
            self.ctx.click_area("property", "协助完成领奖入口", wait_sec=0.4)
            self.ctx.click_area("property", "空白处确认关闭弹窗", wait_sec=0.2)
            self.ctx.click_area("property", "协助底部操作栏", wait_sec=0.3)
            self._assist_summary = "演练模式已完成协助领奖与一键协助"
            return NodeResult.ok(reassigned=True, one_click_assist=True)

        hint = self.ctx.screen_registry.get_area("property", "协助完成提示文字")
        frame0 = mask_uid_region(self.ctx.controller.capture())
        has_assist_hint = self.ctx.vision.find_text(frame0, hint.rect, hint.text, lcs_threshold=0.5).found

        # Open assist entry (opens either '协助报告' modal when rewards are ready, or '协助总览' directly)
        if not self._is_on_assist_report(frame0) and not self._is_on_assist_overview(frame0):
            self.ctx.log(
                "[城市地产] 检测到协助完成提醒，打开协助报告领取奖励并执行一键协助"
                if has_assist_hint
                else "[城市地产] 打开协助总览检查协助领奖与一键协助状态"
            )
            entry_area = self.ctx.screen_registry.get_area("property", "协助完成领奖入口")
            for open_attempt in range(3):
                if self.ctx.should_stop():
                    break
                self._click_point_with_retry_bg_fg(entry_area.rect.center, open_attempt)
                self.ctx.sleep(1.3)
                probe = mask_uid_region(self.ctx.controller.capture())
                if self._is_on_assist_report(probe) or self._is_on_assist_overview(probe):
                    break
                # Only dismiss toast if a pure reward toast ('点击空白处关闭') appeared
                if self._dismiss_reward_toast_if_present():
                    probe = mask_uid_region(self.ctx.controller.capture())
                    if self._is_on_assist_report(probe) or self._is_on_assist_overview(probe):
                        break

        frame = mask_uid_region(self.ctx.controller.capture())
        claimed_assist = False
        dispatched_assist = False

        # Case 1: '协助报告' popup modal (bottom '关闭' + '一键协助'; clicking 一键协助 claims & dispatches!)
        if self._is_on_assist_report(frame):
            claimed_assist = True
            self.ctx.log("[城市地产] 已打开「协助报告」弹窗，准备点击底部「一键协助」安排下一次协助")
            for attempt in range(3):
                if self.ctx.should_stop():
                    break
                dispatch_btn = self._find_button_in_bottom_bar(frame, self.ASSIST_DISPATCH_KEYWORDS)
                if dispatch_btn is None:
                    # Live-calibrated fallback coordinate for '一键协助' on 协助报告 (1171..1261, 974..1005)
                    kw, pt = "一键协助", Point(1216, 989)
                else:
                    kw, pt = dispatch_btn
                self.ctx.log(
                    f"[城市地产] 协助报告检测到「{kw}」({pt.x}, {pt.y})，点击自动派出助手协助 (尝试 {attempt + 1}/3)"
                )
                self._click_point_with_retry_bg_fg(pt, attempt)
                self.ctx.sleep(1.3)
                post = mask_uid_region(self.ctx.controller.capture())
                confirm_hit = self.ctx.vision.find_text(post, Rect(950, 560, 1340, 860), "确认", lcs_threshold=0.6)
                if confirm_hit.found and confirm_hit.center:
                    self._click_point_with_retry_bg_fg(confirm_hit.center, attempt)
                    self.ctx.sleep(0.9)
                    post = mask_uid_region(self.ctx.controller.capture())
                self._dismiss_reward_toast_if_present()
                if not self._is_on_assist_report(post):
                    dispatched_assist = True
                    frame = post
                    break
                frame = post
                self.ctx.log("[城市地产] 点击「一键协助」后「协助报告」未关闭，重试点击...")

            if dispatched_assist:
                self._assist_summary = "已领取协助报告并执行一键协助（已开启下一次协助）"
                self.ctx.log(f"[城市地产] ✅ {self._assist_summary}")
            else:
                close_btn = self._find_button_in_bottom_bar(frame, ("关闭",))
                if close_btn is not None:
                    self.ctx.controller.click(close_btn[1])
                    self.ctx.sleep(0.8)
                self._assist_summary = "已领取协助报告（未能触发一键协助）"
                self.ctx.log(f"[城市地产] ⚠ {self._assist_summary}")

            return NodeResult.ok(
                reassigned=True,
                claimed_assist=claimed_assist,
                one_click_assist=dispatched_assist,
            )

        # Case 2: '协助总览' sub-screen (when no completed report popup was pending)
        if self._is_on_assist_overview(frame):
            # 1. If a bottom-bar 一键领取 / 全部领取 button exists, claim completed assists first
            claim_btn = self._find_button_in_bottom_bar(frame, self.ASSIST_CLAIM_KEYWORDS)
            if claim_btn is not None:
                kw, pt = claim_btn
                self.ctx.log(f"[城市地产] 协助总览检测到「{kw}」({pt.x}, {pt.y})，点击收取协助奖励")
                self.ctx.controller.click(pt)
                self.ctx.sleep(1.1)
                self._dismiss_reward_toast_if_present()
                frame = mask_uid_region(self.ctx.controller.capture())
                # Claiming inside 协助总览 may open 协助报告; if so, click 一键协助 immediately!
                if self._is_on_assist_report(frame):
                    dispatch_btn = self._find_button_in_bottom_bar(frame, self.ASSIST_DISPATCH_KEYWORDS)
                    pt_disp = dispatch_btn[1] if dispatch_btn is not None else Point(1216, 989)
                    self.ctx.controller.click(pt_disp)
                    self.ctx.sleep(1.2)
                    dispatched_assist = True
                    claimed_assist = True
                    frame = mask_uid_region(self.ctx.controller.capture())
                else:
                    claimed_assist = True

            # 2. Check bottom bar for 「一键协助」 (dispatch idle assistants automatically!)
            status_area = self.ctx.screen_registry.get_area("property", "协助上限状态区")
            if not dispatched_assist:
                for attempt in range(3):
                    dispatch_btn = self._find_button_in_bottom_bar(frame, self.ASSIST_DISPATCH_KEYWORDS)
                    if dispatch_btn is not None:
                        kw, pt = dispatch_btn
                        self.ctx.log(f"[城市地产] 协助总览检测到「{kw}」({pt.x}, {pt.y})，自动派出助手协助")
                        self._click_point_with_retry_bg_fg(pt, attempt)
                        self.ctx.sleep(1.2)
                        post = mask_uid_region(self.ctx.controller.capture())
                        confirm_hit = self.ctx.vision.find_text(
                            post, Rect(950, 560, 1340, 860), "确认", lcs_threshold=0.6
                        )
                        if confirm_hit.found and confirm_hit.center:
                            self._click_point_with_retry_bg_fg(confirm_hit.center, attempt)
                            self.ctx.sleep(0.9)
                        self._dismiss_reward_toast_if_present()
                        dispatched_assist = True
                        frame = mask_uid_region(self.ctx.controller.capture())
                        break

                    status_txt = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(frame, status_area.rect))
                    if self.is_assist_quota_full(status_txt):
                        self.ctx.log(f"[城市地产] ℹ 协助位已满（{status_txt}），无需点击一键协助")
                        break
                    if attempt == 0:
                        self.ctx.sleep(0.6)
                        frame = mask_uid_region(self.ctx.controller.capture())

            after_status = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(frame, status_area.rect))
            if dispatched_assist:
                self._assist_summary = f"已执行一键协助（{after_status or '派驻完成'}）"
                self.ctx.log(f"[城市地产] ✅ {self._assist_summary}")
            elif claimed_assist:
                self._assist_summary = f"已收取协助奖励（{after_status or '完成'}）"
            else:
                self._assist_summary = f"协助无需补派（{after_status or '已满'}）"

            # Exit 协助总览 back to 城市地产 main view if still inside it
            if self._is_on_assist_overview(frame):
                self.ctx.controller.key_press("esc")
                self.ctx.sleep(0.8)
        else:
            self.ctx.log("[城市地产] 未能进入协助报告或协助总览界面，跳过协助操作")

        return NodeResult.ok(
            reassigned=True,
            claimed_assist=claimed_assist,
            one_click_assist=dispatched_assist,
        )

    @node_from("检查并领取协助奖励 + 一键协助")
    @operation_node("返回主菜单")
    def back_menu(self) -> NodeResult:
        self.ctx.goto_screen("main_menu")
        parts = [p for p in (self._claim_summary, self._assist_summary) if p]
        msg = f"城市地产处理完成：{'；'.join(parts)}" if parts else "城市地产收租与协助处理完成"
        return NodeResult.ok(msg)
