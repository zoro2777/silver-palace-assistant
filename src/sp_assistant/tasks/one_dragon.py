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
from sp_assistant.tasks.affinity_gift import AffinityGiftTask
from sp_assistant.tasks.daily_claims import DailyClaimsTask
from sp_assistant.tasks.hilbert_hotel import HilbertHotelTask
from sp_assistant.tasks.property_income import PropertyIncomeTask
from sp_assistant.tasks.stamina_farm import StaminaFarmTask

TASK_CLASSES: dict[str, type[Operation]] = {
    PropertyIncomeTask.TASK_ID: PropertyIncomeTask,
    StaminaFarmTask.TASK_ID: StaminaFarmTask,
    HilbertHotelTask.TASK_ID: HilbertHotelTask,
    AffinityGiftTask.TASK_ID: AffinityGiftTask,
    DailyClaimsTask.TASK_ID: DailyClaimsTask,
}

TASK_LABELS: dict[str, str] = {
    PropertyIncomeTask.TASK_ID: PropertyIncomeTask.TASK_NAME,
    StaminaFarmTask.TASK_ID: StaminaFarmTask.TASK_NAME,
    HilbertHotelTask.TASK_ID: HilbertHotelTask.TASK_NAME,
    AffinityGiftTask.TASK_ID: AffinityGiftTask.TASK_NAME,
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
    for task_id in order:
        if ctx.should_stop():
            overall = OpStatus.STOPPED
            ctx.log("=== 收到停止信号，一条龙已安全中止 ===")
            break
        if task_id not in TASK_CLASSES:
            ctx.log(f"[一条龙] 忽略未知任务 ID: {task_id}")
            continue
        res = run_single_task(ctx, task_id)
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
