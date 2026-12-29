"""Headless offscreen smoke test for the PySide6 + FluentWidgets desktop GUI."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from sp_assistant.gui.app import SilverPalaceMainWindow


def test_gui_main_window_instantiates_all_pages():
    app = QApplication.instance() or QApplication([])
    win = SilverPalaceMainWindow(instance_id="test_smoke", dry_run=True)
    assert win.dashboard_page is not None
    assert win.stamina_page is not None
    assert win.combat_page is not None
    assert win.tasks_page is not None
    assert win.probe_page is not None
    assert win.stamina_page.plan_table.rowCount() >= 1
    assert win.probe_page.cal_table.rowCount() >= 11
    win.close()
    app.processEvents()
