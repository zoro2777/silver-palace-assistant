"""Headless offscreen smoke test for the PySide6 + FluentWidgets desktop GUI."""

import os
import shutil

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from sp_assistant.gui.app import SilverPalaceMainWindow


def _cleanup_instance(win: SilverPalaceMainWindow) -> None:
    inst_dir = win.ctx.config_manager.profile_path.parent
    if inst_dir.exists() and inst_dir.name.startswith("test_smoke"):
        shutil.rmtree(inst_dir, ignore_errors=True)


def test_gui_main_window_instantiates_all_pages():
    app = QApplication.instance() or QApplication([])
    win = SilverPalaceMainWindow(instance_id="test_smoke", dry_run=True)
    try:
        assert win.dashboard_page is not None
        assert win.stamina_page is not None
        assert win.combat_page is not None
        assert win.guides_page is not None
        assert win.tasks_page is not None
        assert win.probe_page is not None

        # Default stamina mode & full 26-domain 历练 checklist across 5 categories
        assert win.stamina_page.selected_mode() == "character_growth"
        assert len(win.stamina_page.domain_controls) == 26
        assert list(win.stamina_page.category_tables.keys()) == [
            "日常筹备",
            "潜质探索",
            "行装整顿",
            "手法积累",
            "重案回顾",
        ]
        assert win.stamina_page.plan_table.rowCount() >= 1

        # Weekly boss domains lock multiplier ComboBox to 1x
        boss_ctrl = win.stamina_page.domain_controls["boss_eternity_moment"]
        assert boss_ctrl.single_only is True
        assert boss_ctrl.mult_combo.currentIndex() == 0
        assert not boss_ctrl.mult_combo.isEnabled()

        # Privacy badge on ProbePage & screen calibration table
        assert "隐私保护已开启" in win.probe_page.privacy_badge.text()
        assert win.probe_page.cal_table.rowCount() >= 11

        # CombatPage renders conditional rules section safely
        assert "条件优先级规则" in win.combat_page.detail_box.toPlainText()
    finally:
        win.close()
        app.processEvents()
        _cleanup_instance(win)


def test_stamina_page_toggle_custom_domains_updates_preview():
    app = QApplication.instance() or QApplication([])
    win = SilverPalaceMainWindow(instance_id="test_smoke_stamina", dry_run=True)
    try:
        sp = win.stamina_page
        # Switch to custom mode and toggle specific domains across categories
        sp.set_mode("custom")
        sp.domain_controls["exp_domain"].checkbox.setChecked(False)
        sp.domain_controls["skill_domain"].checkbox.setChecked(False)

        wolf_ctrl = sp.domain_controls["gear_wolf_hunt"]
        wolf_ctrl.runs_spin.setValue(3)
        wolf_ctrl.mult_combo.setCurrentIndex(1)  # 2x
        wolf_ctrl.checkbox.setChecked(True)

        boss_ctrl = sp.domain_controls["boss_eternity_moment"]
        boss_ctrl.runs_spin.setValue(1)
        boss_ctrl.checkbox.setChecked(True)

        assert sp.plan_table.rowCount() == 2
        assert sp.plan_table.item(0, 0).text() == "狼王的狩猎"
        assert sp.plan_table.item(0, 1).text() == "3 次"
        assert sp.plan_table.item(0, 2).text() == "双倍 (2x)"
        assert sp.plan_table.item(1, 0).text() == "永恒与瞬息"
        assert sp.plan_table.item(1, 2).text() == "单倍 (1x)"
        # Dashboard summary stays visibly synced with StaminaPage!
        assert "狼王的狩猎" in win.dashboard_page.stamina_summary_label.text()
    finally:
        win.close()
        app.processEvents()
        _cleanup_instance(win)


def test_dashboard_auto_start_persistence_and_dry_run_safety():
    app = QApplication.instance() or QApplication([])
    inst_id = "test_smoke_autostart"
    win1 = SilverPalaceMainWindow(instance_id=inst_id, dry_run=True)
    try:
        dp = win1.dashboard_page
        dp.cb_auto_start.setChecked(True)
        dp.cb_auto_launch.setChecked(True)
        dp.cb_overlay_hud.setChecked(False)
        dp.exe_path_input.setText(r"C:\Games\SilverPalace\SilverPalaceClient-Win64-Shipping.exe")
        dp.after_finish_combo.setCurrentIndex(1)  # close_game
        dp._save_automation_settings(silent=True)
    finally:
        win1.close()
        app.processEvents()

    # Re-open in dry_run=True: persisted settings load, but countdown/worker NEVER auto-triggers
    win2 = SilverPalaceMainWindow(instance_id=inst_id, dry_run=True)
    try:
        dp2 = win2.dashboard_page
        assert dp2.cb_auto_start.isChecked() is True
        assert dp2.cb_auto_launch.isChecked() is True
        assert dp2.cb_overlay_hud.isChecked() is False
        assert dp2.exe_path_input.text() == r"C:\Games\SilverPalace\SilverPalaceClient-Win64-Shipping.exe"
        assert dp2.after_finish_combo.currentData() == "close_game"
        assert dp2._countdown_timer is None
        assert dp2._worker is None
    finally:
        win2.close()
        app.processEvents()
        _cleanup_instance(win2)


