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


def test_property_assist_one_click_claim_and_dispatch(monkeypatch) -> None:
    """Verify 城市地产 -> 协助总览 claims rewards and clicks bottom '一键协助' (never '召回')."""
    import numpy as np

    from sp_assistant.core.resolution import Point, Rect
    from sp_assistant.tasks.property_income import PropertyIncomeTask

    assert PropertyIncomeTask.is_assist_quota_full("已达到协助上限：3/3") is True
    assert PropertyIncomeTask.is_assist_quota_full("已达到协助上限：1/3") is False
    assert PropertyIncomeTask.is_assist_quota_full("") is False

    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=False)
    task = PropertyIncomeTask(ctx)

    stage = {"step": "claimable"}  # claimable -> ready_dispatch -> full
    clicked_pts: list[tuple[int, int]] = []

    monkeypatch.setattr(ctx, "sleep", lambda sec: None)
    monkeypatch.setattr(ctx.controller, "capture", lambda: np.zeros((1080, 1920, 3), dtype=np.uint8))
    monkeypatch.setattr(ctx.controller, "key_press", lambda *a, **kw: None)
    monkeypatch.setattr(ctx, "click_area", lambda *a, **kw: None)
    monkeypatch.setattr(task, "_is_on_assist_overview", lambda _f: True)
    monkeypatch.setattr(task, "_dismiss_reward_toast_if_present", lambda: False)

    def _fake_click(pt: Point, button: str = "left", hold_sec: float = 0.05) -> None:
        clicked_pts.append((pt.x, pt.y))
        if (pt.x, pt.y) == (1400, 960):
            stage["step"] = "ready_dispatch"
        elif (pt.x, pt.y) == (1650, 960):
            stage["step"] = "full"

    monkeypatch.setattr(ctx.controller, "click", _fake_click)

    def _fake_ocr_rect(_frame, rect: Rect):
        # Bottom bar scan
        if rect.y1 >= 800:
            if stage["step"] == "claimable":
                return [
                    ("召回", 0.99, Rect(1670, 900, 1720, 930)),
                    ("一键领取", 0.98, Rect(1320, 940, 1480, 980)),
                ]
            if stage["step"] == "ready_dispatch":
                return [
                    ("召回", 0.99, Rect(1670, 900, 1720, 930)),
                    ("一键协助", 0.99, Rect(1570, 940, 1730, 980)),
                ]
            return []
        # Top-right quota status scan
        if stage["step"] == "full":
            return [("已达到协助上限：3/3", 0.99, Rect(1630, 134, 1842, 167))]
        return [("协助中：0/3", 0.99, Rect(1630, 134, 1842, 167))]

    monkeypatch.setattr(ctx.vision, "ocr_rect", _fake_ocr_rect)
    monkeypatch.setattr(
        ctx.vision,
        "find_text",
        lambda *a, **kw: type("H", (), {"found": False, "center": None, "text": ""})(),
    )

    res = task.reassign_assistants()
    assert res.data["claimed_assist"] is True
    assert res.data["one_click_assist"] is True
    assert (1400, 960) in clicked_pts  # 一键领取
    assert (1650, 960) in clicked_pts  # 一键协助
    assert (1695, 915) not in clicked_pts  # NEVER 召回


def test_property_assist_report_modal_clicks_one_click_assist(monkeypatch) -> None:
    """Verify clicking top-right badge opens '协助报告' modal and clicks '一键协助' (never blank-dismiss!)."""
    import numpy as np

    from sp_assistant.core.resolution import Point, Rect
    from sp_assistant.tasks.property_income import PropertyIncomeTask

    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=False)
    task = PropertyIncomeTask(ctx)

    state = {"screen": "property_main"}  # property_main -> assist_report -> property_dispatched
    clicked_pts: list[tuple[int, int]] = []

    monkeypatch.setattr(ctx, "sleep", lambda sec: None)
    monkeypatch.setattr(ctx.controller, "capture", lambda: np.zeros((1080, 1920, 3), dtype=np.uint8))
    monkeypatch.setattr(ctx.controller, "key_press", lambda *a, **kw: None)
    monkeypatch.setattr(task, "_dismiss_reward_toast_if_present", lambda: False)

    def _fake_click(pt: Point, button: str = "left", hold_sec: float = 0.05) -> None:
        clicked_pts.append((pt.x, pt.y))
        if pt.x >= 1790 and pt.y <= 230:
            state["screen"] = "assist_report"
        elif 1150 <= pt.x <= 1280 and 950 <= pt.y <= 1020:
            state["screen"] = "property_dispatched"

    monkeypatch.setattr(ctx.controller, "click", _fake_click)

    def _fake_find_text(_frame, rect: Rect, target: str, **_kw):
        if target == "协助完成" and state["screen"] == "property_main":
            return type("H", (), {"found": True, "center": Point(1675, 170), "text": "协助完成，可领取奖励"})()
        if target == "协助报告" and state["screen"] == "assist_report":
            return type("H", (), {"found": True, "center": Point(960, 240), "text": "协助报告"})()
        return type("H", (), {"found": False, "center": None, "text": ""})()

    def _fake_ocr_rect(_frame, rect: Rect):
        if state["screen"] == "assist_report" and rect.y1 >= 800:
            return [
                ("关闭", 1.0, Rect(678, 970, 735, 1007)),
                ("一键协助", 1.0, Rect(1171, 974, 1261, 1005)),
            ]
        return []

    monkeypatch.setattr(ctx.vision, "find_text", _fake_find_text)
    monkeypatch.setattr(ctx.vision, "ocr_rect", _fake_ocr_rect)

    res = task.reassign_assistants()
    assert res.data["claimed_assist"] is True
    assert res.data["one_click_assist"] is True
    assert state["screen"] == "property_dispatched"
    assert (1216, 989) in clicked_pts  # 一键协助 inside 协助报告
    assert (706, 988) not in clicked_pts  # NEVER 关闭
    assert (960, 910) not in clicked_pts  # NEVER blank-dismiss 协助报告


