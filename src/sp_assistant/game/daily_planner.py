"""Smart Daily Activity Planner: reads 城中漫游 quest list and computes minimum tasks for 100/100."""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from sp_assistant.core.resolution import Point, Rect
from sp_assistant.core.vision import mask_uid_region

if TYPE_CHECKING:
    from sp_assistant.core.context import SPContext

DAILY_ACTIVITY_CAP = 100

# Maps recognizable daily quest keywords -> (task_id, relative effort score)
QUEST_TASK_MAPPING: list[tuple[tuple[str, ...], str, int]] = [
    (("地产", "租金", "协助"), "property_income", 1),
    (("礼物", "赠送", "送礼", "送出"), "affinity_gift", 2),
    (("精力", "历练", "体力", "消耗"), "stamina_farm", 3),
    (("希尔伯特", "旅馆"), "hilbert_hotel", 6),
]


@dataclass
class DailyQuestEntry:
    title: str
    points: int
    progress_cur: int = 0
    progress_max: int = 1
    status: str = "前往"  # 领取 | 前往 | 进行中 | 已完成
    mapped_task_id: str | None = None
    effort: int = 10

    @property
    def is_claimable(self) -> bool:
        return "领取" in self.status and "已" not in self.status

    @property
    def is_completed(self) -> bool:
        return "已完成" in self.status or "已领取" in self.status

    @property
    def remaining_stamina(self) -> int:
        if self.mapped_task_id == "stamina_farm" and "精力" in self.title:
            return max(0, self.progress_max - self.progress_cur)
        return 0


@dataclass
class DailyActivityPlan:
    current_points: int
    target_points: int = DAILY_ACTIVITY_CAP
    claimable_points: int = 0
    quests: list[DailyQuestEntry] = field(default_factory=list)
    selected_quests: list[DailyQuestEntry] = field(default_factory=list)
    recommended_task_ids: list[str] = field(default_factory=list)
    extra_stamina_needed: int = 0
    will_reach_cap: bool = False
    chest_100_ready: bool = False
    summary: str = ""


def classify_quest_title(title: str) -> tuple[str | None, int]:
    """Map a Chinese daily quest title to an automated task_id and effort cost."""
    # Avoid false positive on 空闲行程 (contains 消耗 but not 精力)
    if "空闲行程" in title or "采集" in title:
        return None, 99
    for keywords, task_id, effort in QUEST_TASK_MAPPING:
        if any(k in title for k in keywords):
            return task_id, effort
    return None, 99


def parse_daily_quests_from_ocr(
    ocr_hits: list[tuple[str, float, Rect]],
) -> list[DailyQuestEntry]:
    """Group OCR detections inside 每日任务列表区 into structured DailyQuestEntry rows."""
    # Identify quest titles (left column x < 1050, not pure progress strings, length >= 4)
    title_hits = [
        (t.strip(), r)
        for t, _c, r in ocr_hits
        if r.x1 >= 490
        and r.x1 <= 920
        and len(t.strip()) >= 4
        and not t.strip().startswith("进度")
        and not re.fullmatch(r"\+?\d+(/\d+)?", t.strip())
        and "时" not in t.strip()[-2:]
    ]
    title_hits.sort(key=lambda pair: pair[1].y1)

    entries: list[DailyQuestEntry] = []
    seen_titles: set[str] = set()
    for title, t_rect in title_hits:
        if title in seen_titles:
            continue
        seen_titles.add(title)
        band_y1 = t_rect.y1 - 28
        band_y2 = t_rect.y2 + 95

        points = 0
        prog_cur, prog_max = 0, 1
        status = "前往"

        for raw_t, _c, r in ocr_hits:
            txt = raw_t.strip()
            if r.center.y < band_y1 or r.center.y > band_y2:
                continue
            m_pts = re.search(r"\+\s*(\d+)", txt)
            if m_pts and r.x1 >= 1220:
                points = int(m_pts.group(1))
            m_prog = re.search(r"(\d+)\s*/\s*(\d+)", txt)
            if m_prog and r.x1 < 950:
                prog_cur, prog_max = int(m_prog.group(1)), int(m_prog.group(2))
            if r.x1 >= 1420 and any(k in txt for k in ("领取", "前往", "进行中", "已完成", "已领取")):
                status = txt

        if points <= 0:
            continue
        task_id, effort = classify_quest_title(title)
        entries.append(
            DailyQuestEntry(
                title=title,
                points=points,
                progress_cur=prog_cur,
                progress_max=prog_max,
                status=status,
                mapped_task_id=task_id,
                effort=effort,
            )
        )
    return entries


