"""Dashboard page: One-Dragon controls, task toggles, dry-run switch, and live logs."""

from __future__ import annotations

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtWidgets import QApplication, QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    InfoBar,
    LineEdit,
    MessageBox,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SubtitleLabel,
    SwitchButton,
    TitleLabel,
)

from sp_assistant import __version__
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext
from sp_assistant.core.paths import is_frozen
from sp_assistant.core.updater import (
    ReleaseInfo,
    check_latest_release,
    download_and_stage_update,
    is_newer_version,
    launch_self_updater_and_exit,
)
from sp_assistant.game.catalog import GameCatalog
from sp_assistant.game.planner import build_stamina_plan
from sp_assistant.gui.overlay import OverlayHUD
from sp_assistant.gui.worker import TaskRunnerThread
from sp_assistant.tasks.one_dragon import TASK_LABELS


class _UpdateCheckThread(QThread):
    result_ready = Signal(object, str)  # (ReleaseInfo | None, error_msg)

    def run(self) -> None:
        try:
            rel = check_latest_release()
            self.result_ready.emit(rel, "")
        except Exception as exc:
            self.result_ready.emit(None, str(exc))


class _UpdateDownloadThread(QThread):
    progress = Signal(int, int)
    finished_stage = Signal(str, str)  # (staged_dir_str, error_msg)

    def __init__(self, release: ReleaseInfo, parent=None) -> None:
        super().__init__(parent)
        self.release = release

    def run(self) -> None:
        try:
            staged = download_and_stage_update(
                self.release,
                progress_cb=lambda d, t: self.progress.emit(d, t),
            )
            self.finished_stage.emit(str(staged), "")
        except Exception as exc:
            self.finished_stage.emit("", str(exc))


