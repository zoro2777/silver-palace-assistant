"""Coffee Workshop (咖啡工坊) minigame automation: daily/peak shift, recipe matching & QTEs.

Supports 2D background execution inside lobby/brewing UI (no cursor theft) and temporarily
acquires foreground_scope only for the brief 3D walk-to-counter + [F] interaction.
Default zero-cost safe settlement: `claim_rewards=False` skips spending 空闲行程 unless opted in.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

import cv2
import numpy as np

from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.core.resolution import Point, Rect


@dataclass(frozen=True)
class QTEGaugeState:
    """Normalized [0.0, 1.0] cursor & target zone positions detected on a brewing QTE bar."""

    detected: bool
    cursor_pos: float = 0.0
    zone_start: float = 0.0
    zone_end: float = 0.0

    @property
    def in_target_zone(self) -> bool:
        return self.detected and (self.zone_start <= self.cursor_pos <= self.zone_end)


class CoffeeRecipeMatcher:
    """Matches OCR order requirements against clickable counter ingredient labels."""

    INGREDIENT_ALIASES: dict[str, tuple[str, ...]] = {
        "fruity_bean": ("果香型", "果香", "浅烘", "阿拉比卡"),
        "wine_bean": ("酒香型", "酒香"),
        "woody_bean": ("木香型", "木香", "深烘", "罗布斯塔"),
        "cup_small": ("小杯",),
        "cup_medium": ("中杯",),
        "cup_large": ("大杯",),
        "milk": ("牛奶", "鲜奶", "全脂奶"),
        "ice": ("冰块", "加冰"),
        "water": ("热水", "纯净水"),
        "vanilla_syrup": ("经典香草", "香草"),
        "hazelnut_syrup": ("馥郁榛果", "榛果"),
        "caramel_syrup": ("琥珀焦糖", "焦糖", "糖浆"),
        "whipped_cream": ("雪顶", "奶油"),
    }

    @classmethod
    def canonicalize(cls, text: str) -> str | None:
        compact = text.replace(" ", "").strip()
        for key, aliases in cls.INGREDIENT_ALIASES.items():
            if any(a in compact for a in aliases):
                return key
        return None

    @classmethod
    def plan_clicks(
        cls,
        order_texts: list[str],
        station_buttons: list[tuple[str, Rect]],
    ) -> list[tuple[str, Rect]]:
        """Return ordered `(canonical_key, Rect)` clicks required to assemble the current drink."""
        needed: list[str] = []
        for t in order_texts:
            key = cls.canonicalize(t)
            if key and key not in needed:
                needed.append(key)

        station_map: dict[str, Rect] = {}
        for label, rect in station_buttons:
            key = cls.canonicalize(label)
            if key and key not in station_map:
                station_map[key] = rect

        return [(k, station_map[k]) for k in needed if k in station_map]


class CoffeeQTEAnalyzer:
    """HSV horizontal-gauge detector for Coffee Workshop heat-control & milk-foam QTEs."""

    @staticmethod
    def analyze_horizontal_bar(
        frame: np.ndarray,
        bar_roi: Rect,
        *,
        zone_hsv_lo: tuple[int, int, int] = (18, 130, 180),
        zone_hsv_hi: tuple[int, int, int] = (42, 255, 255),
    ) -> QTEGaugeState:
        """Detect bright white cursor needle & golden/green sweet-spot band inside `bar_roi`."""
        if frame is None or frame.size == 0:
            return QTEGaugeState(False)
        fh, fw = frame.shape[:2]
        x1, y1 = max(0, min(fw, bar_roi.x1)), max(0, min(fh, bar_roi.y1))
        x2, y2 = max(x1, min(fw, bar_roi.x2)), max(y1, min(fh, bar_roi.y2))
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0 or crop.shape[1] < 20:
            return QTEGaugeState(False)

        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        width = float(crop.shape[1])

        zone_mask = cv2.inRange(hsv, np.array(zone_hsv_lo), np.array(zone_hsv_hi))
        zone_cols = np.where(zone_mask.sum(axis=0) > 0)[0]
        if zone_cols.size < 4:
            return QTEGaugeState(False)

        # Bright white needle / progress indicator
        needle_mask = cv2.inRange(hsv, np.array([0, 0, 235]), np.array([180, 55, 255]))
        needle_cols = np.where(needle_mask.sum(axis=0) > 0)[0]
        if needle_cols.size == 0:
            return QTEGaugeState(False)

        cursor_x = float(np.median(needle_cols))
        return QTEGaugeState(
            detected=True,
            cursor_pos=round(cursor_x / width, 4),
            zone_start=round(float(zone_cols[0]) / width, 4),
            zone_end=round(float(zone_cols[-1]) / width, 4),
        )


class CoffeeWorkshopTask(Operation):
    """Automated Coffee Workshop (咖啡工坊) barista minigame with zero-cost safe defaults."""

    TASK_ID = "coffee_workshop"
    TASK_NAME = "咖啡工坊（小游戏）"

    # 1920x1080 coordinates (1.5x of 1280x720 base layout; OCR-anchored dynamically during live run)
    PT_CITY_TRENDS = Point(450, 580)
    PT_UNIVERSAL_AFFAIRS = Point(960, 330)
    PT_COFFEE_BANNER = Point(183, 649)
    PT_FAST_TRAVEL = Point(1618, 990)
    PT_TAB_DAILY = Point(177, 122)
    PT_TAB_PEAK = Point(420, 122)
    PT_START_DAILY = Point(1668, 932)
    PT_START_PEAK = Point(1646, 940)
    PT_NEXT_STEP = Point(1683, 989)
    PT_PAUSE_EXIT = Point(192, 985)
    PT_EXIT_SHIFT_CONFIRM = Point(1132, 642)
    PT_LOBBY_EXIT = Point(1845, 60)
    PT_EXIT_CONFIRM = Point(1128, 638)
    PT_RULES_CLOSE = Point(1354, 336)

    ROI_ORDER_PANEL = Rect(40, 120, 560, 660)
    ROI_STATION_PANEL = Rect(1380, 120, 1890, 1040)
    ROI_QTE_BAR = Rect(560, 740, 1360, 880)
    ROI_COUNTER_PROMPT = Rect(940, 460, 1340, 680)
    ROI_REFILL_MODAL = Rect(560, 280, 1360, 780)

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME)
        self._runs_completed: int = 0
        self._cups_served: int = 0
        self._rewards_claimed: int = 0

    def _find_ocr_button(self, frame: np.ndarray, keywords: tuple[str, ...], roi: Rect | None = None) -> Rect | None:
        hits = self.ctx.vision.ocr_rect(frame, roi) if roi is not None else self.ctx.vision.ocr_text(frame)
        for text, _conf, rect in hits:
            compact = text.replace(" ", "")
            if any(k in compact for k in keywords):
                return rect
        return None

    def _check_refill_modal(self, frame: np.ndarray) -> bool:
        """Abort immediately if 空闲行程补充 popup appears while allow_schedule_refill=False."""
        hits = self.ctx.vision.ocr_rect(frame, self.ROI_REFILL_MODAL)
        joined = " ".join(t for t, _, _ in hits)
        if any(k in joined for k in ("空闲行程不足", "补充空闲行程", "恢复空闲行程", "行程计划表")):
            if not self.ctx.profile.coffee_workshop.allow_schedule_refill:
                self.ctx.log("[咖啡工坊] 🛡 检测到空闲行程补充弹窗，按零消耗安全护栏取消并退出")
                cancel_rect = self._find_ocr_button(frame, ("取消", "关闭"), self.ROI_REFILL_MODAL)
                if cancel_rect is not None:
                    self.ctx.controller.click_rect(cancel_rect)
                else:
                    self.ctx.controller.key_press("esc")
                self.ctx.sleep(0.8)
                return True
        return False

    @staticmethod
    def _hits_have(
        hits: list[tuple[str, float, Rect]],
        keywords: tuple[str, ...],
        roi: Rect | None = None,
    ) -> Rect | None:
        for text, _conf, rect in hits:
            if roi is not None and not (
                roi.x1 <= rect.center.x <= roi.x2 and roi.y1 <= rect.center.y <= roi.y2
            ):
                continue
            compact = text.replace(" ", "")
            if any(k in compact for k in keywords):
                return rect
        return None

    def _click_and_verify_transition(
        self,
        step_name: str,
        find_target: Callable[[list[tuple[str, float, Rect]]], Point | Rect | None],
        verify_arrived: Callable[[list[tuple[str, float, Rect]]], bool],
        *,
        max_attempts: int = 4,
        wait_sec: float = 2.0,
    ) -> bool:
        frame = self.ctx.controller.capture()
        hits = self.ctx.vision.ocr_text(frame)
        self.ctx.check_redline(frame, ocr_hits=hits)
        if verify_arrived(hits):
            return True

        for attempt in range(1, max_attempts + 1):
            if self.ctx.should_stop():
                return False
            target = find_target(hits)
            if target is None:
                self.ctx.sleep(0.8)
                frame = self.ctx.controller.capture()
                hits = self.ctx.vision.ocr_text(frame)
                if verify_arrived(hits):
                    return True
                continue
            if attempt >= 3 and getattr(self.ctx.controller, "background_2d", False):
                with self.ctx.controller.foreground_scope():
                    if isinstance(target, Rect):
                        self.ctx.controller.click_rect(target)
                    else:
                        self.ctx.controller.click(target)
            else:
                if isinstance(target, Rect):
                    self.ctx.controller.click_rect(target)
                else:
                    self.ctx.controller.click(target)
            self.ctx.sleep(wait_sec)
            frame = self.ctx.controller.capture()
            hits = self.ctx.vision.ocr_text(frame)
            self.ctx.check_redline(frame, ocr_hits=hits)
            if verify_arrived(hits):
                self.ctx.log(f"[咖啡工坊] 已进入「{step_name}」")
                return True
            self.ctx.log(f"[咖啡工坊] 点击「{step_name}」后页面未跳转，重试 ({attempt}/{max_attempts})...")
        return False

    @operation_node(name="进入咖啡工坊大厅", is_start=True)
    def enter_coffee_lobby(self) -> NodeResult:
        cfg = self.ctx.profile.coffee_workshop
        if not cfg.enabled:
            return NodeResult.ok("skip", skipped=True)

        if self.ctx.dry_run:
            self.ctx.log(
                f"[咖啡工坊][Dry-Run] 路由进入咖啡工坊大厅（模式：{cfg.mode}，局数：{cfg.target_runs}，"
                f"领奖：{cfg.claim_rewards}）"
            )
            self.ctx.goto_screen("main_menu")
            self.ctx.controller.click(self.PT_CITY_TRENDS)
            self.ctx.controller.click(self.PT_UNIVERSAL_AFFAIRS)
            self.ctx.controller.click(self.PT_COFFEE_BANNER)
            self.ctx.controller.click(self.PT_FAST_TRAVEL)
            with self.ctx.controller.foreground_scope():
                self.ctx.controller.key_press("w", hold_sec=0.9)
                self.ctx.controller.key_press("f", hold_sec=0.08)
            return NodeResult.ok("in_lobby")

        # Already inside lobby?
        pre_frame = self.ctx.controller.capture()
        pre_hits = self.ctx.vision.ocr_text(pre_frame)
        self.ctx.check_redline(pre_frame, ocr_hits=pre_hits)
        if self._hits_have(pre_hits, ("日常营业", "峰值营业"), Rect(60, 60, 520, 180)) is not None:
            return NodeResult.ok("in_lobby")

        in_universal_banners = (
            self._hits_have(pre_hits, ("咖啡工坊", "红藤秘弈", "皇家骑术")) is not None
            and self._hits_have(pre_hits, ("万能事务", "城中动向")) is not None
        )
        in_city_trends = self._hits_have(pre_hits, ("万能事务", "城中动向")) is not None
        in_fast_travel = self._hits_have(pre_hits, ("快速移动", "前往")) is not None

        if not (in_universal_banners or in_city_trends or in_fast_travel):
            self.ctx.goto_screen("main_menu")
            if not self._click_and_verify_transition(
                "城中动向",
                lambda h: (
                    Point(btn.center.x, max(40, btn.y1 - 18))
                    if (btn := self._hits_have(h, ("城中动向",))) is not None
                    else self.PT_CITY_TRENDS
                ),
                lambda h: (
                    self._hits_have(h, ("万能事务", "城中动向")) is not None
                    and self._hits_have(h, ("同谋", "邮件", "待办事项")) is None
                ),
                max_attempts=4,
                wait_sec=2.0,
            ):
                return NodeResult.fail("failed_enter_city_trends")

        if not (in_universal_banners or in_fast_travel):
            if not self._click_and_verify_transition(
                "万能事务",
                lambda h: self._hits_have(h, ("万能事务",)) or self.PT_UNIVERSAL_AFFAIRS,
                lambda h: self._hits_have(h, ("咖啡工坊", "红藤秘弈", "皇家骑术")) is not None,
                max_attempts=4,
                wait_sec=2.0,
            ):
                return NodeResult.fail("failed_enter_universal_affairs")

        if not in_fast_travel:
            if not self._click_and_verify_transition(
                "咖啡工坊地图传送",
                lambda h: (
                    Point(btn.center.x, max(200, btn.y1 - 120))
                    if (btn := self._hits_have(h, ("咖啡工坊",))) is not None
                    else self.PT_COFFEE_BANNER
                ),
                lambda h: (
                    self._hits_have(h, ("快速移动", "前往")) is not None
                    or self._hits_have(h, ("日常营业", "峰值营业"), Rect(60, 60, 520, 180)) is not None
                ),
                max_attempts=4,
                wait_sec=2.0,
            ):
                return NodeResult.fail("failed_open_coffee_map_pin")

        post_pin_hits = self.ctx.vision.ocr_text(self.ctx.controller.capture())
        if self._hits_have(post_pin_hits, ("日常营业", "峰值营业"), Rect(60, 60, 520, 180)) is None:
            if not self._click_and_verify_transition(
                "快速移动",
                lambda h: self._hits_have(h, ("快速移动", "前往")) or self.PT_FAST_TRAVEL,
                lambda h: self._hits_have(h, ("快速移动", "前往")) is None,
                max_attempts=4,
                wait_sec=2.2,
            ):
                return NodeResult.fail("failed_fast_travel_coffee")
            self.ctx.sleep(4.2)

            # Brief 3D foreground scope: walk forward to counter and press [F]
            with self.ctx.controller.foreground_scope():
                for _ in range(5):
                    if self.ctx.should_stop():
                        return NodeResult.fail("stopped")
                    frame = self.ctx.controller.capture()
                    if self._find_ocr_button(frame, ("日常营业", "峰值营业"), Rect(60, 60, 520, 180)) is not None:
                        break
                    if self._find_ocr_button(frame, ("咖啡工坊",), self.ROI_COUNTER_PROMPT) is not None:
                        self.ctx.controller.key_press("f", hold_sec=0.08)
                        self.ctx.sleep(2.2)
                        break
                    self.ctx.controller.key_press("w", hold_sec=0.85)
                    self.ctx.sleep(0.35)

        # Dismiss first-time rules modal if present
        frame = self.ctx.controller.capture()
        if self._find_ocr_button(frame, ("规则说明",)) is not None:
            self.ctx.controller.click(self.PT_RULES_CLOSE)
            self.ctx.sleep(0.6)

        final_hits = self.ctx.vision.ocr_text(self.ctx.controller.capture())
        if self._hits_have(final_hits, ("日常营业", "峰值营业", "开始制作"), Rect(60, 60, 1860, 1020)) is None:
            self.ctx.log("[咖啡工坊] ❌ 未能确认进入咖啡工坊大厅，中止以免卡死")
            return NodeResult.fail("failed_enter_coffee_lobby")
        return NodeResult.ok("in_lobby")

    @node_from(from_name="进入咖啡工坊大厅", status="in_lobby")
    @operation_node(name="执行营业制作与结算")
    def run_coffee_shifts(self) -> NodeResult:
        cfg = self.ctx.profile.coffee_workshop
        target_runs = max(1, int(cfg.target_runs))

        for run_idx in range(1, target_runs + 1):
            if self.ctx.should_stop():
                break
            self.ctx.wait_if_paused()
            self.ctx.log(f"[咖啡工坊] 开始第 {run_idx}/{target_runs} 局（{cfg.mode}）")

            if self.ctx.dry_run:
                self.ctx.controller.click(self.PT_TAB_PEAK if cfg.mode == "peak" else self.PT_TAB_DAILY)
                self.ctx.controller.click(self.PT_START_PEAK if cfg.mode == "peak" else self.PT_START_DAILY)
                self._cups_served += cfg.max_cups_per_run
                self._runs_completed += 1
                if cfg.claim_rewards:
                    self._rewards_claimed += 1
                continue

            # Select daily vs peak tab in 2D background mode
            tab_pt = self.PT_TAB_PEAK if cfg.mode == "peak" else self.PT_TAB_DAILY
            self.ctx.controller.click(tab_pt)
            self.ctx.sleep(0.6)
            start_pt = self.PT_START_PEAK if cfg.mode == "peak" else self.PT_START_DAILY
            self.ctx.controller.click(start_pt)
            self.ctx.sleep(2.5)

            # Active shift loop (timed / cup-capped)
            shift_deadline = time.monotonic() + 140.0
            cups_this_run = 0
            while time.monotonic() < shift_deadline and not self.ctx.should_stop():
                self.ctx.wait_if_paused()
                frame = self.ctx.controller.capture()
                self.ctx.check_redline(frame)

                if self._check_refill_modal(frame):
                    return NodeResult.ok("finished")

                # Check settlement / rating screen
                if self._find_ocr_button(frame, ("跳过并退出", "领取奖励", "退出结算", "营业评价", "点击空白")) is not None:
                    self._handle_settlement(frame)
                    break

                # Check QTE gauge (heat hold / milk foam golden zone)
                gauge = CoffeeQTEAnalyzer.analyze_horizontal_bar(frame, self.ROI_QTE_BAR)
                if gauge.detected:
                    if gauge.in_target_zone:
                        self.ctx.controller.key_press("space", hold_sec=0.06)
                        self.ctx.sleep(0.2)
                    else:
                        self.ctx.sleep(0.05)
                    continue

                # Match recipe orders -> click station cards (card sits ~65px above its label) -> click 下一步
                order_hits = self.ctx.vision.ocr_rect(frame, self.ROI_ORDER_PANEL)
                station_hits = self.ctx.vision.ocr_rect(frame, self.ROI_STATION_PANEL)
                clicks = CoffeeRecipeMatcher.plan_clicks(
                    [t for t, _, _ in order_hits],
                    [(t, Rect(r.x1, max(150, r.y1 - 80), r.x2, max(210, r.y1 - 20))) for t, _, r in station_hits],
                )
                for _key, rect in clicks:
                    self.ctx.controller.click_rect(rect)
                    self.ctx.sleep(0.22)

                next_btn = self._find_ocr_button(frame, ("下一步", "出品", "完成制作", "递出"), self.ROI_STATION_PANEL)
                if next_btn is not None:
                    self.ctx.controller.click_rect(next_btn)
                    cups_this_run += 1
                    self._cups_served += 1
                    self.ctx.sleep(0.8)
                else:
                    self.ctx.sleep(0.35)

            self._runs_completed += 1

        return NodeResult.ok("finished")

    def _handle_settlement(self, frame: np.ndarray) -> None:
        cfg = self.ctx.profile.coffee_workshop
        if self._find_ocr_button(frame, ("点击空白", "营业评价")) is not None:
            self.ctx.controller.click(Point(960, 920))
            self.ctx.sleep(1.2)
            frame = self.ctx.controller.capture()

        if cfg.claim_rewards:
            claim_btn = self._find_ocr_button(frame, ("领取奖励", "消耗", "领取"))
            if claim_btn is not None:
                self.ctx.controller.click_rect(claim_btn)
                self.ctx.sleep(1.2)
                post = self.ctx.controller.capture()
                if not self._check_refill_modal(post):
                    self._rewards_claimed += 1
                return

        # Default zero-cost safe exit
        skip_btn = self._find_ocr_button(frame, ("跳过并退出", "退出结算", "离开", "退出"), Rect(400, 860, 1520, 1060))
        if skip_btn is not None:
            self.ctx.controller.click_rect(skip_btn)
        else:
            self.ctx.controller.key_press("esc")
        self.ctx.sleep(1.2)

    @node_from(from_name="进入咖啡工坊大厅", status="skip")
    @node_from(from_name="执行营业制作与结算", status="finished")
    @operation_node(name="退出咖啡工坊并返回主菜单")
    def exit_coffee_workshop(self) -> NodeResult:
        cfg = self.ctx.profile.coffee_workshop
        if not cfg.enabled:
            return NodeResult.ok("done", skipped=True, runs=0)

        if not self.ctx.dry_run:
            self.ctx.controller.click(self.PT_LOBBY_EXIT)
            self.ctx.sleep(0.8)
            frame = self.ctx.controller.capture()
            confirm_btn = self._find_ocr_button(frame, ("退出", "确认"))
            if confirm_btn is not None:
                self.ctx.controller.click_rect(confirm_btn)
            else:
                self.ctx.controller.click(self.PT_EXIT_CONFIRM)
            self.ctx.sleep(2.0)

        self.ctx.goto_screen("main_menu")
        return NodeResult.ok(
            "done",
            runs_completed=self._runs_completed,
            cups_served=self._cups_served,
            rewards_claimed=self._rewards_claimed,
        )