def test_guides_page_loads_all_characters_and_updates_detail_on_click():
    app = QApplication.instance() or QApplication([])
    win = SilverPalaceMainWindow(instance_id="test_smoke_guides", dry_run=True)
    try:
        gp = win.guides_page
        # All 21 real playable characters loaded (sustain_generic excluded from main showcase)
        assert len(gp.characters) == 21
        assert "sustain_generic" not in gp.roster_buttons
        for cid in ("cinderella", "detective", "cynthia_ii", "tinsley", "rex", "fasol", "bensen"):
            assert cid in gp.roster_buttons

        # Clicking a character button updates the detail guide view
        gp.roster_buttons["tinsley"].click()
        app.processEvents()
        assert gp.selected_character_id == "tinsley"
        assert gp.detail_name_label.text() == "汀思黎"
        assert "百年学术积累" in gp.gear_sets_label.text()
        assert "隐密齿轮之谜" in gp.weapons_label.text()
        assert "E 战技" in gp.combo_flow_label.text()

        gp.roster_buttons["detective"].click()
        app.processEvents()
        assert gp.selected_character_id == "detective"
        assert gp.detail_name_label.text() == "主角（侦探）"
        assert "天授君权" in gp.gear_sets_label.text()
        assert "镜中你我之谜" in gp.weapons_label.text()

        # Clicking "追加培养" appends to stamina.character_goals and persists
        assert not any(g.character_id == "detective" for g in win.ctx.profile.stamina.character_goals)
        gp.btn_add_goal.click()
        app.processEvents()
        assert any(g.character_id == "detective" for g in win.ctx.profile.stamina.character_goals)
    finally:
        win.close()
        app.processEvents()
        _cleanup_instance(win)


def test_growth_goal_manager_pin_replace_reorder_delete_and_mode_switch():
    app = QApplication.instance() or QApplication([])
    win = SilverPalaceMainWindow(instance_id="test_smoke_goal_mgr", dry_run=True)
    try:
        sp = win.stamina_page
        gp = win.guides_page

        # Start in custom mode to verify auto-switch back to character_growth
        sp.set_mode("custom")
        assert sp.selected_mode() == "custom"

        # 1. Pin "tinsley" from GuidesPage -> moves to #1 & auto-switches to character_growth
        gp.roster_buttons["tinsley"].click()
        gp.auto_switch_growth_cb.setChecked(True)
        gp.btn_pin_goal.click()
        app.processEvents()
        assert sp.selected_mode() == "character_growth"
        goal_ids = [g.character_id for g in sorted(win.ctx.profile.stamina.character_goals, key=lambda g: g.priority)]
        assert goal_ids[0] == "tinsley"
        assert sp.goals_table.rowCount() == len(goal_ids)
        assert "汀思黎" in sp.goals_table.item(0, 1).text()

        # 2. Reorder down / top / remove directly on StaminaPage
        sp._move_char_goal("tinsley", "down")
        goal_ids_after_down = [g.character_id for g in sorted(win.ctx.profile.stamina.character_goals, key=lambda g: g.priority)]
        assert goal_ids_after_down[1] == "tinsley"

        sp._move_char_goal("tinsley", "top")
        goal_ids_after_top = [g.character_id for g in sorted(win.ctx.profile.stamina.character_goals, key=lambda g: g.priority)]
        assert goal_ids_after_top[0] == "tinsley"

        sp._remove_char_goal("tinsley")
        assert not any(g.character_id == "tinsley" for g in win.ctx.profile.stamina.character_goals)

        # 3. Replace all goals with a single main character from GuidesPage
        gp.roster_buttons["rex"].click()
        gp.btn_replace_goal.click()
        app.processEvents()
        assert [g.character_id for g in win.ctx.profile.stamina.character_goals] == ["rex"]
        assert sp.goals_table.rowCount() == 1
        assert "雷可司" in sp.goals_table.item(0, 1).text()

        # 4. Clear all goals cleanly
        sp._clear_all_char_goals()
        assert win.ctx.profile.stamina.character_goals == []
        assert sp.goals_table.rowCount() == 0

        # 5. Verify TasksPage Silver City Stroll & priority character controls (default OFF)
        tp = win.tasks_page
        assert tp.cb_stroll_enabled.isChecked() is True
        assert tp.stroll_limit_spin.value() == 2
        assert tp.cb_priority_char.isChecked() is False
        assert not tp.priority_char_combo.isEnabled()

        tp.cb_priority_char.setChecked(True)
        app.processEvents()
        assert tp.priority_char_combo.isEnabled()
        tp._save()
        assert win.ctx.profile.affinity_gift.enable_priority_character is True
        assert win.ctx.profile.affinity_gift.priority_character_id != ""
    finally:
        win.close()
        app.processEvents()
        _cleanup_instance(win)
