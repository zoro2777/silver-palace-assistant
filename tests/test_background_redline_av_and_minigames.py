"""Tests for 2D background mode, RedlineGuard, WASAPI AV flash fusion, and minigame modules."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from sp_assistant.combat.audio_detector import (
    AudioFlashCue,
    AudioSpectralAnalyzer,
    WasapiAudioCueWatcher,
)
from sp_assistant.combat.flash_detector import AsyncFlashWatcher, FlashClassifierDetector
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import OpStatus
from sp_assistant.core.redline_guard import RedlineGuard, RedlineViolationError
from sp_assistant.core.resolution import Rect
from sp_assistant.core.win_controller import MockGameController, Win32GameController
from sp_assistant.tasks.coffee_workshop import (
    CoffeeQTEAnalyzer,
    CoffeeRecipeMatcher,
    CoffeeWorkshopTask,
)
from sp_assistant.tasks.one_dragon import run_one_dragon
from sp_assistant.tasks.scarlet_gambit import (
    PlayingCard,
    ScarletGambitSolver,
    ScarletGambitTask,
    ShopOffer,
)


def test_background_2d_flag_and_foreground_scope_nesting():
    ctrl = Win32GameController(background_2d=True)
    assert ctrl.use_background_messages is True
    # Simulate entering 3D foreground_scope depth directly (no live game window needed)
    ctrl._fg_scope_depth += 1
    assert ctrl.use_background_messages is False
    ctrl._fg_scope_depth -= 1
    assert ctrl.use_background_messages is True

    mock_ctrl = MockGameController()
    assert mock_ctrl.fg_scope_entries == 0
    with mock_ctrl.foreground_scope():
        assert mock_ctrl.in_foreground_scope is True
        with mock_ctrl.foreground_scope():
            assert mock_ctrl.in_foreground_scope is True
        assert mock_ctrl.in_foreground_scope is True
    assert mock_ctrl.in_foreground_scope is False
    assert mock_ctrl.fg_scope_entries == 2


def test_goto_screen_verifies_transition_and_retries_with_foreground_fallback(monkeypatch):
    mock_ctrl = MockGameController()
    mock_ctrl.use_background_messages = True
    ctx = SPContext(dry_run=False, controller=mock_ctrl)
    ctx.profile.window.enable_redline_guard = False
    monkeypatch.setattr(ctx, "sleep", lambda _s: None)

    # Simulate screen detection: starts on main_menu, stays on main_menu for attempts 1 & 2,
    # then succeeds on attempt 3 (which triggers foreground_scope fallback!).
    seq = iter(["main_menu", "main_menu", "main_menu", "mail"])
    monkeypatch.setattr(ctx.screen_registry, "detect_screen", lambda _f, _v: (next(seq), 1.0))

    ctx.goto_screen("mail")
    assert ctx.current_screen == "mail"
    assert mock_ctrl.fg_scope_entries == 1
    assert sum(1 for a in mock_ctrl.actions if a.kind == "click") == 3


def test_redline_guard_blocks_payment_gacha_and_evacuates():
    guard = RedlineGuard(enabled=True)

    # Benign screens pass cleanly (including single-glyph OCR noise like '￥8' on coin shops!)
    benign = [
        ("待办事项", 0.99, Rect(80, 40, 220, 90)),
        ("跳过剧情", 0.98, Rect(1200, 820, 1340, 870)),
        ("桌边服务", 0.99, Rect(433, 229, 587, 270)),
        ("￥8", 0.85, Rect(805, 461, 860, 492)),
        ("购买", 0.99, Rect(865, 461, 915, 492)),
    ]
    assert guard.scan_ocr_hits(benign) is None

    # Genuine CNY decimal price or multi-tier top-up grid still triggers payment redline
    v_dec = guard.scan_ocr_hits([("￥30.00", 0.95, Rect(400, 300, 520, 340))])
    assert v_dec is not None and v_dec.category == "payment"
    v_grid = guard.scan_ocr_hits(
        [("¥68", 0.92, Rect(300, 300, 380, 340)), ("¥198", 0.94, Rect(500, 300, 590, 340))]
    )
    assert v_grid is not None and v_grid.category == "payment"

    # Payment hit
    v_pay = guard.scan_ocr_hits([("购买哲人石 ¥648", 0.99, Rect(400, 300, 700, 360))])
    assert v_pay is not None and v_pay.category == "payment"

    # Gacha hit
    v_gacha = guard.scan_ocr_hits([("破幕10次", 0.98, Rect(1400, 900, 1650, 960))])
    assert v_gacha is not None and v_gacha.category == "gacha"

    # Crystal refill hit
    v_crys = guard.scan_ocr_hits([("消耗反应釜晶体补充精力", 0.99, Rect(600, 500, 1100, 560))])
    assert v_crys is not None and v_crys.category == "crystal_refill"

    # Full evacuation raises RedlineViolationError and presses ESC
    ctx = SPContext(dry_run=True)
    with pytest.raises(RedlineViolationError):
        guard.guard_and_evacuate(ctx, ocr_hits=[("破幕10次", 0.99, Rect(100, 100, 200, 140))])
    assert any(a.kind == "key_press" and a.payload["key"] == "esc" for a in ctx.controller.actions)


def test_audio_spectral_analyzer_and_av_flash_fusion():
    sr = 48000
    n = 1024
    t = np.arange(n, dtype=np.float32) / sr
    analyzer = AudioSpectralAnalyzer(sample_rate=sr)

    # 1. Baseline low-frequency combat rumble (250Hz + 400Hz) -> should NOT trigger
    rumble = 0.08 * np.sin(2 * np.pi * 250.0 * t) + 0.05 * np.sin(2 * np.pi * 400.0 * t)
    assert analyzer.process_pcm(rumble, now=1.0) is None
    assert analyzer.process_pcm(rumble, now=1.05) is None

    # 2. Sharp metallic parry ding at 4200Hz superimposed -> MUST trigger AudioFlashCue
    ding = rumble + 0.28 * np.sin(2 * np.pi * 4200.0 * t)
    cue = analyzer.process_pcm(ding, now=1.10)
    assert cue is not None
    assert cue.hf_ratio >= 0.30
    assert cue.strength > 0.5

    # 3. AV Fusion catches a subtle 150px yellow starburst ONLY when audio_cue_recent=True
    detector = FlashClassifierDetector(
        spike_min_cluster=200,
        spike_min_delta=180,
        av_spike_min_cluster=120,
        av_spike_min_delta=110,
    )
    blank = np.full((1080, 1920, 3), 25, dtype=np.uint8)
    assert detector.detect(blank, now=0.0, use_temporal=True).kind is None

    # Create a localized yellow starburst of ~160px after 0.5x downscale (below 200px pure-CV threshold!)
    subtle = blank.copy()
    cv2.circle(subtle, (960, 500), 15, (0, 235, 255), -1)  # vivid golden-yellow BGR (H~27)
    cv2.circle(subtle, (960, 500), 6, (250, 252, 255), -1)  # white-hot core

    # Without audio cue -> rejected (below pure-CV 200px floor)
    res_cv_only = detector.detect(subtle, now=0.04, use_temporal=True, audio_cue_recent=False)
    assert res_cv_only.kind is None

    # Reset baseline & test WITH recent audio cue -> AV fusion fires!
    detector.reset()
    detector.detect(blank, now=0.0, use_temporal=True)
    res_av = detector.detect(subtle, now=0.04, use_temporal=True, audio_cue_recent=True)
    assert res_av.kind == "yellow"
    assert res_av.source == "av_fusion"

    # Also verify WasapiAudioCueWatcher cue injection window
    aw = WasapiAudioCueWatcher()
    aw.inject_cue(AudioFlashCue(timestamp=10.0, strength=0.9, hf_ratio=0.75, rms=0.12))
    assert aw.get_recent_cue(now=10.12, window_sec=0.20) is not None
    assert aw.get_recent_cue(now=10.35, window_sec=0.20) is None
    _ = AsyncFlashWatcher(MockGameController(), enable_audio=False, audio_watcher=aw)


def test_coffee_workshop_matcher_qte_and_dry_run():
    clicks = CoffeeRecipeMatcher.plan_clicks(
        ["果香型", "中杯", "牛奶", "琥珀焦糖"],
        [
            ("木香型", Rect(1760, 240, 1830, 300)),
            ("果香型", Rect(1480, 240, 1540, 300)),
            ("中杯", Rect(1625, 465, 1685, 525)),
            ("牛奶", Rect(1480, 240, 1540, 300)),
            ("琥珀焦糖", Rect(1755, 465, 1835, 525)),
        ],
    )
    assert [k for k, _ in clicks] == ["fruity_bean", "cup_medium", "milk", "caramel_syrup"]

    # Synthetic QTE bar with golden target zone at [0.40..0.60] and white needle at 0.50
    frame = np.zeros((1080, 1920, 3), dtype=np.uint8)
    bar_roi = Rect(600, 760, 1200, 820)
    frame[770:810, 840:960] = (0, 215, 255)  # golden zone (BGR -> H~25)
    frame[765:815, 898:904] = (255, 255, 255)  # bright white needle at x=900 (0.50)
    gauge = CoffeeQTEAnalyzer.analyze_horizontal_bar(frame, bar_roi)
    assert gauge.detected is True
    assert gauge.in_target_zone is True

    # Dry-run execution enters foreground_scope for 3D counter approach and defaults to 0 rewards claimed
    ctx = SPContext(dry_run=True)
    ctx.profile.coffee_workshop.enabled = True
    ctx.profile.coffee_workshop.claim_rewards = False
    res = CoffeeWorkshopTask(ctx).execute()
    assert res.status == OpStatus.SUCCESS
    assert res.data["runs_completed"] == 1
    assert res.data["rewards_claimed"] == 0
    assert ctx.controller.fg_scope_entries >= 1


def test_scarlet_gambit_poker_solver_and_one_dragon_integration():
    # 1. Full house beats two pair
    hand_fh = [
        PlayingCard(14, "S", 0),
        PlayingCard(14, "H", 1),
        PlayingCard(14, "D", 2),
        PlayingCard(13, "S", 3),
        PlayingCard(13, "H", 4),
        PlayingCard(5, "C", 5),
        PlayingCard(2, "C", 6),
    ]
    best_fh = ScarletGambitSolver.choose_best_play(hand_fh)
    assert best_fh.hand_type == "full_house"
    assert len(best_fh.indices) == 5

    # 2. Ace-low straight (A-2-3-4-5)
    hand_wheel = [
        PlayingCard(14, "S", 0),
        PlayingCard(2, "H", 1),
        PlayingCard(3, "D", 2),
        PlayingCard(4, "C", 3),
        PlayingCard(5, "S", 4),
    ]
    best_wheel = ScarletGambitSolver.choose_best_play(hand_wheel)
    assert best_wheel.hand_type == "straight"

    # 3. Discard planner preserves 4-card flush draw, 4-card open-ended/gutshot straight draw, and Two-Pair draw
    hand_draw = [
        PlayingCard(14, "H", 0),
        PlayingCard(11, "H", 1),
        PlayingCard(9, "H", 2),
        PlayingCard(6, "H", 3),
        PlayingCard(3, "C", 4),
        PlayingCard(4, "D", 5),
        PlayingCard(7, "S", 6),
    ]
    discards = ScarletGambitSolver.choose_discard_indices(hand_draw, discards_left=2, score_gap=300)
    assert set(discards) == {4, 5, 6}

    # 3b. 4-card open-ended straight draw (5-6-7-8, 8 outs) preserves the 4 connected ranks
    open_straight_hand = [
        PlayingCard(13, "H", 0),
        PlayingCard(8, "S", 1),
        PlayingCard(7, "D", 2),
        PlayingCard(6, "C", 3),
        PlayingCard(5, "H", 4),
        PlayingCard(2, "S", 5),
        PlayingCard(2, "D", 6),  # Wait: pair of 2s shouldn't override open-ended 5-6-7-8!
    ]
    os_discards = ScarletGambitSolver.choose_discard_indices(open_straight_hand, discards_left=2, score_gap=300)
    assert set(os_discards) == {0, 5, 6}

    # 3c. RunBuildState: Drink level upgrades + Informant synergy + 弃子之冠 filler cards + 苦修 discard reserve
    from sp_assistant.tasks.scarlet_gambit import RunBuildState

    build = RunBuildState()
    assert build.apply_drink_upgrade("琥珀拉格", "提升成对等级，+15传闻+2可信度") == "pair"
    assert build.hand_table["pair"] == (25, 4)
    build.apply_informant("双射之冠", "打出的传闻包含成对类型，这名知情者获得+8可信度")
    build.apply_informant("弃子之冠", "计分时，每有1张不计分的传闻+20传闻")
    build.apply_informant("苦修", "回合结束时，若剩余弃牌次数大于等于3次，这名知情者获得x0.3可信度")
    assert build.reserve_discards == 3

    pair_plus_fillers = [
        PlayingCard(10, "H", 0),
        PlayingCard(10, "S", 1),
        PlayingCard(4, "D", 2),
        PlayingCard(3, "C", 3),
        PlayingCard(2, "H", 4),
    ]
    ev_with_build = ScarletGambitSolver.choose_best_play(pair_plus_fillers, build_state=build)
    # With 弃子之冠 (+20 chips per non-scoring card), solver plays ALL 5 cards (pair + 3 fillers)!
    assert ev_with_build.hand_type == "pair"
    assert len(ev_with_build.indices) == 5
    # With 苦修 (reserve 3 discards), solver preserves discards when discards_left <= 3 and hand can clear
    assert (
        ScarletGambitSolver.choose_discard_indices(
            pair_plus_fillers, discards_left=3, score_gap=1500, build_state=build, hands_left=4
        )
        == []
    )

    # 3d. Chaos (混沌印记 / Stone) card (+50 chips, rankless/suitless) tucks into non-5-card hands automatically
    assert RunBuildState.detect_suit_from_text("将最多3张选定传闻转换为雪花花色") == "S"
    assert RunBuildState.detect_suit_from_text("将最多3张选定传闻转换为羽毛花色") == "C"
    assert RunBuildState.detect_suit_from_text("将最多3张选定传闻转换为月牙花色") == "D"
    assert RunBuildState.detect_suit_from_text("将最多3张选定传闻转换为蔷薇花色") == "H"

    chaos_hand = [
        PlayingCard(10, "H", 0),
        PlayingCard(10, "S", 1),
        PlayingCard(0, "X", 2, bonus_chips=50, is_chaos=True),
        PlayingCard(4, "D", 3),
        PlayingCard(2, "C", 4),
    ]
    ev_chaos = ScarletGambitSolver.choose_best_play(chaos_hand)
    assert ev_chaos.hand_type == "pair"
    assert set(ev_chaos.indices) == {0, 1, 2}  # Pair of 10s + Chaos card (+50 chips -> (10+20+50)*2 = 160)
    assert ev_chaos.expected_score == 160

    # 4. Shop heuristic prioritizes informant > drink > wax_seal within coins
    offers = [
        ShopOffer("火漆", "wax_seal", 3, Rect(100, 100, 200, 200)),
        ShopOffer("桌边饮品", "drink", 4, Rect(220, 100, 320, 200)),
        ShopOffer("高级线人", "informant", 6, Rect(340, 100, 440, 200)),
    ]
    assert ScarletGambitSolver.choose_shop_purchase(offers, coins=6).name == "高级线人"
    assert ScarletGambitSolver.choose_shop_purchase(offers, coins=5).name == "桌边饮品"

    # 5. Table Service 2x2 OCR parsing & Informant priority + 5/5 cap + Wax Seal / OCR glitch handling
    shop_hits = [
        ("14", 0.99, Rect(384, 45, 414, 70)),
        ("知情者 2/5", 0.99, Rect(260, 210, 390, 245)),
        ("火漆印章2/2", 0.99, Rect(1552, 423, 1669, 450)),
        ("暂无道具", 0.99, Rect(600, 380, 740, 410)),
        ("优雅密探", 0.99, Rect(1040, 310, 1200, 345)),
        ("稀有", 0.99, Rect(1040, 355, 1110, 385)),
        ("打出对子时倍率+4", 0.99, Rect(1040, 400, 1340, 430)),
        ("6|购买", 0.99, Rect(1340, 460, 1450, 492)),
        ("琥珀拉格", 0.99, Rect(601, 518, 690, 545)),
        ("提升成对等级，+15传闻+2可信度", 0.99, Rect(601, 551, 858, 571)),
        ("31购买", 0.82, Rect(805, 686, 914, 712)),
        ("衰变", 0.99, Rect(1140, 517, 1191, 546)),
        ("为1张选定传闻添加混沌印记", 0.99, Rect(1142, 552, 1359, 572)),
        ("3|购买", 0.89, Rect(1344, 686, 1454, 712)),
    ]
    coins, inf_cap, parsed_offers = ScarletGambitTask.parse_table_service_state(shop_hits)
    assert coins == 14
    assert inf_cap == (2, 5)
    assert ScarletGambitTask._parse_wax_cap(shop_hits) == (2, 2)
    by_name = {o.name: o for o in parsed_offers}
    assert by_name["优雅密探"].category == "informant" and by_name["优雅密探"].cost == 6
    assert by_name["琥珀拉格"].category == "drink" and by_name["琥珀拉格"].cost == 3
    assert by_name["衰变"].category == "wax_seal" and by_name["衰变"].cost == 3
    best_offer = ScarletGambitSolver.choose_shop_purchase(parsed_offers, coins)
    assert best_offer is not None and best_offer.category == "informant" and best_offer.cost == 6

    # 5b. 4-color suit HSV classifier matches Scarlet Gambit's 4 real card emblems
    import numpy as _np

    def _solid_card_frame(bgr: tuple[int, int, int]) -> _np.ndarray:
        canvas = _np.full((1080, 1920, 3), 245, dtype=_np.uint8)
        canvas[850:935, 545:630] = bgr
        return canvas

    rank_r = Rect(535, 812, 558, 842)
    assert ScarletGambitTask._classify_card_suit(_solid_card_frame((60, 45, 160)), rank_r) == "H"   # Red Rose
    assert ScarletGambitTask._classify_card_suit(_solid_card_frame((65, 175, 220)), rank_r) == "D"  # Gold Crescent
    assert ScarletGambitTask._classify_card_suit(_solid_card_frame((130, 155, 65)), rank_r) == "C"  # Teal Feather
    assert ScarletGambitTask._classify_card_suit(_solid_card_frame((140, 85, 50)), rank_r) == "S"   # Navy Star

    # 5c. Per-round victory banner ('竞秘成功' + '剩余出牌次数' + '点击空白处继续') must NOT trigger final settlement!
    round_clear_banner = [
        ("胜利奖励", 0.99, Rect(1286, 586, 1403, 619)),
        ("竞秘成功", 0.99, Rect(893, 180, 1027, 222)),
        ("剩余出牌次数", 0.99, Rect(760, 520, 920, 550)),
        ("回合2/10", 0.99, Rect(394, 562, 499, 597)),
        ("点击空白处继续", 1.00, Rect(880, 952, 1041, 987)),
    ]
    assert ScarletGambitTask.is_final_settlement_screen(round_clear_banner) is False
    assert ScarletGambitTask.is_in_active_match(round_clear_banner) is True

    round_start_banner = [
        ("回合开始", 1.00, Rect(374, 501, 528, 545)),
        ("回合1/8", 0.98, Rect(394, 562, 499, 597)),
        ("点击空白处继续", 1.00, Rect(880, 952, 1041, 987)),
    ]
    assert ScarletGambitTask.is_in_active_match(round_start_banner) is True

    resume_lobby_hits = [
        ("红藤秘弈", 0.99, Rect(106, 50, 211, 83)),
        ("继续挑战", 0.99, Rect(1620, 926, 1740, 970)),
    ]
    assert ScarletGambitTask.is_in_scarlet_lobby_or_select(resume_lobby_hits) is True
    # Difficulty VI level-select room modifier mentions '桌边服务' and '红藤尽头' -> must NOT be misread as in-match!
    diff6_level_select = [
        ("红藤秘弈", 1.00, Rect(107, 36, 187, 63)),
        ("关卡选择", 1.00, Rect(106, 60, 212, 98)),
        ("红藤尽头", 0.99, Rect(1728, 145, 1815, 172)),
        ("·桌边服务中会提供带有宿命效果", 0.98, Rect(1464, 296, 1833, 319)),
        ("开始竞秘", 0.99, Rect(1621, 976, 1715, 1004)),
    ]
    assert ScarletGambitTask.is_in_scarlet_lobby_or_select(diff6_level_select) is True
    assert ScarletGambitTask.is_in_active_match(diff6_level_select) is False
    assert ScarletGambitTask.parse_displayed_difficulty([("难度II", 0.90, Rect(1457, 146, 1522, 171))]) == 2
    assert ScarletGambitTask.parse_displayed_difficulty([("难度3", 0.95, Rect(1457, 146, 1522, 171))]) == 3

    # Default minigame claim_rewards is True (while allow_schedule_refill stays False)
    default_ctx = SPContext(dry_run=True)
    assert default_ctx.profile.scarlet_gambit.claim_rewards is True
    assert default_ctx.profile.coffee_workshop.claim_rewards is True
    assert default_ctx.profile.scarlet_gambit.allow_schedule_refill is False
    assert default_ctx.profile.coffee_workshop.allow_schedule_refill is False

    final_victory_screen = [
        ("竞秘成功", 0.99, Rect(893, 180, 1027, 222)),
        ("获得道具", 0.99, Rect(914, 393, 1007, 421)),
        ("跳过", 1.00, Rect(679, 973, 734, 1006)),
        ("领取奖励", 1.00, Rect(1168, 974, 1261, 1005)),
    ]
    assert ScarletGambitTask.is_final_settlement_screen(final_victory_screen) is True

    final_defeat_screen = [
        ("竞秘失败", 0.99, Rect(895, 183, 1028, 220)),
        ("无可领取的竞秘奖励", 0.99, Rect(868, 650, 1053, 676)),
        ("退出", 1.00, Rect(680, 975, 732, 1006)),
        ("重新挑战", 1.00, Rect(1168, 974, 1263, 1005)),
    ]
    assert ScarletGambitTask.is_final_settlement_screen(final_defeat_screen) is True

    # 6. End-to-end One-Dragon Dry-Run with Scarlet Gambit enabled
    ctx = SPContext(dry_run=True)
    ctx.profile.scarlet_gambit.enabled = True
    ctx.profile.scarlet_gambit.claim_rewards = False
    summary = run_one_dragon(ctx, only_tasks=["scarlet_gambit"])
    assert summary.status == OpStatus.SUCCESS
    assert summary.results[0].data["runs_completed"] == 1
    assert summary.results[0].data["rewards_claimed"] == 0


def test_harbor_gift_catalog_favorites_and_3phase_planner():
    from sp_assistant.game.gift_planner import (
        CHARACTER_FAVORITES_CACHE,
        HARBOR_GIFT_CATALOG,
        HARBOR_GIFT_ITEMS,
        CharacterGiftPlan,
        build_gift_execution_plan,
        parse_modal_exchange_qty,
        parse_ratio_preset,
        parse_shop_coin_balance,
        resolve_character_favorites,
    )

    assert len(HARBOR_GIFT_ITEMS) == 18
    assert len(CHARACTER_FAVORITES_CACHE) == 14
    assert HARBOR_GIFT_CATALOG["eternal_bouquet"].price == 10000
    assert HARBOR_GIFT_CATALOG["science_frontier"].price == 2000

    # Alias lookup works across English IDs, nicknames, and Chinese names
    fav_ash = resolve_character_favorites("cinderella")
    assert fav_ash is not None and fav_ash.name == "厄什栗"
    assert "science_frontier" in fav_ash.purple
    assert "eternal_bouquet" in fav_ash.gold

    fav_fasol = resolve_character_favorites("法索医生")
    assert fav_fasol is not None and fav_fasol.name == "法索"

    assert parse_ratio_preset("G1P2") == (1, 2)
    assert parse_ratio_preset("P3G0") == (0, 3)

    # 3-phase plan: consume existing inventory first, consolidate shortfalls into one shopping list
    plan = build_gift_execution_plan(
        [
            CharacterGiftPlan("cinderella", gold_count=1, purple_count=2, auto_buy_gold=True, auto_buy_purple=True),
            CharacterGiftPlan("法索", gold_count=0, purple_count=3, auto_buy_gold=False, auto_buy_purple=True),
        ],
        inventory={"science_frontier": 3, "eternal_bouquet": 1},
    )
    assert plan.total_gifts == 6
    # Cinderella uses 1 eternal_bouquet (inv) + 2 science_frontier (inv) -> buys 0
    # Fasol uses remaining 1 science_frontier (inv) + buys 2 science_frontier (2 * 2000 = 4000)
    assert plan.shopping_list == {"science_frontier": 2}
    assert plan.estimated_cost == 4000

    # OCR coin balance & modal exchange quantity parsers
    bal = parse_shop_coin_balance(
        [
            ("120/240", 0.99, Rect(1200, 30, 1320, 70)),
            ("128,450", 0.99, Rect(1450, 35, 1620, 75)),
            ("42", 0.99, Rect(1700, 35, 1760, 75)),
        ]
    )
    assert bal == 128450
    assert parse_modal_exchange_qty([("兑换数量", 0.99, Rect(700, 540, 820, 580)), ("3", 0.99, Rect(950, 550, 980, 590))]) == 3

    # Safe defaults verified on AppProfile
    ctx = SPContext(dry_run=True)
    ag = ctx.profile.affinity_gift
    assert ag.gift_ratio_preset == "P3G0"
    assert ag.auto_buy_purple is False
    assert ag.auto_buy_gold is False
    assert ag.min_coin_reserve == 50000


def test_coffee_vertical_qte_milk_foam_and_order_stability():
    from sp_assistant.tasks.coffee_workshop import CoffeeQTEAnalyzer, CoffeeWorkshopTask

    bar_roi = CoffeeWorkshopTask.ROI_VERTICAL_QTE_BAR
    star_roi = CoffeeWorkshopTask.ROI_STEP4_STAR
    row1_roi = CoffeeWorkshopTask.ROI_ORDER_ROW1

    # 1. Step 3 vertical white target tick + rising colored fill detection
    f3 = np.full((1080, 1920, 3), 20, dtype=np.uint8)
    f3[446:452, 1270:1286] = (230, 230, 230)  # bright white target line around y=449
    f3[460:780, 1270:1286] = (40, 160, 220)   # warm colored rising fill starting at y=460
    assert 445 <= CoffeeQTEAnalyzer.detect_vertical_target_y(f3, bar_roi) <= 452
    assert CoffeeQTEAnalyzer.detect_vertical_fill_top_y(f3, bar_roi) == 460

    # 2. Step 4 milk-foam golden target band + star pointer detection
    f4 = np.full((1080, 1920, 3), 20, dtype=np.uint8)
    # BGR golden-yellow band (H~22, S~180, V~220) at y=360..465
    f4[360:466, 1270:1286] = (70, 180, 225)
    # Bright white star pointer around y=410 in x=1230..1250
    f4[405:416, 1235:1246] = (250, 250, 250)
    gold_range, star_y = CoffeeQTEAnalyzer.detect_milk_foam_state(f4, bar_roi, star_roi)
    assert gold_range is not None and 358 <= gold_range[0] <= 362 and 463 <= gold_range[1] <= 467
    assert star_y is not None and 407 <= star_y <= 413

    # 3. Order Row 1 slide-up stability diff helper
    f_a = np.full((1080, 1920, 3), 30, dtype=np.uint8)
    f_b = f_a.copy()
    assert CoffeeQTEAnalyzer.crop_mean_abs_diff(f_a, f_b, row1_roi) == 0.0
    f_b[200:300, 160:520] = 150
    assert CoffeeQTEAnalyzer.crop_mean_abs_diff(f_a, f_b, row1_roi) > 20.0

    # 4. Self-referential BGR order icon matcher distinguishes matching vs non-matching cards
    card_match = np.zeros((105, 90, 3), dtype=np.uint8)
    card_match[25:80, 20:70] = (40, 180, 90)
    card_match[40:65, 35:55] = (220, 220, 220)
    card_other = np.zeros((105, 90, 3), dtype=np.uint8)
    card_other[20:85, 25:65] = (200, 60, 40)
    slot = np.zeros((120, 104, 3), dtype=np.uint8)
    scaled = cv2.resize(card_match[12:96, 10:80], (56, 67), interpolation=cv2.INTER_AREA)
    slot[25:92, 24:80] = scaled
    s_match = CoffeeQTEAnalyzer.match_order_icon(slot, card_match)
    s_other = CoffeeQTEAnalyzer.match_order_icon(slot, card_other)
    assert s_match > 0.85
    assert s_match > s_other + 0.30
