"""Unit tests for Hilbert Hotel door priority, guide-based catalyst scoring, and turn-in-place navigation."""

from __future__ import annotations

from pathlib import Path

from sp_assistant.core.context import SPContext
from sp_assistant.tasks.hilbert_hotel import HilbertHotelTask

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_hotel_door_priority_ranking() -> None:
    # Boss > Shop/Event > Normal Combat > Special/Modifier Combat
    assert HilbertHotelTask.classify_door_label("首领") == 0
    assert HilbertHotelTask.classify_door_label("补给商店") == 1
    assert HilbertHotelTask.classify_door_label("随机事件") == 1
    assert HilbertHotelTask.classify_door_label("事件") == 1
    assert HilbertHotelTask.classify_door_label("战斗") == 2
    assert HilbertHotelTask.classify_door_label("普通战斗") == 2
    assert HilbertHotelTask.classify_door_label("战斗无伤") == 3
    assert HilbertHotelTask.classify_door_label("战斗·困难") == 3
    assert HilbertHotelTask.classify_door_label("战斗·困") == 3
    assert HilbertHotelTask.classify_door_label("战斗·无尽") == 3
    assert HilbertHotelTask.classify_door_label("精英战斗") == 3
    assert HilbertHotelTask.classify_door_label("强敌") == 3
    assert HilbertHotelTask.classify_door_label("恢复生命值") is None

    # Inside supply shop after finishing shopping, interior shop label must be ignored!
    assert HilbertHotelTask.classify_door_label("补给商店", inside_shop_done=True) is None
    assert HilbertHotelTask.classify_door_label("精英战斗", inside_shop_done=True) == 3
    assert HilbertHotelTask.classify_door_label("战斗", inside_shop_done=True) == 2


def test_hotel_catalyst_scoring_prioritizes_slot1_lead() -> None:
    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=True)
    task = HilbertHotelTask(ctx)
    task._active_lead_id = "cinderella"

    lead_card = "灰姑娘专属：重击触发燃烧范围伤害，暴击提升"
    other_card = "侦探专属：重力势能上限提升"
    generic_card = "全队暴击率与充能效率提升"

    s_lead = task.score_card_for_lead(lead_card, ["暴击"])
    s_other = task.score_card_for_lead(other_card, ["暴击"])
    s_generic = task.score_card_for_lead(generic_card, ["暴击"])

    assert s_lead > s_generic > s_other
    assert s_lead >= 150


def test_hotel_dry_run_end_to_end() -> None:
    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=True)
    ctx.profile.hilbert_hotel.max_runs = 1
    ctx.profile.hilbert_hotel.strategy = "full_clear"
    task = HilbertHotelTask(ctx)
    res = task.execute()
    assert res.status.value == "success"
    assert task._runs_done == 1
    assert task._rooms_cleared >= 1


def test_yellow_and_red_flash_detection_and_reactions() -> None:
    import cv2
    import numpy as np

    from sp_assistant.combat.auto_planner import synthesize_team_rotation
    from sp_assistant.combat.engine import AutoBattleOperator
    from sp_assistant.combat.loader import CombatAssetRepository
    from sp_assistant.combat.state import detect_flash_reaction

    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=True)

    # 1. Yellow flash frame in central combat arena -> detected as "yellow"
    yellow_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    yellow_hsv = np.full((180, 180, 3), (26, 220, 245), dtype=np.uint8)
    yellow_frame[350:530, 870:1050] = cv2.cvtColor(yellow_hsv, cv2.COLOR_HSV2BGR)
    assert detect_flash_reaction(yellow_frame, ctx.vision) == "yellow"

    # 2. Red flash frame in central combat arena -> detected as "red"
    red_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    red_hsv = np.full((180, 180, 3), (3, 230, 240), dtype=np.uint8)
    red_frame[350:530, 870:1050] = cv2.cvtColor(red_hsv, cv2.COLOR_HSV2BGR)
    assert detect_flash_reaction(red_frame, ctx.vision) == "red"

    # 3. AutoBattleOperator triggers RMB parry on parry_flash and Shift+LMB dodge counter on red_flash
    repo = CombatAssetRepository(PROJECT_ROOT / "assets" / "game_data")
    rot = synthesize_team_rotation(["cinderella", "kaodilai", "cynthia_ii", "kulaidi"], repo)
    op = AutoBattleOperator(ctx, repo, team_override=rot)
    summary = op.simulate(
        max_seconds=6.0,
        mock_cues={1.2: "parry_flash", 3.0: "red_flash"},
    )
    assert "黄光右键谐振反击" in summary.reactive_triggers
    assert "红光闪避反击" in summary.reactive_triggers
    red_events = [e for e in summary.events if e.rule_name == "reactive:红光闪避反击"]
    assert [e.op for e in red_events[:2]] == ["dodge", "attack"]


