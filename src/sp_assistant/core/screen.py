"""YAML-driven screen_info registry and BFS multi-hop goto_screen router (modeled on zzz_o)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import yaml

from sp_assistant.core.resolution import Rect
from sp_assistant.core.vision import VisionEngine


@dataclass
class ScreenArea:
    area_name: str
    rect: Rect
    id_mark: bool = False
    text: str = ""
    lcs_percent: float = 0.6
    template_path: str = ""
    template_threshold: float = 0.78
    key_shortcut: str = ""
    goto_list: list[str] = field(default_factory=list)
    calibrated: bool = False


@dataclass
class ScreenInfo:
    screen_id: str
    screen_name: str
    pc_alt: bool = False
    areas: dict[str, ScreenArea] = field(default_factory=dict)

    @property
    def id_marks(self) -> list[ScreenArea]:
        return [a for a in self.areas.values() if a.id_mark]


@dataclass
class RouteStep:
    from_screen: str
    area_name: str
    to_screen: str
    area: ScreenArea


class ScreenRegistry:
    """Loads 1080p screen_info/*.yml and provides screen recognition & BFS navigation."""

    def __init__(self, screen_dir: Path) -> None:
        self.screen_dir = screen_dir
        self.screens: dict[str, ScreenInfo] = {}
        self.by_name: dict[str, ScreenInfo] = {}
        self.reload()

    def reload(self) -> None:
        self.screens.clear()
        self.by_name.clear()
        if not self.screen_dir.exists():
            return
        for yml_path in sorted(self.screen_dir.glob("*.yml")):
            raw = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
            sid = str(raw["screen_id"])
            sname = str(raw.get("screen_name", sid))
            areas: dict[str, ScreenArea] = {}
            for item in raw.get("area_list", []):
                area = ScreenArea(
                    area_name=str(item["area_name"]),
                    rect=Rect.from_list(item["pc_rect"]),
                    id_mark=bool(item.get("id_mark", False)),
                    text=str(item.get("text", "")),
                    lcs_percent=float(item.get("lcs_percent", 0.6)),
                    template_path=str(item.get("template_path", "")),
                    template_threshold=float(item.get("template_threshold", 0.78)),
                    key_shortcut=str(item.get("key_shortcut", "")),
                    goto_list=[str(g) for g in item.get("goto_list", [])],
                    calibrated=bool(item.get("calibrated", False)),
                )
                areas[area.area_name] = area
            info = ScreenInfo(
                screen_id=sid,
                screen_name=sname,
                pc_alt=bool(raw.get("pc_alt", False)),
                areas=areas,
            )
            self.screens[sid] = info
            self.by_name[sname] = info

    def resolve(self, screen_key: str) -> ScreenInfo | None:
        return self.screens.get(screen_key) or self.by_name.get(screen_key)

    def get_area(self, screen_key: str, area_name: str) -> ScreenArea:
        scr = self.resolve(screen_key)
        if scr is None:
            raise KeyError(f"Unknown screen: {screen_key}")
        if area_name not in scr.areas:
            raise KeyError(f"Unknown area '{area_name}' in screen '{scr.screen_id}'")
        return scr.areas[area_name]

    def find_route(self, start: str, target: str) -> list[RouteStep]:
        """Find shortest click/key sequence from start screen to target screen via BFS."""
        src = self.resolve(start)
        dst = self.resolve(target)
        if src is None or dst is None:
            return []
        if src.screen_id == dst.screen_id:
            return []

        visited: set[str] = {src.screen_id}
        queue: deque[tuple[str, list[RouteStep]]] = deque([(src.screen_id, [])])

        while queue:
            cur_id, path = queue.popleft()
            cur_screen = self.screens[cur_id]
            for area in cur_screen.areas.values():
                for next_ref in area.goto_list:
                    nxt = self.resolve(next_ref)
                    if nxt is None or nxt.screen_id in visited:
                        continue
                    step = RouteStep(
                        from_screen=cur_id,
                        area_name=area.area_name,
                        to_screen=nxt.screen_id,
                        area=area,
                    )
                    new_path = [*path, step]
                    if nxt.screen_id == dst.screen_id:
                        return new_path
                    visited.add(nxt.screen_id)
                    queue.append((nxt.screen_id, new_path))
        return []

    def detect_screen(self, frame: np.ndarray, vision: VisionEngine) -> tuple[str | None, float]:
        """Match a captured 1080p frame against all screens' id_mark areas.

        Optimizes OCR latency by running a single pass on the shared top-left
        title header (covering most Silver Palace sub-screens) and caching
        identical ROI crops within the same frame.
        """
        from sp_assistant.core.vision import MatchResult, lcs_ratio

        best_id: str | None = None
        best_score = 0.0

        # Shared top-left title zone [85, 25, 310, 108] covers 8+ sub-screens in one OCR call.
        header_rect = Rect(85, 25, 310, 108)
        header_hits: list[tuple[str, float, Rect]] | None = None
        roi_cache: dict[tuple[int, int, int, int], list[tuple[str, float, Rect]]] = {}

        def _in_rect(inner: Rect, outer: Rect) -> bool:
            return (
                inner.x1 >= outer.x1
                and inner.y1 >= outer.y1
                and inner.x2 <= outer.x2
                and inner.y2 <= outer.y2
            )

        def _match_text_cached(rect: Rect, target: str, lcs_threshold: float) -> MatchResult:
            nonlocal header_hits
            if _in_rect(rect, header_rect):
                if header_hits is None:
                    header_hits = vision.ocr_rect(frame, header_rect)
                hits = [
                    (t, c, r)
                    for t, c, r in header_hits
                    if r.center.x >= rect.x1 - 15
                    and r.center.x <= rect.x2 + 15
                    and r.center.y >= rect.y1 - 15
                    and r.center.y <= rect.y2 + 15
                ]
            else:
                key = (rect.x1, rect.y1, rect.x2, rect.y2)
                if key not in roi_cache:
                    roi_cache[key] = vision.ocr_rect(frame, rect)
                hits = roi_cache[key]

            b_score = 0.0
            b_rect: Rect | None = None
            b_text = ""
            for text, _conf, g_rect in hits:
                sc = lcs_ratio(target, text)
                if sc > b_score:
                    b_score = sc
                    b_rect = g_rect
                    b_text = text
            return MatchResult(
                found=b_score >= lcs_threshold,
                score=round(b_score, 4),
                rect=b_rect,
                text=b_text,
            )

        # Check screens with text marks in header first for fastest hit
        ordered = sorted(
            self.screens.items(),
            key=lambda kv: not all(
                bool(m.text) and _in_rect(m.rect, header_rect) for m in kv[1].id_marks
            ),
        )

        for sid, info in ordered:
            marks = info.id_marks
            if not marks:
                continue
            scores: list[float] = []
            matched_all = True
            for mark in marks:
                hit = None
                if mark.template_path:
                    hit = vision.match_template(
                        frame, mark.template_path, rect=mark.rect, threshold=mark.template_threshold
                    )
                elif mark.text:
                    hit = _match_text_cached(mark.rect, mark.text, mark.lcs_percent)
                if hit is None or not hit.found:
                    matched_all = False
                    break
                scores.append(hit.score)
            if matched_all and scores:
                avg = sum(scores) / len(scores)
                if avg > best_score:
                    best_score = avg
                    best_id = sid
                    if best_score >= 0.99:
                        break
        return best_id, round(best_score, 4)

    def calibration_summary(self) -> dict[str, dict[str, int]]:
        summary: dict[str, dict[str, int]] = {}
        for sid, info in self.screens.items():
            total = len(info.areas)
            calibrated = sum(1 for a in info.areas.values() if a.calibrated)
            summary[sid] = {"total": total, "calibrated": calibrated}
        return summary
