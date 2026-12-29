"""One-Dragon daily/weekly orchestrator and task registry."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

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


def run_one_dragon(ctx: SPContext, only_tasks: list[str] | None = None) -> OneDragonSummary:
    t0 = time.perf_counter()
    ctx.reset_control_flags()
    order = only_tasks if only_tasks is not None else ctx.profile.one_dragon.task_order
    results: list[OperationResult] = []
    overall = OpStatus.SUCCESS

    ctx.log(f"=== 白银之城一条龙启动（模式：{'Dry-Run 演练' if ctx.dry_run else '实机运行'}）===")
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

    ctx.log(f"=== 白银之城一条龙结束：{overall.value}（耗时 {elapsed}s）===")
    return OneDragonSummary(status=overall, elapsed_sec=elapsed, results=results, notified=notified)
