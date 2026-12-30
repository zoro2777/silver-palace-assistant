"""Real-time & dry-run AutoBattleOperator with priority conditional state machine."""

from __future__ import annotations

import ctypes
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from ctypes import wintypes
from dataclasses import dataclass, field

from sp_assistant.combat.flash_detector import AsyncFlashWatcher, FlashClassifierDetector
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.combat.schema import (
    CharacterProfile,
    ConditionalRule,
    ReactiveRule,
    RotationAction,
    RuleCondition,
    TeamRotationConfig,
)
from sp_assistant.combat.state import DEFAULT_CUE_ROIS, BattleStateTracker
from sp_assistant.core.context import SPContext
from sp_assistant.core.resolution import Point
from sp_assistant.core.win_controller import MockGameController

MockCueSchedule = (
    Mapping[float, str | Iterable[str]]
    | Iterable[tuple[float, str | Iterable[str]]]
)
CueProvider = Callable[[float, BattleStateTracker], Iterable[str]]


@dataclass
class CombatStepEvent:
    sim_time_sec: float
    active_character: str
    op: str
    key_sent: str
    comment: str = ""
    rule_name: str = ""


@dataclass
class CombatRunSummary:
    team_id: str
    duration_sec: float
    loops_completed: int
    total_inputs: int
    events: list[CombatStepEvent] = field(default_factory=list)
    rules_triggered: dict[str, int] = field(default_factory=dict)
    reactive_triggers: dict[str, int] = field(default_factory=dict)
    end_reason: str = "timeout"
    final_active_states: list[str] = field(default_factory=list)


def _send_win32_middle_click(hold_sec: float = 0.04) -> None:
    """Send a Win32 middle-mouse click via standard SendInput (used for target lock-on)."""
    if sys.platform != "win32":
        return

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT)]

    class _INPUT(ctypes.Structure):
        _anonymous_ = ("u",)
        _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

    down = _INPUT(type=0, mi=_MOUSEINPUT(0, 0, 0, 0x0020, 0, 0))  # MOUSEEVENTF_MIDDLEDOWN
    up = _INPUT(type=0, mi=_MOUSEINPUT(0, 0, 0, 0x0040, 0, 0))    # MOUSEEVENTF_MIDDLEUP
    ctypes.windll.user32.SendInput(1, ctypes.byref(down), ctypes.sizeof(_INPUT))
    time.sleep(max(0.02, hold_sec))
    ctypes.windll.user32.SendInput(1, ctypes.byref(up), ctypes.sizeof(_INPUT))


def _normalize_cue_schedule(
    mock_cues: MockCueSchedule | None,
) -> list[tuple[float, list[str]]]:
    if not mock_cues:
        return []
    items = mock_cues.items() if isinstance(mock_cues, Mapping) else mock_cues
    normalized: list[tuple[float, list[str]]] = []
    for ts, raw in items:
        cues = [raw] if isinstance(raw, str) else [str(c) for c in raw if str(c)]
        if cues:
            normalized.append((float(ts), cues))
    normalized.sort(key=lambda pair: pair[0])
    return normalized


