"""High-frequency async yellow/red flash detector & preemptive combat watcher.

Architecture inspired by ZenlessZoneZero-OneDragon (zzz_od):
- `AutoBattleDodgeContext` + `YoloStateEventEnum` (non-blocking lock, 20-35ms async polling,
  short event TTL, per-trigger cooldown, optional ONNX 3-class flash classifier plug-in).
- Built-in <2ms CV Starburst + Temporal-Spike + Bright-Core-Halo detector calibrated for
  Silver Palace 1080p combat: detects localized enemy yellow (谐振/招架) and red (闪避反击)
  flashes without missing small starbursts or false-triggering on static scene lights.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import cv2
import numpy as np

from sp_assistant.combat.audio_detector import WasapiAudioCueWatcher
from sp_assistant.core.resolution import Rect
from sp_assistant.core.win_controller import GameController

FlashKind = Literal["yellow", "red"]

# Central combat arena ROI at 1080p (excludes top boss HP bar, bottom HUD/skills, left wheel, right icons)
DEFAULT_FLASH_ROI = Rect(300, 140, 1620, 860)


@dataclass(frozen=True)
class FlashDetectionResult:
    """Single-frame flash classification output."""

    kind: FlashKind | None
    score: float = 0.0
    cluster_area: int = 0
    spike_area: int = 0
    timestamp: float = 0.0
    source: str = "cv"


class _OptionalOnnxFlashClassifier:
    """Optional ZZZ-OD-compatible ONNX 3-class classifier (0=none, 1=red, 2=yellow).

    Automatically activated if the user places a Silver Palace trained `.onnx` model
    under `assets/models/flash_classifier/*.onnx`.
    """

    def __init__(self, model_dir: Path | None = None, conf_threshold: float = 0.85) -> None:
        self._session = None
        self._input_name: str = ""
        self._input_hw: tuple[int, int] = (224, 224)
        self._conf_threshold = conf_threshold
        if model_dir is not None and model_dir.is_dir():
            onnx_files = sorted(model_dir.glob("*.onnx"))
            if onnx_files:
                self._try_load(onnx_files[0])

    @property
    def available(self) -> bool:
        return self._session is not None

    def _try_load(self, model_path: Path) -> None:
        try:
            import onnxruntime as ort

            sess = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
            inp = sess.get_inputs()[0]
            shape = inp.shape
            h = int(shape[2]) if len(shape) >= 4 and isinstance(shape[2], int) else 224
            w = int(shape[3]) if len(shape) >= 4 and isinstance(shape[3], int) else 224
            self._session = sess
            self._input_name = inp.name
            self._input_hw = (h, w)
        except Exception:
            self._session = None

    def predict(self, bgr_frame: np.ndarray, now: float) -> FlashDetectionResult | None:
        if self._session is None or bgr_frame is None or bgr_frame.size == 0:
            return None
        try:
            h, w = self._input_hw
            rgb = cv2.cvtColor(cv2.resize(bgr_frame, (w, h), interpolation=cv2.INTER_LINEAR), cv2.COLOR_BGR2RGB)
            tensor = (rgb.astype(np.float32) / 255.0).transpose(2, 0, 1)[np.newaxis, ...]
            outputs = self._session.run(None, {self._input_name: tensor})
            scores = np.squeeze(outputs[0]).astype(np.float32)
            if scores.ndim != 1 or scores.size < 3:
                return None
            # Softmax if logits are unnormalized
            if float(scores.max()) > 1.0 or float(scores.min()) < 0.0:
                ex = np.exp(scores - float(scores.max()))
                scores = ex / float(ex.sum())
            idx = int(np.argmax(scores))
            conf = float(scores[idx])
            if conf >= self._conf_threshold:
                if idx == 2:
                    return FlashDetectionResult("yellow", score=conf, timestamp=now, source="onnx")
                if idx == 1:
                    return FlashDetectionResult("red", score=conf, timestamp=now, source="onnx")
            return FlashDetectionResult(None, score=conf, timestamp=now, source="onnx")
        except Exception:
            return None


class FlashClassifierDetector:
    """Fast <2ms Yellow/Red combat flash detector combining ZZZ-OD ONNX hook + CV temporal starburst analysis.

    Why CV Starburst + Temporal Spike catches real flashes that static HSV ratio missed:
    1. Real yellow/red enemy warning flashes are localized starbursts (~0.15%–4% of the combat viewport),
       far smaller than naive whole-ROI ratio thresholds like 1.5%.
    2. Flashes consist of a vivid golden-yellow or crimson-red halo clustered around a blinding
       bright core (V >= 235), AND appear suddenly as a sharp frame-to-frame temporal spike compared
       to the EMA background baseline (rejecting static streetlamps, UI, and ambient glow).
    3. Also handles single-frame static detection cleanly when a strong bright localized cluster is present.
    """

    def __init__(
        self,
        roi: Rect = DEFAULT_FLASH_ROI,
        model_dir: Path | None = None,
        *,
        downscale: float = 0.5,
        ema_alpha: float = 0.25,
        spike_min_cluster: int = 200,
        spike_min_delta: int = 180,
        direct_min_cluster: int = 480,
        av_spike_min_cluster: int = 125,
        av_spike_min_delta: int = 115,
    ) -> None:
        self.roi = roi
        self.downscale = downscale
        self.ema_alpha = ema_alpha
        self.spike_min_cluster = spike_min_cluster
        self.spike_min_delta = spike_min_delta
        self.direct_min_cluster = direct_min_cluster
        self.av_spike_min_cluster = av_spike_min_cluster
        self.av_spike_min_delta = av_spike_min_delta
        self._onnx = _OptionalOnnxFlashClassifier(model_dir=model_dir)
        self._yellow_ema: float | None = None
        self._red_ema: float | None = None
        self._frame_count: int = 0
        self._kernel = np.ones((5, 5), np.uint8)

    def reset(self) -> None:
        self._yellow_ema = None
        self._red_ema = None
        self._frame_count = 0

    def _find_best_starburst_cluster(
        self,
        color_mask: np.ndarray,
        core_mask: np.ndarray,
        *,
        min_cluster_area: int | None = None,
        min_core_px: int = 14,
    ) -> tuple[int, int]:
        """Return (best_cluster_area, total_mask_pixels) for clusters backed by a bright core."""
        area_floor = self.spike_min_cluster if min_cluster_area is None else min_cluster_area
        total_px = int(cv2.countNonZero(color_mask))
        if total_px < area_floor:
            return 0, total_px

        closed = cv2.morphologyEx(color_mask, cv2.MORPH_CLOSE, self._kernel)
        num_labels, _labels, stats, _centroids = cv2.connectedComponentsWithStats(closed)
        best_area = 0
        h, w = color_mask.shape[:2]

        for idx in range(1, num_labels):
            area = int(stats[idx, cv2.CC_STAT_AREA])
            if area < area_floor:
                continue
            x = int(stats[idx, cv2.CC_STAT_LEFT])
            y = int(stats[idx, cv2.CC_STAT_TOP])
            bw = int(stats[idx, cv2.CC_STAT_WIDTH])
            bh = int(stats[idx, cv2.CC_STAT_HEIGHT])
            # Pad bounding box slightly so a white-hot center enclosed by a colored ring is counted
            x1, y1 = max(0, x - 6), max(0, y - 6)
            x2, y2 = min(w, x + bw + 6), min(h, y + bh + 6)
            core_px = int(cv2.countNonZero(core_mask[y1:y2, x1:x2]))
            if core_px >= min_core_px:
                if area > best_area:
                    best_area = area
        return best_area, total_px

    def detect(
        self,
        frame: np.ndarray,
        now: float | None = None,
        *,
        use_temporal: bool = True,
        audio_cue_recent: bool = False,
    ) -> FlashDetectionResult:
        """Classify a 1080p BGR combat frame as 'yellow', 'red', or None."""
        ts = time.perf_counter() if now is None else now
        if frame is None or frame.size == 0:
            return FlashDetectionResult(None, timestamp=ts)

        # 1. Optional ONNX classifier (ZZZ-OD style) if a trained model is installed
        if self._onnx.available:
            onnx_res = self._onnx.predict(frame, ts)
            if onnx_res is not None and onnx_res.kind is not None:
                return onnx_res

        fh, fw = frame.shape[:2]
        x1 = max(0, min(fw, self.roi.x1))
        y1 = max(0, min(fh, self.roi.y1))
        x2 = max(x1, min(fw, self.roi.x2))
        y2 = max(y1, min(fh, self.roi.y2))
        crop = frame[y1:y2, x1:x2]
        if crop.size == 0:
            return FlashDetectionResult(None, timestamp=ts)

        if self.downscale != 1.0:
            crop = cv2.resize(
                crop,
                (max(1, int(crop.shape[1] * self.downscale)), max(1, int(crop.shape[0] * self.downscale))),
                interpolation=cv2.INTER_NEAREST,
            )

        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)

        # True white-hot starburst core (blinding near-white center) rejects character orange/red fire VFX!
        white_core_mask = cv2.inRange(hsv, np.array([0, 0, 240]), np.array([180, 105, 255]))
        bright_core_mask = cv2.inRange(hsv, np.array([0, 0, 232]), np.array([180, 255, 255]))
        active_core_mask = white_core_mask if use_temporal else bright_core_mask

        # Yellow/Gold starburst rays (H 19..36 excludes orange fire VFX H 8..18!)
        cluster_floor = self.av_spike_min_cluster if audio_cue_recent else self.spike_min_cluster
        yellow_mask = cv2.inRange(hsv, np.array([19, 155, 225]), np.array([36, 255, 255]))
        y_cluster, y_total = self._find_best_starburst_cluster(
            yellow_mask, active_core_mask, min_cluster_area=cluster_floor
        )

        # Crimson/Red starburst rays (H 0..6 or 174..180 excludes orange fire VFX!)
        red_lo = cv2.inRange(hsv, np.array([0, 170, 215]), np.array([6, 255, 255]))
        red_hi = cv2.inRange(hsv, np.array([174, 170, 215]), np.array([180, 255, 255]))
        red_mask = cv2.bitwise_or(red_lo, red_hi)
        r_cluster, r_total = self._find_best_starburst_cluster(
            red_mask, active_core_mask, min_cluster_area=cluster_floor
        )

        # Temporal spike calculation against rolling EMA baseline
        self._frame_count += 1
        y_base = float(y_total) if self._yellow_ema is None else self._yellow_ema
        r_base = float(r_total) if self._red_ema is None else self._red_ema
        y_spike = int(max(0.0, y_total - y_base))
        r_spike = int(max(0.0, r_total - r_base))

        # Update EMA slowly (cap sudden spikes from polluting the baseline immediately)
        if use_temporal:
            if self._yellow_ema is None:
                self._yellow_ema = float(y_total)
                self._red_ema = float(r_total)
            else:
                self._yellow_ema = (1.0 - self.ema_alpha) * self._yellow_ema + self.ema_alpha * min(
                    float(y_total), self._yellow_ema + 220.0
                )
                self._red_ema = (1.0 - self.ema_alpha) * self._red_ema + self.ema_alpha * min(
                    float(r_total), self._red_ema + 220.0
                )

        # Yellow has priority over Red (parry/resonance > dodge counter, matching ZZZ-OD & Silver Palace)
        yellow_spike_hit = (
            use_temporal
            and self._frame_count >= 2
            and y_cluster >= self.spike_min_cluster
            and y_spike >= self.spike_min_delta
            and y_total >= max(self.spike_min_cluster, int(y_base * 1.85))
        )
        yellow_av_hit = (
            use_temporal
            and audio_cue_recent
            and self._frame_count >= 2
            and y_cluster >= self.av_spike_min_cluster
            and y_spike >= self.av_spike_min_delta
            and y_total >= max(self.av_spike_min_cluster, int(y_base * 1.45))
        )
        yellow_direct_hit = (not use_temporal) and y_cluster >= self.direct_min_cluster

        if yellow_spike_hit or yellow_av_hit or yellow_direct_hit:
            score = min(1.0, max(y_cluster / max(1, self.direct_min_cluster), y_spike / 450.0))
            src = "av_fusion" if (yellow_av_hit and not yellow_spike_hit) else "cv"
            return FlashDetectionResult(
                "yellow",
                score=round(score, 3),
                cluster_area=y_cluster,
                spike_area=y_spike,
                timestamp=ts,
                source=src,
            )

        red_spike_hit = (
            use_temporal
            and self._frame_count >= 2
            and r_cluster >= self.spike_min_cluster
            and r_spike >= self.spike_min_delta
            and r_total >= max(self.spike_min_cluster, int(r_base * 1.85))
        )
        red_av_hit = (
            use_temporal
            and audio_cue_recent
            and self._frame_count >= 2
            and r_cluster >= self.av_spike_min_cluster
            and r_spike >= self.av_spike_min_delta
            and r_total >= max(self.av_spike_min_cluster, int(r_base * 1.45))
        )
        red_direct_hit = (not use_temporal) and r_cluster >= self.direct_min_cluster

        if red_spike_hit or red_av_hit or red_direct_hit:
            score = min(1.0, max(r_cluster / max(1, self.direct_min_cluster), r_spike / 450.0))
            src = "av_fusion" if (red_av_hit and not red_spike_hit) else "cv"
            return FlashDetectionResult(
                "red",
                score=round(score, 3),
                cluster_area=r_cluster,
                spike_area=r_spike,
                timestamp=ts,
                source=src,
            )

        return FlashDetectionResult(None, timestamp=ts, source="cv")


class AsyncFlashWatcher:
    """ZZZ-OD-style dedicated background daemon polling combat flashes at ~28-30 Hz.

    Decouples flash detection from multi-step combo sleeps so AutoBattleOperator and
    HilbertHotelTask can preemptively react to yellow/red flashes within ~35ms.
    """

    def __init__(
        self,
        controller: GameController,
        detector: FlashClassifierDetector | None = None,
        *,
        check_interval_sec: float = 0.035,
        cooldown_sec: float = 1.05,
        global_cooldown_sec: float = 0.95,
        event_ttl_sec: float = 0.45,
        enable_audio: bool = False,
        audio_watcher: WasapiAudioCueWatcher | None = None,
    ) -> None:
        self.controller = controller
        self.detector = detector or FlashClassifierDetector()
        self.check_interval_sec = max(0.015, float(check_interval_sec))
        self.cooldown_sec = max(0.15, float(cooldown_sec))
        self.global_cooldown_sec = max(0.15, float(global_cooldown_sec))
        self.event_ttl_sec = max(0.15, float(event_ttl_sec))
        self.enable_audio = enable_audio
        self._audio_watcher: WasapiAudioCueWatcher | None = audio_watcher or (
            WasapiAudioCueWatcher() if enable_audio else None
        )

        self._stop_event = threading.Event()
        self._check_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._thread: threading.Thread | None = None

        self._pending_cue: str | None = None
        self._pending_expires_at: float = 0.0
        self._last_trigger_at: dict[str, float] = {"parry_flash": -1e9, "red_flash": -1e9}
        self._last_any_trigger_at: float = -1e9

        self.frames_checked: int = 0
        self.yellow_detections: int = 0
        self.red_detections: int = 0
        self.av_fused_detections: int = 0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self.detector.reset()
        self.frames_checked = 0
        self.yellow_detections = 0
        self.red_detections = 0
        self.av_fused_detections = 0
        with self._state_lock:
            self._pending_cue = None
            self._pending_expires_at = 0.0
            self._last_trigger_at = {"parry_flash": -1e9, "red_flash": -1e9}
            self._last_any_trigger_at = -1e9
        if self._audio_watcher is not None and self.enable_audio:
            self._audio_watcher.start()
        self._thread = threading.Thread(target=self._loop, name="sp_flash_watcher", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        self._thread = None
        if self._audio_watcher is not None:
            self._audio_watcher.stop()

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            t0 = time.monotonic()
            if self._check_lock.acquire(blocking=False):
                try:
                    frame = self.controller.capture_fast()
                    audio_recent = (
                        self._audio_watcher.get_recent_cue(now=t0, window_sec=0.20) is not None
                        if self._audio_watcher is not None
                        else False
                    )
                    res = self.detector.detect(
                        frame,
                        now=t0,
                        use_temporal=True,
                        audio_cue_recent=audio_recent,
                    )
                    self.frames_checked += 1
                    if res.kind is not None:
                        cue = "parry_flash" if res.kind == "yellow" else "red_flash"
                        with self._state_lock:
                            per_cue_ready = (t0 - self._last_trigger_at[cue]) >= self.cooldown_sec
                            global_ready = (t0 - self._last_any_trigger_at) >= self.global_cooldown_sec
                            if per_cue_ready and global_ready:
                                self._last_trigger_at[cue] = t0
                                self._last_any_trigger_at = t0
                                self._pending_cue = cue
                                self._pending_expires_at = t0 + self.event_ttl_sec
                                if cue == "parry_flash":
                                    self.yellow_detections += 1
                                else:
                                    self.red_detections += 1
                                if res.source == "av_fusion":
                                    self.av_fused_detections += 1
                except Exception:
                    pass
                finally:
                    self._check_lock.release()
            dt = time.monotonic() - t0
            sleep_rem = self.check_interval_sec - dt
            if sleep_rem > 0:
                self._stop_event.wait(sleep_rem)

    def has_pending_flash(self) -> bool:
        now = time.monotonic()
        with self._state_lock:
            if self._pending_cue is None:
                return False
            if now >= self._pending_expires_at:
                self._pending_cue = None
                return False
            return True

    def consume_flash(self) -> str | None:
        """Consume and return the highest-priority pending flash cue ('parry_flash' | 'red_flash')."""
        now = time.monotonic()
        with self._state_lock:
            if self._pending_cue is None:
                return None
            if now >= self._pending_expires_at:
                self._pending_cue = None
                return None
            cue = self._pending_cue
            self._pending_cue = None
            self._pending_expires_at = 0.0
            return cue