def test_affinity_gift_multi_click_spillover_on_second_slot(monkeypatch) -> None:
    """When Slot 1 has stock=1 and Slot 2 has stock=15, need=3 must click Slot 1 once & Slot 2 TWICE."""
    import numpy as np

    from sp_assistant.core.resolution import Point
    from sp_assistant.tasks.affinity_gift import AffinityGiftTask

    assert AffinityGiftTask.parse_gift_slot_badge("2|15") == (2, 15)
    assert AffinityGiftTask.parse_gift_slot_badge("1l10") == (1, 10)

    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=False)
    task = AffinityGiftTask(ctx)

    slot_stocks = {108: 1, 204: 15, 300: 8}
    slot_selected = {108: 0, 204: 0, 300: 0}
    clicks_per_slot: dict[int, int] = {}

    monkeypatch.setattr(ctx, "sleep", lambda sec: None)
    monkeypatch.setattr(ctx.controller, "capture", lambda: np.zeros((1080, 1920, 3), dtype=np.uint8))

    def _fake_click(pt: Point, button: str = "left", hold_sec: float = 0.05) -> None:
        sx = pt.x
        clicks_per_slot[sx] = clicks_per_slot.get(sx, 0) + 1
        if sx in slot_stocks and slot_selected[sx] < slot_stocks[sx]:
            slot_selected[sx] += 1

    monkeypatch.setattr(ctx.controller, "click", _fake_click)

    def _fake_badge(_img, sx: int) -> tuple[int, int | None]:
        if sx not in slot_stocks:
            return 0, 0
        # Simulate an OCR slash drop on Slot 2's 2nd tap -> right-side (+3) must still verify it!
        if sx == 204 and slot_selected[204] == 2:
            return 0, 215
        return slot_selected[sx], slot_stocks[sx]

    monkeypatch.setattr(task, "_read_gift_slot_badge", _fake_badge)
    monkeypatch.setattr(
        task,
        "_read_gift_ui_status",
        lambda _img: (3, 3, sum(slot_selected.values()), 12),
    )

    total_sel, any_stock = task._select_gifts_across_slots(3)
    assert total_sel == 3
    assert any_stock is True
    assert clicks_per_slot.get(108) == 1
    assert clicks_per_slot.get(204) == 2
    assert 300 not in clicks_per_slot


def test_zzz_od_style_flash_detector_temporal_spike_and_async_watcher() -> None:
    """Verify localized starburst detection, static-light rejection, async watcher & all team YAMLs."""
    import time

    import cv2
    import numpy as np

    from sp_assistant.combat.flash_detector import AsyncFlashWatcher, FlashClassifierDetector
    from sp_assistant.combat.loader import CombatAssetRepository
    from sp_assistant.core.win_controller import MockGameController

    detector = FlashClassifierDetector()

    # 1. Static dim ambient torch across 5 frames -> must NOT trigger after warmup
    ambient = np.zeros((1080, 1920, 3), dtype=np.uint8)
    warm_hsv = np.full((34, 34, 3), (24, 150, 220), dtype=np.uint8)
    ambient[320:354, 620:654] = cv2.cvtColor(warm_hsv, cv2.COLOR_HSV2BGR)
    for _ in range(5):
        res_amb = detector.detect(ambient, use_temporal=True)
        assert res_amb.kind is None

    # 2. Sudden localized enemy yellow starburst (60x60 at 1080p = only ~0.3% of ROI!) -> MUST trigger 'yellow'
    yellow_burst = ambient.copy()
    y_halo = np.full((60, 60, 3), (26, 210, 245), dtype=np.uint8)
    yellow_burst[440:500, 920:980] = cv2.cvtColor(y_halo, cv2.COLOR_HSV2BGR)
    yellow_burst[460:480, 940:960] = (255, 255, 255)  # blinding white-hot flash core
    res_y = detector.detect(yellow_burst, use_temporal=True)
    assert res_y.kind == "yellow"

    # 3. Return to calm frames, then sudden localized red starburst -> MUST trigger 'red'
    for _ in range(4):
        detector.detect(ambient, use_temporal=True)
    red_burst = ambient.copy()
    r_halo = np.full((60, 60, 3), (3, 220, 240), dtype=np.uint8)
    red_burst[440:500, 920:980] = cv2.cvtColor(r_halo, cv2.COLOR_HSV2BGR)
    red_burst[460:480, 940:960] = (255, 255, 255)
    res_r = detector.detect(red_burst, use_temporal=True)
    assert res_r.kind == "red"

    # 4. AsyncFlashWatcher detects a yellow starburst in background thread within <200ms
    ctrl = MockGameController()
    ctrl.set_frame(ambient)
    watcher = AsyncFlashWatcher(ctrl, check_interval_sec=0.02, cooldown_sec=0.3)
    watcher.start()
    try:
        time.sleep(0.08)
        ctrl.set_frame(yellow_burst)
        cue = None
        for _ in range(20):
            cue = watcher.consume_flash()
            if cue is not None:
                break
            time.sleep(0.02)
        assert cue == "parry_flash"
        assert watcher.yellow_detections >= 1
    finally:
        watcher.stop()

    # 5. All static team YAML profiles include BOTH parry_flash and red_flash reactive rules
    repo = CombatAssetRepository(PROJECT_ROOT / "assets" / "game_data")
    for team in repo.list_teams():
        triggers = {r.trigger for r in team.reactive_rules}
        assert "parry_flash" in triggers, f"{team.team_id} missing parry_flash"
        assert "red_flash" in triggers, f"{team.team_id} missing red_flash"