def solve_minimum_daily_plan(
    current_points: int,
    quests: list[DailyQuestEntry],
    target_points: int = DAILY_ACTIVITY_CAP,
) -> DailyActivityPlan:
    """Compute the minimum-effort subset of automatable daily quests to reach target_points."""
    claimable_pts = sum(q.points for q in quests if q.is_claimable)
    effective = current_points + claimable_pts
    deficit = max(0, target_points - effective)

    if deficit == 0:
        return DailyActivityPlan(
            current_points=current_points,
            target_points=target_points,
            claimable_points=claimable_pts,
            quests=quests,
            selected_quests=[],
            recommended_task_ids=[],
            extra_stamina_needed=0,
            will_reach_cap=True,
            summary=(
                f"当前活跃度 {current_points}/{target_points}"
                + (f"（另有 +{claimable_pts} 可直接领取）" if claimable_pts else "")
                + "，已可直接领满今日全部活跃奖励！"
            ),
        )

    candidates = [
        q for q in quests
        if not q.is_completed and not q.is_claimable and q.mapped_task_id is not None
    ]

    best_subset: list[DailyQuestEntry] | None = None
    best_key: tuple[int, int, int] | None = None

    for r in range(1, len(candidates) + 1):
        for combo in itertools.combinations(candidates, r):
            gained = sum(q.points for q in combo)
            if gained < deficit:
                continue
            total_effort = sum(q.effort for q in combo)
            overshoot = gained - deficit
            key = (total_effort, len(combo), overshoot)
            if best_key is None or key < best_key:
                best_key = key
                best_subset = list(combo)

    if best_subset is not None:
        will_reach = True
        chosen = sorted(best_subset, key=lambda q: q.effort)
    else:
        # Take all automatable candidates to get as close as possible
        will_reach = False
        chosen = sorted(candidates, key=lambda q: q.effort)

    task_ids: list[str] = []
    extra_stamina = 0
    for q in chosen:
        if q.mapped_task_id and q.mapped_task_id not in task_ids:
            task_ids.append(q.mapped_task_id)
        extra_stamina = max(extra_stamina, q.remaining_stamina)

    gained_total = sum(q.points for q in chosen)
    chosen_desc = " + ".join(f"{q.title}(+{q.points})" for q in chosen) if chosen else "无可自动完成的任务"
    summary = (
        f"当前活跃度 {current_points}/{target_points}（还差 {deficit} 点）→ "
        f"最优组合：{chosen_desc}（预计达 {min(target_points, effective + gained_total)}/{target_points}）"
    )
    return DailyActivityPlan(
        current_points=current_points,
        target_points=target_points,
        claimable_points=claimable_pts,
        quests=quests,
        selected_quests=chosen,
        recommended_task_ids=task_ids,
        extra_stamina_needed=extra_stamina,
        will_reach_cap=will_reach,
        summary=summary,
    )


def detect_chest_100_ready(frame, vision) -> bool:
    """Detect whether the left-side 100-point gift box is lit up or carries a red notification dot."""
    if frame is None or frame.size == 0:
        return False
    import cv2

    # 1. Check red notification dot at top-right of the 100 gift box [344, 310, 370, 338]
    red_lo = vision.match_hsv_ratio(frame, Rect(344, 310, 370, 338), (0, 130, 160), (12, 255, 255), min_ratio=0.04)
    red_hi = vision.match_hsv_ratio(frame, Rect(344, 310, 370, 338), (168, 130, 160), (180, 255, 255), min_ratio=0.04)
    if red_lo.found or red_hi.found:
        return True
    # 2. Check lit white/gold glow inside the 100 gift box circle [302, 318, 354, 368]
    patch = frame[318:368, 302:354]
    if patch.size > 0:
        hsv = cv2.cvtColor(patch, cv2.COLOR_BGR2HSV)
        if float(hsv[:, :, 2].mean()) >= 150.0:
            return True
    return False


