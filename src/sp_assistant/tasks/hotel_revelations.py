"""Hilbert Hotel Stage III+/IV+ '请选择通关奖励' (Revelation Reward) catalog, icon matcher & guide ranker.

Combines:
1. Fast (<5ms) OpenCV template matching for '+' (unselected) / '↻' (reselect) lobby icons & bundled book covers.
2. Live long-press auto-discovery cache (persisted under config/hotel_revelation_cache/) for any unseen book cover.
3. Guide-backed recommendation ranking driven by user's Character Build Goals + active squad + character guides.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np
import yaml

from sp_assistant.core.resolution import Point, Rect


@dataclass
class RevelationEntry:
    id: str
    name: str
    aliases: list[str] = field(default_factory=list)
    template_file: str = ""
    main_stat: str = ""
    recommended_characters: list[str] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)
    tier_priority: int = 70
    tiers: list[str] = field(default_factory=list)

    def matches_name(self, query: str) -> bool:
        q = re.sub(r"[\s《》「」【】·,，。:：]", "", query).strip()
        if not q:
            return False
        candidates = [self.name, *self.aliases]
        for cand in candidates:
            c = re.sub(r"[\s《》「」【】·,，。:：]", "", cand).strip()
            if c and (q == c or q in c or c in q):
                return True
        return False


@dataclass
class RankedBookChoice:
    slot_idx: int
    name: str
    score: int
    reason: str


def _imread_unicode(path: Path) -> np.ndarray | None:
    if not path.exists():
        return None
    try:
        buf = np.fromfile(str(path), dtype=np.uint8)
        if buf.size == 0:
            return None
        return cv2.imdecode(buf, cv2.IMREAD_COLOR)
    except Exception:
        return None


def _imwrite_unicode(path: Path, img: np.ndarray) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        ok, buf = cv2.imencode(".png", img)
        if not ok:
            return False
        buf.tofile(str(path))
        return True
    except Exception:
        return False


class HotelRevelationCatalog:
    """Loads bundled revelation metadata/templates + user auto-learned cache and ranks modal books."""

    # Calibrated 1080p ROIs for Hilbert Hotel lobby right-side '住宿激励' bar and '请选择通关奖励' modal
    LOBBY_REWARD_BAR_ROI = Rect(1435, 480, 1865, 585)
    MODAL_TITLE_RECT = Rect(440, 240, 760, 340)
    MODAL_COUNT_RECT = Rect(780, 340, 1140, 405)
    MODAL_TRASH_POINT = Point(1080, 367)
    MODAL_CANCEL_POINT = Point(789, 764)
    MODAL_CONFIRM_POINT = Point(1133, 763)
    DETAIL_NAME_RECT = Rect(820, 280, 1340, 340)
    DEFAULT_SLOT_CENTERS: tuple[Point, ...] = (
        Point(603, 456),
        Point(721, 456),
        Point(839, 456),
        Point(956, 456),
        Point(1074, 456),
        Point(1191, 456),
        Point(1309, 456),
    )

    def __init__(self, assets_dir: Path, cache_dir: Path | None = None) -> None:
        self.assets_dir = assets_dir
        self.templates_dir = assets_dir / "templates" / "hotel_rewards"
        self.cache_dir = cache_dir
        self.entries: list[RevelationEntry] = []
        self._templates: list[tuple[str, np.ndarray]] = []  # (name, bgr_img)
        self._char_guide_recs: dict[str, list[str]] = {}  # character_id -> [revelation_name, ...]
        self._icon_plus: np.ndarray | None = _imread_unicode(self.templates_dir / "icon_plus.png")
        self._icon_reselect: np.ndarray | None = _imread_unicode(self.templates_dir / "icon_reselect.png")

        self._load_catalog()
        self._load_character_guide_revelations()
        self._load_user_cache()

    def _load_catalog(self) -> None:
        yml_path = self.assets_dir / "game_data" / "hotel_revelations.yml"
        if not yml_path.exists():
            return
        try:
            data = yaml.safe_load(yml_path.read_text(encoding="utf-8")) or {}
        except Exception:
            return
        for raw in data.get("revelations", []) or []:
            entry = RevelationEntry(
                id=str(raw.get("id", "")),
                name=str(raw.get("name", "")).strip(),
                aliases=[str(a).strip() for a in (raw.get("aliases") or []) if str(a).strip()],
                template_file=str(raw.get("template_file", "")).strip(),
                main_stat=str(raw.get("main_stat", "")).strip(),
                recommended_characters=[str(c).strip() for c in (raw.get("recommended_characters") or [])],
                roles=[str(r).strip() for r in (raw.get("roles") or [])],
                tier_priority=int(raw.get("tier_priority", 70)),
                tiers=[str(t).strip() for t in (raw.get("tiers") or [])],
            )
            if not entry.name:
                continue
            self.entries.append(entry)
            if entry.template_file:
                tpl = _imread_unicode(self.templates_dir / entry.template_file)
                if tpl is not None:
                    self._templates.append((entry.name, tpl))

    def _load_character_guide_revelations(self) -> None:
        """Also ingest any '推荐启示卡' mentions directly from assets/game_data/characters/*.yml."""
        chars_dir = self.assets_dir / "game_data" / "characters"
        if not chars_dir.exists():
            return
        for p in sorted(chars_dir.glob("*.yml")):
            try:
                raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            except Exception:
                continue
            cid = str(raw.get("character_id", p.stem)).strip()
            recs: list[str] = []
            for key in ("recommended_revelations", "recommended_sets", "recommended_equipment"):
                vals = raw.get(key)
                if isinstance(vals, list):
                    for item in vals:
                        s = str(item)
                        if "启示" in s or key == "recommended_revelations":
                            # Extract name before '（' / '('
                            clean = re.split(r"[（(]", s, maxsplit=1)[0].strip()
                            if clean:
                                recs.append(clean)
            if recs:
                self._char_guide_recs[cid] = recs

    def _load_user_cache(self) -> None:
        if self.cache_dir is None:
            return
        meta_path = self.cache_dir / "cache.json"
        if not meta_path.exists():
            return
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return
        for item in meta.get("books", []):
            name = str(item.get("name", "")).strip()
            fname = str(item.get("file", "")).strip()
            if not name or not fname:
                continue
            tpl = _imread_unicode(self.cache_dir / fname)
            if tpl is not None:
                self._templates.append((name, tpl))

    def all_known_names(self) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for e in self.entries:
            if e.name not in seen:
                seen.add(e.name)
                out.append(e.name)
        for name, _ in self._templates:
            if name not in seen:
                seen.add(name)
                out.append(name)
        return out

    def find_entry(self, name: str) -> RevelationEntry | None:
        for e in self.entries:
            if e.matches_name(name):
                return e
        return None

    def detect_lobby_reward_button(
        self,
        safe_img: np.ndarray,
        *,
        threshold: float = 0.72,
    ) -> tuple[str | None, Point | None]:
        """Detect whether the lobby '住宿激励' bar shows '+' (unselected) or '↻' (already selected).

        Returns `('plus' | 'reselect' | None, center_point)`.
        """
        if safe_img is None or safe_img.size == 0:
            return None, None
        roi = self.LOBBY_REWARD_BAR_ROI
        fh, fw = safe_img.shape[:2]
        if fh < roi.y2 or fw < roi.x2:
            return None, None
        strip = safe_img[roi.y1 : roi.y2, roi.x1 : roi.x2]

        best_kind: str | None = None
        best_score = 0.0
        best_pt: Point | None = None
        for kind, tpl in (("plus", self._icon_plus), ("reselect", self._icon_reselect)):
            if tpl is None:
                continue
            th, tw = tpl.shape[:2]
            if strip.shape[0] < th or strip.shape[1] < tw:
                continue
            res = cv2.matchTemplate(strip, tpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if float(max_val) >= threshold and float(max_val) > best_score:
                best_score = float(max_val)
                best_kind = kind
                best_pt = Point(roi.x1 + max_loc[0] + tw // 2, roi.y1 + max_loc[1] + th // 2)
        return best_kind, best_pt

    @classmethod
    def detect_modal_book_slots(cls, modal_img: np.ndarray) -> list[Point]:
        """Locate horizontal centers of all visible revelation books in '请选择通关奖励'."""
        if modal_img is None or modal_img.size == 0:
            return list(cls.DEFAULT_SLOT_CENTERS)
        fh, fw = modal_img.shape[:2]
        if fh < 520 or fw < 1470:
            return list(cls.DEFAULT_SLOT_CENTERS)
        strip = modal_img[410:505, 450:1470]
        gray = cv2.cvtColor(strip, cv2.COLOR_BGR2GRAY)
        col_p90 = np.percentile(gray, 90, axis=0)
        active = np.where(col_p90 > 42)[0]
        if active.size < 40:
            return list(cls.DEFAULT_SLOT_CENTERS)
        runs: list[tuple[int, int]] = []
        s = int(active[0])
        p = int(active[0])
        for c in active[1:]:
            ci = int(c)
            if ci - p > 8:
                runs.append((450 + s, 450 + p))
                s = ci
            p = ci
        runs.append((450 + s, 450 + p))
        centers = [Point((a + b) // 2, 456) for a, b in runs if 65 <= (b - a) <= 135]
        return centers if len(centers) >= 2 else list(cls.DEFAULT_SLOT_CENTERS)

    @staticmethod
    def crop_book_cover(modal_img: np.ndarray, center: Point) -> np.ndarray:
        fh, fw = modal_img.shape[:2]
        y1 = max(0, center.y - 44)
        y2 = min(fh, center.y + 44)
        x1 = max(0, center.x - 40)
        x2 = min(fw, center.x + 40)
        return modal_img[y1:y2, x1:x2]

    def match_book_cover(self, crop: np.ndarray, *, threshold: float = 0.80) -> tuple[str | None, float]:
        """Match an 80x88 book cover crop against bundled + user-cached templates."""
        if crop is None or crop.size == 0 or not self._templates:
            return None, 0.0
        best_name: str | None = None
        best_score = 0.0
        # Compare inner cover region (margin 6px) so gold selection glow/border doesn't hurt matching!
        ch, cw = crop.shape[:2]
        if ch < 24 or cw < 24:
            return None, 0.0
        inner_crop = crop[6 : ch - 6, 6 : cw - 6]
        for name, tpl in self._templates:
            th, tw = tpl.shape[:2]
            if th < 24 or tw < 24:
                continue
            resized_tpl = cv2.resize(tpl[6 : th - 6, 6 : tw - 6], (inner_crop.shape[1], inner_crop.shape[0]))
            res = cv2.matchTemplate(inner_crop, resized_tpl, cv2.TM_CCOEFF_NORMED)
            score = float(res.max())
            if score > best_score:
                best_score = score
                best_name = name
        if best_score >= threshold and best_name:
            return best_name, best_score
        return None, best_score

    def save_discovered_book(self, crop: np.ndarray, name: str) -> None:
        """Persist a newly long-press-discovered book cover + name into the local cache."""
        clean_name = name.strip()
        if not clean_name or crop is None or crop.size == 0:
            return
        self._templates.append((clean_name, crop.copy()))
        if self.cache_dir is None:
            return
        digest = hashlib.sha1(clean_name.encode("utf-8")).hexdigest()[:12]
        fname = f"book_{digest}.png"
        if not _imwrite_unicode(self.cache_dir / fname, crop):
            return
        meta_path = self.cache_dir / "cache.json"
        meta: dict = {"books": []}
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
            except Exception:
                meta = {"books": []}
        books = [b for b in meta.get("books", []) if b.get("name") != clean_name]
        books.append({"name": clean_name, "file": fname})
        meta["books"] = books
        try:
            meta_path.parent.mkdir(parents=True, exist_ok=True)
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    @staticmethod
    def parse_required_count(count_text: str) -> tuple[int, int]:
        """Parse '选择数量 0/2' -> (selected=0, required=2)."""
        m = re.search(r"(\d+)\s*/\s*(\d+)", count_text.replace(" ", ""))
        if not m:
            return 0, 2
        return int(m.group(1)), max(1, int(m.group(2)))

    def rank_books(
        self,
        slot_names: list[str],
        *,
        mode: str = "auto_guide",
        character_goals: list[str] | None = None,
        squad_ids: list[str] | None = None,
        manual_names: list[str] | None = None,
    ) -> list[RankedBookChoice]:
        """Rank visible modal books according to mode ('keep_existing' | 'auto_guide' | 'manual')."""
        goals = list(character_goals or [])
        squad = list(squad_ids or [])
        manual = [m.strip() for m in (manual_names or []) if m and m.strip()]

        ranked: list[RankedBookChoice] = []
        for idx, raw_name in enumerate(slot_names):
            name = raw_name.strip() or f"未知启示#{idx + 1}"
            entry = self.find_entry(name)
            score = entry.tier_priority if entry is not None else 50
            reasons: list[str] = []

            # 1. Explicit manual picks (highest weight when mode == 'manual')
            if mode == "manual" and manual:
                for m_idx, m_name in enumerate(manual):
                    if m_name in name or name in m_name or (entry is not None and entry.matches_name(m_name)):
                        score += 1000 - m_idx * 50
                        reasons.append(f"手动指定#{m_idx + 1}")
                        break

            # 2. Match user's Character Build Goals in strict priority order
            for g_idx, cid in enumerate(goals):
                matched_goal = False
                if entry is not None and cid in entry.recommended_characters:
                    matched_goal = True
                elif cid in self._char_guide_recs:
                    for rec_name in self._char_guide_recs[cid]:
                        if rec_name in name or name in rec_name:
                            matched_goal = True
                            break
                if matched_goal:
                    bonus = max(160, 520 - g_idx * 80)
                    score += bonus
                    reasons.append(f"培养目标#{g_idx + 1}({cid})")
                    break

            # 3. Match active/detected squad characters
            for cid in squad:
                if entry is not None and cid in entry.recommended_characters:
                    score += 180
                    reasons.append(f"阵容匹配({cid})")
                    break

            if not reasons:
                reasons.append(f"社区通用优先级({score})")

            ranked.append(RankedBookChoice(slot_idx=idx, name=name, score=score, reason=" + ".join(reasons)))

        ranked.sort(key=lambda item: (-item.score, item.slot_idx))
        return ranked