def test_silver_city_stroll_and_priority_character_flow(monkeypatch) -> None:
    """Verify Silver City Stroll parsers, priority character first order, and 0/2 clean exit."""
    from sp_assistant.core.config import AffinityGiftSettings
    from sp_assistant.tasks.affinity_gift import AffinityGiftTask

    cfg = AffinityGiftSettings()
    assert cfg.enable_silver_city_stroll is True
    assert cfg.daily_stroll_limit == 2
    assert cfg.enable_priority_character is False

    assert AffinityGiftTask.parse_stroll_remaining("今日剩余次数 2/2") == 2
    assert AffinityGiftTask.parse_stroll_remaining("今日剩余次数1/2") == 1
    assert AffinityGiftTask.parse_stroll_remaining("0/2") == 0
    assert AffinityGiftTask.parse_stroll_remaining("/2") is None

    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=False)
    task = AffinityGiftTask(ctx)

    cind = task.combat_repo.get_character("cinderella")
    afu = task.combat_repo.get_character("afu")
    assert cind is not None and afu is not None
    assert AffinityGiftTask.matches_character_name("厄什栗", cind) is True
    assert AffinityGiftTask.matches_character_name("厄什票", cind) is True  # minor OCR typo tolerance
    assert AffinityGiftTask.matches_character_name("灰姑娘", cind) is True
    assert AffinityGiftTask.matches_character_name("库拉蒂", cind) is False
    assert AffinityGiftTask.matches_character_name("阿芙", afu) is True

    # Simulate priority character 'afu' at slot index 2 (after 库拉蒂, 厄什栗):
    # Must gift & stroll 阿芙 FIRST, then continue default order for 库拉蒂 (without duplicating 阿芙!)
    ctx.profile.affinity_gift.enable_priority_character = True
    ctx.profile.affinity_gift.priority_character_id = "afu"
    ctx.profile.affinity_gift.daily_character_limit = 2
    ctx.profile.affinity_gift.enable_silver_city_stroll = True
    ctx.profile.affinity_gift.daily_stroll_limit = 2

    roster = ["库拉蒂", "厄什栗", "阿芙", "菲斯"]
    gifted_order: list[str] = []
    stroll_order: list[str] = []

    monkeypatch.setattr(ctx, "goto_screen", lambda target, start_screen=None: [])
    monkeypatch.setattr(ctx, "sleep", lambda sec: None)
    monkeypatch.setattr(task, "_find_priority_character_index", lambda _prof: (2, "阿芙", False))
    monkeypatch.setattr(task, "_focus_character_at_index", lambda idx: (roster[idx % len(roster)], False))

    def _fake_gift(name: str, cur_idx: int, per_cap: int, max_c: int):
        gifted_order.append(name)
        task.gifts_sent[name] = 3
        task.characters_gifted += 1
        return True, False, False

    def _fake_stroll(name: str):
        stroll_order.append(name)
        return True, False

    monkeypatch.setattr(task, "_gift_current_character", _fake_gift)
    monkeypatch.setattr(task, "_run_silver_city_stroll_for_current_char", _fake_stroll)

    res = task.execute()
    assert res.status.value == "success"
    assert gifted_order == ["阿芙", "库拉蒂"]
    assert stroll_order == ["阿芙", "库拉蒂"]
    assert task.strolls_completed == 2


def test_hilbert_hotel_skips_daily_squad_detection(monkeypatch) -> None:
    """Hilbert Hotel uses its own independent squad and must NOT detour to daily squad detection."""
    import numpy as np

    from sp_assistant.tasks.hilbert_hotel import HilbertHotelTask

    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=False)
    ctx.profile.hilbert_hotel.enabled = True
    ctx.profile.hilbert_hotel.team_id = "auto"

    visited: list[str] = []
    monkeypatch.setattr(ctx.controller, "capture", lambda: np.zeros((1080, 1920, 3), dtype=np.uint8))
    monkeypatch.setattr(ctx, "goto_screen", lambda target, start_screen=None: visited.append(target) or [])
    task = HilbertHotelTask(ctx)
    monkeypatch.setattr(task, "_detect_active_hotel_state", lambda _f: ("outside", 1, 12))
    monkeypatch.setattr(task, "_read_weekly_points", lambda: (0, 3000))

    res = task.goto_hotel()
    assert res.status.value == "success"
    assert visited == ["hilbert_hotel"]
    assert ctx.detected_squad is None


