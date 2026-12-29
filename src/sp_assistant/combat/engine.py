"""Real-time & dry-run AutoBattleOperator executing community team rotations."""

from __future__ import annotations

from dataclasses import dataclass, field

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.combat.schema import CharacterProfile, RotationAction, TeamRotationConfig
from sp_assistant.core.context import SPContext
from sp_assistant.core.resolution import Rect


@dataclass
class CombatStepEvent:
    sim_time_sec: float
    active_character: str
    op: str
    key_sent: str
    comment: str = ""


@dataclass
class CombatRunSummary:
    team_id: str
    duration_sec: float
    loops_completed: int
    total_inputs: int
    events: list[CombatStepEvent] = field(default_factory=list)


class AutoBattleOperator:
    """Executes YAML team opener + loop + reactive triggers (parry/execution/burst).

    Supports both live execution against the game window and deterministic offline
    simulation (`simulate()`) for verifying community rotations before running live.
    """

    # Default 1080p cues for reactive triggers (calibrated later in battle.yml)
    PARRY_CUE_RECT = Rect(820, 360, 1100, 620)
    EXECUTION_CUE_RECT = Rect(840, 600, 1080, 740)

    def __init__(
        self,
        ctx: SPContext,
        repo: CombatAssetRepository,
        team_id: str,
    ) -> None:
        self.ctx = ctx
        self.repo = repo
        self.team: TeamRotationConfig = repo.get_team(team_id)
        self.active_slot: int = 1
        self._skill_ready_at: dict[tuple[str, str], float] = {}
        self._reactive_ready_at: dict[str, float] = {}

    @property
    def active_character_id(self) -> str:
        idx = max(0, min(len(self.team.members) - 1, self.active_slot - 1))
        return self.team.members[idx]

    def _current_profile(self) -> CharacterProfile:
        prof = self.repo.get_character(self.active_character_id)
        if prof is not None:
            return prof
        return CharacterProfile(character_id=self.active_character_id, name=self.active_character_id)

    def _resolve_slot(self, target: str) -> int:
        if target.isdigit():
            slot = int(target)
            if 1 <= slot <= len(self.team.members):
                return slot
        if target in self.team.members:
            return self.team.members.index(target) + 1
        return self.active_slot

    def _execute_action(
        self,
        action: RotationAction,
        sim_time: float,
        events: list[CombatStepEvent],
        emit_to_controller: bool,
    ) -> float:
        prof = self._current_profile()
        elapsed = 0.0

        if action.op == "switch":
            new_slot = self._resolve_slot(action.target)
            key = str(new_slot)
            self.active_slot = new_slot
            if emit_to_controller:
                self.ctx.controller.key_press(key, hold_sec=action.hold_sec or 0.05)
            events.append(
                CombatStepEvent(sim_time, self.active_character_id, "switch", key, action.comment)
            )
            elapsed += action.wait_after_sec
            return elapsed

        if action.op == "wait":
            wait_s = action.wait_after_sec if action.hold_sec is None else action.hold_sec
            if emit_to_controller:
                self.ctx.sleep(wait_s)
            events.append(
                CombatStepEvent(sim_time, self.active_character_id, "wait", "", action.comment)
            )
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
        cd_key = (self.active_character_id, action.op)
        if spec.cooldown_sec > 0 and sim_time < self._skill_ready_at.get(cd_key, 0.0):
            # Skill still on cooldown; fall back to a light attack tap so DPS never stalls
            if action.op in ("skill", "ultimate"):
                spec = prof.normal_attack
                actual_op = "attack_fallback"
            else:
                return 0.0
        else:
            actual_op = action.op
            if spec.cooldown_sec > 0:
                self._skill_ready_at[cd_key] = sim_time + spec.cooldown_sec

        hold = action.hold_sec if action.hold_sec is not None else spec.hold_sec
        for i in range(max(1, action.repeat)):
            if emit_to_controller:
                self.ctx.controller.key_press(spec.key, hold_sec=hold)
            events.append(
                CombatStepEvent(
                    round(sim_time + elapsed, 3),
                    self.active_character_id,
                    actual_op,
                    spec.key,
                    action.comment,
                )
            )
            elapsed += hold
            if i + 1 < action.repeat:
                if emit_to_controller:
                    self.ctx.sleep(action.interval_sec)
                elapsed += action.interval_sec

        if action.wait_after_sec > 0:
            if emit_to_controller:
                self.ctx.sleep(action.wait_after_sec)
            elapsed += action.wait_after_sec
        return elapsed

    def _check_reactive_triggers(
        self,
        sim_time: float,
        events: list[CombatStepEvent],
        emit_to_controller: bool,
    ) -> float:
        if not self.team.reactive_rules or not emit_to_controller or self.ctx.dry_run:
            return 0.0
        frame = self.ctx.controller.capture()
        extra_elapsed = 0.0
        for rule in self.team.reactive_rules:
            if sim_time < self._reactive_ready_at.get(rule.name, 0.0):
                continue
            triggered = False
            if rule.trigger == "parry_flash":
                # Golden/bright flash cue detection inside center combat zone
                res = self.ctx.vision.match_hsv_ratio(
                    frame, self.PARRY_CUE_RECT, (15, 160, 210), (38, 255, 255), min_ratio=0.04
                )
                triggered = res.found
            elif rule.trigger == "execution_prompt":
                res = self.ctx.vision.find_text(frame, self.EXECUTION_CUE_RECT, "处决", lcs_threshold=0.5)
                triggered = res.found

            if triggered:
                self._reactive_ready_at[rule.name] = sim_time + rule.cooldown_sec
                for act in rule.actions:
                    extra_elapsed += self._execute_action(
                        act, sim_time + extra_elapsed, events, emit_to_controller=True
                    )
                break
        return extra_elapsed

    def simulate(self, max_seconds: float = 15.0) -> CombatRunSummary:
        """Deterministically simulate the team rotation offline without touching real input."""
        return self._run(max_seconds=max_seconds, emit_to_controller=False)

    def run_live(self, max_seconds: float = 90.0, is_victory_fn=None) -> CombatRunSummary:
        """Execute combat rotation against the controller until victory or timeout."""
        return self._run(
            max_seconds=max_seconds,
            emit_to_controller=True,
            is_victory_fn=is_victory_fn,
        )

    def _run(
        self,
        max_seconds: float,
        emit_to_controller: bool,
        is_victory_fn=None,
    ) -> CombatRunSummary:
        sim_time = 0.0
        loops = 0
        events: list[CombatStepEvent] = []

        for act in self.team.opener:
            if self.ctx.should_stop() or sim_time >= max_seconds:
                break
            sim_time += self._execute_action(act, sim_time, events, emit_to_controller)

        while not self.ctx.should_stop() and sim_time < max_seconds:
            if is_victory_fn is not None and is_victory_fn():
                break
            sim_time += self._check_reactive_triggers(sim_time, events, emit_to_controller)
            if not self.team.loop:
                break
            for act in self.team.loop:
                if self.ctx.should_stop() or sim_time >= max_seconds:
                    break
                if is_victory_fn is not None and is_victory_fn():
                    break
                sim_time += self._execute_action(act, sim_time, events, emit_to_controller)
            loops += 1
            if not emit_to_controller and loops > 500:
                break

        return CombatRunSummary(
            team_id=self.team.team_id,
            duration_sec=round(sim_time, 3),
            loops_completed=loops,
            total_inputs=len(events),
            events=events,
        )