def claim_agenda_milestone_chests(ctx: SPContext) -> int:
    """Click the 5 vertical milestone gift boxes (100 -> 20 or 20 -> 100) on 城中漫游 and dismiss reward modals."""
    if ctx.dry_run:
        return 5
    claimed = 0
    for chest_area in (
        "活跃度100宝箱",
        "活跃度80宝箱",
        "活跃度60宝箱",
        "活跃度40宝箱",
        "活跃度20宝箱",
    ):
        if ctx.should_stop():
            break
        ctx.click_area("agenda_daily", chest_area, wait_sec=0.55)
        ctx.click_area("agenda_daily", "空白处关闭弹窗", wait_sec=0.35)
        claimed += 1
    return claimed


def inspect_live_daily_activity(ctx: SPContext) -> DailyActivityPlan:
    """Navigate to 城中漫游, OCR current activity & full daily quest list, and build plan."""
    if ctx.dry_run:
        mock_quests = [
            DailyQuestEntry("累计消耗150点精力", 60, 0, 150, "前往", "stamina_farm", 3),
            DailyQuestEntry("向任意角色送出1份礼物", 20, 0, 1, "前往", "affinity_gift", 2),
            DailyQuestEntry("通关1次希尔伯特旅馆", 80, 0, 1, "前往", "hilbert_hotel", 6),
        ]
        return solve_minimum_daily_plan(40, mock_quests)

    ctx.goto_screen("agenda_daily")
    ctx.sleep(0.8)

    # Read current activity number (can exceed 100, e.g. 210!) and check left 100 gift box glow/red-dot
    act_area = ctx.screen_registry.get_area("agenda_daily", "当前活跃度数字区")
    list_area = ctx.screen_registry.get_area("agenda_daily", "每日任务列表区")

    frame_top = mask_uid_region(ctx.controller.capture())
    act_hits = ctx.vision.ocr_rect(frame_top, act_area.rect)
    current_pts = 0
    for txt, _c, _r in act_hits:
        m = re.search(r"(\d+)", txt)
        if m:
            val = int(m.group(1))
            if 0 <= val <= 999:
                current_pts = val
                break

    chest_100_ready = detect_chest_100_ready(frame_top, ctx.vision)

    # Fast-path: already >= 100 OR left 100 gift box is lit/has red dot -> no need to scroll!
    if current_pts >= DAILY_ACTIVITY_CAP or chest_100_ready:
        effective_pts = max(current_pts, DAILY_ACTIVITY_CAP)
        plan = solve_minimum_daily_plan(effective_pts, [])
        plan.current_points = current_pts
        plan.chest_100_ready = chest_100_ready
        reason_bits: list[str] = []
        if current_pts >= DAILY_ACTIVITY_CAP:
            reason_bits.append(f"左下角活跃度 {current_pts} >= {DAILY_ACTIVITY_CAP}")
        if chest_100_ready:
            reason_bits.append("左侧 100 礼盒已点亮/带红点")
        plan.summary = f"今日活跃度已全部达成（{'，'.join(reason_bits)}），可直接点击礼盒领奖并跳过刷本！"
        ctx.log(f"[每日智能规划] {plan.summary}")
        return plan

    top_quests = parse_daily_quests_from_ocr(ctx.vision.ocr_rect(frame_top, list_area.rect))

    # Scroll down to capture remaining daily quests
    for _ in range(5):
        ctx.controller.mouse_wheel(-360, pt=Point(1000, 560))
        ctx.sleep(0.06)
    ctx.sleep(0.45)
    frame_bot = mask_uid_region(ctx.controller.capture())
    bot_quests = parse_daily_quests_from_ocr(ctx.vision.ocr_rect(frame_bot, list_area.rect))

    # Scroll back up neatly
    for _ in range(5):
        ctx.controller.mouse_wheel(360, pt=Point(1000, 560))
        ctx.sleep(0.05)

    merged: dict[str, DailyQuestEntry] = {}
    for q in (*top_quests, *bot_quests):
        if q.title not in merged:
            merged[q.title] = q

    plan = solve_minimum_daily_plan(current_pts, list(merged.values()))
    plan.chest_100_ready = chest_100_ready
    ctx.log(f"[每日智能规划] {plan.summary}")
    return plan