def test_hilbert_hotel_mid_run_resume_from_room3(monkeypatch) -> None:
    """When already inside Room 3/12, HilbertHotelTask must resume seamlessly without navigating or re-checking in."""
    import numpy as np

    from sp_assistant.core.resolution import Rect
    from sp_assistant.tasks.hilbert_hotel import HilbertHotelTask

    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=False)
    ctx.profile.hilbert_hotel.enabled = True
    ctx.profile.hilbert_hotel.strategy = "full_clear"
    ctx.profile.hilbert_hotel.max_runs = 1

    task = HilbertHotelTask(ctx)
    blank = np.zeros((1080, 1920, 3), dtype=np.uint8)
    monkeypatch.setattr(ctx.controller, "capture", lambda: blank)
    monkeypatch.setattr(ctx, "sleep", lambda _s: None)

    def _fake_ocr_rect(_f, rect: Rect):
        if rect.x2 <= 400 and rect.y2 <= 360:
            return [
                ("进度", 1.0, Rect(51, 118, 104, 148)),
                ("3/12", 1.0, Rect(47, 147, 119, 187)),
                ("摩登时代层级难度1", 0.95, Rect(52, 244, 260, 270)),
                ("与目标交互后进行随机事件", 1.0, Rect(79, 294, 323, 320)),
            ]
        return []

    monkeypatch.setattr(ctx.vision, "ocr_rect", _fake_ocr_rect)
    monkeypatch.setattr(
        ctx.vision,
        "find_text",
        lambda *a, **kw: type("H", (), {"found": False, "center": None, "text": ""})(),
    )

    assert task._detect_active_hotel_state(blank) == ("in_room", 3, 12)

    visited: list[str] = []
    monkeypatch.setattr(ctx, "goto_screen", lambda target, start_screen=None: visited.append(target) or [])
    res_goto = task.goto_hotel()
    assert res_goto.status.value == "success"
    assert visited == []  # Did NOT leave the hotel room!
    assert task._resume_mode == "in_room"
    assert task._resume_room_idx == 3

    lobby_called = []
    checkin_called = []
    cleared_rooms: list[int] = []
    monkeypatch.setattr(task, "_enter_hotel_lobby", lambda: lobby_called.append(True) or True)
    monkeypatch.setattr(task, "_prepare_and_checkin", lambda: checkin_called.append(True) or True)
    monkeypatch.setattr(task, "_handle_card_selection_screens", lambda _p: 0)
    monkeypatch.setattr(task, "_read_room_progress", lambda: f"{3 + len(cleared_rooms)}/12")

    def _fake_clear(_p):
        cur = 3 + len(cleared_rooms)
        cleared_rooms.append(cur)
        return ("settled" if cur >= 5 else "cleared"), False

    monkeypatch.setattr(task, "_clear_single_room", _fake_clear)
    monkeypatch.setattr(task, "_enter_next_portal_door", lambda inside_shop_done=False: True)
    monkeypatch.setattr(task, "_finish_settlement_screen", lambda: None)

    res_run = task.run_hotel_cycles()
    assert res_run.status.value == "success"
    assert lobby_called == []
    assert checkin_called == []
    assert cleared_rooms == [3, 4, 5]
    assert task.ALIGN_TARGET_X == 800
    assert task.target_align_x_for_y(300, is_door=True) == 860
    assert task.target_align_x_for_y(230, is_door=True) == 785
    assert task.target_align_x_for_y(160, is_door=True) == 720


