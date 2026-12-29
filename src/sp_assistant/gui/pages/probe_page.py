"""Phase 0 Environment Probe & 1080p Screen Calibration Status page."""

from __future__ import annotations

import json

from PySide6.QtWidgets import QHBoxLayout, QTableWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    InfoBar,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    TitleLabel,
)

from sp_assistant.core.context import SPContext
from sp_assistant.tools.probe import run_environment_probe


class ProbePage(ScrollArea):
    def __init__(self, ctx: SPContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx

        self.setObjectName("probe_page")
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        layout.addWidget(TitleLabel("Phase 0 实机环境探针与 1080p 画面建档"))
        layout.addWidget(BodyLabel("用于确认《白银之城》窗口句柄、1920×1080 客户区尺寸、管理员权限、截屏画面是否正常，以及各界面坐标校准进度"))

        privacy_card = CardWidget()
        privacy_card.setStyleSheet(
            "CardWidget { border: 1px solid rgba(0, 159, 170, 0.45); "
            "background-color: rgba(0, 159, 170, 0.08); border-radius: 8px; }"
        )
        privacy_layout = QHBoxLayout(privacy_card)
        privacy_layout.setContentsMargins(16, 10, 16, 10)
        self.privacy_badge = StrongBodyLabel("🔒 隐私保护已开启：所有截屏均自动涂黑左下角 UID 区域")
        privacy_layout.addWidget(self.privacy_badge)
        privacy_layout.addStretch(1)
        layout.addWidget(privacy_card)

        btn_row = QHBoxLayout()
        btn_real = PrimaryPushButton("运行实机探针（检测游戏窗口与截屏）")
        btn_real.clicked.connect(lambda: self._run_probe(dry_run=False))
        btn_mock = PushButton("运行离线模拟探针")
        btn_mock.clicked.connect(lambda: self._run_probe(dry_run=True))
        btn_row.addWidget(btn_real)
        btn_row.addWidget(btn_mock)
        btn_row.addStretch(1)
        layout.addLayout(btn_row)

        out_card = CardWidget()
        ol = QVBoxLayout(out_card)
        ol.setContentsMargins(16, 14, 16, 14)
        ol.addWidget(SubtitleLabel("探针检测报告"))
        self.report_box = PlainTextEdit()
        self.report_box.setReadOnly(True)
        self.report_box.setMinimumHeight(200)
        ol.addWidget(self.report_box)
        layout.addWidget(out_card)

        cal_card = CardWidget()
        cl = QVBoxLayout(cal_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.addWidget(SubtitleLabel("1080p screen_info 画面建档与校准进度"))
        self.cal_table = TableWidget()
        self.cal_table.setColumnCount(4)
        self.cal_table.setHorizontalHeaderLabels(["画面 ID", "中文名", "已定义区域数", "已实机校准"])
        self.cal_table.verticalHeader().hide()
        self.cal_table.setMinimumHeight(220)
        cl.addWidget(self.cal_table)
        layout.addWidget(cal_card)
        layout.addStretch(1)

        self.setWidget(container)
        self._refresh_cal_table()

    def _refresh_cal_table(self) -> None:
        self.ctx.screen_registry.reload()
        screens = list(self.ctx.screen_registry.screens.values())
        self.cal_table.setRowCount(len(screens))
        for row, info in enumerate(screens):
            total = len(info.areas)
            cal_cnt = sum(1 for a in info.areas.values() if a.calibrated)
            self.cal_table.setItem(row, 0, QTableWidgetItem(info.screen_id))
            self.cal_table.setItem(row, 1, QTableWidgetItem(info.screen_name))
            self.cal_table.setItem(row, 2, QTableWidgetItem(str(total)))
            self.cal_table.setItem(row, 3, QTableWidgetItem(f"{cal_cnt} / {total}"))
        self.cal_table.resizeColumnsToContents()

    def _run_probe(self, dry_run: bool) -> None:
        probe_ctx = SPContext(
            project_root=self.ctx.project_root,
            instance_id=self.ctx.config_manager.instance_id,
            dry_run=dry_run,
        )
        report = run_environment_probe(probe_ctx, save_capture=not dry_run)
        self.report_box.setPlainText(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        self._refresh_cal_table()
        if report.window_found and report.capture_ok:
            InfoBar.success("探针通过", f"已检测到窗口：{report.window_title} ({report.client_width}x{report.client_height})", parent=self)
        else:
            InfoBar.warning("未检测到实机窗口", "请查看下方探针报告中的提示信息", parent=self)
