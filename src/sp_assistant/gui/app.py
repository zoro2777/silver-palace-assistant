"""Main PySide6 + FluentWidgets window for Silver Palace Assistant."""

from __future__ import annotations

import sys

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication
from qfluentwidgets import FluentIcon, FluentWindow, Theme, setTheme

from sp_assistant import __version__
from sp_assistant.core.context import SPContext
from sp_assistant.core.paths import is_frozen
from sp_assistant.core.updater import cleanup_stale_update_staging
from sp_assistant.gui.hotkeys import GlobalHotkeyWatcher
from sp_assistant.gui.pages.combat_page import CombatPage
from sp_assistant.gui.pages.dashboard_page import DashboardPage
from sp_assistant.gui.pages.guides_page import CharacterGuidesPage
from sp_assistant.gui.pages.probe_page import ProbePage
from sp_assistant.gui.pages.stamina_page import StaminaPage
from sp_assistant.gui.pages.tasks_page import TasksPage


class SilverPalaceMainWindow(FluentWindow):
    def __init__(self, instance_id: str = "01", dry_run: bool = False) -> None:
        super().__init__()
        self.ctx = SPContext(instance_id=instance_id, dry_run=dry_run)

        self.setWindowTitle(f"白银之城日常小助手 v{__version__} · BetterGI 风格一键日常")
        self.resize(1120, 760)
        icon_path = self.ctx.assets_dir / "icons" / "silver_palace_assistant.png"
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

        self.dashboard_page = DashboardPage(self.ctx, self)
        self.stamina_page = StaminaPage(self.ctx, self)
        self.combat_page = CombatPage(self.ctx, self)
        self.guides_page = CharacterGuidesPage(self.ctx, self)
        self.tasks_page = TasksPage(self.ctx, self)
        self.probe_page = ProbePage(self.ctx, self)
        self.stamina_page.plan_changed.connect(self.dashboard_page.refresh_stamina_summary)
        self.guides_page.goal_added.connect(self.stamina_page.refresh_from_profile)
        self.guides_page.goal_added.connect(self.dashboard_page.refresh_stamina_summary)

        self.addSubInterface(self.dashboard_page, FluentIcon.HOME, "一条龙总控")
        self.addSubInterface(self.stamina_page, FluentIcon.CALENDAR, "体力与培养规划")
        self.addSubInterface(self.combat_page, FluentIcon.GAME, "战斗与社区排轴")
        self.addSubInterface(
            self.guides_page,
            getattr(FluentIcon, "BOOK_SHELF", FluentIcon.EDUCATION),
            "角色攻略推荐",
        )
        self.addSubInterface(self.tasks_page, FluentIcon.SETTING, "日常/周常配置")
        self.addSubInterface(self.probe_page, FluentIcon.CAMERA, "环境探针与建档")

        self.hotkeys = GlobalHotkeyWatcher(self, enabled=not dry_run)
        self.hotkeys.toggle_run_pressed.connect(self.dashboard_page.handle_global_toggle_run)
        self.hotkeys.toggle_pause_pressed.connect(self.dashboard_page.handle_global_toggle_pause)

        if not dry_run and self.ctx.profile.one_dragon.auto_start_on_launch:
            self.dashboard_page.start_auto_countdown(
                self.ctx.profile.one_dragon.auto_start_delay_sec
            )

    def closeEvent(self, event) -> None:
        self.hotkeys.stop()
        self.dashboard_page.cleanup()
        super().closeEvent(event)


def launch_gui(instance_id: str = "01", dry_run: bool = False) -> int:
    if is_frozen():
        cleanup_stale_update_staging()
    app = QApplication.instance() or QApplication(sys.argv)
    setTheme(Theme.AUTO)
    win = SilverPalaceMainWindow(instance_id=instance_id, dry_run=dry_run)
    win.show()
    return app.exec()
