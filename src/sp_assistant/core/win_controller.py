"""Non-invasive Win32 window capture and OS-level SendInput controller.

Uses only standard OS window APIs (EnumWindows, GetClientRect, ClientToScreen,
BitBlt / PrintWindow) and foreground-checked SendInput for keyboard/mouse actions.
Includes a MockGameController for deterministic offline dry-runs and unit tests.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass, field

import numpy as np

from sp_assistant.core.resolution import BASE_HEIGHT, BASE_WIDTH, Point, Rect, ResolutionProfile

DEFAULT_WINDOW_KEYWORDS = ("SilverPalace", "白银之城", "Silver Palace")
DEFAULT_PROCESS_KEYWORDS = (
    "silverpalaceclient-win64-shipping.exe",
    "silverpalaceclient",
    "silverpalace",
    "silver_palace",
    "baiyin",
)
EXCLUDED_PROCESS_NAMES = frozenset(
    {
        "msedge.exe",
        "chrome.exe",
        "firefox.exe",
        "brave.exe",
        "opera.exe",
        "antigravity.exe",
        "code.exe",
        "cursor.exe",
        "explorer.exe",
        "windowsterminal.exe",
        "powershell.exe",
        "pwsh.exe",
        "cmd.exe",
        "python.exe",
        "pythonw.exe",
        "silverpalaceassistant.exe",
        "silverpalacelauncherglobal.exe",
        "silverpalacelauncher.exe",
    }
)


def _is_excluded_process(proc_name_lower: str) -> bool:
    if proc_name_lower in EXCLUDED_PROCESS_NAMES:
        return True
    if "assistant" in proc_name_lower or "launcher" in proc_name_lower:
        return True
    return False

if sys.platform == "win32":
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    process_name: str
    pid: int
    client_left: int
    client_top: int
    client_width: int
    client_height: int
    is_foreground: bool


KEY_VK_MAP: dict[str, int] = {
    "a": 0x41, "b": 0x42, "c": 0x43, "d": 0x44, "e": 0x45, "f": 0x46,
    "g": 0x47, "h": 0x48, "i": 0x49, "j": 0x4A, "k": 0x4B, "l": 0x4C,
    "m": 0x4D, "n": 0x4E, "o": 0x4F, "p": 0x50, "q": 0x51, "r": 0x52,
    "s": 0x53, "t": 0x54, "u": 0x55, "v": 0x56, "w": 0x57, "x": 0x58,
    "y": 0x59, "z": 0x5A,
    "0": 0x30, "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34,
    "5": 0x35, "6": 0x36, "7": 0x37, "8": 0x38, "9": 0x39,
    "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "space": 0x20, "shift": 0x10, "lshift": 0xA0, "ctrl": 0x11, "alt": 0x12,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74,
    "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
}


class GameController(ABC):
    """Abstract interface implemented by Win32GameController and MockGameController."""

    @abstractmethod
    def get_window_info(self) -> WindowInfo | None:
        ...

    @abstractmethod
    def get_resolution_profile(self) -> ResolutionProfile:
        ...

    @abstractmethod
    def capture(self) -> np.ndarray:
        """Capture game client area as BGR uint8 ndarray (normalized to 1080p if needed)."""
        ...

    def capture_fast(self) -> np.ndarray:
        """Low-latency thread-safe capture used by high-frequency combat flash detection."""
        return self.capture()

    @abstractmethod
    def click(self, pt: Point, button: str = "left", hold_sec: float = 0.05) -> None:
        ...

    @abstractmethod
    def click_rect(self, rect: Rect, button: str = "left", hold_sec: float = 0.05) -> None:
        ...

    def mouse_down(self, pt: Point, button: str = "left") -> None:
        """Move to pt and press-and-hold mouse button (caller MUST pair with mouse_up in try/finally)."""
        self.click(pt, button=button, hold_sec=0.05)

    def mouse_up(self, button: str = "left") -> None:
        """Release a mouse button previously pressed via mouse_down."""
        return None

    @abstractmethod
    def drag(self, start: Point, end: Point, duration_sec: float = 0.35) -> None:
        ...

    @abstractmethod
    def key_press(self, key: str, hold_sec: float = 0.06) -> None:
        ...

    def key_down(self, key: str) -> None:
        """Press and hold a keyboard key (caller MUST pair with key_up in try/finally)."""
        self.key_press(key, hold_sec=0.04)

    def key_up(self, key: str) -> None:
        """Release a keyboard key previously held via key_down."""
        return None

    @abstractmethod
    def mouse_wheel(self, delta: int, pt: Point | None = None) -> None:
        ...

    @abstractmethod
    def move_mouse_relative(self, dx: int, dy: int = 0, steps: int = 8) -> None:
        """Rotate 3D camera using relative mouse deltas (MOUSEEVENTF_MOVE)."""
        ...

    @contextmanager
    def foreground_scope(self, restore_previous: bool = True) -> Iterator[None]:
        """Temporarily switch to foreground SendInput for 3D actions and restore prior focus on exit."""
        yield

    def is_admin(self) -> bool:
        if sys.platform != "win32":
            return False
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False


@dataclass
class RecordedAction:
    kind: str
    payload: dict
    timestamp: float = field(default_factory=time.time)


class MockGameController(GameController):
    """Offline mock controller for dry-runs, combat simulation, and unit tests."""

    def __init__(
        self,
        width: int = BASE_WIDTH,
        height: int = BASE_HEIGHT,
        auto_scale: bool = True,
    ) -> None:
        self._profile = ResolutionProfile(width=width, height=height, auto_scale=auto_scale)
        self.actions: list[RecordedAction] = []
        self._frame = np.zeros((BASE_HEIGHT, BASE_WIDTH, 3), dtype=np.uint8)
        self.fg_scope_entries: int = 0
        self.in_foreground_scope: bool = False

    @contextmanager
    def foreground_scope(self, restore_previous: bool = True) -> Iterator[None]:
        self.fg_scope_entries += 1
        prev = self.in_foreground_scope
        self.in_foreground_scope = True
        try:
            yield
        finally:
            self.in_foreground_scope = prev

    def set_frame(self, frame: np.ndarray) -> None:
        self._frame = frame

    def get_window_info(self) -> WindowInfo | None:
        return WindowInfo(
            hwnd=0x1080,
            title="白银之城 (Mock)",
            process_name="SilverPalace.exe",
            pid=9999,
            client_left=0,
            client_top=0,
            client_width=self._profile.width,
            client_height=self._profile.height,
            is_foreground=True,
        )

    def get_resolution_profile(self) -> ResolutionProfile:
        return self._profile

    def capture(self) -> np.ndarray:
        return self._frame.copy()

    def click(self, pt: Point, button: str = "left", hold_sec: float = 0.05) -> None:
        client_pt = self._profile.to_client_point(pt)
        self.actions.append(
            RecordedAction("click", {"x": client_pt.x, "y": client_pt.y, "button": button, "hold": hold_sec})
        )

    def click_rect(self, rect: Rect, button: str = "left", hold_sec: float = 0.05) -> None:
        self.click(rect.center, button=button, hold_sec=hold_sec)

    def mouse_down(self, pt: Point, button: str = "left") -> None:
        client_pt = self._profile.to_client_point(pt)
        self.actions.append(RecordedAction("mouse_down", {"x": client_pt.x, "y": client_pt.y, "button": button}))

    def mouse_up(self, button: str = "left") -> None:
        self.actions.append(RecordedAction("mouse_up", {"button": button}))

    def drag(self, start: Point, end: Point, duration_sec: float = 0.35) -> None:
        p1 = self._profile.to_client_point(start)
        p2 = self._profile.to_client_point(end)
        self.actions.append(
            RecordedAction("drag", {"x1": p1.x, "y1": p1.y, "x2": p2.x, "y2": p2.y, "duration": duration_sec})
        )

    def key_press(self, key: str, hold_sec: float = 0.06) -> None:
        self.actions.append(RecordedAction("key_press", {"key": key.lower(), "hold": hold_sec}))

    def key_down(self, key: str) -> None:
        self.actions.append(RecordedAction("key_down", {"key": key.lower()}))

    def key_up(self, key: str) -> None:
        self.actions.append(RecordedAction("key_up", {"key": key.lower()}))

    def mouse_wheel(self, delta: int, pt: Point | None = None) -> None:
        payload = {"delta": delta}
        if pt is not None:
            cp = self._profile.to_client_point(pt)
            payload.update({"x": cp.x, "y": cp.y})
        self.actions.append(RecordedAction("mouse_wheel", payload))

    def move_mouse_relative(self, dx: int, dy: int = 0, steps: int = 8) -> None:
        self.actions.append(RecordedAction("camera_move", {"dx": int(dx), "dy": int(dy), "steps": steps}))


class Win32GameController(GameController):
    """Windows non-invasive PrintWindow/BitBlt capture + 2D background / 3D foreground input controller."""

    def __init__(
        self,
        window_keywords: tuple[str, ...] = DEFAULT_WINDOW_KEYWORDS,
        process_keywords: tuple[str, ...] = DEFAULT_PROCESS_KEYWORDS,
        auto_scale: bool = True,
        require_foreground: bool = True,
        background_2d: bool = False,
    ) -> None:
        self.window_keywords = tuple(k.lower() for k in window_keywords)
        self.process_keywords = tuple(k.lower() for k in process_keywords)
        self.auto_scale = auto_scale
        self.require_foreground = require_foreground
        self.background_2d = background_2d
        self._fg_scope_depth: int = 0
        self._cached_hwnd: int = 0
        self._cached_title: str = ""
        self._cached_proc: str = ""
        self._cached_pid: int = 0
        self._capture_lock = threading.Lock()

    @property
    def use_background_messages(self) -> bool:
        """True when 2D background messaging is enabled and not inside a 3D foreground_scope."""
        return self.background_2d and self._fg_scope_depth == 0

    @contextmanager
    def foreground_scope(self, restore_previous: bool = True) -> Iterator[None]:
        """Bring game to foreground for 3D camera/combat and restore prior user window afterwards."""
        if sys.platform != "win32":
            yield
            return
        user32 = ctypes.windll.user32
        prev_fg = int(user32.GetForegroundWindow()) if self._fg_scope_depth == 0 else 0
        self._fg_scope_depth += 1
        try:
            self.bring_to_foreground()
            yield
        finally:
            self._fg_scope_depth = max(0, self._fg_scope_depth - 1)
            if restore_previous and self._fg_scope_depth == 0 and self.background_2d and prev_fg:
                try:
                    info = self._get_cached_window_info()
                    game_hwnd = info.hwnd if info else 0
                    if prev_fg != game_hwnd and user32.IsWindow(prev_fg) and user32.IsWindowVisible(prev_fg):
                        user32.SetForegroundWindow(prev_fg)
                except Exception:
                    pass

    def _get_cached_window_info(self) -> WindowInfo | None:
        """Fast <0.05ms Win32 check on cached HWND (avoids EnumWindows + psutil on every frame/key)."""
        if sys.platform != "win32" or not self._cached_hwnd:
            return None
        user32 = ctypes.windll.user32
        hwnd = self._cached_hwnd
        if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd):
            self._cached_hwnd = 0
            return None

        class RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        crect = RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(crect)):
            self._cached_hwnd = 0
            return None
        cw = int(crect.right - crect.left)
        ch = int(crect.bottom - crect.top)
        if cw <= 0 or ch <= 0:
            self._cached_hwnd = 0
            return None
        pt = POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        fg_hwnd = int(user32.GetForegroundWindow())
        return WindowInfo(
            hwnd=int(hwnd),
            title=self._cached_title,
            process_name=self._cached_proc,
            pid=self._cached_pid,
            client_left=int(pt.x),
            client_top=int(pt.y),
            client_width=cw,
            client_height=ch,
            is_foreground=(int(hwnd) == fg_hwnd),
        )

    def _get_process_name(self, pid: int) -> str:
        try:
            import psutil

            return psutil.Process(pid).name()
        except Exception:
            return ""

    def list_candidate_windows(self) -> list[WindowInfo]:
        if sys.platform != "win32":
            return []
        user32 = ctypes.windll.user32
        fg_hwnd = int(user32.GetForegroundWindow())
        results: list[WindowInfo] = []

        class RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        class POINT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def enum_cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            title = buf.value.strip()
            if not title:
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) == os.getpid():
                return True
            proc_name = self._get_process_name(int(pid.value))
            tl = title.lower()
            pl = proc_name.lower()
            if _is_excluded_process(pl):
                return True
            proc_match = any(k in pl for k in self.process_keywords)
            title_match = any(k in tl for k in self.window_keywords)
            if proc_match or title_match:
                crect = RECT()
                if not user32.GetClientRect(hwnd, ctypes.byref(crect)):
                    return True
                cw = int(crect.right - crect.left)
                ch = int(crect.bottom - crect.top)
                if cw <= 0 or ch <= 0:
                    return True
                pt = POINT(0, 0)
                user32.ClientToScreen(hwnd, ctypes.byref(pt))
                results.append(
                    WindowInfo(
                        hwnd=int(hwnd),
                        title=title,
                        process_name=proc_name,
                        pid=int(pid.value),
                        client_left=int(pt.x),
                        client_top=int(pt.y),
                        client_width=cw,
                        client_height=ch,
                        is_foreground=(int(hwnd) == fg_hwnd),
                    )
                )
            return True

        user32.EnumWindows(enum_cb, 0)
        return results

    def get_window_info(self) -> WindowInfo | None:
        cached = self._get_cached_window_info()
        if cached is not None:
            return cached
        windows = self.list_candidate_windows()
        if not windows:
            self._cached_hwnd = 0
            return None
        # Prefer exact SilverPalaceClient game binary first, then process keyword, then largest window.
        windows.sort(
            key=lambda w: (
                "silverpalaceclient" in w.process_name.lower(),
                any(k in w.process_name.lower() for k in self.process_keywords),
                w.client_width * w.client_height,
            ),
            reverse=True,
        )
        chosen = windows[0]
        self._cached_hwnd = chosen.hwnd
        self._cached_title = chosen.title
        self._cached_proc = chosen.process_name
        self._cached_pid = chosen.pid
        return chosen

    def get_resolution_profile(self) -> ResolutionProfile:
        info = self.get_window_info()
        if info is None:
            return ResolutionProfile(width=BASE_WIDTH, height=BASE_HEIGHT, auto_scale=self.auto_scale)
        return ResolutionProfile(
            width=info.client_width,
            height=info.client_height,
            auto_scale=self.auto_scale,
        )

    def _capture_raw(self, info: WindowInfo, use_print_window: bool = False) -> np.ndarray:
        if sys.platform != "win32":
            raise RuntimeError("Win32 capture is only supported on Windows.")
        import cv2

        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        w, h = info.client_width, info.client_height

        # Explicit 64-bit Win32 signatures to avoid pointer truncation/OverflowError.
        user32.GetDC.argtypes = [wintypes.HWND]
        user32.GetDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        user32.PrintWindow.restype = wintypes.BOOL

        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.BitBlt.argtypes = [
            wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
        ]
        gdi32.BitBlt.restype = wintypes.BOOL
        gdi32.GetDIBits.argtypes = [
            wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
            ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
        ]
        gdi32.GetDIBits.restype = ctypes.c_int

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", wintypes.DWORD),
                ("biWidth", wintypes.LONG),
                ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD),
                ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD),
                ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG),
                ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD),
            ]

        class BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]

        hdc_src = user32.GetDC(info.hwnd if use_print_window else 0)
        hdc_mem = gdi32.CreateCompatibleDC(hdc_src)
        hbmp = gdi32.CreateCompatibleBitmap(hdc_src, w, h)
        old_obj = gdi32.SelectObject(hdc_mem, hbmp)
        try:
            if use_print_window:
                # PW_CLIENTONLY (0x1) | PW_RENDERFULLCONTENT (0x2)
                user32.PrintWindow(info.hwnd, hdc_mem, 0x00000003)
            else:
                gdi32.BitBlt(hdc_mem, 0, 0, w, h, hdc_src, info.client_left, info.client_top, 0x00CC0020)

            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h  # top-down
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = 0

            buf = np.empty((h, w, 4), dtype=np.uint8)
            gdi32.GetDIBits(hdc_mem, hbmp, 0, h, buf.ctypes.data, ctypes.byref(bmi), 0)
            bgr = buf[:, :, :3].copy()
        finally:
            gdi32.SelectObject(hdc_mem, old_obj)
            gdi32.DeleteObject(hbmp)
            gdi32.DeleteDC(hdc_mem)
            user32.ReleaseDC(info.hwnd if use_print_window else 0, hdc_src)

        if (w, h) != (BASE_WIDTH, BASE_HEIGHT) and self.auto_scale:
            bgr = cv2.resize(bgr, (BASE_WIDTH, BASE_HEIGHT), interpolation=cv2.INTER_AREA)
        return bgr

    def capture(self) -> np.ndarray:
        with self._capture_lock:
            info = self.get_window_info()
            if info is None:
                raise RuntimeError("ERR:GAME_WINDOW_NOT_FOUND")
            # Prefer PrintWindow(PW_CLIENTONLY | PW_RENDERFULLCONTENT) first so occluded windows
            # still produce clean unoccluded game frames; fallback to desktop BitBlt if needed.
            frame = self._capture_raw(info, use_print_window=True)
            if float(frame.mean()) < 1.0:
                fallback = self._capture_raw(info, use_print_window=False)
                if float(fallback.mean()) > float(frame.mean()):
                    return fallback
            return frame

    def capture_fast(self) -> np.ndarray:
        """~2-4ms thread-safe foreground BitBlt capture for 30Hz combat flash watching."""
        with self._capture_lock:
            info = self.get_window_info()
            if info is None:
                raise RuntimeError("ERR:GAME_WINDOW_NOT_FOUND")
            if info.is_foreground:
                frame = self._capture_raw(info, use_print_window=False)
                if float(frame.mean()) >= 1.0:
                    return frame
            return self._capture_raw(info, use_print_window=True)

    def bring_to_foreground(self) -> bool:
        """Attempt to restore and activate the game window via standard Win32 APIs."""
        if sys.platform != "win32":
            return False
        info = self.get_window_info()
        if info is None:
            return False
        if info.is_foreground:
            return True
        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        if user32.IsIconic(info.hwnd):
            user32.ShowWindow(info.hwnd, SW_RESTORE)
        # Brief Alt tap satisfies Windows foreground lock timeout cleanly
        user32.keybd_event(0x12, 0, 0, 0)
        user32.keybd_event(0x12, 0, 0x0002, 0)
        user32.SetForegroundWindow(info.hwnd)
        time.sleep(0.15)
        refreshed = self.get_window_info()
        return bool(refreshed and refreshed.is_foreground)

    def _ensure_foreground(self) -> WindowInfo:
        info = self.get_window_info()
        if info is None:
            raise RuntimeError("ERR:GAME_WINDOW_NOT_FOUND")
        if self.require_foreground and not info.is_foreground:
            if not self.bring_to_foreground():
                raise RuntimeError(f"ERR:GAME_NOT_FOREGROUND (window='{info.title}')")
            info = self.get_window_info()
            if info is None:
                raise RuntimeError("ERR:GAME_WINDOW_NOT_FOUND")
        return info

    def _send_mouse_input(self, flags: int, mouse_data: int = 0) -> None:
        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

        inp = INPUT(type=0, mi=MOUSEINPUT(0, 0, mouse_data, flags, 0, 0))
        ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def _send_key_input(self, vk: int, key_up: bool = False) -> None:
        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

        user32 = ctypes.windll.user32
        scan = user32.MapVirtualKeyW(vk, 0)
        flags = 0x0008  # KEYEVENTF_SCANCODE
        if vk in (0x25, 0x26, 0x27, 0x28):
            flags |= 0x0001  # KEYEVENTF_EXTENDEDKEY
        if key_up:
            flags |= 0x0002  # KEYEVENTF_KEYUP
        inp = INPUT(type=1, ki=KEYBDINPUT(0, scan, flags, 0, 0))
        user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))

    def _move_cursor_physical(self, screen_x: int, screen_y: int) -> None:
        ctypes.windll.user32.SetCursorPos(int(screen_x), int(screen_y))

    @staticmethod
    def _make_lparam(x: int, y: int) -> int:
        return ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)

    def _bg_click(self, info: WindowInfo, cp: Point, button: str = "left", hold_sec: float = 0.085) -> None:
        """Send non-focus-stealing Win32 mouse messages tuned for UE5 unfocused-FPS Slate ticks.

        UE5 throttles background rendering to ~15-30 FPS (33-66ms/frame). Holding cursor alignment
        for >=1-2 unfocused frames before down, during hold, and AFTER up before restoring cursor
        ensures Slate registers Hover -> Press -> Release inside the button without cancelling clicks.
        """
        user32 = ctypes.windll.user32
        hwnd = info.hwnd
        lp = self._make_lparam(cp.x, cp.y)
        sx, sy = info.client_left + cp.x, info.client_top + cp.y

        class _PT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        old_pt = _PT()
        have_old = bool(user32.GetCursorPos(ctypes.byref(old_pt)))
        try:
            user32.SetCursorPos(int(sx), int(sy))
            user32.SendMessageW(hwnd, 0x0006, 1, 0)  # WM_ACTIVATE (WA_ACTIVE)
            user32.PostMessageW(hwnd, 0x0200, 0, lp)  # WM_MOUSEMOVE
            time.sleep(0.065)
            if button == "left":
                user32.PostMessageW(hwnd, 0x0201, 0x0001, lp)  # WM_LBUTTONDOWN (MK_LBUTTON)
                time.sleep(max(0.085, hold_sec))
                user32.PostMessageW(hwnd, 0x0202, 0, lp)  # WM_LBUTTONUP
            else:
                user32.PostMessageW(hwnd, 0x0204, 0x0002, lp)  # WM_RBUTTONDOWN (MK_RBUTTON)
                time.sleep(max(0.085, hold_sec))
                user32.PostMessageW(hwnd, 0x0205, 0, lp)  # WM_RBUTTONUP
            # Crucial: keep cursor aligned for ~1-2 unfocused frames so Slate processes Release inside widget
            time.sleep(0.075)
        finally:
            if have_old:
                user32.SetCursorPos(int(old_pt.x), int(old_pt.y))

    def _bg_drag(self, info: WindowInfo, p1: Point, p2: Point, duration_sec: float = 0.35) -> None:
        user32 = ctypes.windll.user32
        hwnd = info.hwnd
        lp1 = self._make_lparam(p1.x, p1.y)

        class _PT(ctypes.Structure):
            _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

        old_pt = _PT()
        have_old = bool(user32.GetCursorPos(ctypes.byref(old_pt)))
        try:
            user32.SetCursorPos(int(info.client_left + p1.x), int(info.client_top + p1.y))
            user32.SendMessageW(hwnd, 0x0006, 1, 0)
            user32.SendMessageW(hwnd, 0x0200, 0, lp1)
            time.sleep(0.02)
            user32.SendMessageW(hwnd, 0x0201, 0x0001, lp1)
            steps = max(4, int(duration_sec / 0.02))
            for i in range(1, steps + 1):
                t = i / steps
                x = round(p1.x + (p2.x - p1.x) * t)
                y = round(p1.y + (p2.y - p1.y) * t)
                user32.SetCursorPos(int(info.client_left + x), int(info.client_top + y))
                user32.SendMessageW(hwnd, 0x0200, 0x0001, self._make_lparam(x, y))
                time.sleep(duration_sec / steps)
            user32.SendMessageW(hwnd, 0x0202, 0, self._make_lparam(p2.x, p2.y))
        finally:
            if have_old:
                user32.SetCursorPos(int(old_pt.x), int(old_pt.y))

    def _bg_key_press(self, info: WindowInfo, vk: int, hold_sec: float = 0.08) -> None:
        user32 = ctypes.windll.user32
        hwnd = info.hwnd
        scan = int(user32.MapVirtualKeyW(vk, 0)) & 0xFF
        ext = 0x01000000 if vk in (0x25, 0x26, 0x27, 0x28) else 0
        lp_down = 1 | (scan << 16) | ext
        lp_up = 1 | (scan << 16) | ext | (1 << 30) | (1 << 31)
        # Notify UE5 Slate that the window can accept keyboard messages without stealing OS foreground focus
        user32.SendMessageW(hwnd, 0x0006, 1, 0)  # WM_ACTIVATE (WA_ACTIVE)
        user32.PostMessageW(hwnd, 0x0100, vk, lp_down)  # WM_KEYDOWN
        time.sleep(max(0.055, hold_sec))
        user32.PostMessageW(hwnd, 0x0101, vk, lp_up)  # WM_KEYUP
        time.sleep(0.04)

    def _bg_mouse_wheel(self, info: WindowInfo, delta: int, cp: Point | None = None) -> None:
        user32 = ctypes.windll.user32
        hwnd = info.hwnd
        sx = info.client_left + (cp.x if cp is not None else info.client_width // 2)
        sy = info.client_top + (cp.y if cp is not None else info.client_height // 2)
        wparam = (int(delta) & 0xFFFF) << 16
        lparam = self._make_lparam(sx, sy)
        user32.PostMessageW(hwnd, 0x020A, wparam, lparam)  # WM_MOUSEWHEEL

    def click(self, pt: Point, button: str = "left", hold_sec: float = 0.05) -> None:
        if sys.platform != "win32":
            return
        if self.use_background_messages:
            info = self.get_window_info()
            if info is None:
                raise RuntimeError("ERR:GAME_WINDOW_NOT_FOUND")
            profile = ResolutionProfile(info.client_width, info.client_height, auto_scale=self.auto_scale)
            cp = profile.to_client_point(pt)
            self._bg_click(info, cp, button=button, hold_sec=hold_sec)
            return
        info = self._ensure_foreground()
        profile = ResolutionProfile(info.client_width, info.client_height, auto_scale=self.auto_scale)
        cp = profile.to_client_point(pt)
        self._move_cursor_physical(info.client_left + cp.x, info.client_top + cp.y)
        time.sleep(0.03)

        down_flag = 0x0002 if button == "left" else 0x0008
        up_flag = 0x0004 if button == "left" else 0x0010
        self._send_mouse_input(down_flag)
        time.sleep(max(0.02, hold_sec))
        self._send_mouse_input(up_flag)

    def click_rect(self, rect: Rect, button: str = "left", hold_sec: float = 0.05) -> None:
        self.click(rect.center, button=button, hold_sec=hold_sec)

    def mouse_down(self, pt: Point, button: str = "left") -> None:
        if sys.platform != "win32":
            return
        info = self._ensure_foreground()
        profile = ResolutionProfile(info.client_width, info.client_height, auto_scale=self.auto_scale)
        cp = profile.to_client_point(pt)
        self._move_cursor_physical(info.client_left + cp.x, info.client_top + cp.y)
        time.sleep(0.03)
        down_flag = 0x0002 if button == "left" else 0x0008
        self._send_mouse_input(down_flag)

    def mouse_up(self, button: str = "left") -> None:
        if sys.platform != "win32":
            return
        up_flag = 0x0004 if button == "left" else 0x0010
        self._send_mouse_input(up_flag)

    def drag(self, start: Point, end: Point, duration_sec: float = 0.35) -> None:
        if sys.platform != "win32":
            return
        if self.use_background_messages:
            info = self.get_window_info()
            if info is None:
                raise RuntimeError("ERR:GAME_WINDOW_NOT_FOUND")
            profile = ResolutionProfile(info.client_width, info.client_height, auto_scale=self.auto_scale)
            self._bg_drag(info, profile.to_client_point(start), profile.to_client_point(end), duration_sec)
            return
        info = self._ensure_foreground()
        profile = ResolutionProfile(info.client_width, info.client_height, auto_scale=self.auto_scale)
        p1 = profile.to_client_point(start)
        p2 = profile.to_client_point(end)

        self._move_cursor_physical(info.client_left + p1.x, info.client_top + p1.y)
        time.sleep(0.03)
        self._send_mouse_input(0x0002)
        steps = max(4, int(duration_sec / 0.02))
        for i in range(1, steps + 1):
            t = i / steps
            x = round(info.client_left + p1.x + (p2.x - p1.x) * t)
            y = round(info.client_top + p1.y + (p2.y - p1.y) * t)
            self._move_cursor_physical(x, y)
            time.sleep(duration_sec / steps)
        self._send_mouse_input(0x0004)

    def key_press(self, key: str, hold_sec: float = 0.06) -> None:
        if sys.platform != "win32":
            return
        k = key.lower()
        if k in ("lmb", "mouse_left"):
            if self.use_background_messages:
                info = self.get_window_info()
                if info is None:
                    raise RuntimeError("ERR:GAME_WINDOW_NOT_FOUND")
                self._bg_click(info, Point(info.client_width // 2, info.client_height // 2), "left", hold_sec)
                return
            self._ensure_foreground()
            self._send_mouse_input(0x0002)
            time.sleep(max(0.02, hold_sec))
            self._send_mouse_input(0x0004)
            return
        if k in ("rmb", "mouse_right"):
            if self.use_background_messages:
                info = self.get_window_info()
                if info is None:
                    raise RuntimeError("ERR:GAME_WINDOW_NOT_FOUND")
                self._bg_click(info, Point(info.client_width // 2, info.client_height // 2), "right", hold_sec)
                return
            self._ensure_foreground()
            self._send_mouse_input(0x0008)
            time.sleep(max(0.02, hold_sec))
            self._send_mouse_input(0x0010)
            return

        vk = KEY_VK_MAP.get(k)
        if vk is None:
            raise ValueError(f"Unsupported key: {key}")
        if self.use_background_messages:
            info = self.get_window_info()
            if info is None:
                raise RuntimeError("ERR:GAME_WINDOW_NOT_FOUND")
            self._bg_key_press(info, vk, hold_sec=hold_sec)
            return
        self._ensure_foreground()
        self._send_key_input(vk, key_up=False)
        time.sleep(max(0.03, hold_sec))
        self._send_key_input(vk, key_up=True)

    def key_down(self, key: str) -> None:
        if sys.platform != "win32":
            return
        vk = KEY_VK_MAP.get(key.lower())
        if vk is None:
            raise ValueError(f"Unsupported key: {key}")
        self._ensure_foreground()
        self._send_key_input(vk, key_up=False)

    def key_up(self, key: str) -> None:
        if sys.platform != "win32":
            return
        vk = KEY_VK_MAP.get(key.lower())
        if vk is None:
            raise ValueError(f"Unsupported key: {key}")
        self._send_key_input(vk, key_up=True)

    def mouse_wheel(self, delta: int, pt: Point | None = None) -> None:
        if sys.platform != "win32":
            return
        if self.use_background_messages:
            info = self.get_window_info()
            if info is None:
                raise RuntimeError("ERR:GAME_WINDOW_NOT_FOUND")
            profile = ResolutionProfile(info.client_width, info.client_height, auto_scale=self.auto_scale)
            cp = profile.to_client_point(pt) if pt is not None else None
            self._bg_mouse_wheel(info, delta, cp)
            return
        info = self._ensure_foreground()
        if pt is not None:
            profile = ResolutionProfile(info.client_width, info.client_height, auto_scale=self.auto_scale)
            cp = profile.to_client_point(pt)
            self._move_cursor_physical(info.client_left + cp.x, info.client_top + cp.y)
            time.sleep(0.02)
        self._send_mouse_input(0x0800, mouse_data=int(delta))

    def move_mouse_relative(self, dx: int, dy: int = 0, steps: int = 8) -> None:
        if sys.platform != "win32":
            return
        self._ensure_foreground()

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t),
            ]

        class _INPUT_UNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

        n = max(1, int(steps))
        rem_x, rem_y = int(dx), int(dy)
        for i in range(n):
            sx = round(rem_x / (n - i))
            sy = round(rem_y / (n - i))
            rem_x -= sx
            rem_y -= sy
            if sx == 0 and sy == 0:
                continue
            inp = INPUT(type=0, mi=MOUSEINPUT(sx, sy, 0, 0x0001, 0, 0))
            ctypes.windll.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            time.sleep(0.014)