class AutoBattleOperator:
    """Executes YAML team opener -> reactive interrupts -> conditional rules -> fallback loop.

    Inspired by zzz_o's ConditionalOperator + AutoBattleOperator:
    - Reactive rules (parry flash, execution prompt, low HP sustain) have highest priority.
    - Conditional rules evaluate TTL named state flags (`set_state`/`clear_state`), cooldowns,
      active character, energy, and cues in strict priority order.
    - Fallback loop runs steady-state combos when no higher-priority rule matches.
    - Supports both deterministic offline `simulate()` (with optional mock cue injection)
      and throttled real-time `run_live()`.
    """

    # Default 1080p cues exposed on the class for backwards compatibility
    PARRY_CUE_RECT = DEFAULT_CUE_ROIS.parry_flash
    EXECUTION_CUE_RECT = DEFAULT_CUE_ROIS.execution_prompt
    LOW_HP_BAR_RECT = DEFAULT_CUE_ROIS.low_hp_warning
    SKILL_READY_RECT = DEFAULT_CUE_ROIS.skill_ready
    ULTIMATE_READY_RECT = DEFAULT_CUE_ROIS.ultimate_ready

    def __init__(
        self,
        ctx: SPContext,
        repo: CombatAssetRepository,
        team_id: str = "auto",
        team_override: TeamRotationConfig | None = None,
    ) -> None:
        self.ctx = ctx
        self.repo = repo
        if team_override is not None:
            self.team = team_override
        elif team_id == "auto":
            from sp_assistant.combat.auto_planner import (
                detect_live_squad,
                synthesize_team_rotation,
            )

            members = getattr(ctx, "detected_squad", None)
            if not members:
                if ctx.current_screen == "battle" and not ctx.dry_run:
                    # Never leave combat to inspect squad mid-fight
                    ctx.log("[自动排轴] 已在战斗中，跳过切菜单识别编队，使用默认通用阵容排轴")
                    members = ["cinderella", "kaodilai", "cynthia_ii", "kulaidi"]
                else:
                    members = detect_live_squad(ctx, repo)
                    ctx.detected_squad = members
            self.team = synthesize_team_rotation(members, repo)
            ctx.log(f"[自动排轴] 已为当前配队生成战斗轴：{self.team.name}")
        else:
            self.team = repo.get_team(team_id)
        self.state = BattleStateTracker(members=self.team.members)
        self._sorted_reactive_rules: list[ReactiveRule] = [
            rule
            for _, rule in sorted(
                enumerate(self.team.reactive_rules),
                key=lambda item: (-item[1].priority, item[0]),
            )
        ]
        self._sorted_conditional_rules: list[ConditionalRule] = [
            rule
            for _, rule in sorted(
                enumerate(self.team.conditional_rules),
                key=lambda item: (-item[1].priority, item[0]),
            )
        ]
        self._flash_watcher: AsyncFlashWatcher | None = None
        self._in_reactive_handler: bool = False

    def _sleep_interruptible(self, seconds: float) -> bool:
        """Sleep in 25ms slices; returns True early if async watcher caught a yellow/red flash."""
        if seconds <= 0:
            return False
        if self._flash_watcher is None or self._in_reactive_handler:
            self.ctx.sleep(seconds)
            return False
        end_t = time.monotonic() + seconds
        while True:
            if self.ctx.should_stop():
                return True
            if self._flash_watcher.has_pending_flash():
                return True
            rem = end_t - time.monotonic()
            if rem <= 0:
                return False
            self.ctx.sleep(min(0.025, rem))

    def _try_async_flash_interrupt(
        self,
        sim_time: float,
        events: list[CombatStepEvent],
        reactive_triggers: dict[str, int],
        emit_to_controller: bool,
    ) -> tuple[bool, float]:
        """ZZZ-OD style highest-priority preemptive check: consume async flash & fire immediately."""
        if self._flash_watcher is None or self._in_reactive_handler:
            return False, 0.0
        cue = self._flash_watcher.consume_flash()
        if cue is None:
            return False, 0.0
        self.state.inject_cues((cue,), now=sim_time, ttl_sec=0.45)
        active = self.state.active_cues(sim_time)
        return self._try_reactive_rules(
            sim_time, active, events, reactive_triggers, emit_to_controller
        )

    @property
    def active_slot(self) -> int:
        return self.state.active_slot

    @active_slot.setter
    def active_slot(self, value: int) -> None:
        self.state.set_active_slot(value)

    @property
    def active_character_id(self) -> str:
        return self.state.active_character_id

    def _current_profile(self) -> CharacterProfile:
        prof = self.repo.get_character(self.active_character_id)
        if prof is not None:
            return prof
        return CharacterProfile(
            character_id=self.active_character_id, name=self.active_character_id
        )

    def _resolve_slot(self, target: str) -> int:
        return self.state.resolve_slot(target)

    def _dispatch_lock_target(self, key: str, hold_sec: float) -> None:
        k = (key or "mmb").lower()
        if k in ("mmb", "middle", "mouse_middle"):
            if isinstance(self.ctx.controller, MockGameController) or sys.platform != "win32":
                self.ctx.controller.click(Point(960, 540), button="middle", hold_sec=hold_sec)
            else:
                info = self.ctx.controller.get_window_info()
                if info is not None and info.is_foreground:
                    _send_win32_middle_click(hold_sec=hold_sec)
            return
        self.ctx.controller.key_press(k, hold_sec=hold_sec)

    def _evaluate_condition(
        self,
        cond: RuleCondition,
        sim_time: float,
        active_cues: set[str],
    ) -> bool:
        if cond.min_elapsed_sec is not None and sim_time < cond.min_elapsed_sec:
            return False
        if cond.max_elapsed_sec is not None and sim_time > cond.max_elapsed_sec:
            return False

        if cond.active_character:
            allowed = {self.state.resolve_character_id(c) for c in cond.active_character}
            if self.active_character_id not in allowed:
                return False

        if cond.not_active_character:
            disallowed = {self.state.resolve_character_id(c) for c in cond.not_active_character}
            if self.active_character_id in disallowed:
                return False

        for st in cond.state_active:
            if not self.state.is_state_active(st, sim_time):
                return False

        for st in cond.state_missing:
            if self.state.is_state_active(st, sim_time):
                return False

        if cond.any_state_active:
            if not any(self.state.is_state_active(st, sim_time) for st in cond.any_state_active):
                return False

        for st, min_val in cond.state_min_value.items():
            if self.state.state_value(st, sim_time) < min_val:
                return False

        if not self._check_ready_clause(cond.skill_ready, "skill", sim_time):
            return False
        if not self._check_ready_clause(cond.ultimate_ready, "ultimate", sim_time):
            return False
        if not self._check_ready_clause(cond.dodge_ready, "dodge", sim_time):
            return False

        if cond.min_energy is not None:
            if self.state.get_energy(self.active_character_id) < cond.min_energy:
                return False

        if cond.cue_detected:
            for cue in cond.cue_detected:
                if cue not in active_cues:
                    return False

        return True

    def _check_ready_clause(
        self,
        clause: bool | str | None,
        op_name: str,
        sim_time: float,
    ) -> bool:
        if clause is None:
            return True
        if isinstance(clause, bool):
            return self.state.is_op_ready(self.active_character_id, op_name, sim_time) is clause
        target_cid = self.state.resolve_character_id(clause)
        return self.state.is_op_ready(target_cid, op_name, sim_time)

    def _execute_action(
        self,
        action: RotationAction,
        sim_time: float,
        events: list[CombatStepEvent],
        emit_to_controller: bool,
        rule_name: str = "",
    ) -> float:
        prof = self._current_profile()
        elapsed = 0.0

        if action.op == "set_state":
            names = action.resolved_state_names()
            for name in names:
                self.state.set_state(
                    name,
                    now=sim_time,
                    ttl_sec=action.ttl_sec,
                    value=action.state_value,
                    value_add=action.state_value_add,
                )
            events.append(
                CombatStepEvent(
                    round(sim_time, 3),
                    self.active_character_id,
                    "set_state",
                    ",".join(names),
                    action.comment,
                    rule_name=rule_name,
                )
            )
            return 0.0

        if action.op == "clear_state":
            names = action.resolved_state_names()
            for name in names:
                self.state.clear_state(name)
            events.append(
                CombatStepEvent(
                    round(sim_time, 3),
                    self.active_character_id,
                    "clear_state",
                    ",".join(names),
                    action.comment,
                    rule_name=rule_name,
                )
            )
            return 0.0

        if action.op == "switch":
            new_slot = self._resolve_slot(action.target)
            key = str(new_slot)
            self.state.set_active_slot(new_slot)
            if emit_to_controller:
                self.ctx.controller.key_press(key, hold_sec=action.hold_sec or 0.05)
            events.append(
                CombatStepEvent(
                    round(sim_time, 3),
                    self.active_character_id,
                    "switch",
                    key,
                    action.comment,
                    rule_name=rule_name,
                )
            )
            elapsed = action.wait_after_sec
            if emit_to_controller and elapsed > 0:
                self.ctx.sleep(elapsed)
            self.state.advance_time(elapsed)
            return elapsed

        if action.op == "lock_target":
            key = action.target or self.team.lock_target_key or "mmb"
            hold = action.hold_sec if action.hold_sec is not None else 0.04
            if emit_to_controller:
                self._dispatch_lock_target(key, hold_sec=hold)
            self.state.mark_locked(sim_time)
            events.append(
                CombatStepEvent(
                    round(sim_time, 3),
                    self.active_character_id,
                    "lock_target",
                    key,
                    action.comment,
                    rule_name=rule_name,
                )
            )
            elapsed = hold + action.wait_after_sec
            if emit_to_controller and action.wait_after_sec > 0:
                self.ctx.sleep(action.wait_after_sec)
            self.state.advance_time(elapsed)
            return elapsed

        if action.op == "camera_recenter":
            dur = action.hold_sec if action.hold_sec is not None else 0.14
            if emit_to_controller:
                self.ctx.controller.move_mouse_relative(dx=460, dy=0, steps=6)
                self.ctx.controller.key_press("w", hold_sec=0.22)
            self.state.mark_recentered(sim_time)
            events.append(
                CombatStepEvent(
                    round(sim_time, 3),
                    self.active_character_id,
                    "camera_recenter",
                    "rel_turn+w",
                    action.comment,
                    rule_name=rule_name,
                )
            )
            elapsed = dur + action.wait_after_sec
            if emit_to_controller and action.wait_after_sec > 0:
                self.ctx.sleep(action.wait_after_sec)
            self.state.advance_time(elapsed)
            return elapsed

        if action.op == "wait":
            wait_s = action.wait_after_sec if action.hold_sec is None else action.hold_sec
            if emit_to_controller and wait_s > 0:
                self.ctx.sleep(wait_s)
            events.append(
                CombatStepEvent(
                    round(sim_time, 3),
                    self.active_character_id,
                    "wait",
                    "",
                    action.comment,
                    rule_name=rule_name,
                )
            )
            self.state.advance_time(wait_s)
            return wait_s

        spec_map = {
            "attack": prof.normal_attack,
            "heavy": prof.heavy_attack,
            "skill": prof.skill,
            "ultimate": prof.ultimate,
            "dodge": prof.dodge,
            "parry": prof.parry_or_ambush,
            "ambush": prof.parry_or_ambush,
            "execute": prof.execution,
        }
        spec = spec_map[action.op]
        cid = self.active_character_id
        if spec.cooldown_sec > 0 and not self.state.is_op_ready(cid, action.op, sim_time):
            # Skill/ultimate still on cooldown; fall back to a light attack tap so DPS never stalls
            if action.op in ("skill", "ultimate"):
                spec = prof.normal_attack
                actual_op = "attack_fallback"
            else:
                return 0.0
        else:
            actual_op = action.op
            if spec.cooldown_sec > 0:
                self.state.mark_cooldown(cid, action.op, sim_time, spec.cooldown_sec)

        hold = action.hold_sec if action.hold_sec is not None else spec.hold_sec
        for i in range(max(1, action.repeat)):
            if (
                emit_to_controller
                and self._flash_watcher is not None
                and not self._in_reactive_handler
                and self._flash_watcher.has_pending_flash()
            ):
                break
            if emit_to_controller:
                self.ctx.controller.key_press(spec.key, hold_sec=hold)
            self.state.on_action_executed(
                cid, actual_op, energy_gain_override=spec.energy_gain
            )
            events.append(
                CombatStepEvent(
                    round(sim_time + elapsed, 3),
                    cid,
                    actual_op,
                    spec.key,
                    action.comment,
                    rule_name=rule_name,
                )
            )
            elapsed += hold
            if i + 1 < action.repeat:
                if emit_to_controller and action.interval_sec > 0:
                    interrupted = self._sleep_interruptible(action.interval_sec)
                    elapsed += action.interval_sec
                    if interrupted:
                        break
                else:
                    elapsed += action.interval_sec

        if action.wait_after_sec > 0:
            if emit_to_controller:
                self._sleep_interruptible(action.wait_after_sec)
            elapsed += action.wait_after_sec

        self.state.advance_time(elapsed)
        return elapsed

    def _poll_cues(
        self,
        sim_time: float,
        emit_to_controller: bool,
        vision_interval_sec: float,
        battle_end_interval_sec: float,
        pending_mock_cues: list[tuple[float, list[str]]],
        cue_provider: CueProvider | None,
        check_battle_end: bool = True,
    ) -> set[str]:
        while pending_mock_cues and pending_mock_cues[0][0] <= sim_time + 1e-6:
            _, cues = pending_mock_cues.pop(0)
            self.state.inject_cues(cues, now=sim_time, ttl_sec=0.5)

        if cue_provider is not None:
            provided = list(cue_provider(sim_time, self.state))
            if provided:
                self.state.inject_cues(provided, now=sim_time, ttl_sec=0.35)

        if self._flash_watcher is not None:
            async_cue = self._flash_watcher.consume_flash()
            if async_cue is not None:
                self.state.inject_cues((async_cue,), now=sim_time, ttl_sec=0.45)

        if (
            emit_to_controller
            and not self.ctx.dry_run
            and self.state.should_poll_vision(sim_time, vision_interval_sec)
        ):
            frame = self.ctx.controller.capture_fast()
            self.state.detect_visual_cues(
                frame,
                self.ctx.vision,
                sim_time,
                battle_end_interval_sec=battle_end_interval_sec,
                check_battle_end=check_battle_end,
            )

        return self.state.active_cues(sim_time)

    def _try_reactive_rules(
        self,
        sim_time: float,
        active_cues: set[str],
        events: list[CombatStepEvent],
        reactive_triggers: dict[str, int],
        emit_to_controller: bool,
    ) -> tuple[bool, float]:
        if not self._sorted_reactive_rules or not active_cues:
            return False, 0.0

        for rule in self._sorted_reactive_rules:
            if rule.trigger not in active_cues:
                continue
            rule_key = f"reactive:{rule.name}"
            if not self.state.is_rule_ready(rule_key, sim_time):
                continue
            if rule.when is not None and not self._evaluate_condition(
                rule.when, sim_time, active_cues
            ):
                continue

            self.state.mark_rule_triggered(rule_key, sim_time, rule.cooldown_sec)
            self.state.consume_cue(rule.trigger)
            reactive_triggers[rule.name] = reactive_triggers.get(rule.name, 0) + 1
            if emit_to_controller and rule.trigger in ("parry_flash", "red_flash"):
                flash_label = "黄光 → 右键谐振反击" if rule.trigger == "parry_flash" else "红光 → Shift 闪避 + 闪避反击"
                self.ctx.log(f"[战斗] ⚡ 触发{flash_label}（{rule.name}）")
            extra_elapsed = 0.0
            self._in_reactive_handler = True
            try:
                for act in rule.actions:
                    extra_elapsed += self._execute_action(
                        act,
                        sim_time + extra_elapsed,
                        events,
                        emit_to_controller=emit_to_controller,
                        rule_name=f"reactive:{rule.name}",
                    )
            finally:
                self._in_reactive_handler = False
            return True, extra_elapsed

        return False, 0.0

    def _try_conditional_rules(
        self,
        sim_time: float,
        max_seconds: float,
        active_cues: set[str],
        events: list[CombatStepEvent],
        rules_triggered: dict[str, int],
        reactive_triggers: dict[str, int],
        emit_to_controller: bool,
    ) -> tuple[bool, float]:
        if not self._sorted_conditional_rules:
            return False, 0.0

        for rule in self._sorted_conditional_rules:
            rule_key = f"cond:{rule.name}"
            if not self.state.is_rule_ready(rule_key, sim_time):
                continue
            if not self._evaluate_condition(rule.when, sim_time, active_cues):
                continue

            self.state.mark_rule_triggered(rule_key, sim_time, rule.cooldown_sec)
            rules_triggered[rule.name] = rules_triggered.get(rule.name, 0) + 1
            extra_elapsed = 0.0
            for act in rule.actions:
                if self.ctx.should_stop() or (sim_time + extra_elapsed) >= max_seconds:
                    break
                # Preempt multi-action conditional combo immediately if async watcher caught a flash!
                flash_fired, dt_f = self._try_async_flash_interrupt(
                    sim_time + extra_elapsed, events, reactive_triggers, emit_to_controller
                )
                if flash_fired:
                    extra_elapsed += dt_f
                    break
                extra_elapsed += self._execute_action(
                    act,
                    sim_time + extra_elapsed,
                    events,
                    emit_to_controller=emit_to_controller,
                    rule_name=rule.name,
                )
                flash_fired2, dt_f2 = self._try_async_flash_interrupt(
                    sim_time + extra_elapsed, events, reactive_triggers, emit_to_controller
                )
                if flash_fired2:
                    extra_elapsed += dt_f2
                    break
            return True, extra_elapsed

        return False, 0.0

    def _run_periodic_maintenance(
        self,
        sim_time: float,
        active_cues: set[str],
        events: list[CombatStepEvent],
        emit_to_controller: bool,
    ) -> float:
        """Periodic auto-lock-on and gentle camera recenter during live combat."""
        if not emit_to_controller:
            return 0.0
        extra = 0.0
        if self.state.should_auto_lock(sim_time, self.team.auto_lock_interval_sec):
            lock_act = RotationAction(
                op="lock_target",
                target=self.team.lock_target_key,
                wait_after_sec=0.04,
                comment="周期自动锁定目标",
            )
            extra += self._execute_action(
                lock_act,
                sim_time + extra,
                events,
                emit_to_controller=True,
                rule_name="periodic:lock_target",
            )
        if self.state.should_recenter_camera(
            sim_time + extra, self.team.camera_recenter_interval_sec, active_cues
        ):
            recenter_act = RotationAction(
                op="camera_recenter",
                wait_after_sec=0.04,
                comment="未检测到目标锁定，轻转视角寻敌",
            )
            extra += self._execute_action(
                recenter_act,
                sim_time + extra,
                events,
                emit_to_controller=True,
                rule_name="periodic:camera_recenter",
            )
        return extra

    def simulate(
        self,
        max_seconds: float = 15.0,
        *,
        mock_cues: MockCueSchedule | None = None,
        cue_provider: CueProvider | None = None,
    ) -> CombatRunSummary:
        """Deterministically simulate the team rotation offline without touching real input."""
        return self._run(
            max_seconds=max_seconds,
            emit_to_controller=False,
            mock_cues=mock_cues,
            cue_provider=cue_provider,
        )

    def run_live(
        self,
        max_seconds: float = 90.0,
        is_victory_fn: Callable[[], bool] | None = None,
        *,
        vision_interval_sec: float | None = None,
        battle_end_interval_sec: float = 2.0,
    ) -> CombatRunSummary:
        """Execute combat rotation against the controller until victory, defeat, stop, or timeout."""
        return self._run(
            max_seconds=max_seconds,
            emit_to_controller=True,
            is_victory_fn=is_victory_fn,
            vision_interval_sec=vision_interval_sec,
            battle_end_interval_sec=battle_end_interval_sec,
        )

    def _run(
        self,
        max_seconds: float,
        emit_to_controller: bool,
        is_victory_fn: Callable[[], bool] | None = None,
        mock_cues: MockCueSchedule | None = None,
        cue_provider: CueProvider | None = None,
        vision_interval_sec: float | None = None,
        battle_end_interval_sec: float = 2.0,
    ) -> CombatRunSummary:
        self.state.reset()
        sim_time = 0.0
        loops = 0
        events: list[CombatStepEvent] = []
        rules_triggered: dict[str, int] = {}
        reactive_triggers: dict[str, int] = {}
        end_reason = "timeout"

        pending_mock_cues = _normalize_cue_schedule(mock_cues)
        poll_interval = (
            vision_interval_sec
            if vision_interval_sec is not None
            else (0.45 if (emit_to_controller and not self.ctx.dry_run) else max(0.08, self.team.tick_interval_sec))
        )
        start_wall = time.monotonic()

        def _sync_time(cur_sim: float) -> float:
            if emit_to_controller and not self.ctx.dry_run:
                return max(cur_sim, time.monotonic() - start_wall)
            return cur_sim

        # Launch ZZZ-OD-style 30Hz async AV-fused flash watcher during live combat
        if emit_to_controller and not self.ctx.dry_run:
            model_dir = self.ctx.assets_dir / "models" / "flash_classifier"
            detector = FlashClassifierDetector(model_dir=model_dir)
            self._flash_watcher = AsyncFlashWatcher(
                self.ctx.controller,
                detector=detector,
                check_interval_sec=0.035,
                cooldown_sec=1.05,
                global_cooldown_sec=0.95,
                event_ttl_sec=0.45,
                enable_audio=getattr(self.ctx.profile.window, "enable_audio_visual_flash", True),
            )
            self._flash_watcher.start()

        try:
            # --- Phase 1: Opener ---
            for act in self.team.opener:
                if emit_to_controller:
                    self.ctx.wait_if_paused()
                if self.ctx.should_stop():
                    end_reason = "stopped"
                    break
                sim_time = _sync_time(sim_time)
                if sim_time >= max_seconds:
                    break
                if is_victory_fn is not None and is_victory_fn():
                    end_reason = "victory"
                    break

                cues = self._poll_cues(
                    sim_time,
                    emit_to_controller,
                    poll_interval,
                    battle_end_interval_sec,
                    pending_mock_cues,
                    cue_provider,
                    check_battle_end=(is_victory_fn is None),
                )
                if "battle_victory" in cues:
                    end_reason = "victory"
                    break
                if "battle_defeat" in cues:
                    end_reason = "defeat"
                    break

                fired, dt_r = self._try_reactive_rules(
                    sim_time, cues, events, reactive_triggers, emit_to_controller
                )
                if fired:
                    sim_time += dt_r

                sim_time += self._execute_action(
                    act, sim_time, events, emit_to_controller, rule_name="opener"
                )

            # --- Phase 2: Real-time priority loop (Reactive -> Conditional -> Fallback Loop) ---
            loop_idx = 0
            guard_iterations = 0
            while end_reason == "timeout" and sim_time < max_seconds:
                if emit_to_controller:
                    self.ctx.wait_if_paused()
                if self.ctx.should_stop():
                    end_reason = "stopped"
                    break
                sim_time = _sync_time(sim_time)
                if sim_time >= max_seconds:
                    break
                if is_victory_fn is not None and is_victory_fn():
                    end_reason = "victory"
                    break

                guard_iterations += 1
                if not emit_to_controller and guard_iterations > 5000:
                    break

                iter_start = sim_time
                cues = self._poll_cues(
                    sim_time,
                    emit_to_controller,
                    poll_interval,
                    battle_end_interval_sec,
                    pending_mock_cues,
                    cue_provider,
                    check_battle_end=(is_victory_fn is None),
                )
                if "battle_victory" in cues:
                    end_reason = "victory"
                    break
                if "battle_defeat" in cues:
                    end_reason = "defeat"
                    break

                # 1. Highest priority: reactive interrupts
                fired_reactive, dt_r = self._try_reactive_rules(
                    sim_time, cues, events, reactive_triggers, emit_to_controller
                )
                if fired_reactive:
                    sim_time += dt_r
                    continue

                # 2. Periodic lock-on & gentle camera recenter in live combat
                dt_maint = self._run_periodic_maintenance(
                    sim_time, cues, events, emit_to_controller
                )
                if dt_maint > 0:
                    sim_time += dt_maint

                # 3. Second priority: state-machine conditional rules
                fired_cond, dt_c = self._try_conditional_rules(
                    sim_time,
                    max_seconds,
                    cues,
                    events,
                    rules_triggered,
                    reactive_triggers,
                    emit_to_controller,
                )
                if fired_cond:
                    sim_time += dt_c
                    if not self.team.loop:
                        loops += 1
                    if sim_time == iter_start:
                        sim_time += max(0.02, self.team.tick_interval_sec)
                    continue

                # 4. Fallback: step through the base rotation loop one action at a time
                #    so reactive interrupts and conditional rules can pre-empt promptly.
                if self.team.loop:
                    act = self.team.loop[loop_idx]
                    sim_time += self._execute_action(
                        act, sim_time, events, emit_to_controller, rule_name="loop"
                    )
                    loop_idx += 1
                    if loop_idx >= len(self.team.loop):
                        loop_idx = 0
                        loops += 1
                else:
                    step_wait = max(0.05, self.team.tick_interval_sec)
                    if emit_to_controller:
                        self._sleep_interruptible(step_wait)
                    sim_time += step_wait
                    self.state.advance_time(step_wait)

                if sim_time == iter_start:
                    sim_time += max(0.02, self.team.tick_interval_sec)
        finally:
            if self._flash_watcher is not None:
                self._flash_watcher.stop()
                self.ctx.log(
                    f"[自动战斗] 异步红/黄光监测结束：共采样 {self._flash_watcher.frames_checked} 帧，"
                    f"识别黄光 {self._flash_watcher.yellow_detections} 次 / 红光 {self._flash_watcher.red_detections} 次"
                )
                self._flash_watcher = None

        input_count = sum(1 for ev in events if ev.op not in ("set_state", "clear_state"))
        return CombatRunSummary(
            team_id=self.team.team_id,
            duration_sec=round(sim_time, 3),
            loops_completed=loops,
            total_inputs=input_count,
            events=events,
            rules_triggered=rules_triggered,
            reactive_triggers=reactive_triggers,
            end_reason=end_reason,
            final_active_states=sorted(self.state.active_states(sim_time).keys()),
        )