def test_stamina_stabilizer_anti_crystal_guard() -> None:
    from sp_assistant.tasks.stamina_farm import StaminaFarmTask

    # Safe: explicitly mentions 稳定剂, no crystal words, qty >= 1
    assert StaminaFarmTask.is_safe_stabilizer_selection("消耗 1 稳定剂补充 60 精力", "5") is True
    assert StaminaFarmTask.is_safe_stabilizer_selection("消耗1稳定剂补充60精力", "") is True

    # Blocked: mentions 反应釜晶体 / 晶体 / 晶石, or empty, or qty == 0
    assert StaminaFarmTask.is_safe_stabilizer_selection("消耗 50 反应釜晶体补充 60 精力", "12598") is False
    assert StaminaFarmTask.is_safe_stabilizer_selection("消耗 50 晶体补充 60 精力", "999") is False
    assert StaminaFarmTask.is_safe_stabilizer_selection("消耗 1 稳定剂补充 60 精力", "0") is False
    assert StaminaFarmTask.is_safe_stabilizer_selection("", "5") is False


def test_daily_planner_over_100_and_chest_red_dot_detection() -> None:
    import cv2
    import numpy as np

    from sp_assistant.game.daily_planner import (
        detect_chest_100_ready,
        solve_minimum_daily_plan,
    )

    plan = solve_minimum_daily_plan(210, [])
    assert plan.will_reach_cap is True
    assert plan.recommended_task_ids == []

    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=True)
    dark_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    assert detect_chest_100_ready(dark_frame, ctx.vision) is False

    # Red dot on top-right of 100 gift box [344, 310, 370, 338] -> True
    red_dot_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    red_hsv = np.full((28, 26, 3), (2, 220, 230), dtype=np.uint8)
    red_dot_frame[310:338, 344:370] = cv2.cvtColor(red_hsv, cv2.COLOR_HSV2BGR)
    assert detect_chest_100_ready(red_dot_frame, ctx.vision) is True


def test_affinity_gift_parsers_and_defaults() -> None:
    from sp_assistant.core.config import AffinityGiftSettings
    from sp_assistant.tasks.affinity_gift import AffinityGiftTask

    cfg = AffinityGiftSettings()
    assert cfg.auto_buy_when_empty is False
    assert cfg.daily_character_limit == 4
    assert cfg.gifts_per_character == 3

    assert AffinityGiftTask.parse_char_quota_and_selected("0/3 (+0)") == (0, 3, 0)
    assert AffinityGiftTask.parse_char_quota_and_selected("3 /3 (+0)") == (3, 3, 0)
    assert AffinityGiftTask.parse_daily_remaining("①今日可赠送：6") == 6
    assert AffinityGiftTask.parse_daily_remaining("今日可赠送：0") == 0
    assert AffinityGiftTask.parse_daily_remaining("今日可赠送：33") == 3
    assert AffinityGiftTask.parse_gift_slot_badge("1/3") == (1, 3)
    assert AffinityGiftTask.parse_gift_slot_badge("1/1") == (1, 1)
    assert AffinityGiftTask.parse_gift_slot_badge("22") == (0, 22)
    assert AffinityGiftTask.is_affinity_maxed_text("默契等级 10 MAX") is True
    assert AffinityGiftTask.is_affinity_maxed_text("默契等级 5 (982/1500)") is False


def test_stamina_multiplier_resolution_and_safe_defaults() -> None:
    from sp_assistant.core.config import ConfigManager
    from sp_assistant.tasks.stamina_farm import StaminaFarmTask

    # >= 60 -> 2x; 30 <= stamina < 60 -> 1x; single-only domain -> 1x
    assert StaminaFarmTask.resolve_claim_multiplier(240, 30, 60, 2) == 2
    assert StaminaFarmTask.resolve_claim_multiplier(60, 30, 60, 2) == 2
    assert StaminaFarmTask.resolve_claim_multiplier(59, 30, 60, 2) == 1
    assert StaminaFarmTask.resolve_claim_multiplier(45, 30, 60, 2) == 1
    assert StaminaFarmTask.resolve_claim_multiplier(30, 30, 60, 2) == 1
    assert StaminaFarmTask.resolve_claim_multiplier(15, 30, 60, 2, allow_stabilizer_refill=False) == 1
    assert StaminaFarmTask.resolve_claim_multiplier(15, 30, 60, 2, allow_stabilizer_refill=True) == 2
    assert StaminaFarmTask.resolve_claim_multiplier(120, 60, 60, 2) == 1
    assert StaminaFarmTask.resolve_claim_multiplier(120, 30, 60, 1) == 1

    # Verify default profile template has both refill and gift auto-buy safely OFF
    profile = ConfigManager(PROJECT_ROOT, instance_id="__nonexistent_default_check__").load()
    assert profile.stamina.allow_stabilizer_refill is False
    assert profile.stamina.allow_crystal_refill is False
    assert profile.affinity_gift.auto_buy_when_empty is False
    assert profile.affinity_gift.daily_character_limit == 4


