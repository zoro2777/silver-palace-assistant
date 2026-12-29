"""Tests for 1080p baseline geometry & multi-resolution scaling + YAML screen router."""

from pathlib import Path

from sp_assistant.core.context import find_project_root
from sp_assistant.core.resolution import Point, Rect, ResolutionProfile
from sp_assistant.core.screen import ScreenRegistry


def test_resolution_scaling_1080p_and_1440p_and_720p():
    p1080 = ResolutionProfile(1920, 1080)
    assert p1080.is_native_1080p
    assert p1080.to_client_point(Point(960, 540)) == Point(960, 540)

    p1440 = ResolutionProfile(2560, 1440)
    assert not p1440.is_native_1080p
    assert p1440.to_client_point(Point(960, 540)) == Point(1280, 720)
    assert p1440.to_logical_point(Point(1280, 720)) == Point(960, 540)

    p720 = ResolutionProfile(1280, 720)
    scaled_rect = p720.to_client_rect(Rect(192, 108, 1920, 1080))
    assert scaled_rect == Rect(128, 72, 1280, 720)


def test_screen_registry_loads_and_routes_bfs():
    root: Path = find_project_root()
    reg = ScreenRegistry(root / "assets" / "game_data" / "screen_info")
    assert len(reg.screens) >= 11

    route_prop = reg.find_route("world", "property")
    assert [s.to_screen for s in route_prop] == ["main_menu", "property"]

    route_shop = reg.find_route("acquaintances", "gift_shop")
    assert [s.to_screen for s in route_shop] == ["main_menu", "gift_shop"]

    route_direct = reg.find_route("world", "stamina_domains")
    assert [s.to_screen for s in route_direct] == ["main_menu", "agenda_daily", "stamina_domains"]


def test_uid_privacy_mask_blacks_out_bottom_left_on_1080p_and_900p():
    import numpy as np

    from sp_assistant.core.vision import mask_uid_region

    for w, h in [(1920, 1080), (1600, 900)]:
        raw = np.full((h, w, 3), 200, dtype=np.uint8)
        masked = mask_uid_region(raw)
        # Bottom-left UID area must be blacked out (0)
        assert int(masked[h - 10, 50].sum()) == 0
        # Top-right area must remain completely untouched (200 * 3 = 600)
        assert int(masked[20, w - 20].sum()) == 600
        # Original frame is not mutated in place
        assert int(raw[h - 10, 50].sum()) == 600