def test_hilbert_hotel_tier_and_difficulty_parsing_and_selection(monkeypatch) -> None:
    """Verify OCR parsing of all hotel tiers (类别/层级) & difficulties (难度I..V) + selection in _prepare_and_checkin."""
    import numpy as np

    from sp_assistant.core.resolution import Point, Rect
    from sp_assistant.tasks.hilbert_hotel import HilbertHotelTask

    lobby_hits = [
        ("希尔伯特旅馆", 1.0, Rect(111, 53, 259, 82)),
        ("摩登时代层级", 1.0, Rect(1657, 791, 1839, 824)),
        ("窃语与秘辛层级", 1.0, Rect(1430, 890, 1642, 925)),
        ("辉煌岁月层级", 1.0, Rect(1142, 967, 1324, 1001)),
    ]
    parsed_tiers = HilbertHotelTask.parse_lobby_tiers(lobby_hits)
    assert [t for t, _ in parsed_tiers] == ["摩登时代层级", "窃语与秘辛层级", "辉煌岁月层级"]

    prep_hits = [
        ("难度I", 1.0, Rect(129, 968, 199, 999)),
        ("难度ⅡI", 0.96, Rect(414, 969, 490, 997)),  # Real OCR glitch for 难度II!
        ("难度III", 1.0, Rect(697, 969, 782, 997)),
    ]
    parsed_diffs = HilbertHotelTask.parse_difficulty_tabs(prep_hits)
    assert sorted(parsed_diffs.keys()) == [1, 2, 3]
    assert parsed_diffs[2].center == Point(452, 983)

    # End-to-end _prepare_and_checkin selects user-chosen tier ('窃语与秘辛层级') + difficulty (2)
    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=False)
    ctx.profile.hilbert_hotel.tier = "窃语与秘辛层级"
    ctx.profile.hilbert_hotel.difficulty = 2
    task = HilbertHotelTask(ctx)

    state = {"phase": "lobby"}  # lobby -> prep -> in_room
    clicked_pts: list[tuple[int, int]] = []
    blank = np.zeros((1080, 1920, 3), dtype=np.uint8)
    monkeypatch.setattr(ctx.controller, "capture", lambda: blank)
    monkeypatch.setattr(ctx, "sleep", lambda _s: None)
    monkeypatch.setattr(task, "_pick_full_owned_squad", lambda: None)

    def _fake_click(pt: Point, button: str = "left", hold_sec: float = 0.05) -> None:
        clicked_pts.append((pt.x, pt.y))
        if 1420 <= pt.x <= 1650 and 880 <= pt.y <= 935:
            state["phase"] = "prep"
        elif pt.x >= 1500 and pt.y >= 940 and state["phase"] == "prep":
            state["phase"] = "in_room"

    monkeypatch.setattr(ctx.controller, "click", _fake_click)
    monkeypatch.setattr(
        ctx.vision,
        "ocr_text",
        lambda _f: lobby_hits if state["phase"] == "lobby" else prep_hits,
    )

    def _fake_ocr_rect(_f, rect: Rect):
        if state["phase"] == "prep" and rect.x1 >= 1400 and rect.y1 >= 900:
            return [("登记入住", 1.0, Rect(1596, 976, 1686, 1004))]
        if state["phase"] == "in_room" and rect.x2 <= 400:
            return [("进度 1/12", 1.0, Rect(50, 150, 120, 185))]
        return []

    monkeypatch.setattr(ctx.vision, "ocr_rect", _fake_ocr_rect)
    monkeypatch.setattr(
        ctx.vision,
        "find_text",
        lambda *a, **kw: type("H", (), {"found": False, "center": None, "text": ""})(),
    )

    assert task._prepare_and_checkin() is True
    assert (1536, 907) in clicked_pts  # 窃语与秘辛层级
    assert (452, 983) in clicked_pts   # 难度 II (2)


def test_hilbert_hotel_visual_f_ribbon_and_blacklist_trigger(monkeypatch) -> None:
    """Verify <0.5ms double-gold [F] ribbon detector & blacklist-only trigger (accepts ANY [F] prompt)."""
    import numpy as np

    from sp_assistant.core.resolution import Rect
    from sp_assistant.tasks.hilbert_hotel import HilbertHotelTask

    ctx = SPContext(project_root=PROJECT_ROOT, dry_run=True)
    task = HilbertHotelTask(ctx)

    # 1. Blank dark frame has no double-gold ribbon
    blank = np.full((1080, 1920, 3), 25, dtype=np.uint8)
    assert HilbertHotelTask.detect_interact_ribbon_visual(blank) is False

    # 2. Synthetic 1920x1080 [F] ribbon: two gold lines at y=535..536 & y=591..592 (56px apart) + dark interior
    ribbon = blank.copy()
    ribbon[535:537, 1020:1260] = (75, 175, 225)  # BGR gold (~H=23, S=170, V=225)
    ribbon[591:593, 1020:1260] = (75, 175, 225)
    assert HilbertHotelTask.detect_interact_ribbon_visual(ribbon) is True

    # 3. Blacklist-only trigger accepts ANY non-blacklisted [F] prompt (e.g. 'F 购买', 'F 交谈', or bare 'F')
    monkeypatch.setattr(
        ctx.vision,
        "ocr_rect",
        lambda _f, _r: [("F", 0.99, Rect(936, 553, 955, 575)), ("购买", 0.99, Rect(1062, 552, 1110, 576))],
    )
    ok, txt = task._has_valid_f_prompt(ribbon)
    assert ok is True and "购买" in txt

    # Blacklisted '恢复生命' is rejected when walking to Shop NPC!
    monkeypatch.setattr(
        ctx.vision,
        "ocr_rect",
        lambda _f, _r: [("F", 0.99, Rect(936, 553, 955, 575)), ("恢复生命值", 0.99, Rect(1062, 552, 1140, 576))],
    )
    ok_shop, _ = task._has_valid_f_prompt(
        ribbon, exclude_keywords=("钩索", "激励", "恢复", "回复", "生命")
    )
    assert ok_shop is False

    # Bare [F] keycap with blurry/empty OCR text still triggers immediately!
    monkeypatch.setattr(
        ctx.vision,
        "ocr_rect",
        lambda _f, _r: [("F", 0.98, Rect(936, 553, 955, 575))],
    )
    ok_bare, _ = task._has_valid_f_prompt(blank)
    assert ok_bare is True

    # 4. Controller key_down/key_up recorded cleanly on MockGameController
    ctx.controller.key_down("w")
    ctx.controller.key_up("w")
    kinds = [a.kind for a in ctx.controller.actions[-2:]]
    assert kinds == ["key_down", "key_up"]

    # 5. Visual viewport motion diff detects wall/door-leaf collision & portal glow locates open doorway
    assert HilbertHotelTask.compute_viewport_motion_diff(blank, blank) == 0.0
    moved_frame = blank.copy()
    moved_frame[250:750, 400:1500] = 180
    assert HilbertHotelTask.compute_viewport_motion_diff(blank, moved_frame) > 50.0

    portal = blank.copy()
    portal[360:720, 740:900] = (235, 235, 235)  # Bright white glowing doorway centered around x=820
    glow_x = HilbertHotelTask.detect_portal_glow_x(portal, around_x=850)
    assert glow_x is not None and 810 <= glow_x <= 830

    # 6. Warm tan stone floor (uniform gold interior) MUST NOT false-trigger visual [F] ribbon
    tan_floor = np.full((1080, 1920, 3), (75, 115, 145), dtype=np.uint8)
    assert HilbertHotelTask.detect_interact_ribbon_visual(tan_floor) is False


