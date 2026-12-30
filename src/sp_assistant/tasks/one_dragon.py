"""One-Dragon daily/weekly orchestrator and task registry."""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil

from sp_assistant.core.context import SPContext
from sp_assistant.core.notifier import send_notification
from sp_assistant.core.operation import Operation, OperationResult, OpStatus
from sp_assistant.core.redline_guard import RedlineViolationError
from sp_assistant.game.daily_planner import (
    claim_agenda_milestone_chests,
    inspect_live_daily_activity,
)
from sp_assistant.tasks.affinity_gift import AffinityGiftTask
from sp_assistant.tasks.coffee_workshop import CoffeeWorkshopTask
from sp_assistant.tasks.daily_claims import DailyClaimsTask
from sp_assistant.tasks.hilbert_hotel import HilbertHotelTask
from sp_assistant.tasks.property_income import PropertyIncomeTask
from sp_assistant.tasks.scarlet_gambit import ScarletGambitTask
from sp_assistant.tasks.stamina_farm import StaminaFarmTask

TASK_CLASSES: dict[str, type[Operation]] = {
    PropertyIncomeTask.TASK_ID: PropertyIncomeTask,
    StaminaFarmTask.TASK_ID: StaminaFarmTask,
    HilbertHotelTask.TASK_ID: HilbertHotelTask,
    AffinityGiftTask.TASK_ID: AffinityGiftTask,
    CoffeeWorkshopTask.TASK_ID: CoffeeWorkshopTask,
    ScarletGambitTask.TASK_ID: ScarletGambitTask,
    DailyClaimsTask.TASK_ID: DailyClaimsTask,
}

TASK_LABELS: dict[str, str] = {
    PropertyIncomeTask.TASK_ID: PropertyIncomeTask.TASK_NAME,
    StaminaFarmTask.TASK_ID: StaminaFarmTask.TASK_NAME,
    HilbertHotelTask.TASK_ID: HilbertHotelTask.TASK_NAME,
    AffinityGiftTask.TASK_ID: AffinityGiftTask.TASK_NAME,
    CoffeeWorkshopTask.TASK_ID: CoffeeWorkshopTask.TASK_NAME,
    ScarletGambitTask.TASK_ID: ScarletGambitTask.TASK_NAME,
    DailyClaimsTask.TASK_ID: DailyClaimsTask.TASK_NAME,
}


@dataclass
class OneDragonSummary:
    status: OpStatus
    elapsed_sec: float
    results: list[OperationResult] = field(default_factory=list)
    notified: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "elapsed_sec": self.elapsed_sec,
            "notified": self.notified,
            "results": [
                {
                    "op_name": r.op_name,
                    "status": r.status.value,
                    "message": r.message,
                    "elapsed_sec": r.elapsed_sec,
                    "steps": r.steps_executed,
                    "data": r.data,
                }
                for r in self.results
            ],
        }


def run_single_task(ctx: SPContext, task_id: str) -> OperationResult:
    cls = TASK_CLASSES.get(task_id)
    if cls is None:
        raise KeyError(f"Unknown task_id: {task_id}. Available: {list(TASK_CLASSES)}")
    task = cls(ctx)
    return task.execute()


def _ensure_game_running(ctx: SPContext) -> bool:
    """Optionally launch game_exe_path when auto_launch_game is enabled and window is absent."""
    if ctx.dry_run:
        return True
    if ctx.controller.get_window_info() is not None:
        return True
    auto_launch = getattr(ctx.profile.one_dragon, "auto_launch_game", False)
    exe_path = ctx.profile.window.game_exe_path.strip()
    if not auto_launch or not exe_path or not Path(exe_path).exists():
        ctx.log("[一条龙] 未检测到游戏窗口（且未配置有效自动启动路径）")
        return False
    ctx.log(f"[一条龙] 正在启动游戏客户端：{exe_path}")
    subprocess.Popen([exe_path], cwd=str(Path(exe_path).parent))
    for _ in range(60):
        if ctx.should_stop():
            return False
        if ctx.controller.get_window_info() is not None:
            ctx.log("[一条龙] 检测到游戏窗口已启动，等待加载就绪...")
            ctx.sleep(5.0)
            return True
        ctx.sleep(1.5)
    return False


def _close_game_if_requested(ctx: SPContext) -> None:
    if ctx.dry_run or ctx.profile.one_dragon.after_finish != "close_game":
        return
    win = ctx.controller.get_window_info()
    if win is None:
        return
    try:
        ctx.log(f"[一条龙] 任务结束，按配置关闭游戏进程 (PID={win.pid})")
        psutil.Process(win.pid).terminate()
    except Exception as exc:
        ctx.log(f"[一条龙] 关闭游戏失败：{exc}")


