"""Dashboard page: One-Dragon controls, task toggles, dry-run switch, and live logs."""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    CheckBox,
    InfoBar,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SubtitleLabel,
    SwitchButton,
    TitleLabel,
)

from sp_assistant.core.context import SPContext
from sp_assistant.gui.worker import TaskRunnerThread
from sp_assistant.tasks.one_dragon import TASK_LABELS


class DashboardPage(ScrollArea):
    def __init__(self, ctx: SPContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._worker: TaskRunnerThread | None = None
        self._paused = False

        self.setObjectName("dashboard_page")
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        title = TitleLabel("白银之城 · 一条龙控制台")
        subtitle = BodyLabel("1080p 基准视觉自动化 · 支持房产收租、智能体力刷本（单/双倍）、希尔伯特旅馆、红点领取与自动送礼购礼")
        layout.addWidget(title)
        layout.addWidget(subtitle)

        # Control bar card
        ctrl_card = CardWidget()
        ctrl_layout = QHBoxLayout(ctrl_card)
        ctrl_layout.setContentsMargins(16, 14, 16, 14)
        ctrl_layout.setSpacing(12)

        self.btn_start = PrimaryPushButton("启动一条龙")
        self.btn_pause = PushButton("暂停")
        self.btn_stop = PushButton("紧急停止")
        self.btn_pause.setEnabled(False)
        self.btn_stop.setEnabled(False)

        self.dry_run_switch = SwitchButton("离线演练模式 (Dry-Run)")
        self.dry_run_switch.setChecked(True)

        self.status_label = BodyLabel("状态：待机")

        ctrl_layout.addWidget(self.btn_start)
        ctrl_layout.addWidget(self.btn_pause)
        ctrl_layout.addWidget(self.btn_stop)
        ctrl_layout.addSpacing(12)
        ctrl_layout.addWidget(self.dry_run_switch)
        ctrl_layout.addStretch(1)
        ctrl_layout.addWidget(self.status_label)
        layout.addWidget(ctrl_card)

        # Task checklist card
        tasks_card = CardWidget()
        tasks_layout = QVBoxLayout(tasks_card)
        tasks_layout.setContentsMargins(16, 14, 16, 14)
        tasks_layout.setSpacing(10)
        tasks_layout.addWidget(SubtitleLabel("一条龙任务编排（勾选启用，可单独运行）"))

        self._task_checks: dict[str, CheckBox] = {}
        enabled_map = {
            "property_income": self.ctx.profile.property_income.enabled,
            "stamina_farm": self.ctx.profile.stamina.enabled,
            "hilbert_hotel": self.ctx.profile.hilbert_hotel.enabled,
            "affinity_gift": self.ctx.profile.affinity_gift.enabled,
            "daily_claims": self.ctx.profile.daily_claims.enabled,
        }

        for task_id, label in TASK_LABELS.items():
            row = QHBoxLayout()
            cb = CheckBox(label)
            cb.setChecked(enabled_map.get(task_id, True))
            cb.stateChanged.connect(lambda _s, tid=task_id: self._sync_task_toggle(tid))
            btn_single = PushButton("单独运行")
            btn_single.setFixedWidth(96)
            btn_single.clicked.connect(lambda _c=False, tid=task_id: self._start_target(tid))
            row.addWidget(cb)
            row.addStretch(1)
            row.addWidget(btn_single)
            tasks_layout.addLayout(row)
            self._task_checks[task_id] = cb

        layout.addWidget(tasks_card)

        # Live log panel
        log_card = CardWidget()
        log_layout = QVBoxLayout(log_card)
        log_layout.setContentsMargins(16, 14, 16, 14)
        log_layout.setSpacing(8)
        log_header = QHBoxLayout()
        log_header.addWidget(SubtitleLabel("实时运行日志"))
        btn_clear = PushButton("清空日志")
        btn_clear.setFixedWidth(90)
        btn_clear.clicked.connect(lambda: self.log_box.clear())
        log_header.addStretch(1)
        log_header.addWidget(btn_clear)
        log_layout.addLayout(log_header)

        self.log_box = PlainTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setMinimumHeight(240)
        log_layout.addWidget(self.log_box)
        layout.addWidget(log_card)
        layout.addStretch(1)

        self.setWidget(container)

        self.btn_start.clicked.connect(lambda: self._start_target("one_dragon"))
        self.btn_pause.clicked.connect(self._toggle_pause)
        self.btn_stop.clicked.connect(self._stop_worker)

    def _sync_task_toggle(self, task_id: str) -> None:
        checked = self._task_checks[task_id].isChecked()
        p = self.ctx.profile
        if task_id == "property_income":
            p.property_income.enabled = checked
        elif task_id == "stamina_farm":
            p.stamina.enabled = checked
        elif task_id == "hilbert_hotel":
            p.hilbert_hotel.enabled = checked
        elif task_id == "affinity_gift":
            p.affinity_gift.enabled = checked
        elif task_id == "daily_claims":
            p.daily_claims.enabled = checked
        self.ctx.save_profile()

    def _start_target(self, target: str) -> None:
        if self._worker is not None and self._worker.isRunning():
            InfoBar.warning("任务运行中", "请先停止当前任务再启动新任务", parent=self)
            return
        self.ctx.save_profile()
        self._paused = False
        self.btn_pause.setText("暂停")
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_stop.setEnabled(True)
        mode_txt = "演练" if self.dry_run_switch.isChecked() else "实机"
        self.status_label.setText(f"状态：运行中（{mode_txt} · {target}）")

        self._worker = TaskRunnerThread(
            instance_id=self.ctx.config_manager.instance_id,
            target=target,
            dry_run=self.dry_run_switch.isChecked(),
            parent=self,
        )
        self._worker.log_received.connect(self._append_log)
        self._worker.finished_signal.connect(self._on_finished)
        self._worker.start()

    def _toggle_pause(self) -> None:
        if self._worker is None:
            return
        self._paused = not self._paused
        self._worker.set_paused(self._paused)
        self.btn_pause.setText("继续" if self._paused else "暂停")
        self.status_label.setText("状态：已暂停" if self._paused else "状态：运行中")

    def _stop_worker(self) -> None:
        if self._worker is not None:
            self._worker.request_stop()
            self.status_label.setText("状态：正在停止...")

    def _append_log(self, line: str) -> None:
        self.log_box.appendPlainText(line)

    def _on_finished(self, status: str, summary: str) -> None:
        self.btn_start.setEnabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_stop.setEnabled(False)
        self.status_label.setText(f"状态：{status}")
        if status == "success":
            InfoBar.success("运行完成", summary, parent=self)
        elif status == "stopped":
            InfoBar.warning("已停止", summary, parent=self)
        else:
            InfoBar.error("运行异常", summary, parent=self)
