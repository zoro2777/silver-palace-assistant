"""Tests for stamina planner (character growth vs custom + 1x/2x), tasks, and gift auto-buy."""

from pathlib import Path

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.config import ConfigManager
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
    assert len(summary.results) == 7
    assert all(r.status == OpStatus.SUCCESS for r in summary.results)


def test_stamina_planner_revelation_gear_and_26_domains_custom():
    ctx = SPContext(dry_run=True)
    gd = ctx.assets_dir / "game_data"
    catalog = GameCatalog(gd)
    repo = CombatAssetRepository(gd)

    # Default mode must remain character_growth
    assert ctx.profile.stamina.mode == "character_growth"

    # All 26 domains grouped into the 5 real 历练 categories
    grouped = catalog.domains_by_group()
    assert list(grouped.keys()) == ["日常筹备", "潜质探索", "行装整顿", "手法积累", "重案回顾"]
    assert sum(len(items) for items in grouped.values()) == 26

    # farm_revelation_gear=True maps to gear_wolf_hunt (狼王的狩猎)
    ctx.profile.stamina.character_goals[0].farm_revelation_gear = True
    growth_plan = build_stamina_plan(ctx.profile.stamina, catalog, repo)
    assert any(p.domain_id == "gear_wolf_hunt" for p in growth_plan)

    # Custom mode supports per-domain enable/disable + clamps weekly boss multiplier to 1x (60 stamina)
    ctx.profile.stamina.mode = "custom"
    ctx.profile.stamina.custom_targets.clear()
    ctx.profile.stamina.set_custom_target("gear_wolf_hunt", enabled=True, runs=2, reward_multiplier=2)
    ctx.profile.stamina.set_custom_target("boss_eternity_moment", enabled=True, runs=1, reward_multiplier=2)
    ctx.profile.stamina.set_custom_target("exp_domain", enabled=False, runs=3, reward_multiplier=2)

    custom_plan = build_stamina_plan(ctx.profile.stamina, catalog, repo)
    assert [p.domain_id for p in custom_plan] == ["gear_wolf_hunt", "boss_eternity_moment"]
    assert custom_plan[0].reward_multiplier == 2
    assert custom_plan[0].stamina_per_run == 60
    assert custom_plan[1].reward_multiplier == 1
    assert custom_plan[1].stamina_per_run == 60


def test_one_dragon_auto_start_settings_persist(tmp_path: Path):
    cm = ConfigManager(tmp_path, instance_id="persist_check")
    profile = cm.load()
    assert profile.one_dragon.auto_start_on_launch is False
    assert profile.one_dragon.auto_start_delay_sec == 5
    assert profile.one_dragon.auto_launch_game is False
    assert profile.stamina.mode == "character_growth"

    profile.one_dragon.auto_start_on_launch = True
    profile.one_dragon.auto_start_delay_sec = 8
    profile.one_dragon.auto_launch_game = True
    profile.one_dragon.after_finish = "close_game"
    profile.window.game_exe_path = r"D:\Games\SilverPalace\SilverPalaceClient-Win64-Shipping.exe"
    cm.save(profile)

    reloaded = cm.load()
    assert reloaded.one_dragon.auto_start_on_launch is True
    assert reloaded.one_dragon.auto_start_delay_sec == 8
    assert reloaded.one_dragon.auto_launch_game is True
    assert reloaded.one_dragon.after_finish == "close_game"
    assert reloaded.window.game_exe_path == r"D:\Games\SilverPalace\SilverPalaceClient-Win64-Shipping.exe"