def run_one_dragon(ctx: SPContext, only_tasks: list[str] | None = None) -> OneDragonSummary:
    t0 = time.perf_counter()
    ctx.reset_control_flags()
    order = only_tasks if only_tasks is not None else ctx.profile.one_dragon.task_order
    results: list[OperationResult] = []
    overall = OpStatus.SUCCESS

    ctx.log(f"=== 白银之城一条龙启动（模式：{'Dry-Run 演练' if ctx.dry_run else '实机运行'}）===")
    if not _ensure_game_running(ctx):
        return OneDragonSummary(
            status=OpStatus.FAIL,
            elapsed_sec=round(time.perf_counter() - t0, 3),
            results=[],
            notified=False,
        )

    # Smart Daily Activity Planner: inspect 城中漫游 and skip heavy optional tasks when 100/100 is covered
    smart_skip: set[str] = set()
    if (
        only_tasks is None
        and not ctx.dry_run
        and getattr(ctx.profile.one_dragon, "smart_daily_planner", True)
    ):
        try:
            daily_plan = inspect_live_daily_activity(ctx)
            already_100 = (
                daily_plan.current_points >= daily_plan.target_points
                or daily_plan.chest_100_ready
            )
            if already_100:
                ctx.log(
                    f"[每日智能规划] 今日活跃度已达成（{daily_plan.current_points}/{daily_plan.target_points}"
                    + ("，左侧 100 礼盒已点亮" if daily_plan.chest_100_ready else "")
                    + "），直接点击左侧礼盒领取奖励并跳过体力刷本"
                )
                claim_agenda_milestone_chests(ctx)
                smart_skip.update({"stamina_farm", "hilbert_hotel", "affinity_gift"})
            elif daily_plan.will_reach_cap:
                if "hilbert_hotel" not in daily_plan.recommended_task_ids:
                    smart_skip.add("hilbert_hotel")
                    ctx.log("[每日智能规划] 无需打希尔伯特旅馆即可领满 100/100 今日活跃奖励，本次自动跳过旅馆")
                if (
                    daily_plan.current_points + daily_plan.claimable_points >= daily_plan.target_points
                    and "affinity_gift" not in daily_plan.recommended_task_ids
                ):
                    smart_skip.update({"stamina_farm", "affinity_gift"})
                    ctx.log("[每日智能规划] 当前可领取任务已足够达 100/100，本次自动跳过体力刷本与送礼")
        except Exception as exc:
            ctx.log(f"[每日智能规划] 扫描城中漫游异常，回退默认顺序执行：{exc}")

    for task_id in order:
        if ctx.should_stop():
            overall = OpStatus.STOPPED
            ctx.log("=== 收到停止信号，一条龙已安全中止 ===")
            break
        if task_id not in TASK_CLASSES:
            ctx.log(f"[一条龙] 忽略未知任务 ID: {task_id}")
            continue
        if task_id in smart_skip:
            results.append(
                OperationResult(
                    op_name=TASK_LABELS.get(task_id, task_id),
                    status=OpStatus.SKIPPED,
                    message="每日智能规划判定今日活跃度已足够，自动跳过",
                    elapsed_sec=0.0,
                    steps_executed=0,
                )
            )
            continue
        try:
            res = run_single_task(ctx, task_id)
        except RedlineViolationError as exc:
            res = OperationResult(
                op_name=TASK_LABELS.get(task_id, task_id),
                status=OpStatus.FAIL,
                message=str(exc),
                elapsed_sec=0.0,
                steps_executed=0,
            )
            results.append(res)
            overall = OpStatus.FAIL
            ctx.log(f"[一条龙] 🛑 触发全局安全红线，中止后续任务：{exc}")
            break
        results.append(res)
        ctx.log(f"[一条龙] {res.op_name} -> {res.status.value} ({res.message})")
        if res.status == OpStatus.STOPPED:
            overall = OpStatus.STOPPED
            break
        if res.status == OpStatus.FAIL:
            overall = OpStatus.FAIL

    elapsed = round(time.perf_counter() - t0, 3)
    lines = [f"- **{r.op_name}**: `{r.status.value}` — {r.message}" for r in results]
    notified = False
    if not ctx.dry_run:
        notified = send_notification(
            ctx.profile.notification,
            title=f"白银之城一条龙完成 ({overall.value})",
            body="\n".join(lines),
            success=(overall == OpStatus.SUCCESS),
        )

    _close_game_if_requested(ctx)
    ctx.log(f"=== 白银之城一条龙结束：{overall.value}（耗时 {elapsed}s）===")
    return OneDragonSummary(status=overall, elapsed_sec=elapsed, results=results, notified=notified)
