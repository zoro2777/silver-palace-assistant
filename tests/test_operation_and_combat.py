"""Tests for Operation state machine and community auto-battle rotation engine."""

from sp_assistant.combat.engine import AutoBattleOperator
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, OpStatus, node_from, operation_node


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


def test_all_community_team_rotations_simulate_cleanly():
    ctx = SPContext(dry_run=True)
    repo = CombatAssetRepository(ctx.assets_dir / "game_data")
    assert len(repo.list_characters()) >= 6
    assert len(repo.list_teams()) >= 3

    for team in repo.list_teams():
        op = AutoBattleOperator(ctx, repo, team_id=team.team_id)
        summary = op.simulate(max_seconds=12.0)
        assert summary.total_inputs > 10
        assert summary.loops_completed >= 1
        assert summary.duration_sec > 0
