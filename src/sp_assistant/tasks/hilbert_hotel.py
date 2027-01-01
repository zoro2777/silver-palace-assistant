"""Task: Weekly Roguelite 'Hilbert Hotel' (待办事项·希尔伯特旅馆).

Combat & Exploration mechanics specific to Hilbert Hotel:
- You ONLY control the Lead Character (Slot 1 / 主控角色) with continuous attack pressure.
- Slots 2, 3, and 4 are Assist Companions: pressing '2', '3', '4' triggers their assist
  skills whenever their bottom-left energy is full (never switching control off Slot 1).
- Navigation strictly pans camera IN PLACE first to locate & center targets/doors, NEVER
  stepping forward blindly while rotating; supports obstacle strafing and grapple prompts.
- Multi-door priority: (0) Boss -> (1) Shop/Event/Rest -> (2) Normal Combat -> (3) Challenge/Modifier Combat.
- Dedicated handlers for Supply Shop rooms (heal on table -> buy affordable items -> exit to next door),
  Random Event rooms (always pick 1st dialogue option until dialogue ends -> exit to next door),
  and guide-backed Catalyst/Concierge/Souvenir card selection (prioritizing Slot 1 Lead).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

import cv2
import numpy as np
import yaml

from sp_assistant.combat.engine import AutoBattleOperator, _send_win32_middle_click
from sp_assistant.combat.flash_detector import AsyncFlashWatcher, FlashClassifierDetector
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.combat.schema import TeamRotationConfig
from sp_assistant.core.context import SPContext
from sp_assistant.core.operation import NodeResult, Operation, node_from, operation_node
from sp_assistant.core.resolution import Point, Rect
from sp_assistant.core.vision import mask_uid_region
from sp_assistant.tasks.hotel_revelations import HotelRevelationCatalog

DEFAULT_LABEL_ROI = Rect(20, 10, 1915, 640)


@dataclass
class PortalCandidate:
    priority: int
    label: str
    sweep_step: int
    rect: Rect


class HilbertHotelTask(Operation):
    TASK_ID = "hilbert_hotel"
    TASK_NAME = "周常·希尔伯特旅馆"

    CARD_CENTERS = (Point(498, 460), Point(960, 460), Point(1424, 460))
    CARD_RECTS = (
        Rect(340, 220, 660, 740),
        Rect(800, 220, 1120, 740),
        Rect(1260, 220, 1585, 740),
    )
    TIER_POINTS: dict[str, Point] = {
        "摩登时代层级": Point(1748, 808),
        "窃语与秘辛层级": Point(1536, 908),
        "辉煌岁月层级": Point(1233, 984),
    }
    DIFFICULTY_POINTS = {
        1: Point(164, 983),
        2: Point(452, 983),
        3: Point(740, 983),
        4: Point(1028, 983),
        5: Point(1316, 983),
    }
    SQUAD_SLOT_CENTERS = (
        Point(1490, 875),
        Point(1608, 875),
        Point(1708, 875),
        Point(1808, 875),
    )
    # Bottom-left circular squad wheel assist energy ROIs for Slots 2, 3, 4 (1080p calibrated)
    ASSIST_ENERGY_ROIS: dict[str, Rect] = {
        "2": Rect(85, 815, 145, 885),
        "3": Rect(262, 785, 322, 855),
        "4": Rect(195, 880, 260, 945),
    }
    # Supply Shop shelf item card centers (Row1: 3x 催化剂, Row2: 3x 礼宾卡, Row3: 3x 礼宾卡/纪念品) at 1080p
    SHOP_ITEM_POINTS: tuple[Point, ...] = (
        Point(122, 265),
        Point(296, 265),
        Point(470, 265),
        Point(122, 545),
        Point(296, 545),
        Point(470, 545),
        Point(122, 795),
        Point(296, 795),
        Point(470, 795),
    )
    SHOP_BUY_POINT = Point(1662, 989)
    SHOP_BACK_POINT = Point(65, 66)
    # Start x at 1646 (to the right of the circular coin icon) so OCR never reads the coin icon as '9'/'0'
    SHOP_CURRENCY_RECT = Rect(1646, 36, 1765, 88)
    # Post-Boss 12/12 '住宿激励' (Stamina Revelation) calibrated 1080p ROIs & fallback buttons
    REVELATION_STAMINA_RECT = Rect(1660, 32, 1900, 92)
    REVELATION_TITLE_RECT = Rect(440, 240, 860, 340)
    REVELATION_GIVEUP_POINT = Point(618, 761)
    REVELATION_1X_POINT = Point(960, 760)
    REVELATION_2X_POINT = Point(1310, 760)
    # 3000-point Weekly Reward (每周报酬) milestone columns at 1080p: 500, 1000, 1500, 2000, 2500, 3000
    WEEKLY_REWARD_MILESTONES: tuple[tuple[int, Point], ...] = (
        (500, Point(595, 490)),
        (1000, Point(745, 490)),
        (1500, Point(895, 490)),
        (2000, Point(1045, 490)),
        (2500, Point(1195, 490)),
        (3000, Point(1345, 490)),
    )
    LOBBY_WEEKLY_PTS_RECT = Rect(55, 318, 220, 368)
    WEEKLY_PAGE_PTS_RECT = Rect(1560, 740, 1820, 845)
    # Grapple / quick-approach prompt keywords & key ([F] 钩索 calibrated in Hilbert Hotel)
    GRAPPLE_KEYWORDS = ("钩索", "抓取", "牵引", "飞跃")
    GRAPPLE_KEY = "f"
    GRAPPLE_ROI = Rect(480, 60, 1440, 340)
    # Third-person over-the-left-shoulder camera: character stands at x≈650..720 (LEFT of 960 center!).
    # Distant targets converge toward ~860; close doorways must align near x≈720 directly ahead of the character.
    ALIGN_TARGET_X = 800

    @classmethod
    def target_align_x_for_y(cls, label_y: int | None = None, *, is_door: bool = True) -> int:
        """Perspective-corrected screen X directly ahead of the left-offset character (x≈650)."""
        if label_y is None:
            return cls.ALIGN_TARGET_X
        if is_door:
            if label_y > 270:
                return 860
            if label_y > 200:
                return 785
            return 720
        # In-room NPCs / tables (wider interaction radius)
        if label_y > 270:
            return 870
        return 800
    # Tight ROI around live-calibrated [F] (936..955, 553..575) + prompt ribbon (1020..1360, 535..592)
    INTERACT_PROMPT_ROI = Rect(890, 485, 1400, 655)
    # Default blacklist for "press F on any interact prompt" — only skip grapple & optional buff
    DEFAULT_PROMPT_EXCLUDE: tuple[str, ...] = ("钩索", "抓取", "牵引", "飞跃", "激励")
    # Active combat objective keywords (room already has live enemies — NO [F] pillar needed)
    COMBAT_OBJECTIVE_KEYWORDS: tuple[str, ...] = (
        "击败",
        "消灭",
        "敌人",
        "首领",
        "波次",
        "剩余",
        "清除",
        "讨伐",
        "击杀",
        "怪物",
        "存活",
        "坚持",
        "守护",
        "防守",
        "限时",
        "无伤",
        "迎击",
        "战斗中",
    )

    @classmethod
    def _is_active_combat_objective(cls, top_text: str) -> bool:
        """Return True if top-left HUD indicates enemies are ALREADY spawned/fighting (not waiting for [F])."""
        if not top_text:
            return False
        if any(k in top_text for k in ("选择一扇门", "与目标交互", "开启战斗", "随机事件")):
            return False
        return any(k in top_text for k in cls.COMBAT_OBJECTIVE_KEYWORDS)

    @staticmethod
    def detect_active_combat_visual(safe_img: np.ndarray) -> bool:
        """Fast (<1ms) visual detector for spawned enemy HP bars or Boss HP bar (zero OCR).

        Matches sharp horizontal crimson/red HP bars (aspect >= 4.2, fill >= 0.58) in the 3D viewport
        and top-center boss HUD while rejecting organic red shapes (hair, roses, curtains).
        """
        if safe_img is None or safe_img.size == 0:
            return False
        fh, fw = safe_img.shape[:2]
        y1, y2 = int(fh * 0.05), int(fh * 0.74)
        x1, x2 = int(fw * 0.14), int(fw * 0.88)
        if x2 <= x1 or y2 <= y1:
            return False
        roi = safe_img[y1:y2, x1:x2]
        hsv = cv2.cvtColor(roi, cv2.COLOR_BGR2HSV)
        red = (
            ((hsv[:, :, 0] <= 8) | (hsv[:, :, 0] >= 172))
            & (hsv[:, :, 1] >= 145)
            & (hsv[:, :, 2] >= 140)
        ).astype(np.uint8)
        if int(red.sum()) < 90:
            return False
        num_labels, _, stats, _ = cv2.connectedComponentsWithStats(red, connectivity=8)
        for i in range(1, num_labels):
            w = int(stats[i, cv2.CC_STAT_WIDTH])
            h = int(stats[i, cv2.CC_STAT_HEIGHT])
            area = int(stats[i, cv2.CC_STAT_AREA])
            if 34 <= w <= 900 and 3 <= h <= 18 and (w / max(1, h)) >= 4.2 and (area / max(1, w * h)) >= 0.58:
                return True
        return False

    def __init__(self, ctx: SPContext) -> None:
        super().__init__(ctx, op_name=self.TASK_NAME, max_steps=260)
        self.combat_repo = CombatAssetRepository(ctx.assets_dir / "game_data")
        self._hotel_guides = self._load_hotel_guides()
        self.revelation_catalog = HotelRevelationCatalog(
            ctx.assets_dir,
            cache_dir=ctx.project_root / "config" / "hotel_revelation_cache",
        )
        self._runs_done: int = 0
        self._rooms_cleared: int = 0
        self._prepared_rotation: TeamRotationConfig | None = None
        self._active_lead_id: str = "cinderella"
        self._resume_mode: str = "outside"  # "outside" | "in_room" | "in_lobby" | "settled"
        self._resume_room_idx: int = 1
        self._resume_total_rooms: int = 12

    def _load_hotel_guides(self) -> dict:
        guide_path = self.ctx.assets_dir / "game_data" / "hilbert_hotel_guides.yml"
        if not guide_path.exists():
            return {"universal_tier_s": [], "characters": {}}
        try:
            return yaml.safe_load(guide_path.read_text(encoding="utf-8")) or {}
        except Exception:
            return {"universal_tier_s": [], "characters": {}}

    @staticmethod
    def classify_door_label(text: str, *, inside_shop_done: bool = False) -> int | None:
        """Classify a floating room label into priority tier (smaller is better), or None to ignore.

        Priority:
          0: Boss door (首领)
          1: Shop / Event / Rest doors (商店 / 事件 / 随机事件 / 奇遇 / 休息)
          2: Normal Combat doors (普通战斗 / 战斗 without challenge modifiers)
          3: Challenge / Special Combat events (战斗无伤 / 无伤 / 限时 / 精英战斗 / 强敌 / 挑战)
        """
        t = text.strip()
        if not t:
            return None
        # Never treat interior heal table as a portal door
        if any(k in t for k in ("恢复生命", "回复生命", "生命值", "命值", "回复全部")):
            return None
        # When already inside a supply shop room and done shopping, ignore the interior NPC label (incl. truncated "补给，")
        if inside_shop_done and any(k in t for k in ("补给商店", "补给", "商店", "商人", "售货")):
            return None

        if "首领" in t or "BOSS" in t.upper():
            return 0

        # Priority 1: Shop / Random Event / Rest
        if any(k in t for k in ("商店", "补给", "事件", "奇遇", "休息", "歇息", "遭遇")):
            return 1

        # Priority 3: Special/Modifier combat events (check BEFORE generic "战斗"; include truncated "战斗·困")
        if any(k in t for k in ("无伤", "限时", "精英", "强敌", "挑战", "特殊战斗", "困难", "高危", "战斗·", "·困", "困")):
            return 3

        # Priority 2: Normal combat
        if "战斗" in t:
            return 2

        return None

    def score_card_for_lead(self, card_text: str, user_preferred: list[str]) -> int:
        """Score a Catalyst / Concierge / Souvenir card text for the current Slot 1 Lead Character."""
        if not card_text:
            return 0
        score = 0
        chars_map: dict = self._hotel_guides.get("characters", {}) or {}
        lead_cfg: dict = chars_map.get(self._active_lead_id, {}) or {}
        lead_aliases: list[str] = list(lead_cfg.get("aliases", []) or [])
        lead_keywords: list[str] = list(lead_cfg.get("preferred_keywords", []) or [])
        universal: list[str] = list(self._hotel_guides.get("universal_tier_s", []) or [])

        # Highest priority: explicitly usable by / tailored to Slot 1 Lead Character
        lead_named = any(alias and alias in card_text for alias in lead_aliases)
        if lead_named:
            score += 120
        else:
            # Penalize cards that explicitly name another character instead of Lead
            for cid, cinfo in chars_map.items():
                if cid == self._active_lead_id:
                    continue
                other_aliases = cinfo.get("aliases", []) or []
                if any(a and len(a) >= 2 and a in card_text for a in other_aliases):
                    score -= 50
                    break

        for kw in lead_keywords:
            if kw and kw in card_text:
                score += 35

        for kw in user_preferred:
            if kw and kw in card_text:
                score += 20

        for kw in universal:
            if kw and kw in card_text:
                score += 15

        return score

    def _read_weekly_points(self) -> tuple[int, int] | None:
        if self.ctx.dry_run:
            return (0, self.ctx.profile.hilbert_hotel.target_weekly_points)
        area = self.ctx.screen_registry.get_area("hilbert_hotel", "每周积分显示区")
        hits = self.ctx.vision.ocr_rect(mask_uid_region(self.ctx.controller.capture()), area.rect)
        for text, _conf, _rect in hits:
            m = re.search(r"(\d+)\s*/\s*(\d+)", text)
            if m:
                return int(m.group(1)), int(m.group(2))
        return None

    def _read_lobby_weekly_points(self) -> tuple[int, int] | None:
        """Read weekly merit points (e.g. 650/3000) directly from Hotel Lobby or 每周报酬 page."""
        if self.ctx.dry_run:
            return (0, self.ctx.profile.hilbert_hotel.target_weekly_points)
        safe = mask_uid_region(self.ctx.controller.capture())
        for rect in (self.LOBBY_WEEKLY_PTS_RECT, self.WEEKLY_PAGE_PTS_RECT):
            hits = self.ctx.vision.ocr_rect(safe, rect)
            joined = "".join(t.replace(" ", "") for t, _, _ in hits)
            m = re.search(r"(\d+)\s*/\s*(\d+)", joined)
            if m:
                return int(m.group(1)), int(m.group(2))
        return None

    @staticmethod
    def parse_lobby_tiers(hits: list[tuple[str, float, Rect]]) -> list[tuple[str, Rect]]:
        """Extract all selectable Hilbert Hotel category/tier buttons ('...层级') from lobby OCR hits."""
        found: list[tuple[str, Rect]] = []
        seen: set[str] = set()
        for txt, _conf, rect in hits:
            cleaned = txt.replace(" ", "").strip()
            # Ignore top-left header/breadcrumb or room HUD text
            if rect.x2 < 400 and rect.y2 < 320:
                continue
            if "层级" in cleaned and len(cleaned) >= 4:
                tier_name = cleaned.split("难度")[0]
                if not tier_name.endswith("层级"):
                    tier_name = tier_name[: tier_name.rfind("层级") + 2]
                if tier_name and tier_name not in seen:
                    seen.add(tier_name)
                    found.append((tier_name, rect))
        found.sort(key=lambda item: (item[1].center.y, item[1].center.x))
        return found

    @staticmethod
    def parse_difficulty_tabs(hits: list[tuple[str, float, Rect]]) -> dict[int, Rect]:
        """Extract selectable difficulty tabs ('难度I'..'难度V' / '难度1'..'难度5') from the bottom bar."""
        raw_tabs: list[tuple[str, Rect]] = []
        for txt, _conf, rect in hits:
            cleaned = txt.replace(" ", "").strip()
            if rect.y1 < 900 or rect.x1 > 1420:
                continue
            if "难度" in cleaned:
                raw_tabs.append((cleaned, rect))
        raw_tabs.sort(key=lambda item: item[1].center.x)
        if not raw_tabs:
            return {}

        # Left-to-right ordering is authoritative (immune to OCR misreading '难度II' as '难度ⅡI')
        result: dict[int, Rect] = {}
        roman_map = {
            "V": 5, "Ⅴ": 5, "5": 5,
            "IV": 4, "Ⅳ": 4, "4": 4,
            "III": 3, "Ⅲ": 3, "3": 3,
            "II": 2, "Ⅱ": 2, "2": 2,
            "I": 1, "Ⅰ": 1, "1": 1,
        }
        for idx, (label, rect) in enumerate(raw_tabs, start=1):
            suffix = label.split("难度", 1)[-1].upper()
            parsed = roman_map.get(suffix)
            diff_num = parsed if (parsed is not None and parsed >= idx and parsed not in result) else idx
            result[diff_num] = rect
        return result

    @classmethod
    def scan_current_hotel_options(cls, ctx: SPContext) -> tuple[list[str], list[int]]:
        """Read currently visible Hilbert Hotel categories ('...层级') and difficulties ('难度I..V') from the game."""
        if ctx.dry_run:
            return list(cls.TIER_POINTS.keys()), [1, 2, 3]
        safe = mask_uid_region(ctx.controller.capture())
        hits = ctx.vision.ocr_text(safe)
        tiers = [name for name, _ in cls.parse_lobby_tiers(hits)]
        diffs = sorted(cls.parse_difficulty_tabs(hits).keys())
        if tiers:
            existing = list(getattr(ctx.profile.hilbert_hotel, "discovered_tiers", []) or [])
            for t in tiers:
                if t not in existing:
                    existing.append(t)
            ctx.profile.hilbert_hotel.discovered_tiers = existing
        return tiers, diffs

    def _detect_active_hotel_state(self, safe_img: np.ndarray) -> tuple[str, int, int]:
        """Detect whether the game is already mid-run in Hilbert Hotel for seamless resume.

        Returns `(mode, current_room, total_rooms)` where mode is:
          - `"settled"`: already on final settlement screen
          - `"in_room"`: already inside a hotel room, dialogue, or catalyst/card picker
          - `"in_lobby"`: already inside the Hilbert Hotel lobby (rules/check-in screen)
          - `"outside"`: outside the hotel (normal navigation needed)
        """
        if self._is_hotel_settled(safe_img):
            return "settled", 1, 12

        top_left_hits = self.ctx.vision.ocr_rect(safe_img, Rect(35, 35, 380, 345))
        top_joined = " ".join(t for t, _, _ in top_left_hits)
        prog_match = re.search(r"(\d+)\s*/\s*(\d+)", top_joined)
        if prog_match and any(
            k in top_joined
            for k in (
                "进度",
                "摩登时代",
                "窃语与秘辛",
                "辉煌岁月",
                "层级",
                "与目标交互",
                "选择一扇门",
                "随机事件",
                "击败",
                "首领",
                "补给",
                "交互后结算",
                "结算本局",
                "消耗精力",
            )
        ):
            cur_r = max(1, int(prog_match.group(1)))
            tot_r = max(cur_r, int(prog_match.group(2)))
            return "in_room", cur_r, tot_r

        # Post-boss 12/12 '住宿激励' modal already open on screen
        if self._is_on_stamina_revelation_modal(safe_img):
            return "in_room", 12, 12

        # Catalyst / Concierge / Souvenir card selection screen inside an active run
        if any(k in top_joined for k in ("催化剂", "礼宾卡", "纪念品")):
            return "in_room", 1, 12

        # Active random-event dialogue / room without visible progress text
        if any(k in top_joined for k in ("与目标交互后进行随机事件", "与目标交互开启战斗", "选择一扇门")):
            return "in_room", 1, 12

        # Hilbert Hotel lobby screen ("规则说明" top-right or "登记入住"/"继续" bottom-right)
        if self.ctx.vision.find_text(safe_img, Rect(1600, 35, 1800, 100), "规则说明", lcs_threshold=0.6).found:
            return "in_lobby", 1, 12

        return "outside", 1, 12

    @operation_node("进入希尔伯特旅馆", is_start=True)
    def goto_hotel(self) -> NodeResult:
        cfg = self.ctx.profile.hilbert_hotel
        if not cfg.enabled:
            return NodeResult.skipped("希尔伯特旅馆周常未启用")

        # Hilbert Hotel uses its own independent squad inside the hotel prep screen;
        # never detour to the daily-domain 编队 screen before entering the hotel.
        if cfg.team_id and cfg.team_id != "auto":
            self._prepared_rotation = self.combat_repo.get_team(cfg.team_id)
            if self._prepared_rotation and self._prepared_rotation.members:
                self._active_lead_id = self._prepared_rotation.members[0]

        self._resume_mode = "outside"
        self._resume_room_idx = 1
        self._resume_total_rooms = 12
        if not self.ctx.dry_run:
            safe = mask_uid_region(self.ctx.controller.capture())
            mode, cur_r, tot_r = self._detect_active_hotel_state(safe)
            if mode != "outside":
                self._resume_mode = mode
                self._resume_room_idx = cur_r
                self._resume_total_rooms = tot_r
                self.ctx.log(
                    f"[旅馆] ✅ 检测到已在希尔伯特旅馆进度中（状态={mode}，当前进度 {cur_r}/{tot_r}），直接无缝续接！"
                )
                return NodeResult.ok(resumed=True, resume_mode=mode, room=cur_r)

        self.ctx.goto_screen("hilbert_hotel")
        pts = self._read_weekly_points()
        if pts is not None:
            cur_pts, cap_pts = pts
            self.ctx.log(f"[旅馆] 当前每周积分：{cur_pts}/{cap_pts}（目标：{cfg.target_weekly_points}）")
            if cur_pts >= min(cap_pts, cfg.target_weekly_points):
                return NodeResult.skipped(f"本周积分已满 ({cur_pts}/{cap_pts})，跳过旅馆")
        return NodeResult.ok()

    def _enter_hotel_lobby(self) -> bool:
        """Click hotel card -> wait teleport to door -> press F -> wait lobby."""
        self.ctx.click_area("hilbert_hotel", "旅馆玩法入口卡片", wait_sec=2.0)
        if self.ctx.dry_run:
            return True

        for _ in range(15):
            if self.ctx.should_stop():
                return False
            safe = mask_uid_region(self.ctx.controller.capture())
            if self.ctx.vision.find_text(safe, Rect(950, 480, 1280, 620), "希尔伯特旅馆", lcs_threshold=0.6).found:
                self.ctx.log("[旅馆] 已到达希尔伯特旅馆门口，按 F 进入大厅")
                self.ctx.controller.key_press("f", hold_sec=0.08)
                break
            if self.ctx.vision.find_text(safe, Rect(1600, 35, 1800, 100), "规则说明", lcs_threshold=0.6).found:
                return True
            self.ctx.sleep(0.8)

        for _ in range(12):
            if self.ctx.should_stop():
                return False
            safe = mask_uid_region(self.ctx.controller.capture())
            if self.ctx.vision.find_text(safe, Rect(1600, 35, 1800, 100), "规则说明", lcs_threshold=0.6).found:
                return True
            self.ctx.sleep(0.7)
        return False

    def _count_filled_owned_slots(self, safe_img: np.ndarray) -> list[int]:
        """Inspect the 4 circular squad portraits on prep screen; return list of empty/unowned slot indices (0..3)."""
        weak_slots: list[int] = []
        for idx, pt in enumerate(self.SQUAD_SLOT_CENTERS):
            patch = safe_img[pt.y - 24 : pt.y + 24, pt.x - 24 : pt.x + 24]
            if patch.size == 0:
                continue
            hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
            mean_v = float(hsv[:, :, 2].mean())
            mean_s = float(hsv[:, :, 1].mean())
            if mean_v < 78.0 or mean_s < 32.0:
                weak_slots.append(idx)
        return weak_slots

    def _pick_full_owned_squad(self) -> None:
        """Ensure all 4 Hilbert Hotel squad slots are filled with owned characters (prefer keeping full 4/4)."""
        if self.ctx.dry_run:
            return
        safe = mask_uid_region(self.ctx.controller.capture())
        weak_slots = self._count_filled_owned_slots(safe)
        if not weak_slots:
            self.ctx.log("[旅馆] 当前出战阵容已满编 4/4（均为已拥有角色），直接沿用")
            return

        self.ctx.log(f"[旅馆] 检测到编队存在空位/未拥有角色槽位 {weak_slots}，优先寻找满编 4/4 推荐或补齐空位")
        self.ctx.click_area("hilbert_hotel", "推荐搭档按钮", wait_sec=1.2)
        rec_frame = mask_uid_region(self.ctx.controller.capture())
        row_ys = (397, 549, 702)
        portrait_xs = (694, 795, 896, 997)
        best_row = 0
        best_owned_cnt = -1
        for r_idx, ry in enumerate(row_ys):
            owned_cnt = 0
            for px in portrait_xs:
                patch = rec_frame[ry - 20 : ry + 20, px - 20 : px + 20]
                if patch.size == 0:
                    continue
                hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
                if float(hsv[:, :, 2].mean()) >= 82.0 and float(hsv[:, :, 1].mean()) >= 34.0:
                    owned_cnt += 1
            if owned_cnt > best_owned_cnt:
                best_owned_cnt = owned_cnt
                best_row = r_idx

        apply_pt = Point(1206, row_ys[best_row])
        self.ctx.log(f"[旅馆] 选用推荐搭档第 {best_row + 1} 套（检测满编度 {best_owned_cnt}/4）")
        self.ctx.controller.click(apply_pt)
        self.ctx.sleep(1.2)

        # If a slot is still empty/unowned after applying recommended team, open manual picker to fill it
        safe2 = mask_uid_region(self.ctx.controller.capture())
        still_weak = self._count_filled_owned_slots(safe2)
        if still_weak:
            for slot_idx in still_weak:
                slot_pt = self.SQUAD_SLOT_CENTERS[slot_idx]
                self.ctx.log(f"[旅馆] 槽位 {slot_idx + 1} 仍未满编，打开自选配队补入已拥有角色")
                self.ctx.controller.click(slot_pt)
                self.ctx.sleep(1.2)
                f_pick = mask_uid_region(self.ctx.controller.capture())
                # Look for preset squad button or pick an unselected owned character from left/bottom roster
                preset = self.ctx.vision.find_text(f_pick, Rect(1200, 60, 1860, 240), "编队", lcs_threshold=0.6)
                if preset.found and preset.center:
                    self.ctx.controller.click(preset.center)
                    self.ctx.sleep(0.8)
                    f_pick = mask_uid_region(self.ctx.controller.capture())
                else:
                    # Scan roster cards across common left/center grid for a bright owned unselected portrait
                    for gx in (210, 355, 500, 645, 790):
                        for gy in (310, 520, 730):
                            patch = f_pick[gy - 25 : gy + 25, gx - 25 : gx + 25]
                            if patch.size == 0:
                                continue
                            hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
                            if float(hsv[:, :, 2].mean()) >= 85.0 and float(hsv[:, :, 1].mean()) >= 35.0:
                                self.ctx.controller.click(Point(gx, gy))
                                self.ctx.sleep(0.45)
                                break
                        else:
                            continue
                        break
                f_after = mask_uid_region(self.ctx.controller.capture())
                confirm = self.ctx.vision.find_text(f_after, Rect(1100, 900, 1880, 1040), "确认", lcs_threshold=0.6)
                if confirm.found and confirm.center:
                    self.ctx.controller.click(confirm.center)
                    self.ctx.sleep(1.0)
                else:
                    self.ctx.controller.key_press("esc")
                    self.ctx.sleep(1.0)

    def _prepare_and_checkin(self) -> bool:
        """From lobby -> pick configured tier & difficulty -> optional rewards & full 4/4 squad -> 登记入住."""
        cfg = self.ctx.profile.hilbert_hotel
        tier_name = getattr(cfg, "tier", "摩登时代层级") or "摩登时代层级"
        diff = max(1, min(5, int(getattr(cfg, "difficulty", 1))))

        if self.ctx.dry_run:
            self.ctx.click_area("hilbert_hotel", "开始或继续探索按钮", wait_sec=0.4)
            return True

        # 1. Select the user-configured hotel category (层级) on the lobby screen with closed-loop verification
        for tier_attempt in range(3):
            if self.ctx.should_stop():
                return False
            lobby_safe = mask_uid_region(self.ctx.controller.capture())
            lobby_hits = self.ctx.vision.ocr_text(lobby_safe)
            # Already inside tier prep screen?
            if self.parse_difficulty_tabs(lobby_hits) or self.ctx.vision.find_text(
                lobby_safe, Rect(1380, 770, 1870, 860), "配置阵容", lcs_threshold=0.6
            ).found:
                break

            tiers = self.parse_lobby_tiers(lobby_hits)
            if tiers:
                existing = list(getattr(cfg, "discovered_tiers", []) or [])
                for t_name, _ in tiers:
                    if t_name not in existing:
                        existing.append(t_name)
                cfg.discovered_tiers = existing

            target_pt: Point | None = None
            for t_name, t_rect in tiers:
                if tier_name in t_name or t_name in tier_name:
                    target_pt = t_rect.center
                    break
            if target_pt is None:
                target_pt = self.TIER_POINTS.get(tier_name) or self.TIER_POINTS["摩登时代层级"]
            self.ctx.log(
                f"[旅馆] 选择旅馆类别「{tier_name}」({target_pt.x}, {target_pt.y}) (尝试 {tier_attempt + 1}/3)"
            )
            self.ctx.controller.click(target_pt)
            self.ctx.sleep(1.8)

        # 2. Select the user-configured difficulty dynamically via OCR tabs (fallback to DIFFICULTY_POINTS)
        prep_safe = mask_uid_region(self.ctx.controller.capture())
        prep_hits = self.ctx.vision.ocr_text(prep_safe)
        diff_tabs = self.parse_difficulty_tabs(prep_hits)
        chosen_diff = diff
        if diff_tabs:
            if diff not in diff_tabs:
                chosen_diff = max(diff_tabs.keys())
                self.ctx.log(
                    f"[旅馆] 类别「{tier_name}」当前可见最高难度为 {chosen_diff}（配置为 {diff}），自动使用难度 {chosen_diff}"
                )
            diff_pt = diff_tabs[chosen_diff].center
        else:
            diff_pt = self.DIFFICULTY_POINTS.get(diff, self.DIFFICULTY_POINTS[1])

        self.ctx.log(f"[旅馆] 选择「{tier_name}」· 难度 {chosen_diff} ({diff_pt.x}, {diff_pt.y})")
        self.ctx.controller.click(diff_pt)
        self.ctx.sleep(0.9)

        # 3. Handle Stage III+/IV+ '请选择通关奖励' ('+' unselected or '↻' reselect) per user strategy
        self._ensure_stage_revelation_rewards()

        for _ in range(5):
            if self.ctx.should_stop():
                return False
            safe = mask_uid_region(self.ctx.controller.capture())
            modal_title = " ".join(
                t for t, _, _ in self.ctx.vision.ocr_rect(safe, HotelRevelationCatalog.MODAL_TITLE_RECT)
            )
            if "请选择" in modal_title or "通关奖励" in modal_title:
                self._select_revelation_rewards_in_modal()
                continue

            btn_hits = self.ctx.vision.ocr_rect(safe, Rect(1480, 940, 1820, 1030))
            btn_txt = " ".join(t for t, _, _ in btn_hits)
            self.ctx.log(f"[旅馆] 准备界面主按钮状态：{btn_txt!r}")

            if "自选奖励" in btn_txt:
                self.ctx.controller.click(Point(1640, 990))
                self.ctx.sleep(1.0)
                self._select_revelation_rewards_in_modal()
                continue

            if "配置阵容" in btn_txt:
                self._pick_full_owned_squad()
                continue

            if any(k in btn_txt for k in ("登记入住", "继续", "进入", "开始")):
                if "登记入住" in btn_txt:
                    self._pick_full_owned_squad()
                self.ctx.log(f"[旅馆] 点击「{btn_txt}」进入旅馆探索")
                self.ctx.controller.click(Point(1640, 990))
                break

            self.ctx.sleep(1.0)

        for _ in range(22):
            if self.ctx.should_stop():
                return False
            safe = mask_uid_region(self.ctx.controller.capture())
            # If clicking '登记入住' popped up the mandatory '请选择通关奖励' modal, complete it cleanly!
            modal_title = " ".join(
                t for t, _, _ in self.ctx.vision.ocr_rect(safe, HotelRevelationCatalog.MODAL_TITLE_RECT)
            )
            if "请选择" in modal_title or "通关奖励" in modal_title:
                self._select_revelation_rewards_in_modal()
                self.ctx.sleep(0.6)
                self.ctx.controller.click(Point(1640, 990))
                continue
            top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe, Rect(40, 35, 380, 340)))
            if any(k in top for k in ("催化剂", "礼宾卡", "纪念品", "进度", "与目标交互", "开启战斗", "选择一扇门")):
                return True
            self.ctx.sleep(0.8)
        return False

    def _discover_book_name_via_long_press(self, slot_pt: Point, cover_crop: np.ndarray) -> str:
        """Long-press an unseen revelation book to open '道具详情', OCR its official name, and cache it."""
        self.ctx.controller.mouse_down(slot_pt, button="left")
        try:
            self.ctx.sleep(0.90)
        finally:
            self.ctx.controller.mouse_up(button="left")
        self.ctx.sleep(0.42)
        detail_img = mask_uid_region(self.ctx.controller.capture())
        name = " ".join(
            t for t, _, _ in self.ctx.vision.ocr_rect(detail_img, HotelRevelationCatalog.DETAIL_NAME_RECT)
        ).strip()
        # Close '道具详情' overlay via Esc
        self.ctx.controller.key_press("esc", hold_sec=0.05)
        self.ctx.sleep(0.35)
        if name:
            self.revelation_catalog.save_discovered_book(cover_crop, name)
            self.ctx.log(f"[旅馆] 📘 首次长按识图建库成功：「{name}」")
        return name

    def _ensure_stage_revelation_rewards(self) -> bool:
        """Check lobby '住宿激励' bar for '+' (unselected) or '↻' (reselect) and configure per user mode."""
        if self.ctx.dry_run:
            return True
        cfg = self.ctx.profile.hilbert_hotel
        mode = getattr(cfg, "reward_selection_mode", "keep_existing")
        safe = mask_uid_region(self.ctx.controller.capture())
        btn_kind, btn_pt = self.revelation_catalog.detect_lobby_reward_button(safe)
        if btn_kind is None or btn_pt is None:
            return False

        if btn_kind == "reselect" and mode == "keep_existing":
            self.ctx.log("[旅馆] 检测到当前难度已配置通关启示（↻），按「保持游戏内已选」策略直接沿用")
            return True

        action_desc = "首次未选(+)" if btn_kind == "plus" else f"按「{mode}」策略重选(↻)"
        self.ctx.log(f"[旅馆] 识别到「住宿激励」自选启示入口：{action_desc}，点击 ({btn_pt.x}, {btn_pt.y}) 打开选择弹窗")
        self.ctx.controller.click(btn_pt)
        self.ctx.sleep(0.75)
        return self._select_revelation_rewards_in_modal()

    def _select_revelation_rewards_in_modal(self) -> bool:
        """Identify all books in '请选择通关奖励', rank by character goals/guides/manual picks, select & confirm."""
        if self.ctx.dry_run:
            return True
        cfg = self.ctx.profile.hilbert_hotel
        safe = mask_uid_region(self.ctx.controller.capture())
        title = " ".join(
            t for t, _, _ in self.ctx.vision.ocr_rect(safe, HotelRevelationCatalog.MODAL_TITLE_RECT)
        )
        if "请选择" not in title and "通关奖励" not in title:
            return False

        count_txt = " ".join(
            t for t, _, _ in self.ctx.vision.ocr_rect(safe, HotelRevelationCatalog.MODAL_COUNT_RECT)
        )
        selected_now, required = HotelRevelationCatalog.parse_required_count(count_txt)

        # Clear existing picks first via trash button so all book covers are clean and un-occluded
        if selected_now > 0:
            self.ctx.controller.click(HotelRevelationCatalog.MODAL_TRASH_POINT)
            self.ctx.sleep(0.40)
            safe = mask_uid_region(self.ctx.controller.capture())

        slots = HotelRevelationCatalog.detect_modal_book_slots(safe)
        slot_names: list[str] = []
        for idx, pt in enumerate(slots):
            if self.ctx.should_stop():
                return False
            crop = HotelRevelationCatalog.crop_book_cover(safe, pt)
            matched_name, score = self.revelation_catalog.match_book_cover(crop)
            if matched_name is not None:
                slot_names.append(matched_name)
            else:
                discovered = self._discover_book_name_via_long_press(pt, crop)
                slot_names.append(discovered or f"未知启示#{idx + 1}")

        # Gather active character build goals (priority-sorted) + detected squad for ranking
        goals = sorted(self.ctx.profile.stamina.character_goals, key=lambda g: g.priority)
        goal_ids = [g.character_id for g in goals]
        squad_ids = list(self.ctx.detected_squad or [])
        if self._active_lead_id and self._active_lead_id not in squad_ids:
            squad_ids.insert(0, self._active_lead_id)

        mode = getattr(cfg, "reward_selection_mode", "keep_existing")
        rank_mode = "manual" if mode == "manual" else "auto_guide"
        ranked = self.revelation_catalog.rank_books(
            slot_names,
            mode=rank_mode,
            character_goals=goal_ids,
            squad_ids=squad_ids,
            manual_names=list(getattr(cfg, "preferred_revelations", []) or []),
        )
        picks = ranked[: max(1, min(required, len(slots)))]
        pick_summary = ", ".join(f"「{p.name}」({p.reason})" for p in picks)
        self.ctx.log(f"[旅馆] 启示自选池识别={slot_names} → 选定 {len(picks)}/{required}：{pick_summary}")

        for pick in picks:
            self.ctx.controller.click(slots[pick.slot_idx])
            self.ctx.sleep(0.32)

        # Click confirm button (dynamic OCR '确认' or calibrated MODAL_CONFIRM_POINT)
        post_sel = mask_uid_region(self.ctx.controller.capture())
        confirm_hit = self.ctx.vision.find_text(post_sel, Rect(960, 720, 1320, 820), "确认", lcs_threshold=0.6)
        confirm_pt = confirm_hit.center if (confirm_hit.found and confirm_hit.center) else HotelRevelationCatalog.MODAL_CONFIRM_POINT
        self.ctx.controller.click(confirm_pt)
        self.ctx.sleep(0.75)

        # Verify modal closed cleanly (if still open, press Cancel so we never get stuck)
        after = mask_uid_region(self.ctx.controller.capture())
        after_title = " ".join(
            t for t, _, _ in self.ctx.vision.ocr_rect(after, HotelRevelationCatalog.MODAL_TITLE_RECT)
        )
        if "请选择" in after_title or "通关奖励" in after_title:
            self.ctx.log("[旅馆] ⚠ 确认后自选启示弹窗仍未关闭，重试确认或取消防卡死")
            self.ctx.controller.click(HotelRevelationCatalog.MODAL_CONFIRM_POINT)
            self.ctx.sleep(0.6)
            return False
        self.ctx.log("[旅馆] ✅ 已完成通关启示奖励定轨确认")
        return True

    def _is_hotel_settled(self, safe_img: np.ndarray) -> bool:
        """Detect final victory / run-end settlement screen (never falsely triggered by 3D '退房离店' door label)."""
        bot_right = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_img, Rect(1700, 900, 1915, 1065)))
        if any(k in bot_right for k in ("冲刺", "跳跃", "缓行", "奔跑")):
            return False
        top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_img, Rect(740, 25, 1180, 140)))
        bot = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_img, Rect(680, 945, 1240, 1030)))
        return any(k in top for k in ("退房离店", "住宿完成", "住宿中止", "通关", "结算", "探索结束")) or (
            "退出" in bot and ("重新挑战" in bot or "再次" in bot)
        )

    def _handle_card_selection_screens(self, preferred_keywords: list[str]) -> int:
        """Guide-aware Catalyst / Concierge / Souvenir card picker (prioritizing Slot 1 Lead)."""
        if self.ctx.dry_run:
            self.ctx.click_area("hilbert_hotel", "确认选择催化剂", wait_sec=0.3)
            return 1
        handled = 0
        for _ in range(5):
            if self.ctx.should_stop():
                break
            safe = mask_uid_region(self.ctx.controller.capture())
            title_txt = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe, Rect(85, 35, 340, 102)))
            if not any(k in title_txt for k in ("催化剂", "礼宾卡", "纪念品", "选择")):
                break

            scores: list[int] = []
            snippets: list[str] = []
            for card_rect in self.CARD_RECTS:
                card_txt = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe, card_rect))
                scores.append(self.score_card_for_lead(card_txt, preferred_keywords))
                snippets.append(card_txt[:24])

            # Pick highest score; if all tied / <= 0, fast-pick card 0
            chosen_idx = int(max(range(len(scores)), key=lambda i: scores[i])) if max(scores) > 0 else 0
            self.ctx.log(
                f"[旅馆] 「{title_txt}」评分={scores}，选择第 {chosen_idx + 1} 张（{snippets[chosen_idx]}）"
            )
            self.ctx.controller.click(self.CARD_CENTERS[chosen_idx])
            self.ctx.sleep(0.4)
            confirm_hit = self.ctx.vision.find_text(safe, Rect(1520, 940, 1860, 1030), "确认", lcs_threshold=0.6)
            if confirm_hit.found and confirm_hit.center:
                self.ctx.controller.click(confirm_hit.center)
            else:
                self.ctx.click_area("hilbert_hotel", "确认选择催化剂", wait_sec=0.2)
            self.ctx.sleep(1.8)
            handled += 1
        return handled

    def _detect_ready_assist_slots(self, safe_img: np.ndarray) -> list[str]:
        """Fast <1ms pixel check on bottom-left companion HUD icons (2/3/4) to spot full-energy glow."""
        ready: list[str] = []
        for key, roi in self.ASSIST_ENERGY_ROIS.items():
            patch = safe_img[roi.y1 : roi.y2, roi.x1 : roi.x2]
            if patch.size == 0:
                continue
            hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
            # Full-energy icons exhibit bright gold/cyan/white glowing borders (high V and non-zero S)
            bright_glow = ((hsv[:, :, 2] >= 210) & (hsv[:, :, 1] >= 75)).mean()
            if float(bright_glow) >= 0.08:
                ready.append(key)
        return ready

    def _run_hotel_lead_combat(self, max_seconds: float = 110.0) -> str:
        """Continuous Lead Character (Slot 1) combat + bottom-left energy-full 2/3/4 assist skills.

        Eliminates multi-OCR pauses so Lead keeps attacking locked enemies non-stop.
        """
        if self.ctx.dry_run:
            battle_op = AutoBattleOperator(
                self.ctx,
                self.combat_repo,
                team_id=self.ctx.profile.hilbert_hotel.team_id,
                team_override=self._prepared_rotation,
            )
            battle_op.simulate(max_seconds=4.0)
            return "victory"

        self.ctx.current_screen = "battle"
        t0 = time.perf_counter()
        last_chk = 0.0
        last_assist_fallback = 0.0
        last_lock = 0.0
        misses = 0

        # Launch ZZZ-OD-style 30Hz async AV-fused flash watcher so hotel combat also reacts in ~35ms
        flash_watcher = AsyncFlashWatcher(
            self.ctx.controller,
            detector=FlashClassifierDetector(model_dir=self.ctx.assets_dir / "models" / "flash_classifier"),
            check_interval_sec=0.035,
            cooldown_sec=1.05,
            global_cooldown_sec=0.95,
            event_ttl_sec=0.45,
            enable_audio=getattr(self.ctx.profile.window, "enable_audio_visual_flash", True),
        )
        flash_watcher.start()

        def _react_to_flash_if_needed() -> bool:
            cue = flash_watcher.consume_flash()
            if cue == "parry_flash":
                self.ctx.log("[旅馆战斗] ⚡ 检测到黄光 → 右键谐振反击")
                self.ctx.controller.key_press("rmb", hold_sec=0.05)  # 黄光右键谐振/招架
                self.ctx.sleep(0.06)
                self.ctx.controller.key_press("lmb", hold_sec=0.05)
                return True
            if cue == "red_flash":
                self.ctx.log("[旅馆战斗] ⚡ 检测到红光 → Shift 闪避 + 左键闪避反击")
                self.ctx.controller.key_press("shift", hold_sec=0.05)  # 红光精准闪避
                self.ctx.sleep(0.06)
                self.ctx.controller.key_press("lmb", hold_sec=0.05)  # 快速左键闪避反击
                self.ctx.sleep(0.06)
                self.ctx.controller.key_press("lmb", hold_sec=0.05)
                return True
            return False

        fg_scope = self.ctx.controller.foreground_scope()
        fg_scope.__enter__()
        try:
            # Lock onto nearest enemy immediately at battle start
            _send_win32_middle_click(hold_sec=0.04)
            self.ctx.controller.key_press("w", hold_sec=0.25)

            while time.perf_counter() - t0 < max_seconds:
                if self.ctx.should_stop():
                    return "stopped"
                self.ctx.wait_if_paused()

                now = time.perf_counter()

                # 0. Preemptive 30Hz async Yellow/Red flash reaction
                _react_to_flash_if_needed()

                # 1. Ultra-lightweight victory check: ONLY 1 tiny top-left OCR every 3.2s (~0.09s)
                if now - last_chk >= 3.2:
                    last_chk = now
                    safe = mask_uid_region(self.ctx.controller.capture())
                    # Fast <1ms bottom-left energy check -> fire ready 2/3/4 assist skills immediately!
                    for ready_key in self._detect_ready_assist_slots(safe):
                        self.ctx.controller.key_press(ready_key, hold_sec=0.05)
                        self.ctx.sleep(0.04)

                    top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe, Rect(40, 35, 380, 345)))
                    if any(k in top for k in ("催化剂", "礼宾卡", "纪念品", "选择一扇门", "通关", "结算")):
                        return "victory"
                    if self._is_active_combat_objective(top) or self.detect_active_combat_visual(safe):
                        misses = 0
                    else:
                        # Only invoke full settlement check when combat objective vanished
                        if self._is_hotel_settled(safe):
                            return "settled"
                        misses += 1
                        if misses >= 2:
                            return "victory"

                # 2. Periodic re-lock (mmb) + short gap-close step (w) to stay on target
                if now - last_lock >= 3.0:
                    last_lock = now
                    _send_win32_middle_click(hold_sec=0.04)
                    self.ctx.controller.key_press("w", hold_sec=0.18)

                # 3. Fallback bottom-left 2/3/4 assist skill pulse every 4.2s (no-op if not full energy)
                if now - last_assist_fallback >= 4.2:
                    last_assist_fallback = now
                    for assist_key in ("2", "3", "4"):
                        if self.ctx.should_stop():
                            return "stopped"
                        if _react_to_flash_if_needed():
                            break
                        self.ctx.controller.key_press(assist_key, hold_sec=0.04)
                        self.ctx.sleep(0.04)

                # 4. Continuous Lead Character (Slot 1) aggressive combo string + preemptive flash checks
                if not _react_to_flash_if_needed():
                    self.ctx.controller.key_press("q", hold_sec=0.05)
                    self.ctx.sleep(0.04)
                if not _react_to_flash_if_needed():
                    self.ctx.controller.key_press("e", hold_sec=0.05)
                    self.ctx.sleep(0.06)
                for _hit_i in range(6):
                    if self.ctx.should_stop():
                        return "stopped"
                    if _react_to_flash_if_needed():
                        continue
                    self.ctx.controller.key_press("lmb", hold_sec=0.05)
                    self.ctx.sleep(0.07)
                if not _react_to_flash_if_needed():
                    self.ctx.controller.key_press("lmb", hold_sec=0.38)  # Charged Heavy Attack
                    self.ctx.sleep(0.06)
                for _ in range(2):
                    if self.ctx.should_stop():
                        return "stopped"
                    if _react_to_flash_if_needed():
                        continue
                    self.ctx.controller.key_press("lmb", hold_sec=0.05)
                    self.ctx.sleep(0.07)
                if not _react_to_flash_if_needed():
                    self.ctx.controller.key_press("f", hold_sec=0.05)  # Opportunistic execution

            return "timeout"
        finally:
            flash_watcher.stop()
            fg_scope.__exit__(None, None, None)
            self.ctx.log(
                f"[旅馆战斗] 异步红/黄光监测结束：采样 {flash_watcher.frames_checked} 帧，"
                f"黄光 {flash_watcher.yellow_detections} 次 / 红光 {flash_watcher.red_detections} 次"
                f"（音画融合 {flash_watcher.av_fused_detections} 次）"
            )

    def _try_grapple_if_prompted(self, safe_img: np.ndarray) -> bool:
        """If [F] 钩索 appears near top-center while moving across a room, press F to zip forward."""
        hits = self.ctx.vision.ocr_rect(safe_img, self.GRAPPLE_ROI)
        txt = " ".join(t for t, _, _ in hits)
        if any(k in txt for k in self.GRAPPLE_KEYWORDS):
            self.ctx.log(f"[旅馆] 检测到「{txt}」，按 F 触发钩锁快速接近")
            self.ctx.controller.key_press(self.GRAPPLE_KEY, hold_sec=0.08)
            self.ctx.sleep(1.1)
            return True
        return False

    def _find_door_by_priority(
        self,
        safe_img: np.ndarray,
        target_priority: int,
        *,
        inside_shop_done: bool = False,
        roi: Rect = DEFAULT_LABEL_ROI,
    ) -> tuple[str, Rect] | None:
        """Find a portal door strictly matching target_priority (never confusing '战斗·困难' P3 with '战斗' P2)."""
        hits = self.ctx.vision.ocr_rect(safe_img, roi)
        matches: list[tuple[str, Rect]] = []
        for txt, _c, rect in hits:
            if rect.x2 < 340 and rect.y2 < 345:
                continue
            if self.classify_door_label(txt, inside_shop_done=inside_shop_done) == target_priority:
                matches.append((txt, rect))
        if not matches:
            return None
        return min(matches, key=lambda item: abs(item[1].center.x - self.ALIGN_TARGET_X))

    def _center_door_in_place(
        self,
        target_priority: int,
        *,
        inside_shop_done: bool = False,
        roi: Rect = DEFAULT_LABEL_ROI,
        tol_px: int = 120,
        max_turns: int = 6,
    ) -> tuple[str, Rect] | None:
        """Strictly rotate camera IN PLACE (ZERO forward W) until the target-priority door is roughly centered."""
        last_hit: tuple[str, Rect] | None = None
        for _ in range(max_turns):
            if self.ctx.should_stop():
                return None
            safe = mask_uid_region(self.ctx.controller.capture())
            hit = self._find_door_by_priority(safe, target_priority, inside_shop_done=inside_shop_done, roi=roi)
            if hit is None:
                return last_hit
            last_hit = hit
            err_x = hit[1].center.x - self.target_align_x_for_y(hit[1].center.y, is_door=True)
            if abs(err_x) <= tol_px:
                return hit
            turn_dx = max(-1500, min(1500, int(err_x * 2.6)))
            self.ctx.controller.move_mouse_relative(dx=turn_dx, dy=0, steps=6)
            self.ctx.sleep(0.15)
        return last_hit

    def _strafe_align_door(
        self,
        target_priority: int,
        *,
        inside_shop_done: bool = False,
        roi: Rect = DEFAULT_LABEL_ROI,
        tol_px: int = 55,
        max_steps: int = 5,
    ) -> tuple[str, Rect] | None:
        """BetterGI-style lateral A/D alignment: slide left-offset character (x≈650) squarely in front of doorway."""
        last_hit: tuple[str, Rect] | None = None
        prev_abs_err: int | None = None
        for _ in range(max_steps):
            if self.ctx.should_stop():
                return None
            safe = mask_uid_region(self.ctx.controller.capture())
            hit = self._find_door_by_priority(safe, target_priority, inside_shop_done=inside_shop_done, roi=roi)
            if hit is None:
                return last_hit
            last_hit = hit
            target_x = self.target_align_x_for_y(hit[1].center.y, is_door=True)
            err_x = hit[1].center.x - target_x
            if abs(err_x) <= tol_px:
                return hit
            if abs(err_x) > 380 or (prev_abs_err is not None and abs(err_x) >= prev_abs_err - 8):
                # Finish fine-centering with camera if door is very far off or strafe saturated
                return self._center_door_in_place(
                    target_priority, inside_shop_done=inside_shop_done, roi=roi, tol_px=65, max_turns=3
                )
            prev_abs_err = abs(err_x)
            strafe_key = "d" if err_x > 0 else "a"
            hold = max(0.18, min(0.42, abs(err_x) / 480.0))
            self.ctx.controller.key_press(strafe_key, hold_sec=hold)
            self.ctx.sleep(0.14)
        return last_hit

    def _recover_stuck_via_grapple(
        self,
        target_priority: int,
        *,
        inside_shop_done: bool = False,
    ) -> bool:
        """Stuck recovery: pan camera IN PLACE to locate [F] 钩索, zip via F, then re-find & A/D-align target door."""
        self.ctx.log("[旅馆] 疑似卡住，原地旋转镜头寻找「F 钩索」脱困")
        found_grapple = False
        for sweep in range(10):
            if self.ctx.should_stop():
                return False
            safe = mask_uid_region(self.ctx.controller.capture())
            hits = self.ctx.vision.ocr_rect(safe, Rect(360, 40, 1560, 380))
            g_hit = next(((t, r) for t, _, r in hits if any(k in t for k in self.GRAPPLE_KEYWORDS)), None)
            if g_hit is not None:
                err_x = g_hit[1].center.x - self.ALIGN_TARGET_X
                if abs(err_x) > 120:
                    self.ctx.controller.move_mouse_relative(
                        dx=max(-1400, min(1400, int(err_x * 2.4))), dy=0, steps=6
                    )
                    self.ctx.sleep(0.14)
                self.ctx.log(f"[旅馆] 发现脱困钩索「{g_hit[0]}」，按 F 钩索飞跃并重新寻找目标门")
                self.ctx.controller.key_press(self.GRAPPLE_KEY, hold_sec=0.08)
                self.ctx.sleep(1.15)
                found_grapple = True
                break
            if sweep < 9:
                self.ctx.controller.move_mouse_relative(dx=1850, dy=0, steps=10)
                self.ctx.sleep(0.18)

        if not found_grapple:
            return False

        # After grapple landing, rotate IN PLACE to locate target door again & BetterGI A/D align
        for sweep in range(10):
            if self.ctx.should_stop():
                return False
            safe = mask_uid_region(self.ctx.controller.capture())
            if self._find_door_by_priority(safe, target_priority, inside_shop_done=inside_shop_done) is not None:
                self._center_door_in_place(target_priority, inside_shop_done=inside_shop_done, tol_px=120, max_turns=4)
                self._strafe_align_door(target_priority, inside_shop_done=inside_shop_done, tol_px=55, max_steps=6)
                return True
            if sweep < 9:
                self.ctx.controller.move_mouse_relative(dx=1850, dy=0, steps=10)
                self.ctx.sleep(0.18)
        return True

    def _find_matching_label(
        self,
        safe_img: np.ndarray,
        keywords: tuple[str, ...],
        roi: Rect = DEFAULT_LABEL_ROI,
    ) -> tuple[str, Rect] | None:
        hits = self.ctx.vision.ocr_rect(safe_img, roi)
        for kw in keywords:
            for txt, _c, rect in hits:
                # Never confuse top-left HUD quest text ("与目标交互后进行随机事件") with a 3D world label
                if rect.x2 < 360 and rect.y2 < 360:
                    continue
                if kw in txt:
                    return txt, rect
        return None

    def _center_target_in_place(
        self,
        keywords: tuple[str, ...],
        *,
        roi: Rect = DEFAULT_LABEL_ROI,
        tol_px: int = 65,
        max_turns: int = 6,
    ) -> tuple[str, Rect] | None:
        """Strictly rotate camera IN PLACE (ZERO forward W) until target label is centered."""
        last_hit: tuple[str, Rect] | None = None
        for _ in range(max_turns):
            if self.ctx.should_stop():
                return None
            safe = mask_uid_region(self.ctx.controller.capture())
            hit = self._find_matching_label(safe, keywords, roi=roi)
            if hit is None:
                return last_hit
            last_hit = hit
            err_x = hit[1].center.x - self.target_align_x_for_y(hit[1].center.y, is_door=False)
            if abs(err_x) <= tol_px:
                return hit
            turn_dx = max(-1500, min(1500, int(err_x * 2.6)))
            self.ctx.controller.move_mouse_relative(dx=turn_dx, dy=0, steps=6)
            self.ctx.sleep(0.16)
        return last_hit

    def _scan_360_for_label_in_place(
        self,
        keywords: tuple[str, ...],
        *,
        roi: Rect = DEFAULT_LABEL_ROI,
    ) -> tuple[str, Rect] | None:
        """Pure in-place 360° scan for a specific room interactable label, then center IN PLACE."""
        for sweep in range(11):
            if self.ctx.should_stop():
                return None
            safe = mask_uid_region(self.ctx.controller.capture())
            hit = self._find_matching_label(safe, keywords, roi=roi)
            if hit is not None:
                return self._center_target_in_place(keywords, roi=roi)
            if sweep < 10:
                self.ctx.controller.move_mouse_relative(dx=1850, dy=0, steps=10)
                self.ctx.sleep(0.22)
        return None

    @staticmethod
    def detect_interact_ribbon_visual(frame: np.ndarray) -> bool:
        """Sub-millisecond (<0.5ms) OpenCV detector for the universal [F] double-gold-border interact ribbon.

        Live-calibrated at 1920x1080: every interact prompt (开启事件 / 购买 / 恢复生命值 / 开启战斗 / 进入)
        renders two horizontal gold border lines separated by ~56px (e.g. y=535..536 & y=591..592) spanning
        x=1020..1260 with a darker translucent interior. Works for single or stacked prompts in y=490..650.
        """
        if frame is None or frame.size == 0:
            return False
        fh, fw = frame.shape[:2]
        if fh < 660 or fw < 1280:
            return False
        banner = frame[490:650, 1020:1260]
        hsv = cv2.cvtColor(banner, cv2.COLOR_BGR2HSV)
        gold_mask = (
            (hsv[:, :, 0] >= 14)
            & (hsv[:, :, 0] <= 40)
            & (hsv[:, :, 1] >= 55)
            & (hsv[:, :, 2] >= 115)
        )
        row_gold = gold_mask.mean(axis=1)
        gold_rows = np.where(row_gold >= 0.22)[0]
        if gold_rows.size < 2:
            return False
        # Verify a razor-thin top/bottom gold border pair separated by 50..62px around a DARK, NON-GOLD interior
        # (rejects warm-toned stone floors / wooden walls where the entire interior is also tan/gold!)
        sat_ch = hsv[:, :, 1]
        val_ch = hsv[:, :, 2]
        for r_top in gold_rows:
            partners = gold_rows[(gold_rows >= r_top + 50) & (gold_rows <= r_top + 62)]
            if partners.size > 0:
                r_bot = int(partners[0])
                interior_gold = gold_mask[int(r_top) + 6 : r_bot - 6, :]
                interior_sat = sat_ch[int(r_top) + 6 : r_bot - 6, :]
                interior_val = val_ch[int(r_top) + 6 : r_bot - 6, :]
                if (
                    interior_val.size > 0
                    and float(interior_gold.mean()) < 0.06
                    and float(interior_sat.mean()) < 65.0
                    and float(interior_val.mean()) < 120.0
                ):
                    return True
        return False

    def _read_interact_prompt(self, safe_img: np.ndarray) -> str:
        """Fast OCR strictly on the compact [F] interact prompt ROI (~25ms per check)."""
        hits = self.ctx.vision.ocr_rect(safe_img, self.INTERACT_PROMPT_ROI)
        return " ".join(t for t, _, _ in hits)

    def _has_valid_f_prompt(
        self,
        safe_img: np.ndarray,
        *,
        exclude_keywords: tuple[str, ...] = DEFAULT_PROMPT_EXCLUDE,
        prompt_keywords: tuple[str, ...] | None = None,
    ) -> tuple[bool, str]:
        """Detect ANY actionable [F] interact prompt via visual ribbon + keycap OCR, filtering only blacklist."""
        visual_hit = self.detect_interact_ribbon_visual(safe_img)
        hits = self.ctx.vision.ocr_rect(safe_img, self.INTERACT_PROMPT_ROI)
        joined = " ".join(t for t, _, _ in hits)

        # Blacklist filter: skip grapple, optional buff, or explicitly excluded nearby interactables
        if any(ex in joined for ex in exclude_keywords):
            return False, joined

        # Keycap 'F' inside the exact [F] badge zone (x=910..985, y=495..640)
        has_f_keycap = any(
            t.strip().upper() == "F" and 910 <= r.center.x <= 985 and 495 <= r.center.y <= 640
            for t, _, r in hits
        )
        # Visual ribbon MUST be corroborated by either the [F] keycap or readable prompt text (never empty floor!)
        if has_f_keycap or (visual_hit and bool(joined.strip())):
            return True, (joined or "F")

        # Fallback: OCR saw explicit interact keyword inside the prompt ribbon even if gold border dimmed
        if prompt_keywords and any(k in joined for k in prompt_keywords):
            return True, joined
        return False, joined

    def _walk_forward_with_f_brake(
        self,
        max_hold_sec: float,
        *,
        exclude_keywords: tuple[str, ...] = DEFAULT_PROMPT_EXCLUDE,
        prompt_keywords: tuple[str, ...] | None = None,
    ) -> tuple[bool, str]:
        """Hold W while polling the <0.5ms visual [F] ribbon at ~50Hz; brake immediately (<25ms) on appearance!"""
        if self.ctx.dry_run:
            self.ctx.controller.key_press("w", hold_sec=max_hold_sec)
            return False, ""

        deadline = time.perf_counter() + max(0.05, max_hold_sec)
        hit_visual = False
        self.ctx.controller.key_down("w")
        try:
            while time.perf_counter() < deadline and not self.ctx.should_stop():
                fi = self.ctx.controller.capture_fast()
                if self.detect_interact_ribbon_visual(fi):
                    hit_visual = True
                    break
                time.sleep(0.02)
        finally:
            self.ctx.controller.key_up("w")

        if hit_visual:
            time.sleep(0.04)
            chk = mask_uid_region(self.ctx.controller.capture())
            ok, txt = self._has_valid_f_prompt(
                chk, exclude_keywords=exclude_keywords, prompt_keywords=prompt_keywords
            )
            if ok:
                return True, txt
        return False, ""

    def _press_f_and_verify_interaction(
        self,
        before_top: str,
        prompt_keywords: tuple[str, ...],
        target_label: str,
        *,
        exclude_keywords: tuple[str, ...] = DEFAULT_PROMPT_EXCLUDE,
    ) -> bool:
        """Press F and verify the event/shop/heal/battle interaction actually triggered (retrying if F stayed visible)."""
        for f_try in range(3):
            if self.ctx.should_stop():
                return False
            self.ctx.controller.key_press("f", hold_sec=0.09)
            self.ctx.sleep(0.85)
            after = mask_uid_region(self.ctx.controller.capture())
            if self._is_hotel_settled(after):
                return True
            bot_right = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(after, Rect(1700, 900, 1915, 1065)))
            # Dialogue / Shop UI / Card selection / Loading hides the 3D sprint/jump HUD immediately!
            if not any(k in bot_right for k in ("冲刺", "跳跃", "缓行")):
                return True
            after_top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(after, Rect(40, 35, 380, 345)))
            if before_top and after_top and after_top != before_top and "选择一扇门" in after_top:
                return True
            # Shop NPC interaction MUST actually leave 3D HUD (open Shop UI / NPC dialogue) — never falsely succeed in 3D!
            if any(k in target_label for k in ("补给", "商店", "商人")):
                top_ui = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(after, Rect(60, 25, 420, 120)))
                buy_ui = self.ctx.vision.find_text(after, Rect(1520, 930, 1820, 1040), "购买", lcs_threshold=0.6)
                if any(k in top_ui for k in ("商店", "补给", "售货")) or buy_ui.found:
                    return True
                self.ctx.log(f"[旅馆] 按 F 后仍停留在 3D 场景未打开商店界面，重试按 F ({f_try + 2}/3)")
                continue

            # Check if F prompt disappeared (e.g. instant heal table or combat started)
            still_has_f, rem_prompt = self._has_valid_f_prompt(
                after, exclude_keywords=exclude_keywords, prompt_keywords=prompt_keywords
            )
            if not still_has_f:
                if any(k in target_label for k in ("生命", "命值", "恢复", "回复", "战斗", "首领")):
                    return True
                if "与目标交互" not in after_top:
                    return True
                return False
            self.ctx.log(f"[旅馆] 按 F 后提示「{rem_prompt}」仍在，重试按 F ({f_try + 2}/3)")
        return False

    def _walk_to_interactable_and_press_f(
        self,
        label_keywords: tuple[str, ...],
        prompt_keywords: tuple[str, ...],
        *,
        max_steps: int = 28,
        exclude_keywords: tuple[str, ...] = DEFAULT_PROMPT_EXCLUDE,
    ) -> bool:
        """Align right-offset character to in-room target, approach with 50Hz visual [F] instant braking,
        press F on ANY non-blacklisted [F] prompt, and verify interaction (backstep on true overshoot).
        """
        safe_init = mask_uid_region(self.ctx.controller.capture())
        before_top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_init, Rect(40, 35, 380, 345)))

        # Fast path: already standing at [F] prompt -> trigger immediately!
        has_init_f, init_prompt = self._has_valid_f_prompt(
            safe_init, exclude_keywords=exclude_keywords, prompt_keywords=prompt_keywords
        )
        if has_init_f:
            self.ctx.log(f"[旅馆] 已在目标交互点旁，识别到 [F]「{init_prompt}」，立即按 F 交互")
            if self._press_f_and_verify_interaction(
                before_top, prompt_keywords, label_keywords[0], exclude_keywords=exclude_keywords
            ):
                return True

        hit = self._scan_360_for_label_in_place(label_keywords)
        if hit is None:
            return False
        self.ctx.log(f"[旅馆] 原地锁定室内目标「{hit[0]}」(x={hit[1].center.x}, y={hit[1].center.y})，直线靠近交互")

        stalled_steps = 0
        miss_streak = 0
        overshoot_recoveries = 0
        last_y: int | None = hit[1].center.y
        strafe_dir = "a"
        for _step in range(max_steps):
            if self.ctx.should_stop():
                return False
            safe = mask_uid_region(self.ctx.controller.capture())
            has_f, prompt = self._has_valid_f_prompt(
                safe, exclude_keywords=exclude_keywords, prompt_keywords=prompt_keywords
            )
            if has_f:
                self.ctx.log(f"[旅馆] 到达「{hit[0]}」旁，识别到 [F]「{prompt}」，立即按 F 交互")
                if self._press_f_and_verify_interaction(
                    before_top, prompt_keywords, hit[0], exclude_keywords=exclude_keywords
                ):
                    return True

            cur = self._find_matching_label(safe, label_keywords)
            if cur is not None:
                miss_streak = 0
                if abs(cur[1].center.x - self.target_align_x_for_y(cur[1].center.y, is_door=False)) > 70:
                    self._center_target_in_place(label_keywords, tol_px=45, max_turns=4)
                    post_turn = mask_uid_region(self.ctx.controller.capture())
                    has_post_f, post_prompt = self._has_valid_f_prompt(
                        post_turn, exclude_keywords=exclude_keywords, prompt_keywords=prompt_keywords
                    )
                    if has_post_f:
                        self.ctx.log(f"[旅馆] 对齐后识别到 [F]「{post_prompt}」，立即按 F 交互")
                        if self._press_f_and_verify_interaction(
                            before_top, prompt_keywords, hit[0], exclude_keywords=exclude_keywords
                        ):
                            return True
                    continue
                if last_y is not None and abs(cur[1].center.y - last_y) <= 6:
                    stalled_steps += 1
                else:
                    stalled_steps = 0
                last_y = cur[1].center.y
                if stalled_steps >= 5:
                    self.ctx.log(f"[旅馆] 靠近「{hit[0]}」受阻（疑似桌子），向 {strafe_dir.upper()} 绕行")
                    self.ctx.controller.key_press("s", hold_sec=0.25)
                    self.ctx.controller.key_press(strafe_dir, hold_sec=0.65)
                    self.ctx.controller.key_press("w", hold_sec=0.35)
                    strafe_dir = "d" if strafe_dir == "a" else "a"
                    stalled_steps = 0
                    self._center_target_in_place(label_keywords, tol_px=45, max_turns=4)
                    continue
                # Hold W with 50Hz visual [F] instant braking so we freeze within <25ms the moment [F] appears!
                step_hold = 0.28 if cur[1].center.y > 270 else 0.18
                braked, braked_prompt = self._walk_forward_with_f_brake(
                    step_hold, exclude_keywords=exclude_keywords, prompt_keywords=prompt_keywords
                )
                if braked:
                    self.ctx.log(f"[旅馆] ⚡ 50Hz 视觉急停命中 [F]「{braked_prompt}」，立即按 F 交互")
                    if self._press_f_and_verify_interaction(
                        before_top, prompt_keywords, hit[0], exclude_keywords=exclude_keywords
                    ):
                        return True
                self.ctx.sleep(0.04)
            else:
                # Guard against 1-frame translucent label OCR flicker before assuming overshoot!
                miss_streak += 1
                if miss_streak < 2:
                    self.ctx.sleep(0.10)
                    continue
                miss_streak = 0
                overshoot_recoveries += 1
                self.ctx.log(f"[旅馆] 目标标签离开视野，轻退一步检测 [F] 提示（恢复 {overshoot_recoveries}/3）")
                self.ctx.controller.key_press("s", hold_sec=0.22)
                self.ctx.sleep(0.08)
                back_frame = mask_uid_region(self.ctx.controller.capture())
                has_back_f, back_prompt = self._has_valid_f_prompt(
                    back_frame, exclude_keywords=exclude_keywords, prompt_keywords=prompt_keywords
                )
                if has_back_f:
                    self.ctx.log(f"[旅馆] 后退一步命中 [F]「{back_prompt}」，按 F 交互")
                    if self._press_f_and_verify_interaction(
                        before_top, prompt_keywords, hit[0], exclude_keywords=exclude_keywords
                    ):
                        return True
                if overshoot_recoveries >= 3:
                    return False
                self.ctx.controller.key_press("s", hold_sec=0.32)
                self.ctx.sleep(0.12)
                re_hit = self._scan_360_for_label_in_place(label_keywords)
                if re_hit is not None:
                    hit = re_hit
                    last_y = re_hit[1].center.y
                    stalled_steps = 0
        return False

    def _read_shop_currency(self, safe_img: np.ndarray) -> int | None:
        hits = self.ctx.vision.ocr_rect(safe_img, self.SHOP_CURRENCY_RECT)
        for txt, _, _ in hits:
            m = re.search(r"\d+", txt.replace(",", ""))
            if m:
                return int(m.group(0))
        return None

    def _handle_supply_shop_room(self, preferred_catalysts: list[str]) -> bool:
        """Supply Shop Room flow:
        1) Click/interact '恢复生命值' on the table to heal full HP.
        2) Talk to Shop NPC ('补给商店') and buy the first few affordable items until unable to buy.
        3) Exit shop UI cleanly and return True so exit door scanning ignores interior shop labels.
        """
        if self.ctx.dry_run:
            return True

        self.ctx.log("[旅馆] 进入「补给商店」房间：先回复全部生命，再与 NPC 对话购买补给")

        # 1. Heal full HP at the table (skip 360° scan if heal label is already gone while 补给商店 is visible!)
        init_shop_frame = mask_uid_region(self.ctx.controller.capture())
        init_shop_hits = self.ctx.vision.ocr_rect(init_shop_frame, DEFAULT_LABEL_ROI)
        init_shop_labels = " ".join(
            t for t, _, r in init_shop_hits if not (r.x2 < 360 and r.y2 < 360)
        )
        should_try_heal = (
            any(k in init_shop_labels for k in ("恢复生命", "回复生命", "生命值", "命值", "恢复"))
            or not any(k in init_shop_labels for k in ("补给商店", "补给", "商店"))
        )
        healed = False
        if should_try_heal:
            healed = self._walk_to_interactable_and_press_f(
                ("恢复生命", "回复生命", "生命值", "命值", "恢复"),
                ("恢复", "回复", "生命", "交互", "使用"),
                max_steps=28,
                exclude_keywords=("钩索", "抓取", "牵引", "飞跃", "激励", "购买", "商店", "补给"),
            )
        if healed:
            self.ctx.log("[旅馆] ✅ 已点击桌上回复全部生命，后退侧移绕开桌子前往 NPC")
            self.ctx.controller.key_press("s", hold_sec=0.45)
            self.ctx.controller.key_press("a", hold_sec=0.55)
            self.ctx.sleep(0.4)

        # 2. Walk to Shop NPC and open shop UI (accept ANY non-blacklisted [F] prompt via 50Hz visual brake!)
        opened_shop = self._walk_to_interactable_and_press_f(
            ("补给商店", "商店", "补给", "商人"),
            ("补给", "商店", "对话", "购买", "交互", "交谈"),
            max_steps=28,
            exclude_keywords=("钩索", "抓取", "牵引", "飞跃", "激励", "恢复", "回复", "生命"),
        )
        if not opened_shop:
            return True

        # Advance any brief NPC greeting until shop UI opens (up to 5 taps)
        in_shop_ui = False
        for _ in range(5):
            if self.ctx.should_stop():
                return True
            safe = mask_uid_region(self.ctx.controller.capture())
            top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe, Rect(60, 25, 420, 120)))
            buy_btn = self.ctx.vision.find_text(safe, Rect(1520, 930, 1820, 1040), "购买", lcs_threshold=0.6)
            if any(k in top for k in ("商店", "补给", "售货")) or buy_btn.found:
                in_shop_ui = True
                break
            opts = self.ctx.vision.ocr_rect(safe, Rect(1180, 380, 1840, 800))
            if opts:
                opts.sort(key=lambda item: item[2].y1)
                self.ctx.log(f"[旅馆] 商店 NPC 对话选择第 1 项「{opts[0][0]}」")
                self.ctx.controller.click(opts[0][2].center)
                self.ctx.sleep(1.0)
            else:
                self.ctx.controller.click(Point(960, 880))
                self.ctx.sleep(0.7)

        if in_shop_ui:
            self._buy_affordable_shop_items(preferred_catalysts)
            self._close_shop_ui()

        self.ctx.log("[旅馆] 补给商店流程完成，后退侧移绕开商店 NPC 准备转向出口门进入下一房间")
        self.ctx.controller.key_press("s", hold_sec=0.45)
        self.ctx.controller.key_press("d", hold_sec=0.75)
        self.ctx.sleep(0.18)
        return True

    def _close_shop_ui(self) -> bool:
        """Close the Supply Shop UI cleanly via Esc / top-left back button until 3D exploration HUD returns."""
        for attempt in range(5):
            if self.ctx.should_stop():
                return False
            safe = mask_uid_region(self.ctx.controller.capture())
            top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe, Rect(60, 25, 420, 120)))
            buy_btn = self.ctx.vision.find_text(safe, Rect(1520, 930, 1820, 1040), "购买", lcs_threshold=0.6)
            bot_right = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe, Rect(1700, 900, 1915, 1065)))
            if (
                not any(k in top for k in ("商店", "补给", "售货"))
                and not buy_btn.found
                and any(k in bot_right for k in ("冲刺", "跳跃", "缓行"))
            ):
                return True
            if attempt in (1, 3):
                self.ctx.controller.click(self.SHOP_BACK_POINT)
            else:
                self.ctx.controller.key_press("esc", hold_sec=0.06)
            self.ctx.sleep(0.95)
        return False

    def _buy_affordable_shop_items(self, preferred_catalysts: list[str]) -> int:
        """Buy affordable items from the 1080p Supply Shop shelves, stopping when currency is depleted."""
        bought = 0
        consecutive_fails = 0
        last_known_bal: int | None = None
        for idx, pt in enumerate(self.SHOP_ITEM_POINTS):
            if self.ctx.should_stop():
                break
            before_frame = mask_uid_region(self.ctx.controller.capture())
            bal_now = self._read_shop_currency(before_frame)
            bal_before = bal_now if bal_now is not None else last_known_bal
            if bal_before is not None:
                last_known_bal = bal_before
                if bal_before < 100:
                    self.ctx.log(f"[旅馆] 当前旅馆币余额 {bal_before} 较低，结束采购")
                    break

            self.ctx.controller.click(pt)
            self.ctx.sleep(0.35)
            sel_frame = mask_uid_region(self.ctx.controller.capture())
            buy_hit = self.ctx.vision.find_text(sel_frame, Rect(1520, 930, 1820, 1040), "购买", lcs_threshold=0.6)
            self.ctx.controller.click(buy_hit.center if (buy_hit.found and buy_hit.center) else self.SHOP_BUY_POINT)
            self.ctx.sleep(1.10)

            after = mask_uid_region(self.ctx.controller.capture())
            # Dismiss any reward / confirmation popup if triggered
            close_hint = self.ctx.vision.find_text(after, Rect(740, 820, 1180, 1020), "点击空白处关闭", lcs_threshold=0.6)
            if close_hint.found:
                self.ctx.controller.click(Point(960, 880))
                self.ctx.sleep(0.55)
            else:
                confirm_pop = self.ctx.vision.find_text(after, Rect(860, 620, 1320, 820), "确认", lcs_threshold=0.6)
                if confirm_pop.found and confirm_pop.center:
                    self.ctx.controller.click(confirm_pop.center)
                    self.ctx.sleep(0.75)

            self._handle_card_selection_screens(preferred_catalysts)
            # Capture a FRESH frame after dismissing popups/cards; if header still occluded by toast, tap blank once
            after_fresh = mask_uid_region(self.ctx.controller.capture())
            bal_after = self._read_shop_currency(after_fresh)
            if bal_after is None:
                self.ctx.controller.click(Point(960, 880))
                self.ctx.sleep(0.45)
                after_fresh = mask_uid_region(self.ctx.controller.capture())
                bal_after = self._read_shop_currency(after_fresh)
            if bal_after is not None:
                last_known_bal = bal_after
            if bal_before is not None and bal_after is not None and bal_after < bal_before:
                bought += 1
                consecutive_fails = 0
                self.ctx.log(f"[旅馆] ✅ 购入商店第 {idx + 1} 件商品（余额 {bal_before} → {bal_after}）")
            else:
                consecutive_fails += 1
                if consecutive_fails >= 4:
                    self.ctx.log(f"[旅馆] 连续 {consecutive_fails} 项无法购买（余额 {bal_after}），退出商店")
                    break
        return bought

    def _handle_random_event_dialogue(self, preferred_catalysts: list[str]) -> bool:
        """Advance random event dialogue, always picking the 1st dialogue option until dialogue ends."""
        if self.ctx.dry_run:
            return True
        acted = False
        for _ in range(28):
            if self.ctx.should_stop():
                return acted
            safe = mask_uid_region(self.ctx.controller.capture())
            if self._is_hotel_settled(safe):
                return True

            # Handle any Catalyst / Concierge / Souvenir popup triggered by the event
            if self._handle_card_selection_screens(preferred_catalysts) > 0:
                acted = True
                continue

            # Check for "点击空白处关闭" reward/souvenir toast first
            close_hint = self.ctx.vision.find_text(safe, Rect(740, 820, 1180, 1020), "点击空白处关闭", lcs_threshold=0.6)
            if close_hint.found:
                self.ctx.log("[旅馆] 关闭随机事件奖励弹窗")
                self.ctx.controller.click(Point(960, 880))
                self.ctx.sleep(0.9)
                acted = True
                continue

            # Check if 3D exploration HUD ("选择一扇门" / "冲刺" / "跳跃") is back -> dialogue ended!
            top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe, Rect(40, 35, 380, 345)))
            bot_right = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe, Rect(1700, 900, 1915, 1065)))
            if "选择一扇门" in top or any(k in bot_right for k in ("冲刺", "跳跃", "缓行")):
                break

            # Look for dialogue choice buttons on the right -> ALWAYS pick the FIRST (topmost) option!
            opts = self.ctx.vision.ocr_rect(safe, Rect(1180, 380, 1840, 800))
            valid_opts = [o for o in opts if len(o[0].strip()) >= 2]
            if valid_opts:
                valid_opts.sort(key=lambda item: item[2].y1)
                first_txt, _c, first_rect = valid_opts[0]
                self.ctx.log(f"[旅馆] 随机事件对话：选择第 1 个选项「{first_txt}」")
                self.ctx.controller.click(first_rect.center)
                self.ctx.sleep(1.0)
                acted = True
                continue

            # Check narrative text box (filter out single-char HUD noise like '米')
            narr_hits = self.ctx.vision.ocr_rect(safe, Rect(580, 825, 1360, 945))
            meaningful_narr = [t.strip() for t, _, _ in narr_hits if len(t.strip()) >= 3]
            if meaningful_narr:
                self.ctx.controller.click(Point(960, 880))
                self.ctx.sleep(0.75)
                acted = True
                continue

            # Fallback: click once if neither HUD nor dialogue text matched yet (mid-transition)
            self.ctx.controller.click(Point(960, 880))
            self.ctx.sleep(0.75)
            acted = True
        return acted

    @staticmethod
    def compute_viewport_motion_diff(frame_a: np.ndarray, frame_b: np.ndarray) -> float:
        """Measure mean pixel motion in central 3D viewport (excluding HUD) to detect wall/door-leaf collisions."""
        if frame_a is None or frame_b is None or frame_a.size == 0 or frame_b.size == 0:
            return 999.0
        fh = min(frame_a.shape[0], frame_b.shape[0])
        fw = min(frame_a.shape[1], frame_b.shape[1])
        y1, y2 = int(fh * 0.18), int(fh * 0.80)
        x1, x2 = int(fw * 0.20), int(fw * 0.82)
        if x2 <= x1 or y2 <= y1:
            return 999.0
        return float(cv2.absdiff(frame_a[y1:y2, x1:x2], frame_b[y1:y2, x1:x2]).mean())

    @staticmethod
    def detect_portal_glow_x(
        safe_img: np.ndarray,
        around_x: int = 800,
        half_width: int = 240,
    ) -> int | None:
        """Locate the horizontal center of the open portal's bright-white doorway glow closest to around_x.

        Uses contiguous horizontal run splitting so adjacent portals in wide halls never interfere,
        and works both across huge rooms (distant small glow) and right at the threshold (wide glow).
        """
        if safe_img is None or safe_img.size == 0:
            return None
        fh, fw = safe_img.shape[:2]
        x1 = max(140, min(fw - 1, int(around_x) - half_width))
        x2 = max(x1 + 1, min(fw - 140, int(around_x) + half_width))
        y1, y2 = max(0, min(fh, 290)), max(0, min(fh, 760))
        crop = safe_img[y1:y2, x1:x2]
        if crop.size == 0:
            return None
        hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        glow = (hsv[:, :, 2] >= 200) & (hsv[:, :, 1] <= 55)
        col_counts = glow.sum(axis=0)
        active_cols = np.where(col_counts >= 14)[0]
        if active_cols.size < 18:
            return None
        runs: list[tuple[int, int]] = []
        run_start = int(active_cols[0])
        run_prev = int(active_cols[0])
        for c_raw in active_cols[1:]:
            c = int(c_raw)
            if c - run_prev > 15:
                runs.append((run_start, run_prev))
                run_start = c
            run_prev = c
        runs.append((run_start, run_prev))
        valid = [(a, b) for a, b in runs if 18 <= (b - a + 1) <= 1500]
        if not valid:
            return None
        best = min(valid, key=lambda r: abs((x1 + (r[0] + r[1]) / 2.0) - around_x))
        return int(x1 + (best[0] + best[1]) / 2.0)

    def _escape_door_trap(
        self,
        target_prio: int,
        strafe_dir: str,
        *,
        inside_shop_done: bool = False,
        reason: str = "门板/墙体受阻",
    ) -> bool:
        """Escape an inward-swinging door-leaf V-trap: ALWAYS back out with S FIRST, then strafe & 360° re-aim."""
        self.ctx.log(
            f"[旅馆] 🚧 检测到{reason}，执行防卡门脱困：先长按 S 后退退出门板死角 → 向 {strafe_dir.upper()} 绕门重瞄"
        )
        # 1. Back straight out of the V-pocket between wall & open door leaf
        self.ctx.controller.key_press("s", hold_sec=0.85)
        self.ctx.sleep(0.15)
        # 2. Sidestep toward the open side of the doorway (alternating D / A across retries)
        self.ctx.controller.key_press(strafe_dir, hold_sec=0.90)
        self.ctx.sleep(0.15)
        self.ctx.controller.key_press("w", hold_sec=0.25)
        self.ctx.sleep(0.14)

        # 3. Re-acquire the target door in place (current view first, then 360° sweep)
        re_hit = self._center_door_in_place(
            target_prio, inside_shop_done=inside_shop_done, tol_px=120, max_turns=4
        )
        if re_hit is None:
            for _sw in range(10):
                if self.ctx.should_stop():
                    return False
                sc = mask_uid_region(self.ctx.controller.capture())
                if self._find_door_by_priority(sc, target_prio, inside_shop_done=inside_shop_done) is not None:
                    re_hit = self._center_door_in_place(
                        target_prio, inside_shop_done=inside_shop_done, tol_px=120, max_turns=4
                    )
                    break
                self.ctx.controller.move_mouse_relative(dx=1850, dy=0, steps=10)
                self.ctx.sleep(0.18)
        if re_hit is None:
            return False
        self._strafe_align_door(target_prio, inside_shop_done=inside_shop_done, tol_px=55, max_steps=3)
        return True

    def _enter_next_portal_door(self, *, inside_shop_done: bool = False) -> bool:
        """Scan IN PLACE (ZERO forward W) to discover doors, pick highest priority, center IN PLACE, and walk."""
        if self.ctx.dry_run:
            self.ctx.click_area("hilbert_hotel", "房间节点1", wait_sec=0.3)
            return True

        before_prog = self._read_room_progress()
        discovered: list[PortalCandidate] = []
        current_sweep = 0

        # Phase 1: Pure IN-PLACE scan (ZERO forward W) — NEVER spin away if door(s) are already visible!
        for scan_pass in range(2):
            peeked_sibling = False
            for sweep in range(10):
                if self.ctx.should_stop():
                    return False
                current_sweep = sweep
                safe = mask_uid_region(self.ctx.controller.capture())
                hits = self.ctx.vision.ocr_rect(safe, DEFAULT_LABEL_ROI)
                frame_doors: list[PortalCandidate] = []
                for txt, _c, rect in hits:
                    if rect.x2 < 340 and rect.y2 < 345:
                        continue
                    prio = self.classify_door_label(txt, inside_shop_done=inside_shop_done)
                    if prio is not None:
                        cand = PortalCandidate(priority=prio, label=txt, sweep_step=sweep, rect=rect)
                        discovered.append(cand)
                        frame_doors.append(cand)
                if discovered:
                    # Stop immediately if:
                    # - Any door is already visible on the initial screen (sweep == 0), OR
                    # - Top-priority Boss (P0) / Shop / Event (P1) was found, OR
                    # - We already discovered >=2 distinct doors (all doors on the exit wall), OR
                    # - Already peeked once for a sibling door, OR the found door isn't clipped at the far right edge.
                    distinct_labels = {d.label for d in discovered}
                    clipped_right_only = (
                        sweep > 0
                        and not peeked_sibling
                        and len(distinct_labels) == 1
                        and len(frame_doors) == 1
                        and frame_doors[0].rect.center.x > 1450
                    )
                    if not clipped_right_only:
                        break
                    peeked_sibling = True
                    self.ctx.controller.move_mouse_relative(dx=1100, dy=0, steps=6)
                    self.ctx.sleep(0.18)
                    continue
                if sweep < 9:
                    self.ctx.controller.move_mouse_relative(dx=1850, dy=0, steps=10)
                    self.ctx.sleep(0.20)
            if discovered:
                break
            if scan_pass == 0:
                self.ctx.log("[旅馆] 原地 360° 未见门标签（可能贴门/贴墙），后退一步再原地重扫")
                self.ctx.controller.key_press("s", hold_sec=0.85)
                self.ctx.sleep(0.22)

        if not discovered:
            self.ctx.log("[旅馆] ⚠ 原地重扫仍未识别到下一扇门标签")
            return False

        # Pick best door by priority: 0 (Boss) < 1 (Shop/Event) < 2 (Normal Combat) < 3 (Challenge Combat)
        best = min(discovered, key=lambda d: (d.priority, abs(d.rect.center.x - self.ALIGN_TARGET_X)))
        unique_summary = ", ".join(sorted({f"{d.label}(P{d.priority})" for d in discovered}))
        self.ctx.log(
            f"[旅馆] 原地扫描发现门：[{unique_summary}] → 优先选择「{best.label}」(P{best.priority})"
        )

        # Phase 2: Closed-loop IN-PLACE rotation back to chosen door priority until visible & centered (ZERO W!)
        target_prio = best.priority
        if best.sweep_step != current_sweep:
            delta_steps = best.sweep_step - current_sweep
            if delta_steps > 5:
                delta_steps -= 10
            elif delta_steps < -5:
                delta_steps += 10
            step_dir = 1850 if delta_steps > 0 else -1850
            for _ in range(10):
                safe_chk = mask_uid_region(self.ctx.controller.capture())
                if self._find_door_by_priority(safe_chk, target_prio, inside_shop_done=inside_shop_done) is not None:
                    break
                self.ctx.controller.move_mouse_relative(dx=step_dir, dy=0, steps=10)
                self.ctx.sleep(0.18)

        centered = self._center_door_in_place(target_prio, inside_shop_done=inside_shop_done, tol_px=120, max_turns=6)
        if centered is None:
            self.ctx.log(f"[旅馆] 未能原地重新锁定「{best.label}」(P{target_prio})，取消盲走")
            return False

        # BetterGI-style Stage 2: Lateral A/D strafe to align character onto the doorway centerline!
        aligned = self._strafe_align_door(target_prio, inside_shop_done=inside_shop_done, tol_px=55, max_steps=6)
        if aligned is not None:
            centered = aligned

        self.ctx.log(f"[旅馆] 已通过镜头+左右平移对齐「{centered[0]}」正中 (P{target_prio}, x={centered[1].center.x})，开始直走")

        # Phase 3: Walk directly straight into the target portal (no false grapple spins on distant doors!)
        blocked_steps = 0
        lost_steps = 0
        escape_attempts = 0
        last_label_y: int | None = centered[1].center.y
        last_aim_x: int = centered[1].center.x
        anchor_y: int | None = centered[1].center.y
        steps_since_anchor = 0
        last_motion_diff: float = 999.0
        strafe_dir = "d"
        used_grapple = False
        used_stuck_grapple = False
        for _ in range(38):
            if self.ctx.should_stop():
                return False
            safe = mask_uid_region(self.ctx.controller.capture())
            # Room-transition fade guard: don't misinterpret white/black loading screen as stuck
            frame_mean = float(safe.mean()) if safe.size > 0 else 128.0
            if frame_mean < 16.0 or frame_mean > 238.0:
                self.ctx.sleep(0.8)
                new_prog = self._read_room_progress()
                if new_prog and before_prog and new_prog != before_prog:
                    self.ctx.log(f"[旅馆] 过场结束，已进入下一房间：{before_prog} → {new_prog}")
                    return True
                continue

            all_hits = self.ctx.vision.ocr_rect(safe, Rect(20, 10, 1915, 680))

            # Extract top-left progress/objective, grapple prompt, interact prompt, and strict-priority door in 1 pass
            cur_prog = ""
            top_parts: list[str] = []
            prompt_parts: list[str] = []
            grapple_x: int | None = None
            door_candidates: list[tuple[str, Rect]] = []
            for txt, _c, rect in all_hits:
                if rect.x1 < 380 and rect.y2 < 350:
                    top_parts.append(txt)
                    if rect.x1 < 185 and 115 <= rect.y1 <= 205:
                        m = re.search(r"\d+\s*/\s*\d+", txt)
                        if m:
                            cur_prog = m.group(0).replace(" ", "")
                    continue
                if 480 <= rect.center.x <= 1440 and 60 <= rect.center.y <= 340 and any(k in txt for k in self.GRAPPLE_KEYWORDS):
                    grapple_x = rect.center.x
                if 840 <= rect.center.x <= 1380 and 420 <= rect.center.y <= 670:
                    prompt_parts.append(txt)
                if rect.y2 <= 640 and self.classify_door_label(txt, inside_shop_done=inside_shop_done) == target_prio:
                    door_candidates.append((txt, rect))

            cur_hit = (
                min(door_candidates, key=lambda item: abs(item[1].center.x - last_aim_x))
                if door_candidates
                else None
            )

            if cur_prog and before_prog and cur_prog != before_prog:
                self.ctx.log(f"[旅馆] 已穿门进入下一房间：{before_prog} → {cur_prog}")
                return True

            top_txt = " ".join(top_parts)
            if (
                any(k in top_txt for k in ("开启战斗", "与目标交互", "催化剂", "礼宾卡", "纪念品"))
                or self._is_active_combat_objective(top_txt)
                or self.detect_active_combat_visual(safe)
            ):
                self.ctx.log("[旅馆] 穿门后检测到新房间目标/敌人，立即切换至房间处理")
                return True

            # Only trigger [F] 钩索 if grapple is aligned toward the visible door (never grapple away into a pillar!)
            if (
                grapple_x is not None
                and not used_grapple
                and cur_hit is not None
                and abs(grapple_x - cur_hit[1].center.x) <= 420
                and cur_hit[1].center.y >= 170
            ):
                self.ctx.log("[旅馆] 检测到「F 钩索」且方向与目标门一致，触发钩锁快速接近")
                self.ctx.controller.key_press(self.GRAPPLE_KEY, hold_sec=0.08)
                self.ctx.sleep(1.1)
                used_grapple = True
                self._center_door_in_place(target_prio, inside_shop_done=inside_shop_done, tol_px=120, max_turns=4)
                self._strafe_align_door(target_prio, inside_shop_done=inside_shop_done, tol_px=55, max_steps=5)
                continue

            prompt_txt = " ".join(prompt_parts)
            if any(k in prompt_txt for k in ("进入", "开启", "前往", "开门")) and "激励" not in prompt_txt:
                self.ctx.controller.key_press("f", hold_sec=0.08)
                self.ctx.sleep(1.6)
                return True

            if cur_hit is not None:
                lost_steps = 0
                aim_x = cur_hit[1].center.x
                # Refine aim toward the bright white open portal glow (works both at mid/close range and avoids dark door leaf)
                glow_x = self.detect_portal_glow_x(safe, cur_hit[1].center.x, half_width=240)
                if glow_x is not None and abs(glow_x - cur_hit[1].center.x) <= 220:
                    aim_x = glow_x
                last_aim_x = aim_x
                target_x = self.target_align_x_for_y(cur_hit[1].center.y, is_door=True)
                err_x = aim_x - target_x
                if abs(err_x) > 75:
                    if glow_x is not None:
                        strafe_k = "d" if err_x > 0 else "a"
                        self.ctx.controller.key_press(strafe_k, hold_sec=max(0.16, min(0.36, abs(err_x) / 480.0)))
                        self.ctx.sleep(0.10)
                    else:
                        self._strafe_align_door(target_prio, inside_shop_done=inside_shop_done, tol_px=55, max_steps=3)

                # Long-window stall check: distant doors naturally shift only 2..8px per step across huge halls!
                # Only treat as stalled if BOTH viewport motion is low AND cumulative y barely changed over 6 steps.
                if anchor_y is None or abs(cur_hit[1].center.y - anchor_y) > 12:
                    anchor_y = cur_hit[1].center.y
                    steps_since_anchor = 0
                else:
                    steps_since_anchor += 1
                last_label_y = cur_hit[1].center.y

                if steps_since_anchor >= 6 and last_motion_diff < 8.5:
                    steps_since_anchor = 0
                    blocked_steps = 0
                    escape_attempts += 1
                    if (
                        escape_attempts >= 2
                        and not inside_shop_done
                        and not used_stuck_grapple
                        and self._recover_stuck_via_grapple(target_prio, inside_shop_done=inside_shop_done)
                    ):
                        used_stuck_grapple = True
                        continue
                    escaped = self._escape_door_trap(
                        target_prio, strafe_dir, inside_shop_done=inside_shop_done, reason="持续多步位移停滞"
                    )
                    strafe_dir = "a" if strafe_dir == "d" else "d"
                    if not escaped:
                        return False
                    continue
            else:
                # White door label frequently blends into bright white portal fog: keep tracking portal glow directly!
                glow_x = self.detect_portal_glow_x(safe, last_aim_x, half_width=260)
                if glow_x is not None:
                    lost_steps = 0
                    last_aim_x = glow_x
                    target_x = self.target_align_x_for_y(last_label_y, is_door=True)
                    err_x = glow_x - target_x
                    if abs(err_x) > 80:
                        strafe_k = "d" if err_x > 0 else "a"
                        self.ctx.controller.key_press(strafe_k, hold_sec=max(0.16, min(0.36, abs(err_x) / 480.0)))
                        self.ctx.sleep(0.10)
                else:
                    lost_steps += 1
                    max_lost = 4 if (last_label_y is not None and last_label_y <= 220) else 3
                    if lost_steps >= max_lost:
                        escape_attempts += 1
                        if (
                            escape_attempts >= 2
                            and not inside_shop_done
                            and not used_stuck_grapple
                            and self._recover_stuck_via_grapple(target_prio, inside_shop_done=inside_shop_done)
                        ):
                            used_stuck_grapple = True
                            lost_steps = 0
                            continue
                        escaped = self._escape_door_trap(
                            target_prio, strafe_dir, inside_shop_done=inside_shop_done, reason="目标门离开视野/被门板遮挡"
                        )
                        strafe_dir = "a" if strafe_dir == "d" else "d"
                        lost_steps = 0
                        blocked_steps = 0
                        if not escaped:
                            return False
                        continue

            door_exclude = ("钩索", "抓取", "牵引", "飞跃", "激励", "恢复", "回复", "生命", "购买", "商店", "补给")
            door_entry_kws = ("进入", "开启", "前往", "开门")
            if last_label_y is None or last_label_y > 275:
                door_hold = 0.85  # Long smooth stride across huge halls
            elif last_label_y > 220:
                door_hold = 0.55
            else:
                door_hold = 0.36  # Tight control right at the doorway threshold
            braked, braked_txt = self._walk_forward_with_f_brake(
                door_hold, exclude_keywords=door_exclude, prompt_keywords=door_entry_kws
            )
            if braked and any(k in braked_txt for k in door_entry_kws):
                self.ctx.log(f"[旅馆] ⚡ 穿门途中视觉急停命中 [F]「{braked_txt}」，按 F 进门")
                self.ctx.controller.key_press("f", hold_sec=0.09)
                self.ctx.sleep(1.8)
                post_prog = self._read_room_progress()
                if not before_prog or (post_prog and post_prog != before_prog):
                    return True
                continue
            self.ctx.sleep(0.06 if door_hold < 0.60 else 0.08)

            # Fast 1-step visual collision detector: if W produced near-zero viewport change, escape V-trap immediately!
            after_w = mask_uid_region(self.ctx.controller.capture_fast())
            after_mean = float(after_w.mean()) if after_w.size > 0 else 128.0
            if after_mean < 16.0 or after_mean > 238.0:
                continue  # Loading transition fade into next room
            motion_diff = self.compute_viewport_motion_diff(safe, after_w)
            last_motion_diff = motion_diff
            if motion_diff < 4.5:
                blocked_steps += 1
                if motion_diff < 2.8 or blocked_steps >= 2:
                    self.ctx.log(f"[旅馆] 🧱 视觉碰撞检测触发（前进画面变化仅 {motion_diff:.2f}），立即执行 S 后退绕门脱困")
                    blocked_steps = 0
                    steps_since_anchor = 0
                    escape_attempts += 1
                    escaped = self._escape_door_trap(
                        target_prio, strafe_dir, inside_shop_done=inside_shop_done, reason="顶到门板/门框"
                    )
                    strafe_dir = "a" if strafe_dir == "d" else "d"
                    if not escaped:
                        return False
            else:
                blocked_steps = 0
        return False

    def _read_room_progress(self) -> str:
        safe = mask_uid_region(self.ctx.controller.capture())
        hits = self.ctx.vision.ocr_rect(safe, Rect(35, 115, 185, 210))
        for txt, _, _ in hits:
            m = re.search(r"\d+\s*/\s*\d+", txt)
            if m:
                return m.group(0).replace(" ", "")
        return ""

    def _clear_single_room(self, preferred_catalysts: list[str]) -> tuple[str, bool]:
        """Handle one room: cards -> instant combat / shop / event / combat pillar -> post-room cards.

        Returns (outcome, inside_shop_done) where outcome is 'cleared' | 'settled' | 'stopped'.
        """
        if self.ctx.dry_run:
            self._run_hotel_lead_combat(max_seconds=4.0)
            self._handle_card_selection_screens(preferred_catalysts)
            self._rooms_cleared += 1
            return "cleared", False

        self._handle_card_selection_screens(preferred_catalysts)

        safe0 = mask_uid_region(self.ctx.controller.capture())
        if self._is_hotel_settled(safe0):
            return "settled", False

        top0 = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe0, Rect(40, 35, 380, 355)))
        room_label_hits = self.ctx.vision.ocr_rect(safe0, DEFAULT_LABEL_ROI)
        room_labels = " ".join(t for t, _, r in room_label_hits if not (r.x2 < 360 and r.y2 < 360))

        # Fast-path 0: Post-Boss 12/12 checkout room ('交互后结算本局' / '退房离店' / '住宿激励' / open modal)
        if self._is_on_stamina_revelation_modal(safe0) or self._is_post_boss_checkout_room(top0, room_labels):
            self._handle_post_boss_checkout_room()
            self._rooms_cleared += 1
            return "settled", False

        # IMPORTANT: Supply Shop rooms ALREADY display "选择一扇门进入下一房间" on entry!
        # Always check for Supply Shop interior labels BEFORE the "选择一扇门" already-cleared fast-path!
        # Note: distinguish an interior shop (恢复生命/命值 OR 补给/商店 sitting at mid/lower depth y>=270 alongside an exit door)
        # from a cleared hall that merely has a distant "补给商店" exit door!
        has_heal_label = any(k in room_labels for k in ("恢复生命", "回复生命", "生命值", "命值"))
        has_shop_npc_with_other_door = any(
            any(k in t for k in ("补给商店", "补给", "商店")) and r.center.y >= 285
            for t, _, r in room_label_hits
            if not (r.x2 < 360 and r.y2 < 360)
        ) and any(
            "战斗" in t or "首领" in t or "事件" in t
            for t, _, r in room_label_hits
            if not (r.x2 < 360 and r.y2 < 360)
        )
        # Distinguish "interior Supply Shop room" vs "cleared hall with a distant 补给商店 exit door":
        # Inside a Supply Shop room, the heal table (恢复生命/命值) is visible OR the NPC is closer (larger y) than the exit door!
        if has_heal_label or (
            has_shop_npc_with_other_door
            and any(
                any(k in t for k in ("补给商店", "补给", "商店")) and r.center.y >= 300
                for t, _, r in room_label_hits
                if not (r.x2 < 360 and r.y2 < 360)
            )
            and min(
                (
                    r.center.y
                    for t, _, r in room_label_hits
                    if not (r.x2 < 360 and r.y2 < 360) and any(k in t for k in ("战斗", "首领", "事件"))
                ),
                default=999,
            )
            < 285
        ):
            self._handle_supply_shop_room(preferred_catalysts)
            self._rooms_cleared += 1
            return "cleared", True

        # Fast-path 1: Non-shop room is already cleared (e.g. resumed in a cleared combat/event room with doors open)
        if "选择一扇门" in top0:
            self._rooms_cleared += 1
            return "cleared", False

        # Fast-path 2: Instant-spawn combat room (enemies already active on entry — NO [F] interaction needed!)
        if self._is_active_combat_objective(top0) or self.detect_active_combat_visual(safe0):
            self.ctx.log(
                f"[旅馆] ⚡ 进房即检测到活跃敌人/战斗目标（{top0 or '视觉红条/血条'}），立即开启自动战斗！"
            )
            status = self._run_hotel_lead_combat(max_seconds=140.0)
            if status == "settled":
                self._rooms_cleared += 1
                return "settled", False
            if status == "stopped":
                return "stopped", False
            self.ctx.sleep(1.8)
            self._handle_card_selection_screens(preferred_catalysts)
            self._rooms_cleared += 1
            safe_imm_end = mask_uid_region(self.ctx.controller.capture())
            if self._is_hotel_settled(safe_imm_end):
                return "settled", False
            imm_top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_imm_end, Rect(40, 35, 380, 345)))
            imm_lbls = " ".join(
                t
                for t, _, r in self.ctx.vision.ocr_rect(safe_imm_end, DEFAULT_LABEL_ROI)
                if not (r.x2 < 360 and r.y2 < 360)
            )
            if self._is_post_boss_checkout_room(imm_top, imm_lbls):
                self._handle_post_boss_checkout_room()
                return "settled", False
            return "cleared", False

        # Detect if this room is a Random Event room ("与目标交互后进行随机事件")
        # IMPORTANT: Do NOT misclassify "与目标交互开启战斗/首领" (e.g. 12/12 Boss room) as a Random Event!
        if "随机事件" in top0 or ("与目标交互" in top0 and "战斗" not in top0 and "首领" not in top0):
            self.ctx.log("[旅馆] 识别为「随机事件」房间：原地寻找事件目标并交互对话（默认选第 1 项）")
            ev_prompt_kws = ("开启事件", "开启", "事件", "对话", "查看", "调查", "交互", "接听", "触碰", "探索", "交谈", "检查", "打开")
            interacted = False
            for ev_attempt in range(2):
                interacted = self._walk_to_interactable_and_press_f(
                    ("随机事件", "事件"),
                    ev_prompt_kws,
                    max_steps=28,
                )
                if interacted:
                    break
                if ev_attempt == 0:
                    self.ctx.log("[旅馆] 随机事件首次靠近未触发交互，后退重试锁定事件目标")
                    self.ctx.controller.key_press("s", hold_sec=0.6)
                    self.ctx.sleep(0.15)
            if interacted:
                self._handle_random_event_dialogue(preferred_catalysts)
            self._rooms_cleared += 1
            safe_ev_end = mask_uid_region(self.ctx.controller.capture())
            return ("settled" if self._is_hotel_settled(safe_ev_end) else "cleared"), False

        # Detect Boss / Combat start pillar ("与目标交互开启战斗" / "首领战斗") -> locate IN PLACE, press F, fight!
        if "首领" in room_labels or "开启战斗" in room_labels or ("与目标交互" in top0 and ("战斗" in top0 or "首领" in top0)):
            self.ctx.log("[旅馆] 识别为首领/战斗开启房间：原地锁定开启战斗目标并触发战斗")
            started = self._walk_to_interactable_and_press_f(
                ("首领战斗", "开启战斗", "首领"),
                ("开启战斗", "挑战", "首领", "战斗"),
                max_steps=28,
            )
            if started:
                self.ctx.sleep(1.8)
                status = self._run_hotel_lead_combat(max_seconds=160.0)
                if status == "settled":
                    self._rooms_cleared += 1
                    return "settled", False
                if status == "stopped":
                    return "stopped", False
                self.ctx.sleep(2.2)
                self._handle_card_selection_screens(preferred_catalysts)
                self._rooms_cleared += 1
                safe_boss_end = mask_uid_region(self.ctx.controller.capture())
                if self._is_hotel_settled(safe_boss_end):
                    return "settled", False
                boss_top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_boss_end, Rect(40, 35, 380, 345)))
                boss_lbls = " ".join(
                    t
                    for t, _, r in self.ctx.vision.ocr_rect(safe_boss_end, DEFAULT_LABEL_ROI)
                    if not (r.x2 < 360 and r.y2 < 360)
                )
                if self._is_post_boss_checkout_room(boss_top, boss_lbls):
                    self._handle_post_boss_checkout_room()
                    return "settled", False
                return "cleared", False

        # Walk toward room center with 50Hz [F] brake + instant visual enemy detection
        need_combat = False
        inside_shop_done = False
        for _ in range(8):
            if self.ctx.should_stop():
                return "stopped", inside_shop_done
            safe = mask_uid_region(self.ctx.controller.capture())
            if self._is_hotel_settled(safe):
                return "settled", inside_shop_done
            if self._handle_card_selection_screens(preferred_catalysts) > 0:
                continue

            top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe, Rect(40, 35, 380, 355)))
            if self._is_on_stamina_revelation_modal(safe) or self._is_post_boss_checkout_room(top, ""):
                self._handle_post_boss_checkout_room()
                self._rooms_cleared += 1
                return "settled", inside_shop_done
            if "选择一扇门" in top:
                self._rooms_cleared += 1
                return "cleared", inside_shop_done
            if self._is_active_combat_objective(top) or self.detect_active_combat_visual(safe):
                self.ctx.log(
                    f"[旅馆] ⚡ 进房步行中快速识别到敌人/战斗目标（{top or '视觉红条/血条'}），立即开战！"
                )
                need_combat = True
                break

            # Re-check if supply shop / post-boss checkout labels entered view after stepping in
            mid_labels = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe, Rect(120, 60, 1800, 560)))
            if self._is_post_boss_checkout_room(top, mid_labels):
                self._handle_post_boss_checkout_room()
                self._rooms_cleared += 1
                return "settled", inside_shop_done
            if not inside_shop_done and ("恢复生命" in mid_labels or "回复生命" in mid_labels):
                self._handle_supply_shop_room(preferred_catalysts)
                inside_shop_done = True
                break

            prompt = self._read_interact_prompt(safe)
            if any(k in prompt for k in ("开启战斗", "挑战", "首领")):
                self.ctx.log(f"[旅馆] 触发房间战斗「{prompt}」(F)")
                self.ctx.controller.key_press("f", hold_sec=0.08)
                self.ctx.sleep(1.8)
                need_combat = True
                break
            if any(k in prompt for k in ("对话", "事件", "交互", "查看", "触碰", "交谈")):
                self.ctx.log(f"[旅馆] 触发随机事件/对话「{prompt}」(F)")
                self.ctx.controller.key_press("f", hold_sec=0.08)
                self.ctx.sleep(1.4)
                self._handle_random_event_dialogue(preferred_catalysts)
                continue
            if self._try_grapple_if_prompted(safe):
                continue

            braked, braked_txt = self._walk_forward_with_f_brake(
                0.55,
                exclude_keywords=self.DEFAULT_PROMPT_EXCLUDE,
                prompt_keywords=("开启战斗", "挑战", "对话", "事件", "交互", "查看", "触碰", "交谈", "开启"),
            )
            if braked:
                self.ctx.log(f"[旅馆] ⚡ 进房途中视觉急停命中 [F]「{braked_txt}」，立即按 F")
                self.ctx.controller.key_press("f", hold_sec=0.09)
                if any(k in braked_txt for k in ("战斗", "挑战", "首领")):
                    self.ctx.sleep(1.8)
                    need_combat = True
                    break
                self.ctx.sleep(1.3)
                post_f = mask_uid_region(self.ctx.controller.capture())
                if self._is_on_stamina_revelation_modal(post_f):
                    self._handle_post_boss_checkout_room()
                    self._rooms_cleared += 1
                    return "settled", inside_shop_done
                post_top = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(post_f, Rect(40, 35, 380, 355)))
                if self._is_active_combat_objective(post_top) or self.detect_active_combat_visual(post_f):
                    need_combat = True
                    break
                self._handle_random_event_dialogue(preferred_catalysts)
                continue

            # Fast <1ms visual ambush check immediately after walking forward (zero OCR latency!)
            post_walk = mask_uid_region(self.ctx.controller.capture_fast())
            if self.detect_active_combat_visual(post_walk):
                self.ctx.log("[旅馆] ⚡ 前进一步后视觉检测到刷出的敌人血条，立即开战！")
                need_combat = True
                break
            self.ctx.sleep(0.14)

        if need_combat:
            status = self._run_hotel_lead_combat(max_seconds=140.0)
            if status == "settled":
                self._rooms_cleared += 1
                return "settled", inside_shop_done
            if status == "stopped":
                return "stopped", inside_shop_done
            self.ctx.sleep(1.8)
            self._handle_card_selection_screens(preferred_catalysts)

        self._rooms_cleared += 1
        safe_end = mask_uid_region(self.ctx.controller.capture())
        return ("settled" if self._is_hotel_settled(safe_end) else "cleared"), inside_shop_done

    def _is_on_stamina_revelation_modal(self, safe_img: np.ndarray) -> bool:
        """Detect whether the 12/12 post-boss '住宿激励' (stamina reward) modal is currently open."""
        title = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_img, self.REVELATION_TITLE_RECT))
        if "住宿激励" in title:
            return True
        bar = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(safe_img, Rect(520, 710, 1460, 815)))
        return "单倍领取" in bar or "双倍领取" in bar

    @staticmethod
    def parse_stamina_revelation_modal(
        hits: list[tuple[str, float, Rect]],
    ) -> tuple[int | None, int, int, Point | None, Point | None, Point | None]:
        """Parse (cur_stamina, cost_1x, cost_2x, pt_giveup, pt_1x, pt_2x) from 住宿激励 modal OCR hits."""
        cur_stamina: int | None = None
        cost_1x = 60
        cost_2x = 120
        pt_giveup: Point | None = None
        pt_1x: Point | None = None
        pt_2x: Point | None = None
        for txt, _c, rect in hits:
            cleaned = txt.replace(" ", "").strip()
            # Top-right stamina balance, e.g. '21/240+'
            if rect.x1 >= 1640 and rect.y2 <= 105:
                m_st = re.search(r"(\d+)\s*/\s*(\d+)", cleaned)
                if m_st:
                    cur_stamina = int(m_st.group(1))
            # Bottom action bar (y=700..820)
            if 690 <= rect.center.y <= 830:
                if "放弃" in cleaned:
                    pt_giveup = rect.center
                elif "单倍" in cleaned:
                    pt_1x = rect.center
                elif "双倍" in cleaned:
                    pt_2x = rect.center
                else:
                    m_cost = re.search(r"[xX×](\d+)", cleaned)
                    if m_cost:
                        val = int(m_cost.group(1))
                        if rect.center.x < 1100 and 10 <= val <= 200:
                            cost_1x = val
                        elif rect.center.x >= 1100 and 20 <= val <= 300:
                            cost_2x = val
        return cur_stamina, cost_1x, cost_2x, pt_giveup, pt_1x, pt_2x

    def _resolve_stamina_revelation_modal(self) -> str:
        """Handle the open '住宿激励' modal: claim 2x/1x if enabled & stamina is sufficient, else click '放弃'.

        Never triggers crystal refill. Returns 'claimed_2x' | 'claimed_1x' | 'skipped_low_stamina' | 'skipped_disabled'.
        """
        cfg = self.ctx.profile.hilbert_hotel
        safe = mask_uid_region(self.ctx.controller.capture())
        hits = self.ctx.vision.ocr_rect(safe, Rect(440, 30, 1900, 840))
        cur_stamina, cost_1x, cost_2x, pt_giveup, pt_1x, pt_2x = self.parse_stamina_revelation_modal(hits)
        giveup_pt = pt_giveup or self.REVELATION_GIVEUP_POINT
        claim_1x_pt = pt_1x or self.REVELATION_1X_POINT
        claim_2x_pt = pt_2x or self.REVELATION_2X_POINT

        outcome = "skipped_disabled"
        if not getattr(cfg, "claim_stamina_revelation", False):
            self.ctx.log("[旅馆] 未开启「消耗精力领取住宿激励」，点击「放弃」关闭弹窗")
            self.ctx.controller.click(giveup_pt)
            self.ctx.sleep(0.9)
        elif cur_stamina is None:
            self.ctx.log("[旅馆] 未能识别当前精力数值，为安全起见点击「放弃」跳过住宿激励")
            self.ctx.controller.click(giveup_pt)
            self.ctx.sleep(0.9)
            outcome = "skipped_low_stamina"
        else:
            pref_mult = int(getattr(cfg, "stamina_revelation_multiplier", 2))
            if pref_mult >= 2 and cur_stamina >= cost_2x:
                self.ctx.log(
                    f"[旅馆] 当前精力 {cur_stamina} ≥ {cost_2x}，点击「双倍领取」换取住宿激励！"
                )
                self.ctx.controller.click(claim_2x_pt)
                outcome = "claimed_2x"
            elif cur_stamina >= cost_1x:
                self.ctx.log(
                    f"[旅馆] 当前精力 {cur_stamina} ≥ {cost_1x}（不足双倍 {cost_2x} 或仅选单倍），点击「单倍领取」换取住宿激励！"
                )
                self.ctx.controller.click(claim_1x_pt)
                outcome = "claimed_1x"
            else:
                self.ctx.log(
                    f"[旅馆] 当前精力 {cur_stamina} 不足（单倍需 {cost_1x}），点击「放弃」跳过住宿激励（绝不消耗晶体）"
                )
                self.ctx.controller.click(giveup_pt)
                outcome = "skipped_low_stamina"
            self.ctx.sleep(1.3)

        # Dismiss any reward toast / unexpected refill modal & confirm we returned cleanly to 3D room
        for _ in range(5):
            if self.ctx.should_stop():
                break
            after = mask_uid_region(self.ctx.controller.capture())
            if self._is_hotel_settled(after):
                break
            bot_right = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(after, Rect(1700, 900, 1915, 1065)))
            if any(k in bot_right for k in ("冲刺", "跳跃", "缓行", "奔跑")) and not self._is_on_stamina_revelation_modal(after):
                break
            # Anti-crystal guard: if a stamina-refill prompt ever appears, ESC out immediately!
            mid_txt = " ".join(t for t, _, _ in self.ctx.vision.ocr_rect(after, Rect(450, 250, 1470, 820)))
            if any(k in mid_txt for k in ("精力不足", "补充精力", "反应釜", "晶体", "稳定剂")):
                self.ctx.log("[旅馆] 🛡 检测到精力补充弹窗，按 Esc 立即取消")
                self.ctx.controller.key_press("esc", hold_sec=0.06)
                self.ctx.sleep(0.8)
                continue
            close_hint = self.ctx.vision.find_text(after, Rect(700, 820, 1220, 1030), "点击空白处关闭", lcs_threshold=0.6)
            if close_hint.found:
                self.ctx.controller.click(Point(960, 880))
                self.ctx.sleep(0.75)
                continue
            if self._is_on_stamina_revelation_modal(after):
                self.ctx.controller.click(giveup_pt)
                self.ctx.sleep(0.8)
                continue
            self.ctx.controller.click(Point(960, 880))
            self.ctx.sleep(0.7)
        return outcome

    def _is_post_boss_checkout_room(self, top_text: str, room_labels: str) -> bool:
        """Detect the 12/12 post-boss room showing '交互后结算本局' / '退房离店' / '住宿激励'."""
        return any(k in top_text for k in ("交互后结算", "结算本局", "消耗精力换取奖励")) or any(
            k in room_labels for k in ("退房离店", "住宿激励")
        )

    def _handle_post_boss_checkout_room(self) -> bool:
        """Handle 12/12 post-boss room: optionally claim '住宿激励' (if enabled & stamina sufficient), then '退房离店'."""
        if self.ctx.dry_run:
            return True

        cfg = self.ctx.profile.hilbert_hotel
        safe0 = mask_uid_region(self.ctx.controller.capture())

        # Case A: Resumed while the '住宿激励' modal is already open
        if self._is_on_stamina_revelation_modal(safe0):
            self._resolve_stamina_revelation_modal()
            safe0 = mask_uid_region(self.ctx.controller.capture())
        elif getattr(cfg, "claim_stamina_revelation", False):
            self.ctx.log("[旅馆] 已开启「消耗精力领取住宿激励」，前往「住宿激励」检查当前精力并领取")
            opened_rev = self._walk_to_interactable_and_press_f(
                ("住宿激励", "激励"),
                ("领取奖励", "领取", "住宿激励", "激励", "奖励", "交互"),
                max_steps=28,
                exclude_keywords=("钩索", "抓取", "牵引", "飞跃", "退房", "离店"),
            )
            if opened_rev:
                self.ctx.sleep(0.6)
                if self._is_on_stamina_revelation_modal(mask_uid_region(self.ctx.controller.capture())):
                    self._resolve_stamina_revelation_modal()
            # Back up slightly so both '退房离店' and the room doorway are cleanly in view
            self.ctx.controller.key_press("s", hold_sec=0.65)
            self.ctx.controller.key_press("a", hold_sec=0.55)
            self.ctx.sleep(0.20)
        else:
            self.ctx.log("[旅馆] 未勾选「住宿激励」，直接前往「退房离店」结算本局")

        # Now walk to '退房离店' and interact / enter to trigger the final settlement screen!
        for attempt in range(2):
            if self.ctx.should_stop():
                return False
            if self._is_hotel_settled(mask_uid_region(self.ctx.controller.capture())):
                return True
            ok = self._walk_to_interactable_and_press_f(
                ("退房离店", "退房", "离店"),
                ("退房", "离店", "结算", "退出", "离开", "交互"),
                max_steps=28,
                exclude_keywords=("钩索", "抓取", "牵引", "飞跃", "激励", "领取奖励"),
            )
            if ok:
                self.ctx.sleep(2.2)
                after = mask_uid_region(self.ctx.controller.capture())
                # If a confirmation popup ("确认退房" / "确认") appears before settlement, click confirm
                confirm_hit = self.ctx.vision.find_text(after, Rect(860, 620, 1340, 840), "确认", lcs_threshold=0.6)
                if confirm_hit.found and confirm_hit.center and not self._is_hotel_settled(after):
                    self.ctx.log("[旅馆] 点击「确认」完成退房结算")
                    self.ctx.controller.click(confirm_hit.center)
                    self.ctx.sleep(2.5)
                if self._is_hotel_settled(mask_uid_region(self.ctx.controller.capture())):
                    return True
            if attempt == 0:
                self.ctx.controller.key_press("s", hold_sec=0.80)
                self.ctx.sleep(0.20)
        return self._is_hotel_settled(mask_uid_region(self.ctx.controller.capture()))

    def _finish_settlement_screen(self) -> None:
        if self.ctx.dry_run:
            return
        for _ in range(5):
            safe_s = mask_uid_region(self.ctx.controller.capture())
            exit_hit = self.ctx.vision.find_text(safe_s, Rect(680, 945, 920, 1030), "退出", lcs_threshold=0.7)
            if exit_hit.found and exit_hit.center:
                self.ctx.log("[旅馆] 在结算界面点击「退出」返回大厅")
                self.ctx.controller.click(exit_hit.center)
                self.ctx.sleep(5.5)
                return
            self.ctx.sleep(1.0)

    @node_from("进入希尔伯特旅馆")
    @operation_node("执行旅馆周常轮次")
    def run_hotel_cycles(self) -> NodeResult:
        cfg = self.ctx.profile.hilbert_hotel
        rooms_per_run = 3 if cfg.strategy == "floor1_speedrun" else 24

        self.ctx.log(
            f"[旅馆] 类别={getattr(cfg, 'tier', '摩登时代层级')}，难度={getattr(cfg, 'difficulty', 1)}，"
            f"策略={cfg.strategy}，最多 {cfg.max_runs} 轮（单主控持续连招 + 2/3/4 满能量协战技）"
        )

        if self._resume_mode == "outside":
            if not self._enter_hotel_lobby():
                return NodeResult.fail("未能进入希尔伯特旅馆大厅")

        for run_idx in range(1, cfg.max_runs + 1):
            if self.ctx.should_stop():
                break
            resuming_room = self._resume_mode == "in_room"
            resuming_settled = self._resume_mode == "settled"
            start_room_idx = self._resume_room_idx if resuming_room else 1
            if resuming_room and self._resume_total_rooms > rooms_per_run and cfg.strategy != "floor1_speedrun":
                rooms_per_run = self._resume_total_rooms
            self._resume_mode = "outside"

            if resuming_settled:
                self.ctx.log("[旅馆] 检测到当前停留在旅馆结算页，直接完成退房结算")
                settled = True
            else:
                if resuming_room:
                    self.ctx.log(
                        f"[旅馆] 第 {run_idx}/{cfg.max_runs} 轮从第 {start_room_idx}/{self._resume_total_rooms} 间房无缝续接继续探索！"
                    )
                else:
                    self.ctx.log(f"[旅馆] 第 {run_idx}/{cfg.max_runs} 轮入住开始")
                    if not self._prepare_and_checkin():
                        self.ctx.log("[旅馆] 入住流程未就绪，中止本轮")
                        break

                self._handle_card_selection_screens(cfg.preferred_catalysts)
                settled = False

                for room_idx in range(start_room_idx, rooms_per_run + 1):
                    if self.ctx.should_stop():
                        break
                    prog = self._read_room_progress() if not self.ctx.dry_run else f"{room_idx}/12"
                    self.ctx.log(f"[旅馆] 清理第 {room_idx} 间房（进度 {prog or '?'}）")
                    outcome, inside_shop_done = self._clear_single_room(cfg.preferred_catalysts)
                    if outcome == "settled":
                        self.ctx.log("[旅馆] ✅ 检测到旅馆通关/结算界面！")
                        settled = True
                        break
                    if outcome == "stopped":
                        break

                    if room_idx < rooms_per_run and not self.ctx.should_stop():
                        moved = self._enter_next_portal_door(inside_shop_done=inside_shop_done)
                        if not moved and not self.ctx.dry_run:
                            if self._is_hotel_settled(mask_uid_region(self.ctx.controller.capture())):
                                settled = True
                                break

            if settled:
                self._finish_settlement_screen()
            elif cfg.strategy == "floor1_speedrun":
                self.ctx.log("[旅馆] 已完成速刷轮次，按 Esc 执行结算退房")
                if not self.ctx.dry_run:
                    self.ctx.controller.key_press("esc")
                    self.ctx.sleep(1.2)
                self.ctx.click_area("hilbert_hotel", "快速结算退房按钮", wait_sec=1.5)
                if not self.ctx.dry_run:
                    safe = mask_uid_region(self.ctx.controller.capture())
                    confirm_hit = self.ctx.vision.find_text(safe, Rect(950, 700, 1280, 815), "确认", lcs_threshold=0.7)
                    if confirm_hit.found and confirm_hit.center:
                        self.ctx.controller.click(confirm_hit.center)
                    else:
                        self.ctx.controller.click(Point(1132, 763))
                    self.ctx.sleep(4.0)
                    self._finish_settlement_screen()

            self._runs_done += 1

            # Check lobby weekly points after each run so we automatically stop once target (3000) is full!
            if not self.ctx.dry_run and run_idx < cfg.max_runs:
                pts_now = self._read_lobby_weekly_points()
                if pts_now is not None:
                    cur_p, cap_p = pts_now
                    goal_p = min(cap_p, cfg.target_weekly_points)
                    self.ctx.log(f"[旅馆] 本轮后每周功绩进度：{cur_p}/{cap_p}（目标 {goal_p}）")
                    if cur_p >= goal_p:
                        self.ctx.log("[旅馆] ✅ 已刷满目标每周积分，结束循环并前往领取「每周报酬」")
                        break

        return NodeResult.ok(runs_done=self._runs_done, rooms_cleared=self._rooms_cleared, strategy=cfg.strategy)

    @node_from("执行旅馆周常轮次")
    @operation_node("领取旅馆周常积分奖励")
    def claim_weekly_points(self) -> NodeResult:
        self.ctx.log("[旅馆] 打开「每周报酬」（3000 积分档位页）并逐档领取已解锁奖励")
        claimed_tiers: list[int] = []
        if self.ctx.dry_run:
            self.ctx.click_area("hilbert_hotel", "旅馆大厅每周报酬入口", wait_sec=0.3)
            claimed_tiers = [500, 1000]
        else:
            opened_weekly = False
            for _ in range(18):
                safe = mask_uid_region(self.ctx.controller.capture())
                # Already on 每周报酬 page?
                if self.ctx.vision.find_text(safe, Rect(540, 300, 820, 390), "每周报酬", lcs_threshold=0.6).found:
                    opened_weekly = True
                    break
                if self.ctx.vision.find_text(safe, Rect(50, 270, 220, 380), "每周报酬", lcs_threshold=0.6).found:
                    self.ctx.click_area("hilbert_hotel", "旅馆大厅每周报酬入口", wait_sec=1.5)
                    opened_weekly = True
                    break
                self.ctx.sleep(1.0)

            if opened_weekly:
                pts = self._read_lobby_weekly_points()
                cur_pts = pts[0] if pts is not None else 3000
                cap_pts = pts[1] if pts is not None else 3000
                self.ctx.log(f"[旅馆] 每周报酬页面当前功绩进度：{cur_pts}/{cap_pts}")

                for tier_pts, tier_pt in self.WEEKLY_REWARD_MILESTONES:
                    if self.ctx.should_stop():
                        break
                    if cur_pts < tier_pts:
                        break
                    self.ctx.controller.click(tier_pt)
                    self.ctx.sleep(0.85)
                    # Check if reward modal popped up (每周报酬 header temporarily obscured by reward popup)
                    after = mask_uid_region(self.ctx.controller.capture())
                    still_page = self.ctx.vision.find_text(
                        after, Rect(540, 300, 820, 390), "每周报酬", lcs_threshold=0.6
                    ).found
                    if not still_page:
                        claimed_tiers.append(tier_pts)
                        self.ctx.log(f"[旅馆] ✅ 已领取每周报酬 {tier_pts} 积分档位奖励")
                        self.ctx.controller.click(Point(960, 880))
                        self.ctx.sleep(0.75)

                # Exit 每周报酬 page back to lobby
                self.ctx.controller.key_press("esc")
                self.ctx.sleep(1.0)

            for _ in range(4):
                scr, _ = self.ctx.screen_registry.detect_screen(self.ctx.controller.capture(), self.ctx.vision)
                if scr == "main_menu":
                    self.ctx.current_screen = "main_menu"
                    break
                self.ctx.controller.key_press("esc")
                self.ctx.sleep(1.8)
        self.ctx.goto_screen("main_menu")
        return NodeResult.ok(
            f"希尔伯特旅馆完成 {self._runs_done} 轮（共清理 {self._rooms_cleared} 间房，领取档位 {claimed_tiers}）",
            runs_done=self._runs_done,
            rooms_cleared=self._rooms_cleared,
            claimed_tiers=claimed_tiers,
        )
