"""Central runtime context (SPContext) bridging config, controller, vision, routing, and logging."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from pathlib import Path

from sp_assistant.core.config import AppProfile, ConfigManager
from sp_assistant.core.paths import get_assets_dir, get_runtime_root
from sp_assistant.core.redline_guard import RedlineGuard
from sp_assistant.core.screen import RouteStep, ScreenRegistry
from sp_assistant.core.vision import VisionEngine
from sp_assistant.core.win_controller import (
    GameController,
    MockGameController,
    Win32GameController,
)


def find_project_root() -> Path:
    """Locate runtime project root (executable dir when frozen, repo root in dev)."""
    return get_runtime_root()


class SPContext:
    """Shared execution context injected into every Operation, Task, and GUI worker."""

    def __init__(
        self,
        project_root: Path | None = None,
        instance_id: str = "01",
        dry_run: bool = False,
        controller: GameController | None = None,
        log_callback: Callable[[str], None] | None = None,
    ) -> None:
        self.project_root = project_root or find_project_root()
        self.config_manager = ConfigManager(self.project_root, instance_id=instance_id)
        self.profile: AppProfile = self.config_manager.load()
        self.dry_run = dry_run
        self._log_callback = log_callback
        self.logs: list[str] = []

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self.current_screen: str = "world"
        self.detected_squad: list[str] | None = None

        self.assets_dir = get_assets_dir(project_root)
        self.screen_registry = ScreenRegistry(self.assets_dir / "game_data" / "screen_info")
        self.vision = VisionEngine(templates_dir=self.assets_dir / "templates")
        self.redline_guard = RedlineGuard(enabled=self.profile.window.enable_redline_guard)

        if controller is not None:
            self.controller = controller
        elif dry_run:
            self.controller = MockGameController(
                width=self.profile.window.base_width,
                height=self.profile.window.base_height,
                auto_scale=self.profile.window.auto_scale_resolution,
            )
        else:
            self.controller = Win32GameController(
                window_keywords=tuple(self.profile.window.window_keywords),
                process_keywords=tuple(self.profile.window.process_keywords),
                auto_scale=self.profile.window.auto_scale_resolution,
                require_foreground=self.profile.window.require_foreground,
                background_2d=self.profile.window.background_2d_mode,
            )

    def check_redline(self, frame=None, *, ocr_hits=None) -> None:
        """Run semantic payment/gacha/crystal redline guard on a frame or OCR hits."""
        if not self.profile.window.enable_redline_guard:
            return
        self.redline_guard.enabled = True
        self.redline_guard.guard_and_evacuate(self, frame, ocr_hits=ocr_hits)

    def log(self, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {message}"
        self.logs.append(line)
        if self._log_callback is not None:
            self._log_callback(line)

    def request_stop(self) -> None:
        self._stop_event.set()
        self._pause_event.clear()

    def reset_control_flags(self) -> None:
        self._stop_event.clear()
        self._pause_event.clear()

    def set_paused(self, paused: bool) -> None:
        if paused:
            self._pause_event.set()
        else:
            self._pause_event.clear()

    def should_stop(self) -> bool:
        return self._stop_event.is_set()

    def wait_if_paused(self) -> None:
        while self._pause_event.is_set() and not self._stop_event.is_set():
            time.sleep(0.05)

    def sleep(self, seconds: float) -> None:
        if self.dry_run or seconds <= 0:
            return
        end = time.perf_counter() + seconds
        while time.perf_counter() < end:
            if self.should_stop():
                return
            time.sleep(min(0.05, max(0.0, end - time.perf_counter())))

    def reload_profile(self) -> AppProfile:
        self.profile = self.config_manager.load()
        return self.profile

    def save_profile(self) -> Path:
        return self.config_manager.save(self.profile)

    # Real loading-animation wait times observed on SilverPalaceClient-Win64-Shipping.exe
    SCREEN_LOAD_WAIT_SEC: dict[str, float] = {
        "property": 3.2,
        "battle_pass": 4.0,
        "acquaintances": 4.2,
        "squad": 2.4,
        "agenda_daily": 2.0,
        "gift_shop": 2.0,
        "mail": 1.6,
        "main_menu": 1.5,
        "world": 1.5,
    }

    def goto_screen(self, target_screen: str, start_screen: str | None = None) -> list[RouteStep]:
        """Navigate along the YAML screen_info graph from start/current screen to target."""
        origin = start_screen or self.current_screen
        if not self.dry_run and start_screen is None:
            frame = self.controller.capture()
            self.check_redline(frame)
            detected, _ = self.screen_registry.detect_screen(frame, self.vision)
            if detected:
                origin = detected

        route = self.screen_registry.find_route(origin, target_screen)
        if origin == target_screen:
            self.current_screen = target_screen
            return []

        if not route:
            # Fallback: return to main_menu via ESC then route from main_menu
            if origin != "main_menu":
                self.controller.key_press("esc")
                self.sleep(1.4)
                route = self.screen_registry.find_route("main_menu", target_screen)
                if not route:
                    self.log(f"[路由] 无法从 {origin} 路由到 {target_screen}")
                    return []

        for step in route:
            if self.should_stop():
                break
            wait_s = self.SCREEN_LOAD_WAIT_SEC.get(step.to_screen, 1.4)
            use_bg = bool(getattr(self.controller, "use_background_messages", False))
            max_attempts = 1 if self.dry_run else 3

            for attempt in range(1, max_attempts + 1):
                if self.should_stop():
                    break
                # Attempt 1: prefer shortcut (except world->main_menu in BG mode).
                # Attempt 2 in BG mode: if shortcut didn't transition, try clicking the area rect directly.
                # Attempt 3: briefly acquire foreground_scope so stubborn UE5 screens always transition.
                use_shortcut = bool(step.area.key_shortcut) and not (
                    use_bg and step.from_screen == "world" and step.to_screen == "main_menu"
                )
                if attempt == 2 and use_bg and use_shortcut and step.area.rect.width > 0:
                    use_shortcut = False

                def _perform_step(use_key: bool = use_shortcut, st: RouteStep = step) -> None:
                    if use_key and st.area.key_shortcut:
                        self.log(f"[路由] {st.from_screen} --(按键 {st.area.key_shortcut})--> {st.to_screen}")
                        self.controller.key_press(st.area.key_shortcut)
                    else:
                        self.log(f"[路由] {st.from_screen} --(点击 {st.area_name})--> {st.to_screen}")
                        self.controller.click_rect(st.area.rect)

                if attempt >= 3 and use_bg:
                    with self.controller.foreground_scope():
                        if step.from_screen == "world" and step.to_screen == "main_menu":
                            self.log("[路由] world --(前台兜底按键 esc)--> main_menu")
                            self.controller.key_press("esc")
                        else:
                            _perform_step()
                else:
                    _perform_step()

                self.sleep(wait_s if attempt == 1 else max(1.2, wait_s))
                if self.dry_run or self.should_stop():
                    self.current_screen = step.to_screen
                    break

                frame = self.controller.capture()
                try:
                    self.check_redline(frame)
                except Exception as exc:
                    if "ERR:REDLINE_BLOCKED" in str(exc):
                        raise

                detected, _ = self.screen_registry.detect_screen(frame, self.vision)
                if detected == step.to_screen:
                    self.current_screen = step.to_screen
                    break
                if detected is not None and detected != step.from_screen:
                    self.current_screen = detected
                    break
                if detected is None:
                    # Loading transition or screen without unique YAML anchor; avoid blind double-clicking
                    self.current_screen = step.to_screen
                    break

                # Still stuck on step.from_screen -> retry!
                if attempt < max_attempts:
                    self.log(
                        f"[路由] 执行「{step.area_name}」后仍停留在 {step.from_screen}，"
                        f"重试 ({attempt}/{max_attempts - 1})..."
                    )
                else:
                    self.log(
                        f"[路由] ⚠️ 连续 {max_attempts} 次执行「{step.area_name}」后仍在 {step.from_screen}"
                    )
                    self.current_screen = step.from_screen

        # In live mode, verify arrival on target_screen (e.g., if a reward modal swallowed ESC)
        if not self.dry_run and target_screen == "main_menu" and not self.should_stop():
            use_bg = bool(getattr(self.controller, "use_background_messages", False))
            for _ in range(2):
                frame = self.controller.capture()
                detected, _ = self.screen_registry.detect_screen(frame, self.vision)
                if detected == "main_menu":
                    break
                if use_bg and detected == "world":
                    self.log("[路由] 当前仍在 world，后台点击右上角 Esc 菜单图标返回主菜单")
                    self.click_area("world", "打开主菜单", wait_sec=1.2)
                    chk_f = self.controller.capture()
                    chk_scr, _ = self.screen_registry.detect_screen(chk_f, self.vision)
                    if chk_scr == "world":
                        self.log("[路由] 顶栏已折叠，瞬切前台按 ESC 呼出主菜单并自动归还焦点")
                        with self.controller.foreground_scope():
                            self.controller.key_press("esc", hold_sec=0.08)
                            self.sleep(1.3)
                else:
                    self.log(f"[路由] 当前仍在 {detected or '弹窗'}，补按 ESC 返回主菜单")
                    self.controller.key_press("esc")
                    self.sleep(1.2)
            self.current_screen = "main_menu"
        return route

    def click_area(self, screen_key: str, area_name: str, wait_sec: float = 0.35) -> None:
        area = self.screen_registry.get_area(screen_key, area_name)
        if area.key_shortcut:
            self.controller.key_press(area.key_shortcut)
        else:
            self.controller.click_rect(area.rect)
        self.sleep(wait_sec)
