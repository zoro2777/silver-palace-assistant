"""Coffee Workshop (咖啡工坊) minigame automation: daily/peak shift, recipe matching & QTEs.

Supports 2D background execution inside lobby/brewing UI (no cursor theft) and temporarily
acquires foreground_scope only for the brief 3D walk-to-counter + [F] interaction.
Default zero-cost safe settlement: `claim_rewards=False` skips spending 空闲行程 unless opted in.
"""

from __future__ import annotations

import ctypes
import sys
import time
from collections.abc import Callable
from ctypes import wintypes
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


    @staticmethod
    def detect_vertical_target_y(frame: np.ndarray, bar_roi: Rect) -> int:
        """Locate the bright white horizontal target tick ('精确火候') inside the vertical QTE bar."""
        fh, fw = frame.shape[:2]
        x1, y1 = max(0, min(fw, bar_roi.x1)), max(0, min(fh, bar_roi.y1))
        x2, y2 = max(x1, min(fw, bar_roi.x2)), max(y1, min(fh, bar_roi.y2))
        col = frame[y1:y2, x1:x2]
        if col.size == 0:
            return 450
        hsv = cv2.cvtColor(col, cv2.COLOR_BGR2HSV)
        row_v = hsv[:, :, 2].mean(axis=1)
        row_s = hsv[:, :, 1].mean(axis=1)
        tick_rows = np.where((row_v > 95) & (row_s < 45))[0]
        if tick_rows.size > 0:
            return int(y1 + float(np.median(tick_rows)))
        return 450

    @staticmethod
    def detect_vertical_fill_top_y(frame: np.ndarray, bar_roi: Rect) -> int | None:
        """Locate the top y-coordinate of the colored rising fill inside the vertical QTE bar."""
        fh, fw = frame.shape[:2]
        x1, y1 = max(0, min(fw, bar_roi.x1)), max(0, min(fh, bar_roi.y1))
        x2, y2 = max(x1, min(fw, bar_roi.x2)), max(y1, min(fh, bar_roi.y2))
        col = frame[y1:y2, x1:x2]
        if col.size == 0:
            return None
        hsv = cv2.cvtColor(col, cv2.COLOR_BGR2HSV)
        row_v = hsv[:, :, 2].mean(axis=1)
        row_s = hsv[:, :, 1].mean(axis=1)
        filled = np.where((row_v > 90) & (row_s > 30))[0]
        if filled.size < 4:
            return None
        return int(y1 + int(filled[0]))

    @staticmethod
    def detect_milk_foam_state(
        frame: np.ndarray,
        bar_roi: Rect,
        star_roi: Rect,
    ) -> tuple[tuple[int, int] | None, int | None]:
        """Detect Step 4 ('牛奶打发') golden target band (top, bottom) and left star pointer y."""
        if frame is None or frame.size == 0:
            return None, None
        fh, fw = frame.shape[:2]

        bx1, by1 = max(0, min(fw, bar_roi.x1)), max(0, min(fh, bar_roi.y1))
        bx2, by2 = max(bx1, min(fw, bar_roi.x2)), max(by1, min(fh, bar_roi.y2))
        bar = frame[by1:by2, bx1:bx2]
        gold_range: tuple[int, int] | None = None
        if bar.size > 0:
            hsv = cv2.cvtColor(bar, cv2.COLOR_BGR2HSV)
            rv = hsv[:, :, 2].mean(axis=1)
            rs = hsv[:, :, 1].mean(axis=1)
            rh = hsv[:, :, 0].mean(axis=1)
            gold_rows = np.where((rv > 130) & (rs > 50) & (rh >= 12) & (rh <= 38))[0]
            if gold_rows.size >= 20:
                gold_range = (int(by1 + int(gold_rows[0])), int(by1 + int(gold_rows[-1])))

        sx1, sy1 = max(0, min(fw, star_roi.x1)), max(0, min(fh, star_roi.y1))
        sx2, sy2 = max(sx1, min(fw, star_roi.x2)), max(sy1, min(fh, star_roi.y2))
        star_crop = frame[sy1:sy2, sx1:sx2]
        star_y: int | None = None
        if star_crop.size > 0:
            shsv = cv2.cvtColor(star_crop, cv2.COLOR_BGR2HSV)
            ys, _ = np.where((shsv[:, :, 2] > 235) & (shsv[:, :, 1] < 65))
            if ys.size >= 15:
                star_y = int(sy1 + float(np.median(ys)))

        return gold_range, star_y

    @staticmethod
    def crop_mean_abs_diff(frame_a: np.ndarray, frame_b: np.ndarray, roi: Rect) -> float:
        """Compute mean absolute pixel difference inside `roi` to detect order slide-up motion."""
        if frame_a is None or frame_b is None or frame_a.size == 0 or frame_b.size == 0:
            return 999.0
        fh = min(frame_a.shape[0], frame_b.shape[0])
        fw = min(frame_a.shape[1], frame_b.shape[1])
        x1, y1 = max(0, min(fw, roi.x1)), max(0, min(fh, roi.y1))
        x2, y2 = max(x1, min(fw, roi.x2)), max(y1, min(fh, roi.y2))
        if x2 <= x1 or y2 <= y1:
            return 999.0
        a = frame_a[y1:y2, x1:x2]
        b = frame_b[y1:y2, x1:x2]
        return float(cv2.absdiff(a, b).mean())

    @staticmethod
    def match_order_icon(slot_bgr: np.ndarray, card_bgr: np.ndarray) -> float:
        """Self-referential multi-scale BGR template similarity between an order icon and a live station card."""
        if slot_bgr is None or card_bgr is None or slot_bgr.size == 0 or card_bgr.size == 0:
            return -1.0
        ch, cw = card_bgr.shape[:2]
        if ch < 30 or cw < 30:
            return -1.0
        icon = card_bgr[12 : max(13, ch - 9), 10 : max(11, cw - 10)]
        ih, iw = icon.shape[:2]
        sh, sw = slot_bgr.shape[:2]
        best = -1.0
        for scale in (0.68, 0.75, 0.82, 0.88):
            th, tw = int(ih * scale), int(iw * scale)
            if th < 8 or tw < 8 or th >= sh or tw >= sw:
                continue
            tpl = cv2.resize(icon, (tw, th), interpolation=cv2.INTER_AREA)
            res = cv2.matchTemplate(slot_bgr, tpl, cv2.TM_CCOEFF_NORMED)
            v = float(res.max())
            if v > best:
                best = v
        return best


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
    PT_HEAT_HOLD_BTN = Point(1728, 896)
    PT_PAUSE_EXIT = Point(192, 985)
    PT_EXIT_SHIFT_CONFIRM = Point(1132, 642)
    PT_LOBBY_EXIT = Point(1845, 60)
    PT_EXIT_CONFIRM = Point(1128, 638)
    PT_RULES_CLOSE = Point(1354, 336)

    ROI_ORDER_PANEL = Rect(40, 120, 560, 660)
    ROI_STATION_PANEL = Rect(1380, 120, 1890, 1040)
    ROI_QTE_BAR = Rect(560, 740, 1360, 880)
    ROI_VERTICAL_QTE_BAR = Rect(1270, 285, 1286, 785)
    ROI_STEP4_STAR = Rect(1220, 285, 1265, 785)
    ROI_ORDER_ROW1 = Rect(50, 192, 556, 312)
    ROI_COUNTER_PROMPT = Rect(940, 460, 1340, 680)
    ROI_REFILL_MODAL = Rect(560, 280, 1360, 780)

    # 1920x1080 live-calibrated Top Active Order (Row 1) icon slots & Right-Panel station card boxes
    ORDER_ROW1_Y = (192, 312)
    ORDER_SLOT_XS: tuple[int, ...] = (204, 304, 404, 504)
    STEP1_BEANS: tuple[tuple[str, Rect], ...] = (
        ("果香型", Rect(1465, 210, 1555, 315)),
        ("酒香型", Rect(1609, 210, 1699, 315)),
        ("木香型", Rect(1753, 210, 1843, 315)),
    )
    STEP1_CUPS: tuple[tuple[str, Rect], ...] = (
        ("小杯", Rect(1465, 436, 1555, 541)),
        ("中杯", Rect(1609, 436, 1699, 541)),
        ("大杯", Rect(1753, 436, 1843, 541)),
    )
    STEP2_INGREDIENTS: tuple[tuple[str, Rect], ...] = (
        ("牛奶", Rect(1465, 210, 1555, 315)),
        ("冰块", Rect(1609, 210, 1699, 315)),
        ("热水", Rect(1753, 210, 1843, 315)),
        ("经典香草", Rect(1465, 436, 1555, 541)),
        ("馥郁榛果", Rect(1609, 436, 1699, 541)),
        ("琥珀焦糖", Rect(1753, 436, 1843, 541)),
        ("雪顶", Rect(1465, 662, 1555, 767)),
    )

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

        # Already inside lobby, actively brewing, or sitting on shift settlement screen?
        pre_frame = self.ctx.controller.capture()
        pre_hits = self.ctx.vision.ocr_text(pre_frame)
        self.ctx.check_redline(pre_frame, ocr_hits=pre_hits)
        if (
            self._hits_have(
                pre_hits,
                ("营业失败", "营业成功", "营业完成", "经营评分", "跳过并退出", "点击空白处继续"),
            )
            is not None
        ):
            self._handle_settlement(pre_frame, force_skip=True)
            pre_frame = self.ctx.controller.capture()
            pre_hits = self.ctx.vision.ocr_text(pre_frame)
        g_pre, s_pre = CoffeeQTEAnalyzer.detect_milk_foam_state(
            pre_frame, self.ROI_VERTICAL_QTE_BAR, self.ROI_STEP4_STAR
        )
        if (
            self._hits_have(pre_hits, ("日常营业", "峰值营业"), Rect(60, 60, 520, 180)) is not None
            or self._hits_have(
                pre_hits,
                ("咖啡豆&杯型", "配料选择", "精确火候", "火候控制", "基础配料选择", "牛奶打发", "打发牛奶", "Step4"),
            )
            is not None
            or (g_pre is not None and s_pre is not None)
        ):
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

    def _match_best_card(
        self,
        frame: np.ndarray,
        slot_idx: int,
        candidates: tuple[tuple[str, Rect], ...],
        *,
        min_score: float = 0.60,
    ) -> tuple[str, Rect, float] | None:
        y1, y2 = self.ORDER_ROW1_Y
        cx = self.ORDER_SLOT_XS[slot_idx]
        slot_bgr = frame[y1:y2, max(0, cx - 52) : cx + 52]
        best_item: tuple[str, Rect, float] | None = None
        for name, rect in candidates:
            card_bgr = frame[rect.y1 : rect.y2, rect.x1 : rect.x2]
            score = CoffeeQTEAnalyzer.match_order_icon(slot_bgr, card_bgr)
            if best_item is None or score > best_item[2]:
                best_item = (name, rect, score)
        if best_item is not None and best_item[2] >= min_score:
            return best_item
        return None

    def _perform_vertical_heat_qte(self, initial_frame: np.ndarray) -> bool:
        """Hold '火候控制' in pure 2D background mode until rising fill hits the '精确火候' white line."""
        target_y = CoffeeQTEAnalyzer.detect_vertical_target_y(initial_frame, self.ROI_VERTICAL_QTE_BAR)
        # Compensate ~35ms reaction + frame latency at ~500 px/s rise speed
        release_y = target_y + 18

        info = self.ctx.controller.get_window_info()
        if sys.platform != "win32" or info is None or not getattr(self.ctx.controller, "use_background_messages", False):
            # Fallback for non-Win32 / foreground mode
            self.ctx.controller.click(self.PT_HEAT_HOLD_BTN, hold_sec=0.70)
            return True

        prof = self.ctx.controller.get_resolution_profile()
        cp = prof.to_client_point(self.PT_HEAT_HOLD_BTN)
        lparam = (cp.y << 16) | (cp.x & 0xFFFF)
        user32 = ctypes.windll.user32
        old_pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(old_pt))
        hit_target = False
        try:
            user32.SetCursorPos(info.client_left + cp.x, info.client_top + cp.y)
            user32.SendMessageW(info.hwnd, 0x0006, 1, 0)  # WM_ACTIVATE
            user32.PostMessageW(info.hwnd, 0x0200, 0, lparam)  # WM_MOUSEMOVE
            time.sleep(0.06)
            user32.PostMessageW(info.hwnd, 0x0201, 1, lparam)  # WM_LBUTTONDOWN
            hold_deadline = time.monotonic() + 2.4
            while time.monotonic() < hold_deadline and not self.ctx.should_stop():
                time.sleep(0.025)
                fi = self.ctx.controller.capture_fast()
                top_y = CoffeeQTEAnalyzer.detect_vertical_fill_top_y(fi, self.ROI_VERTICAL_QTE_BAR)
                if top_y is not None and top_y <= release_y:
                    hit_target = True
                    break
            user32.PostMessageW(info.hwnd, 0x0202, 0, lparam)  # WM_LBUTTONUP
            time.sleep(0.07)
        finally:
            user32.SetCursorPos(old_pt.x, old_pt.y)
        self.ctx.log(
            f"[咖啡工坊] Step3 火候控制完成（目标线 y={target_y}，命中={'是' if hit_target else '超时释放'}）"
        )
        return hit_target

    def _perform_milk_foam_qte(self, initial_frame: np.ndarray) -> bool:
        """Hold-and-balance '牛奶打发' (Step 4) in pure 2D background mode using inertia-aware PD control.

        Physics (1920x1080 live-calibrated):
        - Star pointer `✦` accelerates downward under gravity (`y` increases) when released.
        - Holding `Point(1728, 896)` accelerates `✦` upward (`y` decreases) after ~0.18s inertia lag.
        - Short taps cannot overcome downward momentum; each press enforces a minimum hold dwell
          (`>= 0.14s`) and predicts `y + vy * 0.22` into the moving ~105px golden band.
        """
        info = self.ctx.controller.get_window_info()
        if sys.platform != "win32" or info is None or not getattr(self.ctx.controller, "use_background_messages", False):
            # Foreground / non-Win32 fallback: deliberate medium hold pulses
            for _ in range(3):
                self.ctx.controller.click(self.PT_HEAT_HOLD_BTN, hold_sec=0.32)
                self.ctx.sleep(0.18)
            return True

        prof = self.ctx.controller.get_resolution_profile()
        cp = prof.to_client_point(self.PT_HEAT_HOLD_BTN)
        lparam = (cp.y << 16) | (cp.x & 0xFFFF)
        user32 = ctypes.windll.user32
        old_pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(old_pt))

        holding = False
        hold_started_at = 0.0
        release_started_at = 0.0
        prev_star_y: int | None = None
        prev_ts = time.monotonic()
        vel_y = 0.0  # smoothed px/s (>0 falling down, <0 rising up)
        miss_frames = 0
        hold_pulses = 0
        completed = False

        # Seed initial state
        init_gold, init_star = CoffeeQTEAnalyzer.detect_milk_foam_state(
            initial_frame, self.ROI_VERTICAL_QTE_BAR, self.ROI_STEP4_STAR
        )
        if init_star is not None:
            prev_star_y = init_star

        try:
            user32.SetCursorPos(info.client_left + cp.x, info.client_top + cp.y)
            user32.SendMessageW(info.hwnd, 0x0006, 1, 0)  # WM_ACTIVATE
            user32.PostMessageW(info.hwnd, 0x0200, 0, lparam)  # WM_MOUSEMOVE
            time.sleep(0.04)

            deadline = time.monotonic() + 14.0
            while time.monotonic() < deadline and not self.ctx.should_stop():
                now = time.monotonic()
                fi = self.ctx.controller.capture_fast()
                gold, star_y = CoffeeQTEAnalyzer.detect_milk_foam_state(
                    fi, self.ROI_VERTICAL_QTE_BAR, self.ROI_STEP4_STAR
                )
                if gold is None:
                    miss_frames += 1
                    if miss_frames >= 6:
                        completed = True
                        break
                    time.sleep(0.03)
                    continue
                miss_frames = 0

                if star_y is not None:
                    dt = max(0.015, now - prev_ts)
                    if prev_star_y is not None:
                        inst_vy = (star_y - prev_star_y) / dt
                        vel_y = 0.55 * vel_y + 0.45 * inst_vy
                    prev_star_y = star_y
                    prev_ts = now

                    g_top, g_bot = gold
                    target_y = 0.5 * (g_top + g_bot)
                    # Lead-compensated predicted position (~0.21s inertia horizon)
                    pred_y = star_y + vel_y * 0.21

                    if not holding:
                        # Start holding if star/prediction is below center or near bottom edge
                        min_rel_ok = (now - release_started_at) >= 0.08
                        if min_rel_ok and (pred_y > target_y + 8.0 or star_y > g_bot - 16):
                            user32.PostMessageW(info.hwnd, 0x0201, 1, lparam)  # WM_LBUTTONDOWN
                            holding = True
                            hold_started_at = now
                            hold_pulses += 1
                    else:
                        # Enforce deliberate hold (>= 0.14s, never micro-tap!) unless shooting past top edge
                        held_for = now - hold_started_at
                        emergency_top = star_y < g_top + 6 and vel_y < -80.0
                        if emergency_top or (held_for >= 0.14 and (pred_y < target_y - 10.0 or star_y < g_top + 14)):
                            user32.PostMessageW(info.hwnd, 0x0202, 0, lparam)  # WM_LBUTTONUP
                            holding = False
                            release_started_at = now

                time.sleep(0.025)
        finally:
            if holding:
                user32.PostMessageW(info.hwnd, 0x0202, 0, lparam)
                time.sleep(0.05)
            user32.SetCursorPos(old_pt.x, old_pt.y)

        self.ctx.log(
            f"[咖啡工坊] Step4 牛奶打发完成（长按脉冲={hold_pulses} 次，结束={'正常完成' if completed else '超时退出'}）"
        )
        return completed

    def _wait_order_row1_stable(
        self,
        prev_order_frame: np.ndarray | None,
        *,
        expect_new_order: bool,
    ) -> np.ndarray:
        """Wait until Order Row 1 finishes fading out / sliding upward before matching Step 1 icons."""
        if expect_new_order:
            self.ctx.sleep(0.38)
        deadline = time.monotonic() + (2.8 if expect_new_order else 1.4)
        t_start = time.monotonic()
        last_frame = self.ctx.controller.capture_fast()
        stable_streak = 0
        saw_order_change = (not expect_new_order) or (prev_order_frame is None)

        while time.monotonic() < deadline and not self.ctx.should_stop():
            self.ctx.sleep(0.16)
            cur = self.ctx.controller.capture_fast()

            # If Step 4 golden bar appeared while waiting after Step 3, bail immediately!
            g_range, s_y = CoffeeQTEAnalyzer.detect_milk_foam_state(
                cur, self.ROI_VERTICAL_QTE_BAR, self.ROI_STEP4_STAR
            )
            if g_range is not None and s_y is not None:
                return cur

            if not saw_order_change and prev_order_frame is not None:
                change_diff = CoffeeQTEAnalyzer.crop_mean_abs_diff(cur, prev_order_frame, self.ROI_ORDER_ROW1)
                if change_diff >= 6.5 or (time.monotonic() - t_start) >= 1.5:
                    saw_order_change = True

            motion_diff = CoffeeQTEAnalyzer.crop_mean_abs_diff(cur, last_frame, self.ROI_ORDER_ROW1)
            last_frame = cur
            if saw_order_change and motion_diff < 2.8:
                bean_probe = self._match_best_card(cur, 0, self.STEP1_BEANS, min_score=0.55)
                if bean_probe is not None:
                    stable_streak += 1
                    if stable_streak >= 2:
                        return cur
                else:
                    stable_streak = 0
            else:
                stable_streak = 0
        return last_frame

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

            # Check if already mid-shift (seamless resume!)
            pre_frame = self.ctx.controller.capture()
            pre_hits = self.ctx.vision.ocr_text(pre_frame)
            g_pre, s_pre = CoffeeQTEAnalyzer.detect_milk_foam_state(
                pre_frame, self.ROI_VERTICAL_QTE_BAR, self.ROI_STEP4_STAR
            )
            already_brewing = (
                self._hits_have(
                    pre_hits,
                    ("咖啡豆&杯型", "配料选择", "精确火候", "火候控制", "基础配料选择", "牛奶打发", "打发牛奶", "Step4"),
                )
                is not None
                or (g_pre is not None and s_pre is not None)
            )
            if not already_brewing:
                # Select daily vs peak tab and click 开始制作 with closed-loop verification
                tab_pt = self.PT_TAB_PEAK if cfg.mode == "peak" else self.PT_TAB_DAILY
                self.ctx.controller.click(tab_pt)
                self.ctx.sleep(0.6)
                start_pt = self.PT_START_PEAK if cfg.mode == "peak" else self.PT_START_DAILY
                if not self._click_and_verify_transition(
                    "开始制作",
                    lambda h, sp=start_pt: (
                        self._hits_have(h, ("开始制作", "开始营业"), Rect(1450, 840, 1860, 1020)) or sp
                    ),
                    lambda h: self._hits_have(h, ("开始制作",), Rect(1450, 840, 1860, 1020)) is None,
                    max_attempts=4,
                    wait_sec=2.5,
                ):
                    self.ctx.log("[咖啡工坊] ❌ 点击「开始制作」未进入营业界面，跳过本局")
                    break
                # Wait for loading screen to finish (up to 12s)
                for _ in range(12):
                    if self.ctx.should_stop():
                        break
                    lh = self.ctx.vision.ocr_text(self.ctx.controller.capture())
                    if self._hits_have(lh, ("咖啡豆", "配料选择", "精确火候", "下一步")) is not None:
                        break
                    self.ctx.sleep(1.0)

            # Active shift loop (covers up to 4.5-minute full shift)
            shift_deadline = time.monotonic() + 300.0
            cups_this_run = 0
            cup_counted = False
            step1_had_cup = False
            expect_order_slide = False
            last_order_frame: np.ndarray | None = None
            last_unknown_log = 0.0
            while time.monotonic() < shift_deadline and not self.ctx.should_stop():
                self.ctx.wait_if_paused()
                frame = self.ctx.controller.capture()
                full_hits = self.ctx.vision.ocr_text(frame)
                self.ctx.check_redline(frame, ocr_hits=full_hits)

                if self._check_refill_modal(frame):
                    return NodeResult.ok("finished")

                # Check settlement / rating screen
                if (
                    self._hits_have(
                        full_hits,
                        (
                            "跳过并退出",
                            "领取奖励",
                            "退出结算",
                            "营业评价",
                            "营业结束",
                            "营业完成",
                            "营业成功",
                            "营业失败",
                            "经营评分",
                            "重新挑战",
                            "再次营业",
                        ),
                    )
                    is not None
                    or self._hits_have(full_hits, ("退出",), Rect(520, 900, 900, 1050)) is not None
                ):
                    self._handle_settlement(frame)
                    break

                # Step 4: Milk Foam Hold-Balance QTE ('牛奶打发' — OCR or verified 2-frame golden band + star)
                g_range, s_y = CoffeeQTEAnalyzer.detect_milk_foam_state(
                    frame, self.ROI_VERTICAL_QTE_BAR, self.ROI_STEP4_STAR
                )
                gold_band_valid = g_range is not None and (65 <= (g_range[1] - g_range[0]) <= 165)
                is_step4 = self._hits_have(full_hits, ("牛奶打发", "打发牛奶", "Step4", "Step 4")) is not None
                if (
                    not is_step4
                    and gold_band_valid
                    and s_y is not None
                    and self._hits_have(full_hits, ("咖啡豆&杯型", "配料选择", "精确火候", "火候控制")) is None
                ):
                    self.ctx.sleep(0.12)
                    g2, s2 = CoffeeQTEAnalyzer.detect_milk_foam_state(
                        self.ctx.controller.capture_fast(), self.ROI_VERTICAL_QTE_BAR, self.ROI_STEP4_STAR
                    )
                    is_step4 = g2 is not None and (65 <= (g2[1] - g2[0]) <= 165) and s2 is not None
                if is_step4:
                    self._perform_milk_foam_qte(frame)
                    expect_order_slide = True
                    self.ctx.sleep(0.85)
                    continue

                # Step 3: Vertical Heat Control QTE ('精确火候' / '火候控制')
                if self._hits_have(full_hits, ("精确火候", "火候控制")) is not None:
                    self._perform_vertical_heat_qte(frame)
                    if not cup_counted:
                        cups_this_run += 1
                        self._cups_served += 1
                        cup_counted = True
                    expect_order_slide = True
                    self.ctx.sleep(1.35)
                    continue

                # Step 1: 咖啡豆 & 杯型 (wait for Row 1 slide-up to settle before matching!)
                if self._hits_have(full_hits, ("咖啡豆&杯型", "咖啡豆"), Rect(20, 120, 1650, 920)) is not None:
                    stable_frame = self._wait_order_row1_stable(
                        last_order_frame, expect_new_order=expect_order_slide
                    )
                    expect_order_slide = False
                    bean = self._match_best_card(stable_frame, 0, self.STEP1_BEANS, min_score=0.52)
                    cup = self._match_best_card(stable_frame, 1, self.STEP1_CUPS, min_score=0.62)
                    if bean is None:
                        # Row 1 may still be empty/transitioning; re-check next tick instead of blind click
                        self.ctx.sleep(0.3)
                        continue
                    last_order_frame = stable_frame
                    cup_counted = False
                    step1_had_cup = cup is not None
                    chosen_cup = cup if cup is not None else (self.STEP1_CUPS[0][0], self.STEP1_CUPS[0][1], 0.0)
                    self.ctx.log(
                        f"[咖啡工坊] Step1 匹配订单：{bean[0]}({bean[2]:.2f}) + "
                        f"{chosen_cup[0]}({chosen_cup[2]:.2f})"
                    )
                    self.ctx.controller.click_rect(bean[1])
                    self.ctx.sleep(0.16)
                    self.ctx.controller.click_rect(chosen_cup[1])
                    self.ctx.sleep(0.16)
                    next_btn = self._hits_have(full_hits, ("下一步",), self.ROI_STATION_PANEL)
                    self.ctx.controller.click_rect(next_btn) if next_btn else self.ctx.controller.click(
                        self.PT_NEXT_STEP
                    )
                    self.ctx.sleep(0.65)
                    continue

                # Step 2: 配料选择 (exclude Slot 2 if it was already matched as a Cup on Step 1!)
                if self._hits_have(full_hits, ("配料选择", "基础配料选择")) is not None:
                    slot_order = (2, 3) if step1_had_cup else (1, 2, 3)
                    picked_names: list[str] = []
                    picked_rects: list[Rect] = []
                    for s_idx in slot_order:
                        ing = self._match_best_card(frame, s_idx, self.STEP2_INGREDIENTS, min_score=0.74)
                        if ing is not None and ing[0] not in picked_names:
                            picked_names.append(ing[0])
                            picked_rects.append(ing[1])
                    self.ctx.log(f"[咖啡工坊] Step2 匹配配料：{picked_names or ['无额外配料']}")
                    for r in picked_rects:
                        self.ctx.controller.click_rect(r)
                        self.ctx.sleep(0.16)
                    next_btn = self._hits_have(full_hits, ("下一步", "出品", "完成制作"), self.ROI_STATION_PANEL)
                    self.ctx.controller.click_rect(next_btn) if next_btn else self.ctx.controller.click(
                        self.PT_NEXT_STEP
                    )
                    # Peak Shift (峰值营业) finishes the cup directly after Step 2 (no Step 3/4),
                    # so arm order slide-up wait and count the served cup here as well.
                    if cfg.mode == "peak" and not cup_counted:
                        cups_this_run += 1
                        self._cups_served += 1
                        cup_counted = True
                    expect_order_slide = True
                    self.ctx.sleep(0.65 if cfg.mode == "peak" else 0.90)
                    continue

                now_m = time.monotonic()
                if now_m - last_unknown_log >= 4.0:
                    sample_txt = [t for t, _, _ in full_hits if "UID" not in t and "ms" not in t][:8]
                    self.ctx.log(f"[咖啡工坊] 等待界面过渡：{sample_txt}")
                    last_unknown_log = now_m
                self.ctx.sleep(0.45)

            self._runs_completed += 1

        return NodeResult.ok("finished")

    def _handle_settlement(self, frame: np.ndarray, *, force_skip: bool = False) -> None:
        """Handle both 1-stage (Daily) and 2-stage (Peak: Rating -> Reward/Exit) settlement screens."""
        cfg = self.ctx.profile.coffee_workshop
        want_claim = cfg.claim_rewards and not force_skip

        # Wait briefly for settlement animations/buttons to finish fading in
        cur_frame = frame
        for _ in range(5):
            if self.ctx.should_stop():
                return
            hits = self.ctx.vision.ocr_text(cur_frame)
            if self._hits_have(hits, ("日常营业", "峰值营业"), Rect(60, 60, 520, 180)) is not None:
                return

            has_stage2_btns = (
                self._hits_have(
                    hits,
                    ("跳过并退出", "领取奖励", "退出结算", "重新挑战", "离开", "退出"),
                    Rect(400, 860, 1520, 1060),
                )
                is not None
            )
            has_stage1_continue = (
                self._hits_have(hits, ("点击空白", "营业评价", "完成订单数量", "完成时间")) is not None
            )

            # Stage 1 (Peak Shift summary / rating card) -> click blank area to advance to Stage 2
            if has_stage1_continue and not has_stage2_btns:
                self.ctx.log("[咖啡工坊] 结算第一阶段（评分汇总），点击继续进入领奖/退出页")
                self.ctx.controller.click(Point(960, 920))
                self.ctx.sleep(1.8)
                cur_frame = self.ctx.controller.capture()
                continue

            # Buttons still fading in on initial '营业完成' flash -> wait a beat and re-read
            if not has_stage2_btns:
                self.ctx.sleep(1.0)
                cur_frame = self.ctx.controller.capture()
                continue

            # Stage 2: Claim rewards or zero-cost safe exit
            if want_claim:
                claim_btn = self._hits_have(hits, ("领取奖励", "领取"), Rect(900, 860, 1600, 1060))
                if claim_btn is not None:
                    self.ctx.controller.click_rect(claim_btn)
                    self.ctx.sleep(1.6)
                    post = self.ctx.controller.capture()
                    if not self._check_refill_modal(post):
                        self._rewards_claimed += 1
                        return
                    # Refill modal cancelled -> fall back to safe exit on next loop pass
                    want_claim = False
                    cur_frame = self.ctx.controller.capture()
                    continue

            skip_btn = self._hits_have(
                hits, ("跳过并退出", "退出结算", "离开", "退出"), Rect(400, 860, 1100, 1060)
            )
            if skip_btn is not None:
                self.ctx.controller.click_rect(skip_btn)
                self.ctx.sleep(2.0)
                cur_frame = self.ctx.controller.capture()
                post_hits = self.ctx.vision.ocr_text(cur_frame)
                if self._hits_have(post_hits, ("跳过并退出", "重新挑战", "领取奖励")) is None:
                    return
                continue

            self.ctx.controller.click(Point(960, 920))
            self.ctx.sleep(1.4)
            cur_frame = self.ctx.controller.capture()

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