def test_hilbert_hotel_instant_combat_detection_and_no_false_grapple_on_distant_door(monkeypatch) -> None:
    """Auto-spawned enemies trigger combat immediately without [F], and distant open-hall doors never falsely grapple."""
    import numpy as np

    from sp_assistant.core.resolution import Rect

    ctx = SPContext(project_root=PROJECT_ROOT, instance_id="99", dry_run=True)
    ctx.dry_run = False
    task = HilbertHotelTask(ctx)

    # 1. Objective text classification
    assert HilbertHotelTask._is_active_combat_objective("Esc 击败所有敌人：0/12") is True
    assert HilbertHotelTask._is_active_combat_objective("消灭剩余波次敌人") is True
    assert HilbertHotelTask._is_active_combat_objective("选择一扇门进入下一房间") is False
    assert HilbertHotelTask._is_active_combat_objective("与目标交互开启战斗") is False

    # 2. Visual enemy HP bar detector (<1ms): catches crisp crimson bar, rejects blank & organic blob
    blank = np.full((1080, 1920, 3), 25, dtype=np.uint8)
    assert HilbertHotelTask.detect_active_combat_visual(blank) is False

    blob_only = blank.copy()
    blob_only[350:420, 620:690] = (25, 25, 210)  # 70x70 square red hair/cloth blob (aspect 1.0)
    assert HilbertHotelTask.detect_active_combat_visual(blob_only) is False

    enemy_bar = blank.copy()
    enemy_bar[300:308, 860:950] = (20, 20, 220)  # 90x8 crimson enemy HP bar (aspect 11.25)
    assert HilbertHotelTask.detect_active_combat_visual(enemy_bar) is True

    # 3. Adjacent portals in wide hall: detect_portal_glow_x isolates the target portal without jumping to neighbor
    two_doors = blank.copy()
    two_doors[315:430, 500:620] = (235, 235, 235)  # Left door (战斗) centered at 560
    two_doors[315:430, 950:1080] = (235, 235, 235)  # Right door (随机事件) centered at 1015
    assert 995 <= (HilbertHotelTask.detect_portal_glow_x(two_doors, around_x=1015) or 0) <= 1035
    assert 540 <= (HilbertHotelTask.detect_portal_glow_x(two_doors, around_x=560) or 0) <= 580

    # 4. _clear_single_room immediately launches combat on auto-spawned enemy room (zero W steps, zero F presses)
    combat_calls: list[float] = []
    monkeypatch.setattr(ctx.controller, "capture", lambda: enemy_bar)
    monkeypatch.setattr(ctx.controller, "capture_fast", lambda: enemy_bar)
    monkeypatch.setattr(task, "_handle_card_selection_screens", lambda _prefs: 0)
    monkeypatch.setattr(task, "_is_hotel_settled", lambda _img: False)
    monkeypatch.setattr(ctx.vision, "ocr_rect", lambda _img, _rect: [("击败所有敌人：0/12", 0.96, Rect(55, 280, 250, 310))])

    def _fake_combat(max_seconds: float = 110.0) -> str:
        combat_calls.append(max_seconds)
        return "victory"

    monkeypatch.setattr(task, "_run_hotel_lead_combat", _fake_combat)
    ctx.controller.actions.clear()
    outcome, shop_done = task._clear_single_room([])
    assert outcome == "cleared"
    assert shop_done is False
    assert len(combat_calls) == 1
    assert not any(a.kind == "key_press" and a.key in ("w", "f") for a in ctx.controller.actions)

    # 5. When next-room doors (even P2/P3) are already visible at sweep=0, Phase 1 NEVER spins camera 360°
    scan_calls = 0

    def _ocr_visible_doors(_img, rect):
        nonlocal scan_calls
        if rect.x2 <= 200:
            return [("8/12", 0.99, Rect(50, 148, 118, 185))] if scan_calls < 3 else [("9/12", 0.99, Rect(50, 148, 118, 185))]
        scan_calls += 1
        if scan_calls >= 3:
            return [("9/12", 0.99, Rect(50, 148, 118, 185))]
        return [
            ("战斗", 0.96, Rect(820, 290, 880, 320)),
            ("战斗·无尽", 0.95, Rect(1180, 290, 1300, 320)),
        ]

    monkeypatch.setattr(ctx.controller, "capture", lambda: blank)
    monkeypatch.setattr(ctx.controller, "capture_fast", lambda: blank)
    monkeypatch.setattr(ctx.vision, "ocr_rect", _ocr_visible_doors)
    monkeypatch.setattr(ctx, "sleep", lambda _s: None)
    ctx.controller.actions.clear()
    moved = task._enter_next_portal_door(inside_shop_done=False)
    assert moved is True
    # Zero 1850px search sweeps occurred because doors were already visible on frame 0
    assert not any(a.kind == "move_mouse_relative" and abs(a.dx or 0) >= 1500 for a in ctx.controller.actions)


