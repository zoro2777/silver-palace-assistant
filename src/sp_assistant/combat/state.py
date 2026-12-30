"""Real-time combat state tracker, TTL buff/flag store, and 1080p visual cue detector.

Inspired by zzz_o's StateRecorder + AutoBattleCustomContext (set_state/clear_state)
and throttled visual battle state detection.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

import numpy as np

from sp_assistant.core.resolution import Rect
from sp_assistant.core.vision import VisionEngine, crop_roi, lcs_ratio


@dataclass
class StateEntry:
    """A custom named combat state/buff flag with optional TTL expiry."""

    name: str
    set_at: float
    expires_at: float | None = None
    value: int = 1

    def is_expired(self, now: float) -> bool:
        return self.expires_at is not None and now >= self.expires_at

    def remaining(self, now: float) -> float:
        if self.expires_at is None:
            return float("inf")
        return max(0.0, self.expires_at - now)


@dataclass(frozen=True)
class BattleCueROIs:
    """1080p normalized ROIs for real-time combat visual cue detection."""

    parry_flash: Rect = Rect(520, 200, 1400, 740)
    red_flash: Rect = Rect(520, 200, 1400, 740)
    execution_prompt: Rect = Rect(840, 630, 1080, 750)
    low_hp_warning: Rect = Rect(710, 965, 1210, 1010)
    skill_ready: Rect = Rect(1520, 910, 1640, 1020)
    ultimate_ready: Rect = Rect(1670, 895, 1810, 1030)
    battle_end: Rect = Rect(720, 120, 1200, 240)
    target_lock: Rect = Rect(760, 260, 1160, 660)


DEFAULT_CUE_ROIS = BattleCueROIs()


def detect_flash_reaction(
    frame: np.ndarray,
    vision: VisionEngine,
    rois: BattleCueROIs = DEFAULT_CUE_ROIS,
) -> str | None:
    """Fast <1ms HSV flash cue detector for real-time combat loops (zero OCR).

    Returns:
        'yellow' -> enemy yellow/gold flash (click RMB to Parry/Resonance 谐振)
        'red'    -> enemy crimson/red flash (press Shift dodge + fast LMB Dodge Counter 闪避反击)
        None     -> no flash cue detected
    """
    if frame is None or frame.size == 0:
        return None
    yellow = vision.match_hsv_ratio(
        frame, rois.parry_flash, (16, 165, 225), (36, 255, 255), min_ratio=0.015
    )
    if yellow.found:
        return "yellow"

    red_lo = vision.match_hsv_ratio(
        frame, rois.red_flash, (0, 175, 215), (8, 255, 255), min_ratio=0.015
    )
    red_hi = vision.match_hsv_ratio(
        frame, rois.red_flash, (172, 175, 215), (180, 255, 255), min_ratio=0.015
    )
    if red_lo.found or red_hi.found:
        return "red"
    return None

_DEFAULT_ACTION_ENERGY_GAIN: dict[str, float] = {
    "attack": 7.5,
    "attack_fallback": 6.0,
    "heavy": 12.0,
    "skill": 24.0,
    "dodge": 8.0,
    "parry": 25.0,
    "ambush": 18.0,
    "execute": 20.0,
}


class BattleStateTracker:
    """Tracks squad slot, cooldowns, energy, TTL state flags, and visual combat cues."""

    def __init__(
        self,
        members: list[str],
        rois: BattleCueROIs = DEFAULT_CUE_ROIS,
        initial_energy: float = 100.0,
    ) -> None:
        if not members:
            raise ValueError("BattleStateTracker requires at least one team member")
        self.members: list[str] = list(members)
        self.rois: BattleCueROIs = rois
        self.initial_energy: float = float(max(0.0, min(100.0, initial_energy)))

        self.active_slot: int = 1
        self._op_ready_at: dict[tuple[str, str], float] = {}
        self._energy: dict[str, float] = {}
        self._states: dict[str, StateEntry] = {}
        self._rule_ready_at: dict[str, float] = {}
        self._cues: dict[str, float] = {}  # cue_name -> expires_at

        # Throttling timestamps for live visual polling and periodic utility ticks
        self._last_vision_poll: float = -1e9
        self._last_ocr_poll: float = -1e9
        self._last_battle_end_poll: float = -1e9
        self._last_lock_at: float = -1e9
        self._last_recenter_at: float = 0.0
        self.reset()

    def reset(self) -> None:
        """Reset all per-fight runtime timers, flags, cooldowns, and energy."""
        self.active_slot = 1
        self._op_ready_at.clear()
        self._energy = {cid: self.initial_energy for cid in self.members}
        self._states.clear()
        self._rule_ready_at.clear()
        self._cues.clear()
        self._last_vision_poll = -1e9
        self._last_ocr_poll = -1e9
        self._last_battle_end_poll = -1e9
        self._last_lock_at = -1e9
        self._last_recenter_at = 0.0

    # --- Squad / Slot Tracking ---

    @property
    def active_character_id(self) -> str:
        idx = max(0, min(len(self.members) - 1, self.active_slot - 1))
        return self.members[idx]

    def resolve_slot(self, target: str) -> int:
        if target.isdigit():
            slot = int(target)
            if 1 <= slot <= len(self.members):
                return slot
        if target in self.members:
            return self.members.index(target) + 1
        return self.active_slot

    def resolve_character_id(self, target: str) -> str:
        if target in self.members:
            return target
        if target.isdigit():
            slot = int(target)
            if 1 <= slot <= len(self.members):
                return self.members[slot - 1]
        return target

    def set_active_slot(self, slot: int) -> str:
        self.active_slot = max(1, min(len(self.members), int(slot)))
        return self.active_character_id

    # --- Cooldown & Energy Tracking ---

    def is_op_ready(self, character_id: str, op: str, now: float) -> bool:
        return now >= self._op_ready_at.get((character_id, op), 0.0)

    def cooldown_remaining(self, character_id: str, op: str, now: float) -> float:
        return max(0.0, self._op_ready_at.get((character_id, op), 0.0) - now)

    def mark_cooldown(self, character_id: str, op: str, now: float, cooldown_sec: float) -> None:
        if cooldown_sec > 0:
            self._op_ready_at[(character_id, op)] = now + cooldown_sec

    def get_energy(self, character_id: str) -> float:
        return round(self._energy.get(character_id, 0.0), 2)

    def set_energy(self, character_id: str, value: float) -> None:
        self._energy[character_id] = max(0.0, min(100.0, float(value)))

    def add_energy(self, character_id: str, delta: float) -> float:
        cur = self._energy.get(character_id, 0.0)
        nxt = max(0.0, min(100.0, cur + float(delta)))
        self._energy[character_id] = nxt
        return nxt

    def on_action_executed(
        self,
        character_id: str,
        op: str,
        energy_gain_override: float | None = None,
    ) -> None:
        if op == "ultimate":
            self.set_energy(character_id, 0.0)
            return
        gain = (
            energy_gain_override
            if energy_gain_override is not None
            else _DEFAULT_ACTION_ENERGY_GAIN.get(op, 0.0)
        )
        if gain > 0:
            self.add_energy(character_id, gain)
            # Off-field allies gain partial resonance energy
            for cid in self.members:
                if cid != character_id:
                    self.add_energy(cid, gain * 0.25)

    def advance_time(self, dt: float) -> None:
        """Apply lightweight passive energy regeneration across the squad."""
        if dt <= 0:
            return
        active = self.active_character_id
        for cid in self.members:
            rate = 2.8 if cid == active else 1.6
            self.add_energy(cid, rate * dt)

    # --- Custom Named TTL State Flags (zzz_o set_state / clear_state pattern) ---

    def set_state(
        self,
        name: str,
        now: float,
        ttl_sec: float | None = None,
        value: int | None = None,
        value_add: int | None = None,
    ) -> StateEntry | None:
        if not name:
            return None
        if ttl_sec is not None and ttl_sec <= 0:
            self._states.pop(name, None)
            return None

        existing = self._states.get(name)
        if existing is not None and existing.is_expired(now):
            existing = None

        base_val = existing.value if existing is not None else 0
        if value is not None:
            final_val = int(value)
        elif value_add is not None:
            final_val = base_val + int(value_add)
        else:
            final_val = existing.value if existing is not None else 1

        if value is not None and value_add is not None:
            final_val += int(value_add)

        expires_at = (now + ttl_sec) if ttl_sec is not None else None
        entry = StateEntry(name=name, set_at=now, expires_at=expires_at, value=final_val)
        self._states[name] = entry
        return entry

    def clear_state(self, name: str) -> bool:
        return self._states.pop(name, None) is not None

    def prune_expired(self, now: float) -> list[str]:
        expired = [k for k, entry in self._states.items() if entry.is_expired(now)]
        for k in expired:
            self._states.pop(k, None)
        return expired

    def is_state_active(self, name: str, now: float) -> bool:
        entry = self._states.get(name)
        if entry is None:
            return False
        if entry.is_expired(now):
            self._states.pop(name, None)
            return False
        return True

    def state_value(self, name: str, now: float, default: int = 0) -> int:
        if not self.is_state_active(name, now):
            return default
        return self._states[name].value

    def state_remaining(self, name: str, now: float) -> float:
        if not self.is_state_active(name, now):
            return 0.0
        return self._states[name].remaining(now)

    def active_states(self, now: float) -> dict[str, StateEntry]:
        self.prune_expired(now)
        return dict(self._states)

    # --- Rule Cooldowns ---

    def is_rule_ready(self, rule_key: str, now: float) -> bool:
        return now >= self._rule_ready_at.get(rule_key, 0.0)

    def mark_rule_triggered(self, rule_key: str, now: float, cooldown_sec: float) -> None:
        if cooldown_sec > 0:
            self._rule_ready_at[rule_key] = now + cooldown_sec

    # --- Cues & 1080p Visual Cue Detectors ---

    def inject_cues(self, cues: Iterable[str], now: float, ttl_sec: float = 0.5) -> None:
        for cue in cues:
            if cue:
                self._cues[cue] = max(self._cues.get(cue, 0.0), now + max(0.01, ttl_sec))

    def consume_cue(self, cue: str) -> None:
        self._cues.pop(cue, None)

    def active_cues(self, now: float) -> set[str]:
        expired = [k for k, exp in self._cues.items() if now >= exp]
        for k in expired:
            self._cues.pop(k, None)
        return set(self._cues.keys())

    def detect_visual_cues(
        self,
        frame: np.ndarray,
        vision: VisionEngine,
        now: float,
        *,
        ocr_interval_sec: float = 2.5,
        battle_end_interval_sec: float = 2.5,
        force_ocr: bool = False,
        check_battle_end: bool = True,
    ) -> set[str]:
        """Inspect a 1080p frame for combat visual cues using fast HSV + throttled OCR."""
        detected: set[str] = set()
        if frame is None or frame.size == 0:
            return detected

        self._last_vision_poll = now

        # 1a. Golden/yellow flash (黄光 -> 右键谐振/招架) in central combat arena
        parry_res = vision.match_hsv_ratio(
            frame, self.rois.parry_flash, (16, 165, 225), (36, 255, 255), min_ratio=0.015
        )
        if parry_res.found:
            detected.add("parry_flash")

        # 1b. Crimson/red flash (红光 -> Shift 闪避 + 左键闪避反击) in central combat arena
        red_lo = vision.match_hsv_ratio(
            frame, self.rois.red_flash, (0, 175, 215), (8, 255, 255), min_ratio=0.015
        )
        red_hi = vision.match_hsv_ratio(
            frame, self.rois.red_flash, (172, 175, 215), (180, 255, 255), min_ratio=0.015
        )
        if (red_lo.found or red_hi.found) and "parry_flash" not in detected:
            detected.add("red_flash")

        # 2. Low-HP red danger warning (check both low-hue and high-hue HSV red bands)
        low_hp_lo = vision.match_hsv_ratio(
            frame, self.rois.low_hp_warning, (0, 150, 160), (10, 255, 255), min_ratio=0.14
        )
        low_hp_hi = vision.match_hsv_ratio(
            frame, self.rois.low_hp_warning, (170, 150, 160), (180, 255, 255), min_ratio=0.14
        )
        if low_hp_lo.found or low_hp_hi.found:
            detected.add("low_hp")

        # 3. Skill (E) ready bright glow
        skill_glow = vision.match_hsv_ratio(
            frame, self.rois.skill_ready, (80, 110, 200), (125, 255, 255), min_ratio=0.12
        )
        if skill_glow.found:
            detected.add("skill_ready")

        # 4. Ultimate (Q) / Reactor ready bright golden/violet glow
        ult_glow = vision.match_hsv_ratio(
            frame, self.rois.ultimate_ready, (14, 140, 210), (42, 255, 255), min_ratio=0.12
        )
        if ult_glow.found:
            detected.add("ultimate_ready")
            detected.add("reactor_ready")

        # 5. Lock-on reticle / enemy HP marker cue in center target zone
        lock_cue = vision.match_hsv_ratio(
            frame, self.rois.target_lock, (0, 140, 180), (15, 255, 255), min_ratio=0.008
        )
        if lock_cue.found:
            detected.add("target_locked")

        # 6. Execution prompt (处决) via throttled OCR (with fast bright-pixel pre-check)
        if force_ocr or (now - self._last_ocr_poll >= ocr_interval_sec):
            self._last_ocr_poll = now
            exec_roi = crop_roi(frame, self.rois.execution_prompt)
            if exec_roi.size > 0 and int(np.count_nonzero(exec_roi > 140)) >= 20:
                exec_res = vision.find_text(
                    frame, self.rois.execution_prompt, "处决", lcs_threshold=0.5
                )
                if exec_res.found:
                    detected.add("execution_prompt")

        # 7. Battle victory / defeat banner check (single OCR pass, throttled like zzz_o check_end_interval)
        if check_battle_end and (
            force_ocr or (now - self._last_battle_end_poll >= battle_end_interval_sec)
        ):
            self._last_battle_end_poll = now
            end_roi = crop_roi(frame, self.rois.battle_end)
            if end_roi.size > 0 and int(np.count_nonzero(end_roi > 150)) >= 30:
                hits = vision.ocr_rect(frame, self.rois.battle_end)
                if any(lcs_ratio("挑战成功", text) >= 0.6 for text, _c, _r in hits):
                    detected.add("battle_victory")
                elif any(lcs_ratio("挑战失败", text) >= 0.6 for text, _c, _r in hits):
                    detected.add("battle_defeat")

        if detected:
            self.inject_cues(detected, now=now, ttl_sec=0.35)
        return detected

    # --- Periodic Lock-on & Camera Recenter Scheduling ---

    def should_poll_vision(self, now: float, interval_sec: float) -> bool:
        return interval_sec <= 0 or (now - self._last_vision_poll >= interval_sec)

    def should_auto_lock(self, now: float, interval_sec: float) -> bool:
        return interval_sec > 0 and (now - self._last_lock_at >= interval_sec)

    def mark_locked(self, now: float) -> None:
        self._last_lock_at = now

    def should_recenter_camera(
        self, now: float, interval_sec: float, active_cues: set[str]
    ) -> bool:
        if interval_sec <= 0 or "target_locked" in active_cues:
            return False
        return now - self._last_recenter_at >= interval_sec

    def mark_recentered(self, now: float) -> None:
        self._last_recenter_at = now
