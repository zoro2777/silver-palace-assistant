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
