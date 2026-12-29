"""Background QThread task runner bridging SPContext logs and stop/pause controls to Qt UI."""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from sp_assistant.core.context import SPContext
from sp_assistant.tasks.one_dragon import run_one_dragon, run_single_task


class TaskRunnerThread(QThread):
    log_received = Signal(str)
    finished_signal = Signal(str, str)  # (status, summary_text)

    def __init__(
        self,
        instance_id: str,
        target: str = "one_dragon",
        dry_run: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.instance_id = instance_id
        self.target = target
        self.dry_run = dry_run
        self._ctx: SPContext | None = None

    def request_stop(self) -> None:
        if self._ctx is not None:
            self._ctx.request_stop()

    def set_paused(self, paused: bool) -> None:
        if self._ctx is not None:
            self._ctx.set_paused(paused)

    def run(self) -> None:
        self._ctx = SPContext(
            instance_id=self.instance_id,
            dry_run=self.dry_run,
            log_callback=lambda msg: self.log_received.emit(msg),
        )
        try:
            if self.target == "one_dragon":
                summary = run_one_dragon(self._ctx)
                self.finished_signal.emit(
                    summary.status.value,
                    f"一条龙结束：{summary.status.value}（耗时 {summary.elapsed_sec}s，共 {len(summary.results)} 项）",
                )
            else:
                res = run_single_task(self._ctx, self.target)
                self.finished_signal.emit(
                    res.status.value,
                    f"{res.op_name}：{res.status.value} — {res.message}",
                )
        except Exception as exc:
            self.log_received.emit(f"[ERROR] 执行异常：{exc}")
            self.finished_signal.emit("fail", f"执行异常：{exc}")
