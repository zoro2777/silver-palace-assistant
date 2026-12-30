"""Computer vision utilities: ROI crop, OpenCV template matching, and lazy RapidOCR."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from sp_assistant.core.resolution import BASE_HEIGHT, BASE_WIDTH, Point, Rect

# Bottom-left UID & latency HUD region in 1920x1080 logical coordinates (privacy mask)
UID_MASK_RECT_1080P = Rect(0, 1020, 360, 1080)


def mask_uid_region(frame: np.ndarray) -> np.ndarray:
    """Return a copy of `frame` with the bottom-left UID/network HUD blacked out.

    Automatically scales the 1080p logical UID mask to match `frame`'s actual resolution.
    """
    out = frame.copy()
    h, w = out.shape[:2]
    if h <= 0 or w <= 0:
        return out
    sx = w / float(BASE_WIDTH)
    sy = h / float(BASE_HEIGHT)
    x1 = max(0, min(w, round(UID_MASK_RECT_1080P.x1 * sx)))
    y1 = max(0, min(h, round(UID_MASK_RECT_1080P.y1 * sy)))
    x2 = max(x1, min(w, round(UID_MASK_RECT_1080P.x2 * sx)))
    y2 = max(y1, min(h, round(UID_MASK_RECT_1080P.y2 * sy)))
    out[y1:y2, x1:x2] = 0
    return out


def save_image_safe(frame: np.ndarray, out_path: Path, mask_uid: bool = True) -> Path:
    """Encode and save a BGR image safely (Unicode-path friendly) with mandatory UID masking."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img = mask_uid_region(frame) if mask_uid else frame
    ok, encoded = cv2.imencode(out_path.suffix or ".png", img)
    if not ok:
        raise RuntimeError(f"Failed to encode image for {out_path}")
    out_path.write_bytes(encoded.tobytes())
    return out_path


@dataclass
class MatchResult:
    found: bool
    score: float
    rect: Rect | None = None
    text: str = ""

    @property
    def center(self) -> Point | None:
        return self.rect.center if self.rect else None


def crop_roi(frame: np.ndarray, rect: Rect) -> np.ndarray:
    h, w = frame.shape[:2]
    x1 = max(0, min(w, rect.x1))
    y1 = max(0, min(h, rect.y1))
    x2 = max(x1, min(w, rect.x2))
    y2 = max(y1, min(h, rect.y2))
    return frame[y1:y2, x1:x2]


def lcs_ratio(needle: str, haystack: str) -> float:
    """Longest common subsequence ratio relative to needle length (like zzz_o)."""
    if not needle:
        return 1.0
    if not haystack:
        return 0.0
    n, m = len(needle), len(haystack)
    dp = [0] * (m + 1)
    for ch in needle:
        prev = 0
        for j, hc in enumerate(haystack, start=1):
            temp = dp[j]
            if ch == hc:
                dp[j] = prev + 1
            elif dp[j - 1] > dp[j]:
                dp[j] = dp[j - 1]
            prev = temp
    return dp[m] / float(n)


