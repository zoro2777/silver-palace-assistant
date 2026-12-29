"""Tests for stamina planner (character growth vs custom + 1x/2x), tasks, and gift auto-buy."""

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import OpStatus
from sp_assistant.game.catalog import GameCatalog
from sp_assistant.game.planner import build_stamina_plan
from sp_assistant.tasks.affinity_gift import AffinityGiftTask
from sp_assistant.tasks.one_dragon import run_one_dragon


def test_stamina_planner_growth_and_custom_modes():
    ctx = SPContext(dry_run=True)
    gd = ctx.assets_dir / "game_data"
    catalog = GameCatalog(gd)
    repo = CombatAssetRepository(gd)

    # Character growth mode
    ctx.profile.stamina.mode = "character_growth"
    growth_plan = build_stamina_plan(ctx.profile.stamina, catalog, repo)
    assert len(growth_plan) >= 2
    assert all(p.reward_multiplier == 2 for p in growth_plan)
    assert sum(p.runs for p in growth_plan) <= ctx.profile.stamina.max_runs_per_session

    # Custom mode with 1x reward multiplier
    ctx.profile.stamina.mode = "custom"
    ctx.profile.stamina.custom_targets[0].reward_multiplier = 1
    custom_plan = build_stamina_plan(ctx.profile.stamina, catalog, repo)
    assert custom_plan[0].reward_multiplier == 1
    assert custom_plan[0].stamina_per_run == 30
    assert custom_plan[1].reward_multiplier == 2
    assert custom_plan[1].stamina_per_run == 60


def test_affinity_gift_auto_buy_respects_budget_cap():
    ctx = SPContext(dry_run=True)
    ctx.profile.affinity_gift.auto_buy_when_empty = True
    # silver_pocket_watch (珐琅怀表) costs 2000 each -> daily_count 3 needs 6000; budget 4500 allows buying 2
    ctx.profile.affinity_gift.daily_budget_cap = 4500
    ctx.profile.affinity_gift.targets = [ctx.profile.affinity_gift.targets[0]]

    task = AffinityGiftTask(ctx, stock_overrides={"silver_pocket_watch": 0})
    res = task.execute()
    assert res.status == OpStatus.SUCCESS
    assert res.data["gifts_bought"]["silver_pocket_watch"] == 2
    assert res.data["gifts_sent"]["cinderella"] == 2
    assert res.data["budget_spent"] == 4000


def test_full_one_dragon_dry_run():
    ctx = SPContext(dry_run=True)
    summary = run_one_dragon(ctx)
    assert summary.status == OpStatus.SUCCESS
    assert len(summary.results) == 5
    assert all(r.status == OpStatus.SUCCESS for r in summary.results)
