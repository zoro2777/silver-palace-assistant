"""Lightweight BetterGI-style global hotkey watcher (F9 start/stop, F10 pause/resume)."""

from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QObject, QTimer, Signal

VK_F9 = 0x78
VK_F10 = 0x79


class GlobalHotkeyWatcher(QObject):
    """Polls global Win32 key state safely without intrusive global DLL hooks."""

    toggle_run_pressed = Signal()
    toggle_pause_pressed = Signal()

    def __init__(self, parent=None, enabled: bool = True) -> None:
        super().__init__(parent)
        self._f9_down = False
        self._f10_down = False
        self._timer = QTimer(self)
        self._timer.setInterval(110)
        self._timer.timeout.connect(self._poll)
        if enabled and sys.platform == "win32":
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def _poll(self) -> None:
        try:
            user32 = ctypes.windll.user32
            f9 = bool(user32.GetAsyncKeyState(VK_F9) & 0x8000)
            f10 = bool(user32.GetAsyncKeyState(VK_F10) & 0x8000)
        except Exception:
            return

        if f9 and not self._f9_down:
            self.toggle_run_pressed.emit()
        self._f9_down = f9

        if f10 and not self._f10_down:
            self.toggle_pause_pressed.emit()
        self._f10_down = f10