class DashboardPage(ScrollArea):
    def __init__(self, ctx: SPContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self._worker: TaskRunnerThread | None = None
        self._paused = False
        self._countdown_timer: QTimer | None = None
        self._countdown_remaining = 0
        self._loading_ui = True
        self._overlay = OverlayHUD()
        self._update_check_thread: _UpdateCheckThread | None = None
        self._update_dl_thread: _UpdateDownloadThread | None = None
        self._manual_update_check = False

        self.setObjectName("dashboard_page")
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        header_row = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(4)
        title = TitleLabel("白银之城 · 一条龙控制台")
        subtitle = BodyLabel(
            "BetterGI 风格一键清日常 · 全局热键 F9 启动/停止、F10 暂停/继续 · 1080p 基准自动缩放"
        )
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        header_row.addLayout(title_col, stretch=1)

        self.game_badge = BodyLabel("⚪ 检测游戏窗口中...")
        self.game_badge.setStyleSheet(
            "padding: 6px 12px; border-radius: 8px; "
            "background-color: rgba(128, 128, 128, 36); font-weight: 600;"
        )
        self.btn_check_update = PushButton(f"检查更新 (v{__version__})")
        header_row.addWidget(self.game_badge)
        header_row.addWidget(self.btn_check_update)
        layout.addLayout(header_row)

        # Control bar card
        ctrl_card = CardWidget()
        ctrl_layout = QHBoxLayout(ctrl_card)
        ctrl_layout.setContentsMargins(16, 14, 16, 14)
        ctrl_layout.setSpacing(12)

        self.btn_start = PrimaryPushButton("▶ 启动一条龙 (F9)")
        self.btn_pause = PushButton("暂停 (F10)")
        self.btn_stop = PushButton("紧急停止 (F9)")
        self.btn_cancel_countdown = PushButton("取消自动启动")
        self.btn_pause.setEnabled(False)
        self.btn_stop.setEnabled(False)
        self.btn_cancel_countdown.setVisible(False)

        self.dry_run_switch = SwitchButton("离线演练模式 (Dry-Run)")
        self.dry_run_switch.setChecked(self.ctx.dry_run)

        self.status_label = BodyLabel("状态：待机")

        ctrl_layout.addWidget(self.btn_start)
        ctrl_layout.addWidget(self.btn_pause)
        ctrl_layout.addWidget(self.btn_stop)
        ctrl_layout.addWidget(self.btn_cancel_countdown)
        ctrl_layout.addSpacing(12)
        ctrl_layout.addWidget(self.dry_run_switch)
        ctrl_layout.addStretch(1)
        ctrl_layout.addWidget(self.status_label)
        layout.addWidget(ctrl_card)

        # One-Dragon automation & launch settings card
        auto_card = CardWidget()
        auto_layout = QVBoxLayout(auto_card)
        auto_layout.setContentsMargins(16, 14, 16, 14)
        auto_layout.setSpacing(10)
        auto_layout.addWidget(SubtitleLabel("一条龙自动化设置（打开即清日常 · BetterGI 风格）"))

        toggle_row = QHBoxLayout()
        delay_sec = self.ctx.profile.one_dragon.auto_start_delay_sec
        self.cb_auto_start = CheckBox(f"打开软件后自动开始一条龙（{delay_sec} 秒倒计时可取消）")
        self.cb_auto_start.setChecked(self.ctx.profile.one_dragon.auto_start_on_launch)
        self.cb_auto_launch = CheckBox("游戏未启动时自动拉起")
        self.cb_auto_launch.setChecked(self.ctx.profile.one_dragon.auto_launch_game)
        self.cb_overlay_hud = CheckBox("运行时显示游戏内悬浮状态栏（点击穿透）")
        self.cb_overlay_hud.setChecked(self.ctx.profile.one_dragon.show_overlay_hud)
        toggle_row.addWidget(self.cb_auto_start)
        toggle_row.addSpacing(12)
        toggle_row.addWidget(self.cb_auto_launch)
        toggle_row.addSpacing(12)
        toggle_row.addWidget(self.cb_overlay_hud)
        toggle_row.addStretch(1)
        auto_layout.addLayout(toggle_row)

        toggle_row2 = QHBoxLayout()
        self.cb_smart_daily = CheckBox("智能每日活跃规划（读取城中漫游列表，算最少任务领满 100/100 奖励）")
        self.cb_smart_daily.setChecked(self.ctx.profile.one_dragon.smart_daily_planner)
        self.cb_auto_update = CheckBox("启动时自动检查 GitHub Release 新版本")
        self.cb_auto_update.setChecked(self.ctx.profile.one_dragon.auto_check_updates)
        toggle_row2.addWidget(self.cb_smart_daily)
        toggle_row2.addSpacing(12)
        toggle_row2.addWidget(self.cb_auto_update)
        toggle_row2.addStretch(1)
        auto_layout.addLayout(toggle_row2)

        toggle_row3 = QHBoxLayout()
        self.cb_bg_2d = CheckBox("2D 后台模式（菜单/小游戏不抢鼠标，3D 战斗临时切前台并归还焦点）")
        self.cb_bg_2d.setChecked(getattr(self.ctx.profile.window, "background_2d_mode", True))
        self.cb_redline = CheckBox("全局付费/抽卡安全红线（误入自动 ESC 撤离）")
        self.cb_redline.setChecked(getattr(self.ctx.profile.window, "enable_redline_guard", True))
        self.cb_av_flash = CheckBox("音画融合红黄光预警（WASAPI 音频 + 视觉）")
        self.cb_av_flash.setChecked(getattr(self.ctx.profile.window, "enable_audio_visual_flash", True))
        toggle_row3.addWidget(self.cb_bg_2d)
        toggle_row3.addSpacing(10)
        toggle_row3.addWidget(self.cb_redline)
        toggle_row3.addSpacing(10)
        toggle_row3.addWidget(self.cb_av_flash)
        toggle_row3.addStretch(1)
        auto_layout.addLayout(toggle_row3)

        exe_row = QHBoxLayout()
        exe_row.addWidget(BodyLabel("游戏客户端路径："))
        self.exe_path_input = LineEdit()
        self.exe_path_input.setPlaceholderText("可选：填写 SilverPalaceClient-Win64-Shipping.exe 绝对路径")
        self.exe_path_input.setText(self.ctx.profile.window.game_exe_path)
        self.btn_browse_exe = PushButton("浏览...")
        self.btn_browse_exe.setFixedWidth(84)
        exe_row.addWidget(self.exe_path_input, stretch=1)
        exe_row.addWidget(self.btn_browse_exe)
        auto_layout.addLayout(exe_row)

        after_row = QHBoxLayout()
        after_row.addWidget(BodyLabel("完成后动作："))
        self.after_finish_combo = ComboBox()
        self.after_finish_combo.addItem("仅发送通知 (notify_only)", userData="notify_only")
        self.after_finish_combo.addItem("关闭游戏 (close_game)", userData="close_game")
        self.after_finish_combo.addItem("无操作 (none)", userData="none")
        for idx in range(self.after_finish_combo.count()):
            if self.after_finish_combo.itemData(idx) == self.ctx.profile.one_dragon.after_finish:
                self.after_finish_combo.setCurrentIndex(idx)
                break
        self.btn_save_auto = PushButton("保存自动化设置")
        after_row.addWidget(self.after_finish_combo)
        after_row.addStretch(1)
        after_row.addWidget(self.btn_save_auto)
        auto_layout.addLayout(after_row)
        layout.addWidget(auto_card)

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
            "coffee_workshop": self.ctx.profile.coffee_workshop.enabled,
            "scarlet_gambit": self.ctx.profile.scarlet_gambit.enabled,
            "daily_claims": self.ctx.profile.daily_claims.enabled,
        }

        self.stamina_summary_label = BodyLabel("")
        self.stamina_summary_label.setStyleSheet("color: #4A7BD0; font-size: 12px;")

        for task_id, label in TASK_LABELS.items():
            row = QHBoxLayout()
            cb = CheckBox(label)
            cb.setChecked(enabled_map.get(task_id, True))
            cb.stateChanged.connect(lambda _s, tid=task_id: self._sync_task_toggle(tid))
            btn_single = PushButton("单独运行")
            btn_single.setFixedWidth(96)
            btn_single.clicked.connect(lambda _c=False, tid=task_id: self._start_target(tid))
            row.addWidget(cb)
            if task_id == "stamina_farm":
                row.addSpacing(10)
                row.addWidget(self.stamina_summary_label)
            row.addStretch(1)
            row.addWidget(btn_single)
            tasks_layout.addLayout(row)
            self._task_checks[task_id] = cb

        self.refresh_stamina_summary()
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
        self.btn_cancel_countdown.clicked.connect(lambda: self.cancel_auto_countdown(silent=False))
        self.cb_auto_start.stateChanged.connect(lambda _s: self._save_automation_settings(silent=True))
        self.cb_auto_launch.stateChanged.connect(lambda _s: self._save_automation_settings(silent=True))
        self.cb_overlay_hud.stateChanged.connect(lambda _s: self._save_automation_settings(silent=True))
        self.cb_smart_daily.stateChanged.connect(lambda _s: self._save_automation_settings(silent=True))
        self.cb_auto_update.stateChanged.connect(lambda _s: self._save_automation_settings(silent=True))
        self.cb_bg_2d.stateChanged.connect(lambda _s: self._save_automation_settings(silent=True))
        self.cb_redline.stateChanged.connect(lambda _s: self._save_automation_settings(silent=True))
        self.cb_av_flash.stateChanged.connect(lambda _s: self._save_automation_settings(silent=True))
        self.after_finish_combo.currentIndexChanged.connect(lambda _i: self._save_automation_settings(silent=True))
        self.exe_path_input.editingFinished.connect(lambda: self._save_automation_settings(silent=True))
        self.btn_browse_exe.clicked.connect(self._browse_game_exe)
        self.btn_save_auto.clicked.connect(lambda: self._save_automation_settings(silent=False))
        self.btn_check_update.clicked.connect(lambda: self._check_for_updates(manual=True))
        self._loading_ui = False

        # Live game window detection badge (BetterGI-style)
        self._game_poll_timer = QTimer(self)
        self._game_poll_timer.setInterval(2500)
        self._game_poll_timer.timeout.connect(self._refresh_game_badge)
        if self.ctx.dry_run:
            self.game_badge.setText("🧪 离线演练模式 (Dry-Run)")
        else:
            self._refresh_game_badge()
            self._game_poll_timer.start()
            if self.ctx.profile.one_dragon.auto_check_updates:
                QTimer.singleShot(1800, lambda: self._check_for_updates(manual=False))

    def _refresh_game_badge(self) -> None:
        if self.ctx.dry_run:
            return
        try:
            win = self.ctx.controller.get_window_info()
        except Exception:
            win = None
        if win is not None:
            self.game_badge.setText(f"🟢 已连接《白银之城》 ({win.client_width}×{win.client_height})")
            self.game_badge.setStyleSheet(
                "padding: 6px 12px; border-radius: 8px; "
                "background-color: rgba(34, 150, 82, 48); color: #1A7F44; font-weight: 600;"
            )
            if self._overlay.isVisible():
                self._overlay.dock_to_game_window(
                    win.client_left, win.client_top, win.client_width, win.client_height
                )
        else:
            self.game_badge.setText("⚪ 未检测到游戏窗口 — 打开游戏后按 F9 启动")
            self.game_badge.setStyleSheet(
                "padding: 6px 12px; border-radius: 8px; "
                "background-color: rgba(128, 128, 128, 36); font-weight: 600;"
            )

    def handle_global_toggle_run(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._append_log("[热键 F9] 收到全局急停信号，正在安全终止任务...")
            self._stop_worker()
        else:
            self._start_target("one_dragon")

    def handle_global_toggle_pause(self) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._toggle_pause()

    def cleanup(self) -> None:
        self._game_poll_timer.stop()
        self.cancel_auto_countdown(silent=True)
        if self._worker is not None and self._worker.isRunning():
            self._worker.request_stop()
        self._overlay.hide()
        self._overlay.close()

    def refresh_stamina_summary(self) -> None:
        """Keep Dashboard's stamina task row visibly synced with StaminaPage's active plan."""
        try:
            gd = self.ctx.assets_dir / "game_data"
            plan = build_stamina_plan(
                self.ctx.profile.stamina, GameCatalog(gd), CombatAssetRepository(gd)
            )
            mode_tag = "自定义" if self.ctx.profile.stamina.mode == "custom" else "培养目标"
            if plan:
                preview = "、".join(
                    f"{p.domain_name}×{p.runs}({p.reward_multiplier}x)" for p in plan[:3]
                )
                if len(plan) > 3:
                    preview += f" 等{len(plan)}项"
                self.stamina_summary_label.setText(f"[{mode_tag}] {preview}")
            else:
                self.stamina_summary_label.setText(f"[{mode_tag}] 当前无待刷副本")
        except Exception:
            pass

    def _browse_game_exe(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择《白银之城》游戏客户端可执行文件",
            self.exe_path_input.text().strip(),
            "Executable Files (*.exe);;All Files (*)",
        )
        if path:
            self.exe_path_input.setText(path)
            self._save_automation_settings(silent=False)

    def _save_automation_settings(self, silent: bool = False) -> None:
        if self._loading_ui:
            return
        od = self.ctx.profile.one_dragon
        od.auto_start_on_launch = self.cb_auto_start.isChecked()
        od.auto_launch_game = self.cb_auto_launch.isChecked()
        od.show_overlay_hud = self.cb_overlay_hud.isChecked()
        od.smart_daily_planner = self.cb_smart_daily.isChecked()
        od.auto_check_updates = self.cb_auto_update.isChecked()
        self.ctx.profile.window.background_2d_mode = self.cb_bg_2d.isChecked()
        self.ctx.profile.window.enable_redline_guard = self.cb_redline.isChecked()
        self.ctx.profile.window.enable_audio_visual_flash = self.cb_av_flash.isChecked()
        if hasattr(self.ctx.controller, "background_2d"):
            self.ctx.controller.background_2d = self.cb_bg_2d.isChecked()
        self.ctx.redline_guard.enabled = self.cb_redline.isChecked()
        after_val = self.after_finish_combo.currentData()
        if after_val in ("none", "close_game", "notify_only"):
            od.after_finish = after_val
        self.ctx.profile.window.game_exe_path = self.exe_path_input.text().strip()
        self.ctx.save_profile()
        if not silent:
            InfoBar.success("已保存", "一条龙自动化与启动设置已保存", parent=self)

    def start_auto_countdown(self, delay_sec: int | None = None) -> None:
        """Start a cancellable countdown before triggering One-Dragon (never used in dry_run)."""
        if self.ctx.dry_run:
            return
        self.cancel_auto_countdown(silent=True)
        seconds = self.ctx.profile.one_dragon.auto_start_delay_sec if delay_sec is None else delay_sec
        self._countdown_remaining = max(1, int(seconds))
        self.btn_cancel_countdown.setVisible(True)
        self.status_label.setText(f"状态：{self._countdown_remaining} 秒后自动启动一条龙（可取消）")
        self._countdown_timer = QTimer(self)
        self._countdown_timer.setInterval(1000)
        self._countdown_timer.timeout.connect(self._on_countdown_tick)
        self._countdown_timer.start()

    def cancel_auto_countdown(self, silent: bool = False) -> None:
        if self._countdown_timer is not None:
            self._countdown_timer.stop()
            self._countdown_timer.deleteLater()
            self._countdown_timer = None
        self._countdown_remaining = 0
        self.btn_cancel_countdown.setVisible(False)
        if not silent:
            self.status_label.setText("状态：已取消自动启动")

    def _on_countdown_tick(self) -> None:
        self._countdown_remaining -= 1
        if self._countdown_remaining <= 0:
            self.cancel_auto_countdown(silent=True)
            self._start_target("one_dragon")
            return
        self.status_label.setText(f"状态：{self._countdown_remaining} 秒后自动启动一条龙（可取消）")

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
        elif task_id == "coffee_workshop":
            p.coffee_workshop.enabled = checked
        elif task_id == "scarlet_gambit":
            p.scarlet_gambit.enabled = checked
        elif task_id == "daily_claims":
            p.daily_claims.enabled = checked
        self.ctx.save_profile()

    def _show_overlay_if_enabled(self, target: str) -> None:
        if self.dry_run_switch.isChecked() or not self.cb_overlay_hud.isChecked():
            return
        self._overlay.reset_logs(f"启动任务：{target}")
        self._overlay.set_status("▶ 运行中", "running")
        try:
            win = self.ctx.controller.get_window_info()
            if win is not None:
                self._overlay.dock_to_game_window(
                    win.client_left, win.client_top, win.client_width, win.client_height
                )
            else:
                self._overlay.move(24, 760)
        except Exception:
            self._overlay.move(24, 760)
        self._overlay.show()

    def _start_target(self, target: str) -> None:
        self.cancel_auto_countdown(silent=True)
        if self._worker is not None and self._worker.isRunning():
            InfoBar.warning("任务运行中", "请先停止当前任务再启动新任务", parent=self)
            return
        self.ctx.save_profile()
        self._paused = False
        self.btn_pause.setText("暂停 (F10)")
        self.btn_start.setEnabled(False)
        self.btn_pause.setEnabled(True)
        self.btn_stop.setEnabled(True)
        mode_txt = "演练" if self.dry_run_switch.isChecked() else "实机"
        self.status_label.setText(f"状态：运行中（{mode_txt} · {target}）")
        self._show_overlay_if_enabled(target)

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
        self.btn_pause.setText("继续 (F10)" if self._paused else "暂停 (F10)")
        self.status_label.setText("状态：已暂停" if self._paused else "状态：运行中")
        if self._overlay.isVisible():
            self._overlay.set_status("⏸ 已暂停" if self._paused else "▶ 运行中", "paused" if self._paused else "running")

    def _stop_worker(self) -> None:
        self.cancel_auto_countdown(silent=False)
        if self._worker is not None:
            self._worker.request_stop()
            self.status_label.setText("状态：正在停止...")
            if self._overlay.isVisible():
                self._overlay.set_status("⏹ 停止中", "error")

    def _append_log(self, line: str) -> None:
        self.log_box.appendPlainText(line)
        if self._overlay.isVisible():
            self._overlay.push_log(line)

    def _on_finished(self, status: str, summary: str) -> None:
        self.btn_start.setEnabled(True)
        self.btn_pause.setEnabled(False)
        self.btn_stop.setEnabled(False)
        self._overlay.hide()
        self.status_label.setText(f"状态：{status}")
        if status == "success":
            InfoBar.success("运行完成", summary, parent=self)
        elif status == "stopped":
            InfoBar.warning("已停止", summary, parent=self)
        else:
            InfoBar.error("运行异常", summary, parent=self)

    def _check_for_updates(self, manual: bool = True) -> None:
        if self._update_check_thread is not None and self._update_check_thread.isRunning():
            return
        self._manual_update_check = manual
        if manual:
            self.btn_check_update.setEnabled(False)
            self.btn_check_update.setText("检查更新中...")
        self._update_check_thread = _UpdateCheckThread(self)
        self._update_check_thread.result_ready.connect(self._on_update_checked)
        self._update_check_thread.start()

    def _on_update_checked(self, release: object, err: str) -> None:
        self.btn_check_update.setEnabled(True)
        self.btn_check_update.setText(f"检查更新 (v{__version__})")
        if err:
            if self._manual_update_check:
                InfoBar.warning("检查更新失败", f"无法连接 GitHub Releases：{err}", parent=self)
            return
        if not isinstance(release, ReleaseInfo):
            if self._manual_update_check:
                InfoBar.info("暂无发布版本", "GitHub 仓库尚未发布公开 Release", parent=self)
            return
        if not is_newer_version(release.version, __version__):
            if self._manual_update_check:
                InfoBar.success("已是最新版本", f"当前已是最新版 v{__version__}", parent=self)
            return

        notes = (release.body or "包含日常自动化优化与问题修复。").strip()
        if len(notes) > 420:
            notes = notes[:420] + "..."
        box = MessageBox(
            f"发现新版本 {release.tag_name}",
            f"当前版本：v{__version__} → 最新版本：{release.tag_name}\n\n{notes}\n\n"
            f"点击「确认」将自动下载并替换程序（保留你的 config 配置与日志）后重启。",
            self.window(),
        )
        if box.exec():
            self._start_update_download(release)

    def _start_update_download(self, release: ReleaseInfo) -> None:
        if not is_frozen():
            InfoBar.info(
                "源码开发模式",
                f"检测到新版本 {release.tag_name}，源码模式请使用 git pull 更新，或下载 Release 压缩包。",
                parent=self,
            )
            return
        self.btn_check_update.setEnabled(False)
        self.btn_check_update.setText("下载更新中...")
        self._append_log(f"[自动更新] 开始下载 {release.asset_name} ...")
        self._update_dl_thread = _UpdateDownloadThread(release, self)
        self._update_dl_thread.progress.connect(self._on_update_progress)
        self._update_dl_thread.finished_stage.connect(self._on_update_staged)
        self._update_dl_thread.start()

    def _on_update_progress(self, done: int, total: int) -> None:
        if total > 0:
            pct = int(done * 100 / total)
            self.btn_check_update.setText(f"下载中 {pct}%")

    def _on_update_staged(self, staged_dir: str, err: str) -> None:
        if err or not staged_dir:
            self.btn_check_update.setEnabled(True)
            self.btn_check_update.setText(f"检查更新 (v{__version__})")
            InfoBar.error("自动更新失败", err or "解压失败", parent=self)
            return
        import os
        import threading
        from pathlib import Path

        self._append_log("[自动更新] 下载并解压完成，正在应用更新并自动重启...")
        launch_self_updater_and_exit(Path(staged_dir))
        # Guarantee DLL handles are released promptly even if Qt event loop exits or threads linger
        killer = threading.Timer(0.5, lambda: os._exit(0))
        killer.daemon = True
        killer.start()
        win = self.window()
        if win is not None:
            win.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()
