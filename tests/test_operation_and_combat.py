"""Tests for Operation state machine and conditional state-machine auto-battle engine."""

from __future__ import annotations

import numpy as np

from sp_assistant.combat.engine import AutoBattleOperator
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.combat.schema import (
    ConditionalRule,
    RotationAction,
    RuleCondition,
    TeamRotationConfig,
)
from sp_assistant.combat.state import BattleStateTracker
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, OpStatus, node_from, operation_node
from sp_assistant.core.win_controller import MockGameController


class _SampleBranchOp(Operation):
    def __init__(self, ctx: SPContext, branch: str) -> None:
        super().__init__(ctx, op_name="branch_test")
        self.branch = branch

    @operation_node("start", is_start=True)
    def step_start(self) -> NodeResult:
        return NodeResult.ok(self.branch)

    @node_from("start", status="go_a")
    @operation_node("node_a")
    def step_a(self) -> NodeResult:
        return NodeResult.ok("done_a", picked="a")

    @node_from("start", status="go_b")
    @operation_node("node_b")
    def step_b(self) -> NodeResult:
        return NodeResult.ok("done_b", picked="b")


def test_operation_branching_and_stop():
    ctx = SPContext(dry_run=True)
    res_a = _SampleBranchOp(ctx, "go_a").execute()
    assert res_a.status == OpStatus.SUCCESS
    assert res_a.steps_executed == ["start", "node_a"]
    assert res_a.data["picked"] == "a"

    ctx.request_stop()
    res_stopped = _SampleBranchOp(ctx, "go_b").execute()
    assert res_stopped.status == OpStatus.STOPPED


def test_battle_state_tracker_ttl_clear_and_energy():
    tracker = BattleStateTracker(members=["cinderella", "kulaidi", "cynthia_ii", "detective"])

    # Set TTL state, verify active before expiry and expired at/after expiry
    tracker.set_state("team_buff_cynthia", now=1.0, ttl_sec=5.0)
    assert tracker.is_state_active("team_buff_cynthia", now=1.0)
    assert tracker.is_state_active("team_buff_cynthia", now=5.9)
    assert round(tracker.state_remaining("team_buff_cynthia", now=4.0), 2) == 2.0
    assert not tracker.is_state_active("team_buff_cynthia", now=6.0)
    assert tracker.state_remaining("team_buff_cynthia", now=6.0) == 0.0

    # Set permanent state, increment value_add, and clear_state explicitly
    tracker.set_state("combo_stack", now=2.0, value=1)
    tracker.set_state("combo_stack", now=2.5, value_add=2)
    assert tracker.is_state_active("combo_stack", now=999.0)
    assert tracker.state_value("combo_stack", now=999.0) == 3
    assert tracker.clear_state("combo_stack") is True
    assert not tracker.is_state_active("combo_stack", now=999.0)

    # Energy consumption on ultimate and regeneration on actions/time
    assert tracker.get_energy("cinderella") == 100.0
    tracker.on_action_executed("cinderella", "ultimate")
    assert tracker.get_energy("cinderella") == 0.0
    tracker.on_action_executed("cinderella", "skill")
    tracker.advance_time(5.0)
    assert tracker.get_energy("cinderella") > 30.0


def test_conditional_rule_priority_and_buff_refresh():
    ctx = SPContext(dry_run=True)
    repo = CombatAssetRepository(ctx.assets_dir / "game_data")

    custom_team = TeamRotationConfig(
        team_id="test_priority_refresh",
        name="Priority & Buff Refresh Test",
        members=["cinderella", "cynthia_ii", "kulaidi"],
        opener=[
            RotationAction(op="switch", target="cynthia_ii"),
            RotationAction(op="skill"),
            RotationAction(op="set_state", state_name="team_buff_cynthia", ttl_sec=2.0),
            RotationAction(op="switch", target="cinderella"),
        ],
        conditional_rules=[
            # Declared FIRST but lower priority (50)
            ConditionalRule(
                name="low_prio_burst",
                priority=50,
                cooldown_sec=3.0,
                when=RuleCondition(active_character="cinderella", state_active=["team_buff_cynthia"]),
                actions=[RotationAction(op="attack", repeat=1, comment="low_prio")],
            ),
            # Declared SECOND but higher priority (90) -> must win when buff is active!
            ConditionalRule(
                name="high_prio_burst",
                priority=90,
                cooldown_sec=3.0,
                when=RuleCondition(active_character="cinderella", state_active=["team_buff_cynthia"]),
                actions=[
                    RotationAction(op="skill", comment="high_prio"),
                    RotationAction(op="set_state", state_name="burst_done", ttl_sec=1.5),
                ],
            ),
            # Fires once team_buff_cynthia expires (after t=2.0s)
            ConditionalRule(
                name="refresh_cynthia_buff",
                priority=95,
                cooldown_sec=2.0,
                when=RuleCondition(state_missing=["team_buff_cynthia"]),
                actions=[
                    RotationAction(op="switch", target="cynthia_ii"),
                    RotationAction(op="heavy"),
                    RotationAction(op="set_state", state_name="team_buff_cynthia", ttl_sec=4.0),
                    RotationAction(op="switch", target="cinderella"),
                ],
            ),
        ],
        loop=[
            RotationAction(op="attack", repeat=2, interval_sec=0.2, wait_after_sec=0.2),
        ],
    )
    repo.teams[custom_team.team_id] = custom_team

    op = AutoBattleOperator(ctx, repo, team_id=custom_team.team_id)
    summary = op.simulate(max_seconds=6.5)

    # First conditional rule triggered after opener must be high_prio_burst (priority 90 > 50)
    cond_events = [e for e in summary.events if e.rule_name in ("high_prio_burst", "low_prio_burst")]
    assert cond_events, "Expected conditional burst rules to fire"
    assert cond_events[0].rule_name == "high_prio_burst"

    # Buff expires at ~2.0s, triggering refresh_cynthia_buff automatically
    assert summary.rules_triggered.get("refresh_cynthia_buff", 0) >= 1
    assert summary.rules_triggered.get("high_prio_burst", 0) >= 1