class VisionEngine:
    """OpenCV template matcher + pluggable lazy-loaded OCR engine."""

    def __init__(self, templates_dir: Path | None = None) -> None:
        self.templates_dir = templates_dir
        self._ocr_engine = None
        self._ocr_loaded = False
        self._template_cache: dict[str, np.ndarray] = {}

    def _ensure_ocr(self):
        if self._ocr_loaded:
            return self._ocr_engine
        self._ocr_loaded = True
        try:
            from rapidocr_onnxruntime import RapidOCR

            # Game UI text is horizontal; disabling angle classification speeds up OCR ~2x.
            self._ocr_engine = RapidOCR(use_cls=False)
        except Exception:
            self._ocr_engine = None
        return self._ocr_engine

    @property
    def ocr_available(self) -> bool:
        return self._ensure_ocr() is not None

    def ocr_rect(self, frame: np.ndarray, rect: Rect) -> list[tuple[str, float, Rect]]:
        """Run OCR inside rect and return [(text, confidence, global_rect), ...]."""
        ocr = self._ensure_ocr()
        if ocr is None:
            return []
        h, w = frame.shape[:2]
        pad = 12 if (rect.width < 260 or rect.height < 90) else 0
        padded = Rect(
            max(0, rect.x1 - pad),
            max(0, rect.y1 - pad),
            min(w, rect.x2 + pad),
            min(h, rect.y2 + pad),
        )
        roi = crop_roi(frame, padded)
        if roi.size == 0:
            return []
        res, _ = ocr(roi)
        if not res:
            return []
        hits: list[tuple[str, float, Rect]] = []
        for item in res:
            box, text, conf = item[0], str(item[1]), float(item[2])
            xs = [int(p[0]) for p in box]
            ys = [int(p[1]) for p in box]
            global_rect = Rect(
                padded.x1 + min(xs),
                padded.y1 + min(ys),
                padded.x1 + max(xs),
                padded.y1 + max(ys),
            )
            hits.append((text, conf, global_rect))
        return hits

    def ocr_text(self, frame: np.ndarray) -> list[tuple[str, float, Rect]]:
        """Run OCR over the full frame and return [(text, confidence, global_rect), ...]."""
        if frame is None or frame.size == 0:
            return []
        h, w = frame.shape[:2]
        return self.ocr_rect(frame, Rect(0, 0, w, h))

    def find_text(
        self,
        frame: np.ndarray,
        rect: Rect,
        target: str,
        lcs_threshold: float = 0.6,
    ) -> MatchResult:
        hits = self.ocr_rect(frame, rect)
        best_score = 0.0
        best_rect: Rect | None = None
        best_text = ""
        for text, _conf, g_rect in hits:
            score = lcs_ratio(target, text)
            if score > best_score:
                best_score = score
                best_rect = g_rect
                best_text = text
        return MatchResult(
            found=best_score >= lcs_threshold,
            score=round(best_score, 4),
            rect=best_rect,
            text=best_text,
        )

    def _load_template(self, rel_path: str) -> np.ndarray | None:
        if rel_path in self._template_cache:
            return self._template_cache[rel_path]
        if self.templates_dir is None:
            return None
        full_path = self.templates_dir / rel_path
        if not full_path.exists():
            return None
        data = np.fromfile(str(full_path), dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        if img is not None:
            self._template_cache[rel_path] = img
        return img

    def match_template(
        self,
        frame: np.ndarray,
        template: np.ndarray | str,
        rect: Rect | None = None,
        threshold: float = 0.78,
    ) -> MatchResult:
        tpl = self._load_template(template) if isinstance(template, str) else template
        if tpl is None or tpl.size == 0:
            return MatchResult(found=False, score=0.0)
        offset_x = rect.x1 if rect else 0
        offset_y = rect.y1 if rect else 0
        region = crop_roi(frame, rect) if rect else frame
        if region.shape[0] < tpl.shape[0] or region.shape[1] < tpl.shape[1]:
            return MatchResult(found=False, score=0.0)
        res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        th, tw = tpl.shape[:2]
        hit_rect = Rect(
            offset_x + max_loc[0],
            offset_y + max_loc[1],
            offset_x + max_loc[0] + tw,
            offset_y + max_loc[1] + th,
        )
        return MatchResult(found=float(max_val) >= threshold, score=round(float(max_val), 4), rect=hit_rect)

    def match_hsv_ratio(
        self,
        frame: np.ndarray,
        rect: Rect,
        hsv_lower: tuple[int, int, int],
        hsv_upper: tuple[int, int, int],
        min_ratio: float = 0.12,
    ) -> MatchResult:
        """Detect bright cues (e.g., parry flash, red dot badge, burst gauge) by HSV coverage."""
        roi = crop_roi(frame, rect)
        if roi.size == 0:
            return MatchResult(found=False, score=0.0)
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        mask = cv2.inRange(hsv, np.array(hsv_lower, dtype=np.uint8), np.array(hsv_upper, dtype=np.uint8))
        ratio = float(np.count_nonzero(mask)) / float(mask.size)
        return MatchResult(found=ratio >= min_ratio, score=round(ratio, 4), rect=rect)
