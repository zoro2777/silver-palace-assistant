"""Global semantic safety redline guard for payment, top-up, gacha, and crystal refill screens.

Prevents automation from ever interacting with real-money top-up, Philosopher's Stone,
paid bundles, gacha pulls, or Reactor Crystal refills. On violation, logs an alert,
attempts safe ESC evacuation, and raises RedlineViolationError (never silently ignored).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from sp_assistant.core.context import SPContext
    from sp_assistant.core.resolution import Rect
    from sp_assistant.core.vision import VisionEngine


@dataclass(frozen=True)
class RedlineViolation:
    category: str  # "payment" | "gacha" | "crystal_refill"
    keyword: str
    matched_text: str
    rect: Rect | None = None


class RedlineViolationError(RuntimeError):
    """Raised when automation encounters a forbidden payment/gacha/crystal screen."""

    def __init__(self, violation: RedlineViolation) -> None:
        self.violation = violation
        super().__init__(
            f"ERR:REDLINE_BLOCKED [{violation.category}] 命中禁区词 '{violation.keyword}' (OCR: '{violation.matched_text}')"
        )


PAYMENT_KEYWORDS: tuple[str, ...] = (
    "哲人石",
    "哲石炼取",
    "礼包中心",
    "首充",
    "商城充值",
    "充值中心",
    "确认支付",
    "立即支付",
    "微信支付",
    "支付宝",
    "购买等级",
    "查看真理的蓝图",
    "充值金额",
    "扫码支付",
)

# Payment-exclusive context keywords that confirm a currency symbol ('¥'/'￥') is a real top-up screen
# (excludes generic '购买' which also appears in in-game coin shops like 桌边服务 / 银河商港)
PAYMENT_CURRENCY_CONTEXT_KEYWORDS: tuple[str, ...] = (
    "充值",
    "支付",
    "礼包",
    "月卡",
    "首充",
    "实付",
    "订单",
    "扫码",
    "人民币",
    "CNY",
)

# Matches genuine CNY price tags (e.g. '¥6.00', '￥30.00', '¥648') while rejecting single-glyph icon noise like '￥8'
_DECIMAL_CURRENCY_RE = re.compile(r"[¥￥]\s*\d+\.\d{2}(?:\D|$)")
_TIER_CURRENCY_RE = re.compile(r"[¥￥]\s*(?:6|12|18|30|68|98|128|198|328|648)(?:\.00)?(?:\D|$)")

GACHA_KEYWORDS: tuple[str, ...] = (
    "破幕1次",
    "破幕10次",
    "破幕十次",
    "破幕一次",
    "唤幕",
    "十连",
)

CRYSTAL_KEYWORDS: tuple[str, ...] = (
    "反应釜晶体",
)


class RedlineGuard:
    """Semantic OCR guard that detects payment/gacha/crystal modals without blocking benign HUD areas."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        block_payment: bool = True,
        block_gacha: bool = True,
        block_crystal_refill: bool = True,
    ) -> None:
        self.enabled = enabled
        self.block_payment = block_payment
        self.block_gacha = block_gacha
        self.block_crystal_refill = block_crystal_refill

    def scan_ocr_hits(self, hits: list[tuple[str, float, Any]]) -> RedlineViolation | None:
        """Scan `(text, conf, rect)` tuples and return the first redline hit, if any."""
        if not self.enabled or not hits:
            return None

        currency_tier_hits: list[tuple[str, Any]] = []
        has_payment_context = False

        for raw_text, conf, rect in hits:
            compact = raw_text.replace(" ", "").replace("「", "").replace("」", "")
            if not compact:
                continue
            if self.block_payment:
                for kw in PAYMENT_KEYWORDS:
                    if kw in compact:
                        return RedlineViolation("payment", kw, raw_text, rect)
                if any(ctx_kw in compact for ctx_kw in PAYMENT_CURRENCY_CONTEXT_KEYWORDS):
                    has_payment_context = True
                if conf >= 0.85 and _DECIMAL_CURRENCY_RE.search(compact):
                    return RedlineViolation("payment", "CNY_PRICE", raw_text, rect)
                if conf >= 0.80 and _TIER_CURRENCY_RE.search(compact):
                    currency_tier_hits.append((raw_text, rect))
            if self.block_gacha:
                for kw in GACHA_KEYWORDS:
                    if kw in compact:
                        return RedlineViolation("gacha", kw, raw_text, rect)
            if self.block_crystal_refill:
                for kw in CRYSTAL_KEYWORDS:
                    if kw in compact:
                        return RedlineViolation("crystal_refill", kw, raw_text, rect)

        # Require >=2 real CNY tier tags (e.g. ¥68 + ¥198 top-up grid) OR explicit payment context + tier tag
        if self.block_payment and currency_tier_hits:
            if len(currency_tier_hits) >= 2 or has_payment_context:
                raw_text, rect = currency_tier_hits[0]
                return RedlineViolation("payment", "CNY_TIER", raw_text, rect)
        return None

    def scan_frame(self, frame: np.ndarray, vision: VisionEngine) -> RedlineViolation | None:
        if not self.enabled or frame is None or frame.size == 0:
            return None
        try:
            hits = vision.ocr_text(frame)
        except Exception:
            return None
        return self.scan_ocr_hits(hits)

    def guard_and_evacuate(
        self,
        ctx: SPContext,
        frame: np.ndarray | None = None,
        *,
        ocr_hits: list[tuple[str, float, Any]] | None = None,
        max_esc: int = 3,
    ) -> None:
        """Inspect current frame/OCR hits; if redline triggered, press ESC to retreat and raise."""
        if not self.enabled:
            return
        violation = (
            self.scan_ocr_hits(ocr_hits)
            if ocr_hits is not None
            else (self.scan_frame(frame, ctx.vision) if frame is not None else None)
        )
        if violation is None:
            return

        ctx.log(
            f"[安全红线] 拦截到禁止界面 [{violation.category}]："
            f"命中 '{violation.keyword}'（OCR='{violation.matched_text}'），立即执行 ESC 撤离！"
        )
        for attempt in range(max_esc):
            if ctx.should_stop():
                break
            ctx.controller.key_press("esc")
            ctx.sleep(0.8)
            if ctx.dry_run:
                break
            try:
                post_frame = ctx.controller.capture()
                still_bad = self.scan_frame(post_frame, ctx.vision)
                if still_bad is None:
                    ctx.log(f"[安全红线] 第 {attempt + 1} 次 ESC 已安全撤离禁区界面")
                    break
            except Exception:
                break
        raise RedlineViolationError(violation)