def test_reactive_interrupts_parry_execution_and_low_hp():
    ctx = SPContext(dry_run=True)
    repo = CombatAssetRepository(ctx.assets_dir / "game_data")
    op = AutoBattleOperator(ctx, repo, team_id="cinderella_kulaidi_sustain")

    summary = op.simulate(
        max_seconds=10.0,
        mock_cues={
            2.2: ["parry_flash"],
            4.5: ["execution_prompt"],
            6.5: ["low_hp"],
        },
    )

    assert summary.reactive_triggers.get("闪光完美化解反击", 0) >= 1
    assert summary.reactive_triggers.get("破盾处决收割", 0) >= 1
    assert summary.reactive_triggers.get("库拉蒂危急庇护救急", 0) >= 1

    ops_fired = [e.op for e in summary.events]
    assert "parry" in ops_fired
    assert "execute" in ops_fired
    # Low-HP emergency rule switches to kulaidi and refreshes shield_up
    low_hp_events = [e for e in summary.events if e.rule_name == "reactive:库拉蒂危急庇护救急"]
    assert any(e.active_character == "kulaidi" for e in low_hp_events)
    assert any(e.op == "set_state" and e.key_sent == "shield_up" for e in low_hp_events)


def test_cooldown_fallback_avoids_stalling():
    ctx = SPContext(dry_run=True)
    repo = CombatAssetRepository(ctx.assets_dir / "game_data")
    cd_team = TeamRotationConfig(
        team_id="test_cd_fallback",
        name="Cooldown Fallback Test",
        members=["cinderella"],
        loop=[
            RotationAction(op="skill", wait_after_sec=0.1),
            RotationAction(op="skill", wait_after_sec=0.1),
            RotationAction(op="ultimate", wait_after_sec=0.1),
            RotationAction(op="ultimate", wait_after_sec=0.1),
        ],
    )
    repo.teams[cd_team.team_id] = cd_team

    op = AutoBattleOperator(ctx, repo, team_id="test_cd_fallback")
    summary = op.simulate(max_seconds=3.0)

    ops = [e.op for e in summary.events]
    assert "skill" in ops
    assert "ultimate" in ops
    assert "attack_fallback" in ops
    assert summary.loops_completed >= 2


def test_visual_cue_detection_and_live_mock_run():
    mock_ctrl = MockGameController()
    ctx = SPContext(dry_run=False, controller=mock_ctrl)
    repo = CombatAssetRepository(ctx.assets_dir / "game_data")

    # Build a synthetic 1080p BGR frame with golden parry flash + red low-HP warning
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    parry_rect = AutoBattleOperator.PARRY_CUE_RECT
    frame[parry_rect.y1:parry_rect.y2, parry_rect.x1:parry_rect.x2] = (0, 215, 255)  # BGR gold
    low_hp_rect = AutoBattleOperator.LOW_HP_BAR_RECT
    frame[low_hp_rect.y1:low_hp_rect.y2, low_hp_rect.x1:low_hp_rect.x2] = (0, 0, 240)  # BGR red
    mock_ctrl.set_frame(frame)

    tracker = BattleStateTracker(members=["cinderella", "kulaidi"])
    cues = tracker.detect_visual_cues(frame, ctx.vision, now=1.0, check_battle_end=False)
    assert "parry_flash" in cues
    assert "low_hp" in cues

    # Run live briefly against MockGameController until victory callback fires
    op = AutoBattleOperator(ctx, repo, team_id="cinderella_kulaidi_sustain")
    calls = {"n": 0}

    def _victory_after_a_few_ticks() -> bool:
        calls["n"] += 1
        return calls["n"] >= 8

    # Replace ctx.sleep with no-op so unit test runs instantly while dry_run=False
    ctx.sleep = lambda _sec: None  # type: ignore[method-assign]
    summary = op.run_live(max_seconds=5.0, is_victory_fn=_victory_after_a_few_ticks)
    assert summary.end_reason == "victory"
    assert summary.total_inputs > 0
    assert any(a.kind == "click" and a.payload.get("button") == "middle" for a in mock_ctrl.actions)
    assert summary.reactive_triggers.get("闪光完美化解反击", 0) >= 1


def test_all_community_team_rotations_simulate_cleanly():
    ctx = SPContext(dry_run=True)
    repo = CombatAssetRepository(ctx.assets_dir / "game_data")
    assert len(repo.list_characters()) >= 7
    assert len(repo.list_teams()) >= 4

    cinderella = repo.get_character("cinderella")
    kulaidi = repo.get_character("kulaidi")
    assert cinderella is not None and cinderella.name == "厄什栗·灰姑娘"
    assert kulaidi is not None and kulaidi.name == "库拉蒂"

    expected_teams = {
        "burn_break_afu",
        "burst_cinderella",
        "general_4p_cycle",
        "cinderella_kulaidi_sustain",
    }
    assert expected_teams.issubset({t.team_id for t in repo.list_teams()})

    for team in repo.list_teams():
        op = AutoBattleOperator(ctx, repo, team_id=team.team_id)
        summary = op.simulate(max_seconds=15.0)
        assert summary.total_inputs > 10
        assert summary.loops_completed >= 1
        assert summary.duration_sec > 0
        assert summary.rules_triggered, f"Expected conditional rules to trigger for {team.team_id}"
