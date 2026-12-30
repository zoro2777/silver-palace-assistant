"""BetterGI-style click-through transparent HUD overlay docked to the game window."""

from __future__ import annotations

import ctypes
import sys
from collections import deque

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget


class OverlayHUD(QWidget):
    """Non-intrusive, always-on-top, click-through live status & log HUD."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._lines: deque[str] = deque(maxlen=5)
        self._dock_anchor: tuple[int, int, int, int] | None = None

        self.setWindowTitle("白银之城小助手 · 悬浮状态栏")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowOpacity(0.80)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        self.panel = QFrame(self)
        self.panel.setObjectName("hudPanel")
        self.panel.setStyleSheet(
            """
            #hudPanel {
                background-color: rgba(16, 22, 34, 125);
                border: 1px solid rgba(168, 198, 240, 82);
                border-radius: 10px;
            }
            QLabel {
                color: #EEF4FF;
                font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
                background: transparent;
            }
            """
        )

        inner = QVBoxLayout(self.panel)
        inner.setContentsMargins(12, 9, 12, 9)
        inner.setSpacing(5)

        header = QHBoxLayout()
        self.title_label = QLabel("✦ 白银之城小助手")
        self.title_label.setStyleSheet("font-size: 12px; font-weight: 700; color: #DCEBFF;")
        self.badge_label = QLabel("▶ 运行中")
        self.badge_label.setStyleSheet(
            "font-size: 11px; font-weight: 600; color: #7CFFB2; "
            "background-color: rgba(46, 160, 96, 80); padding: 1px 6px; border-radius: 4px;"
        )
        header.addWidget(self.title_label)
        header.addStretch(1)
        header.addWidget(self.badge_label)
        inner.addLayout(header)

        self.log_label = QLabel("等待任务日志...")
        self.log_label.setWordWrap(True)
        self.log_label.setStyleSheet("font-size: 11px; color: #C9D8EE; line-height: 1.35;")
        inner.addWidget(self.log_label)

        self.hint_label = QLabel("快捷键：F9 启动/停止  ·  F10 暂停/继续")
        self.hint_label.setStyleSheet("font-size: 10px; color: #8FA8C8;")
        inner.addWidget(self.hint_label)

        root.addWidget(self.panel)
        self.setFixedWidth(360)

    def _apply_win32_click_through(self) -> None:
        if sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            user32 = ctypes.windll.user32
            gwl_exstyle = -20
            ws_ex_layered = 0x00080000
            ws_ex_transparent = 0x00000020
            ws_ex_noactivate = 0x08000000
            ws_ex_toolwindow = 0x00000080
            style = user32.GetWindowLongW(hwnd, gwl_exstyle)
            user32.SetWindowLongW(
                hwnd,
                gwl_exstyle,
                style | ws_ex_layered | ws_ex_transparent | ws_ex_noactivate | ws_ex_toolwindow,
            )
        except Exception:
            pass

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._apply_win32_click_through()

    def dock_to_game_window(
        self,
        client_left: int,
        client_top: int,
        client_width: int,
        client_height: int = 1080,
    ) -> None:
        """Align the HUD neatly inside the bottom-left corner of the game window."""
        self._dock_anchor = (client_left, client_top, client_width, client_height)
        self._reposition_to_anchor()

    def _reposition_to_anchor(self) -> None:
        self.adjustSize()
        if self._dock_anchor is None:
            return
        client_left, client_top, _client_width, client_height = self._dock_anchor
        x = max(12, client_left + 16)
        y = max(12, client_top + client_height - self.height() - 18)
        self.move(x, y)

    def set_status(self, text: str, state: str = "running") -> None:
        self.badge_label.setText(text)
        if state == "paused":
            style = (
                "font-size: 11px; font-weight: 600; color: #FFD875; "
                "background-color: rgba(180, 130, 30, 95); padding: 1px 6px; border-radius: 4px;"
            )
        elif state == "error":
            style = (
                "font-size: 11px; font-weight: 600; color: #FF9494; "
                "background-color: rgba(180, 46, 46, 95); padding: 1px 6px; border-radius: 4px;"
            )
        else:
            style = (
                "font-size: 11px; font-weight: 600; color: #7CFFB2; "
                "background-color: rgba(46, 160, 96, 80); padding: 1px 6px; border-radius: 4px;"
            )
        self.badge_label.setStyleSheet(style)

    def push_log(self, line: str) -> None:
        self._lines.append(line)
        self.log_label.setText("\n".join(self._lines))
        self._reposition_to_anchor()

    def reset_logs(self, header_msg: str = "准备启动一条龙...") -> None:
        self._lines.clear()
        self._lines.append(header_msg)
        self.log_label.setText(header_msg)
        self._reposition_to_anchor()