def test_stamina_farm_multi_run_adaptive_multiplier_and_clean_exit(monkeypatch) -> None:
    """Verify 95 stamina (runs=3, refill OFF): Run1=2x(->35) -> Run2=1x(->5) -> 退出历练 (no Run3)."""
    from sp_assistant.core.config import CustomDomainTarget
    from sp_assistant.tasks.stamina_farm import StaminaFarmTask

    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=False)
    ctx.profile.stamina.mode = "custom"
    ctx.profile.stamina.allow_stabilizer_refill = False
    ctx.profile.stamina.custom_targets = [
        CustomDomainTarget(domain_id="exp_domain", runs=3, reward_multiplier=2, enabled=True)
    ]

    task = StaminaFarmTask(ctx)
    live_stamina = [95]
    clicks: list[tuple[str, str]] = []
    claimed_multipliers: list[int] = []

    monkeypatch.setattr(ctx, "goto_screen", lambda target, start_screen=None: [])
    monkeypatch.setattr(ctx, "sleep", lambda sec: None)

    def _fake_click_area(screen_key: str, area_name: str, wait_sec: float = 0.35) -> None:
        clicks.append((screen_key, area_name))

    monkeypatch.setattr(ctx, "click_area", _fake_click_area)
    monkeypatch.setattr(task, "_read_current_stamina", lambda: (live_stamina[0], 240))
    monkeypatch.setattr(task, "_click_domain_go_button", lambda domain, mode: True)
    monkeypatch.setattr(task, "_approach_and_open_reward_beacon", lambda: True)
    monkeypatch.setattr(ctx.controller, "key_press", lambda *a, **kw: None)
    monkeypatch.setattr(ctx.controller, "capture", lambda: __import__("numpy").zeros((1080, 1920, 3), dtype=__import__("numpy").uint8))
    monkeypatch.setattr(ctx.vision, "find_text", lambda *a, **kw: type("H", (), {"found": True, "center": None})())
    monkeypatch.setattr(ctx.vision, "ocr_rect", lambda *a, **kw: [])

    from sp_assistant.combat import engine as combat_engine

    monkeypatch.setattr(combat_engine.AutoBattleOperator, "run_live", lambda self, **kw: None)

    def _fake_claim(multiplier: int, claim_area: str, mult_label: str, domain=None):
        claimed_multipliers.append(multiplier)
        cost = 60 if multiplier == 2 else 30
        live_stamina[0] = max(0, live_stamina[0] - cost)
        return True, multiplier

    monkeypatch.setattr(task, "_claim_reward_and_verify", _fake_claim)
    monkeypatch.setattr(
        "sp_assistant.tasks.stamina_farm.detect_live_squad",
        lambda _ctx, _repo: ["cinderella", "afu", "kulaidi", "cynthia_ii"],
    )

    res = task.execute()
    assert res.status.value == "success"
    assert claimed_multipliers == [2, 1]
    assert live_stamina[0] == 5
    assert task._completed_runs == 2
    assert ("stamina_domains", "再次挑战按钮") in clicks
    assert clicks.count(("stamina_domains", "再次挑战按钮")) == 1
    assert ("stamina_domains", "退出副本按钮") in clicks


def test_stamina_farm_skips_before_entering_when_below_min(monkeypatch) -> None:
    """Verify <30 stamina with stabilizer refill OFF skips before entering any domain."""
    from sp_assistant.core.config import CustomDomainTarget
    from sp_assistant.tasks.stamina_farm import StaminaFarmTask

    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=False)
    ctx.profile.stamina.mode = "custom"
    ctx.profile.stamina.allow_stabilizer_refill = False
    ctx.profile.stamina.custom_targets = [
        CustomDomainTarget(domain_id="exp_domain", runs=2, reward_multiplier=2, enabled=True)
    ]

    task = StaminaFarmTask(ctx)
    visited: list[str] = []
    monkeypatch.setattr(ctx, "goto_screen", lambda target, start_screen=None: visited.append(target) or [])
    monkeypatch.setattr(ctx, "sleep", lambda sec: None)
    monkeypatch.setattr(task, "_read_current_stamina", lambda: (7, 240))

    res = task.execute()
    assert res.status.value == "skipped"
    assert task._completed_runs == 0
    assert visited == ["stamina_domains", "main_menu"]