def test_hilbert_hotel_supply_shop_not_skipped_when_choose_door_hud_visible(monkeypatch) -> None:
    """Supply Shop room shows '选择一扇门' on entry and truncated '命值'/'补给，' labels; must run shop & ignore NPC on exit."""
    import numpy as np

    from sp_assistant.core.resolution import Rect

    ctx = SPContext(project_root=PROJECT_ROOT, instance_id="99", dry_run=True)
    ctx.dry_run = False
    task = HilbertHotelTask(ctx)
    blank = np.full((1080, 1920, 3), 25, dtype=np.uint8)

    # 1. Truncated NPC label '补给，' is ignored once inside_shop_done=True (never mistaken for P1 exit door)
    assert HilbertHotelTask.classify_door_label("补给，", inside_shop_done=False) == 1
    assert HilbertHotelTask.classify_door_label("补给，", inside_shop_done=True) is None
    assert HilbertHotelTask.classify_door_label("命值", inside_shop_done=False) is None

    # 2. _clear_single_room MUST enter _handle_supply_shop_room even though top-left says '选择一扇门进入下一房间'
    shop_called = False

    def _ocr_shop_room(_img, rect):
        if rect.x2 <= 400:
            return [("选择一扇门进入下一房间", 0.98, Rect(82, 297, 299, 316))]
        return [
            ("选择一扇门进入下一房间", 0.98, Rect(82, 297, 299, 316)),
            ("战斗", 0.96, Rect(975, 256, 1023, 283)),
            ("补给，", 0.91, Rect(874, 306, 917, 332)),
            ("命值", 0.90, Rect(1031, 358, 1076, 385)),
        ]

    def _fake_shop(_prefs):
        nonlocal shop_called
        shop_called = True
        return True

    monkeypatch.setattr(ctx.controller, "capture", lambda: blank)
    monkeypatch.setattr(task, "_handle_card_selection_screens", lambda _prefs: 0)
    monkeypatch.setattr(task, "_is_hotel_settled", lambda _img: False)
    monkeypatch.setattr(ctx.vision, "ocr_rect", _ocr_shop_room)
    monkeypatch.setattr(task, "_handle_supply_shop_room", _fake_shop)

    outcome, inside_shop_done = task._clear_single_room([])
    assert outcome == "cleared"
    assert shop_called is True
    assert inside_shop_done is True


def test_hilbert_hotel_stamina_revelation_parsing_and_safe_decisions(monkeypatch) -> None:
    """12/12 '住宿激励' parses live stamina & 60/120 costs, claims 2x/1x when sufficient, and gives up when low."""
    import numpy as np

    from sp_assistant.core.resolution import Point, Rect

    ctx = SPContext(project_root=PROJECT_ROOT, instance_id="99", dry_run=True)
    ctx.dry_run = False
    task = HilbertHotelTask(ctx)
    blank = np.full((1080, 1920, 3), 25, dtype=np.uint8)

    def _make_hits(stamina_str: str) -> list[tuple[str, float, Rect]]:
        return [
            (stamina_str, 0.99, Rect(1754, 46, 1870, 76)),
            ("住宿激励", 0.99, Rect(480, 268, 611, 310)),
            ("放弃", 0.99, Rect(594, 747, 641, 774)),
            ("X60", 0.92, Rect(856, 750, 903, 774)),
            ("单倍领取", 0.99, Rect(961, 748, 1050, 774)),
            ("X120", 0.90, Rect(1201, 750, 1260, 773)),
            ("双倍领取", 0.99, Rect(1310, 748, 1400, 774)),
        ]

    cur, c1, c2, p_g, p_1, p_2 = HilbertHotelTask.parse_stamina_revelation_modal(_make_hits("21/240+"))
    assert (cur, c1, c2) == (21, 60, 120)
    assert p_g == Point(617, 760)
    assert p_1 == Point(1005, 761)
    assert p_2 == Point(1355, 761)

    monkeypatch.setattr(ctx.controller, "capture", lambda: blank)
    monkeypatch.setattr(ctx, "sleep", lambda _s: None)
    monkeypatch.setattr(task, "_is_hotel_settled", lambda _img: False)
    monkeypatch.setattr(task, "_is_on_stamina_revelation_modal", lambda _img: False)

    def _run_case(enabled: bool, mult: int, stamina_str: str) -> tuple[str, Point]:
        ctx.profile.hilbert_hotel.claim_stamina_revelation = enabled
        ctx.profile.hilbert_hotel.stamina_revelation_multiplier = mult  # type: ignore[assignment]
        ctx.controller.actions.clear()
        calls = 0

        def _ocr(_img, rect):
            nonlocal calls
            calls += 1
            if rect.x1 >= 1700 and rect.y1 >= 900:
                return [("冲刺", 0.99, Rect(1770, 984, 1815, 1006))]
            return _make_hits(stamina_str)

        monkeypatch.setattr(ctx.vision, "ocr_rect", _ocr)
        res = task._resolve_stamina_revelation_modal()
        clicks = [
            Point(a.payload["x"], a.payload["y"])
            for a in ctx.controller.actions
            if a.kind == "click" and "x" in a.payload and "y" in a.payload
        ]
        assert clicks
        return res, clicks[0]

    # 1. Disabled -> always clicks '放弃' even with 240 stamina
    res, pt = _run_case(False, 2, "240/240+")
    assert res == "skipped_disabled" and pt == Point(617, 760)

    # 2. Enabled + 150 stamina + 2x preferred -> clicks '双倍领取'
    res, pt = _run_case(True, 2, "150/240+")
    assert res == "claimed_2x" and pt == Point(1355, 761)

    # 3. Enabled + 85 stamina + 2x preferred -> gracefully downgrades to '单倍领取'
    res, pt = _run_case(True, 2, "85/240+")
    assert res == "claimed_1x" and pt == Point(1005, 761)

    # 4. Enabled + 150 stamina + 1x only -> clicks '单倍领取'
    res, pt = _run_case(True, 1, "150/240+")
    assert res == "claimed_1x" and pt == Point(1005, 761)

    # 5. Enabled + 22 stamina -> clicks '放弃' (never triggers crystal refill)
    res, pt = _run_case(True, 2, "22/240+")
    assert res == "skipped_low_stamina" and pt == Point(617, 760)


def test_hotel_revelation_catalog_templates_ranking_and_cache(tmp_path) -> None:
    """Bundled templates, +/reselect detection, character-goal ranking, manual picks, and local cache work end-to-end."""
    import cv2
    import numpy as np

    from sp_assistant.tasks.hotel_revelations import HotelRevelationCatalog

    cat = HotelRevelationCatalog(PROJECT_ROOT / "assets", cache_dir=tmp_path / "rev_cache")
    assert len(cat.entries) >= 18
    assert cat._icon_plus is not None and cat._icon_reselect is not None

    # 1. All 7 bundled templates self-match cleanly above 0.95
    expected_books = {
        "fall_of_decayed_house.png": "枯朽之屋的倒塌",
        "song_of_paladin.png": "圣骑士之歌",
        "curse_of_hellhound.png": "魔犬的诅咒",
        "until_death_parts_us.png": "直到死亡分离我们",
        "thunder_strike.png": "雷霆之击",
        "death_of_a_clerk.png": "小办事员之死",
        "kill_your_darlings.png": "杀死汝爱",
    }
    for fname, cname in expected_books.items():
        tpl = cv2.imread(str(PROJECT_ROOT / "assets" / "templates" / "hotel_rewards" / fname))
        assert tpl is not None
        matched, score = cat.match_book_cover(tpl)
        assert matched == cname and score >= 0.95

    # 2. Detect '+' vs '↻' inside lobby reward bar
    canvas_plus = np.full((1080, 1920, 3), 20, dtype=np.uint8)
    canvas_plus[500:560, 1650:1710] = cat._icon_plus
    kind_p, pt_p = cat.detect_lobby_reward_button(canvas_plus)
    assert kind_p == "plus" and pt_p is not None and 1675 <= pt_p.x <= 1685

    canvas_re = np.full((1080, 1920, 3), 20, dtype=np.uint8)
    canvas_re[501:561, 1728:1788] = cat._icon_reselect
    kind_r, pt_r = cat.detect_lobby_reward_button(canvas_re)
    assert kind_r == "reselect" and pt_r is not None and 1753 <= pt_r.x <= 1763

    # 3. Guide-backed ranking respects character build goals priority
    pool = [
        "枯朽之屋的倒塌",
        "圣骑士之歌",
        "魔犬的诅咒",
        "直到死亡分离我们",
        "雷霆之击",
        "小办事员之死",
        "杀死汝爱",
    ]
    ranked_rex = cat.rank_books(pool, mode="auto_guide", character_goals=["rex", "morgane"])
    assert ranked_rex[0].name in ("雷霆之击", "杀死汝爱", "直到死亡分离我们", "魔犬的诅咒")
    assert "rex" in ranked_rex[0].reason
    assert any(r.name == "枯朽之屋的倒塌" and "morgane" in r.reason for r in ranked_rex)

    # 4. Manual mode pins explicit picks to the top
    ranked_man = cat.rank_books(pool, mode="manual", manual_names=["小办事员之死", "圣骑士之歌"])
    assert [r.name for r in ranked_man[:2]] == ["小办事员之死", "圣骑士之歌"]

    # 5. Long-press discovered book persists into local cache and reloads cleanly
    synthetic_cover = np.zeros((88, 80, 3), dtype=np.uint8)
    cv2.rectangle(synthetic_cover, (14, 14), (66, 74), (40, 180, 240), -1)
    cv2.circle(synthetic_cover, (40, 44), 16, (200, 60, 180), -1)
    cat.save_discovered_book(synthetic_cover, "测试新启示")
    cat_reloaded = HotelRevelationCatalog(PROJECT_ROOT / "assets", cache_dir=tmp_path / "rev_cache")
    m_new, s_new = cat_reloaded.match_book_cover(synthetic_cover)
    assert m_new == "测试新启示" and s_new >= 0.95





