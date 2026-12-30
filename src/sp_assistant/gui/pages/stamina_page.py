"""Stamina & Growth Planner page: character growth mode vs full 26-domain 历练 checklist + 1x/2x rewards."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QStackedWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    InfoBar,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SegmentedWidget,
    SpinBox,
    SubtitleLabel,
    TableWidget,
    TitleLabel,
)

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.config import CustomDomainTarget
from sp_assistant.core.context import SPContext
from sp_assistant.game.catalog import DomainEntry, GameCatalog
from sp_assistant.game.planner import build_stamina_plan


@dataclass
class DomainRowControls:
    domain: DomainEntry
    checkbox: CheckBox
    runs_spin: SpinBox
    mult_combo: ComboBox
    single_only: bool


class StaminaPage(ScrollArea):
    plan_changed = Signal()

    def __init__(self, ctx: SPContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        gd = ctx.assets_dir / "game_data"
        self.catalog = GameCatalog(gd)
        self.combat_repo = CombatAssetRepository(gd)
        self._loading_ui = True

        self.setObjectName("stamina_page")
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        layout.addWidget(TitleLabel("体力规划与 26 项历练清单"))
        layout.addWidget(
            BodyLabel(
                "默认按游戏内置「培养目标」自动拆解副本，也可切换「自定义逐项勾选历练副本」，"
                "在 5 大分类 26 项真实副本中按项设置刷取开关、次数与单/双倍领奖"
            )
        )

        # 1. Top control card
        gen_card = CardWidget()
        gen_layout = QHBoxLayout(gen_card)
        gen_layout.setContentsMargins(16, 14, 16, 14)
        gen_layout.setSpacing(12)

        gen_layout.addWidget(BodyLabel("规划模式："))
        self.mode_combo = ComboBox()
        self.mode_combo.addItem("按游戏「培养目标」刷取（默认）", userData="character_growth")
        self.mode_combo.addItem("自定义逐项勾选历练副本", userData="custom")
        self._select_mode_combo(self.ctx.profile.stamina.mode)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        gen_layout.addWidget(self.mode_combo)

        gen_layout.addWidget(BodyLabel("默认领奖倍率："))
        self.mult_combo = ComboBox()
        self.mult_combo.addItems(["单倍 (1x)", "双倍 (2x)"])
        self.mult_combo.setCurrentIndex(1 if self.ctx.profile.stamina.default_reward_multiplier == 2 else 0)
        gen_layout.addWidget(self.mult_combo)

        gen_layout.addWidget(BodyLabel("单次最大轮数："))
        self.max_runs_spin = SpinBox()
        self.max_runs_spin.setRange(1, 30)
        self.max_runs_spin.setValue(self.ctx.profile.stamina.max_runs_per_session)
        self.max_runs_spin.valueChanged.connect(self._on_max_runs_changed)
        gen_layout.addWidget(self.max_runs_spin)

        self.btn_save = PrimaryPushButton("保存并刷新计划")
        self.btn_save.clicked.connect(self._save_and_refresh)
        gen_layout.addStretch(1)
        gen_layout.addWidget(self.btn_save)
        layout.addWidget(gen_card)

        # 2. Character growth quick-add & batch multiplier helper card
        helper_card = CardWidget()
        helper_layout = QHBoxLayout(helper_card)
        helper_layout.setContentsMargins(16, 12, 16, 12)
        helper_layout.setSpacing(10)

        self.char_combo = ComboBox()
        for ch in self.combat_repo.list_characters():
            self.char_combo.addItem(f"{ch.name} ({ch.character_id})", userData=ch.character_id)
        btn_add_char = PushButton("+ 添加培养目标角色")
        btn_add_char.clicked.connect(self._add_char_goal)

        btn_apply_mult = PushButton("批量套用默认倍率")
        btn_apply_mult.clicked.connect(self._apply_default_multiplier_to_all)

        self.stabilizer_cb = CheckBox("精力不足时使用稳定剂补充（默认关闭，绝不消耗反应釜晶体）")
        self.stabilizer_cb.setChecked(bool(getattr(self.ctx.profile.stamina, "allow_stabilizer_refill", False)))
        self.stabilizer_cb.stateChanged.connect(self._on_stabilizer_toggled)

        helper_layout.addWidget(BodyLabel("培养角色："))
        helper_layout.addWidget(self.char_combo)
        helper_layout.addWidget(btn_add_char)
        helper_layout.addWidget(self.stabilizer_cb)
        helper_layout.addStretch(1)
        helper_layout.addWidget(btn_apply_mult)
        layout.addWidget(helper_card)

        # 2.5 Character growth goal manager card (reorder / pin / delete / clear)
        goals_card = CardWidget()
        goals_layout = QVBoxLayout(goals_card)
        goals_layout.setContentsMargins(16, 14, 16, 14)
        goals_layout.setSpacing(8)

        goals_header = QHBoxLayout()
        goals_header.addWidget(SubtitleLabel("当前角色培养目标列表（按优先级从上到下展开）"))
        self.goals_count_label = BodyLabel("")
        self.btn_clear_goals = PushButton("清空培养列表")
        self.btn_clear_goals.clicked.connect(self._clear_all_char_goals)
        goals_header.addStretch(1)
        goals_header.addWidget(self.goals_count_label)
        goals_header.addWidget(self.btn_clear_goals)
        goals_layout.addLayout(goals_header)

        self.goals_table = TableWidget()
        self.goals_table.setColumnCount(5)
        self.goals_table.setHorizontalHeaderLabels(["优先级", "培养角色", "自动拆解材料副本", "领奖倍率", "管理操作"])
        self.goals_table.verticalHeader().hide()
        self.goals_table.verticalHeader().setDefaultSectionSize(44)
        self.goals_table.setMinimumHeight(140)
        goals_layout.addWidget(self.goals_table)
        layout.addWidget(goals_card)

        # 3. Full 26-item categorized 历练 checklist card
        checklist_card = CardWidget()
        checklist_layout = QVBoxLayout(checklist_card)
        checklist_layout.setContentsMargins(16, 14, 16, 14)
        checklist_layout.setSpacing(10)

        checklist_header = QHBoxLayout()
        checklist_header.addWidget(SubtitleLabel("历练全部副本分类清单（自定义模式按勾选顺序刷取）"))
        self.enabled_count_label = BodyLabel("")
        checklist_header.addStretch(1)
        checklist_header.addWidget(self.enabled_count_label)
        checklist_layout.addLayout(checklist_header)

        self.category_pivot = SegmentedWidget()
        self.category_stack = QStackedWidget()
        self.category_tables: dict[str, TableWidget] = {}
        self.domain_controls: dict[str, DomainRowControls] = {}

        grouped = self.catalog.domains_by_group()
        existing_targets = {t.domain_id: t for t in self.ctx.profile.stamina.custom_targets}
        first_group: str | None = None

        for idx, (group_name, domains) in enumerate(grouped.items()):
            if first_group is None:
                first_group = group_name
            table = self._build_category_table(domains, existing_targets)
            self.category_tables[group_name] = table
            self.category_stack.addWidget(table)
            self.category_pivot.addItem(
                routeKey=group_name,
                text=f"{group_name} ({len(domains)})",
                onClick=lambda _checked=False, target_idx=idx: self.category_stack.setCurrentIndex(target_idx),
            )

        if first_group is not None:
            self.category_pivot.setCurrentItem(first_group)
            self.category_stack.setCurrentIndex(0)

        checklist_layout.addWidget(self.category_pivot)
        checklist_layout.addWidget(self.category_stack)
        layout.addWidget(checklist_card)

        # 4. Resolved execution plan preview table
        preview_card = CardWidget()
        prev_layout = QVBoxLayout(preview_card)
        prev_layout.setContentsMargins(16, 14, 16, 14)
        prev_layout.setSpacing(8)
        self.plan_header = SubtitleLabel("当前生效的体力刷本队列")
        prev_layout.addWidget(self.plan_header)

        self.plan_table = TableWidget()
        self.plan_table.setColumnCount(5)
        self.plan_table.setHorizontalHeaderLabels(["副本名称", "刷取次数", "领奖倍率", "预计体力", "规划来源"])
        self.plan_table.verticalHeader().hide()
        self.plan_table.setMinimumHeight(220)
        prev_layout.addWidget(self.plan_table)
        layout.addWidget(preview_card)
        layout.addStretch(1)

        self.setWidget(container)
        self._loading_ui = False
        self._update_enabled_summary()
        self._refresh_goals_table()
        self._refresh_plan_table()

    def _build_category_table(
        self,
        domains: list[DomainEntry],
        existing_targets: dict[str, CustomDomainTarget],
    ) -> TableWidget:
        table = TableWidget()
        table.setColumnCount(7)
        table.setHorizontalHeaderLabels(
            ["刷取", "副本名称", "分类", "精力消耗", "刷取次数", "领奖倍率", "产出 / 套装说明"]
        )
        table.verticalHeader().hide()
        table.verticalHeader().setDefaultSectionSize(44)
        table.setRowCount(len(domains))

        for row, domain in enumerate(domains):
            existing = existing_targets.get(domain.domain_id)
            single_only = domain.stamina_cost_1x == domain.stamina_cost_2x

            cb = CheckBox("")
            cb.setChecked(bool(existing and existing.enabled))
            cb_holder = QWidget()
            cb_layout = QHBoxLayout(cb_holder)
            cb_layout.setContentsMargins(0, 0, 0, 0)
            cb_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cb_layout.addWidget(cb)
            table.setCellWidget(row, 0, cb_holder)

            name_item = self._readonly_item(domain.name)
            group_item = self._readonly_item(domain.category_group)
            cost_text = (
                f"{domain.stamina_cost_1x} (仅单倍)"
                if single_only
                else f"{domain.stamina_cost_1x} / {domain.stamina_cost_2x}"
            )
            cost_item = self._readonly_item(cost_text)
            desc_item = self._readonly_item(domain.description)

            table.setItem(row, 1, name_item)
            table.setItem(row, 2, group_item)
            table.setItem(row, 3, cost_item)
            table.setItem(row, 6, desc_item)

            runs_spin = SpinBox()
            runs_spin.setRange(1, 10)
            runs_spin.setValue(max(1, min(10, existing.runs)) if existing else 2)
            runs_spin.setFixedWidth(108)
            table.setCellWidget(row, 4, runs_spin)

            mult_combo = ComboBox()
            mult_combo.addItems(["单倍 (1x)", "双倍 (2x)"])
            mult_combo.setFixedWidth(116)
            if single_only:
                mult_combo.setCurrentIndex(0)
                mult_combo.setEnabled(False)
            else:
                mult_val = existing.reward_multiplier if existing else self.ctx.profile.stamina.default_reward_multiplier
                mult_combo.setCurrentIndex(1 if mult_val == 2 else 0)
            table.setCellWidget(row, 5, mult_combo)

            self.domain_controls[domain.domain_id] = DomainRowControls(
                domain=domain,
                checkbox=cb,
                runs_spin=runs_spin,
                mult_combo=mult_combo,
                single_only=single_only,
            )

            cb.stateChanged.connect(lambda _s, did=domain.domain_id: self._on_domain_row_changed(did))
            runs_spin.valueChanged.connect(lambda _v, did=domain.domain_id: self._on_domain_row_changed(did))
            mult_combo.currentIndexChanged.connect(lambda _i, did=domain.domain_id: self._on_domain_row_changed(did))

        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.setColumnWidth(0, 56)
        table.setColumnWidth(1, 126)
        table.setColumnWidth(2, 88)
        table.setColumnWidth(3, 96)
        table.setColumnWidth(4, 118)
        table.setColumnWidth(5, 126)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Stretch)
        table.setMinimumHeight(max(200, min(420, 44 * len(domains) + 46)))
        return table

    @staticmethod
    def _readonly_item(text: str) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        return item

    def _select_mode_combo(self, mode: str) -> None:
        for idx in range(self.mode_combo.count()):
            if self.mode_combo.itemData(idx) == mode:
                self.mode_combo.setCurrentIndex(idx)
                return

    def selected_mode(self) -> Literal["character_growth", "custom"]:
        val = self.mode_combo.currentData()
        return "custom" if val == "custom" else "character_growth"

    def set_mode(self, mode: Literal["character_growth", "custom"]) -> None:
        self._select_mode_combo(mode)
        self.ctx.profile.stamina.mode = mode
        self._refresh_plan_table()

    def _current_multiplier(self) -> Literal[1, 2]:
        return 2 if self.mult_combo.currentIndex() == 1 else 1

    def _row_multiplier(self, ctrl: DomainRowControls) -> Literal[1, 2]:
        if ctrl.single_only:
            return 1
        return 2 if ctrl.mult_combo.currentIndex() == 1 else 1

    def _on_mode_changed(self) -> None:
        if self._loading_ui:
            return
        self.ctx.profile.stamina.mode = self.selected_mode()
        self.ctx.save_profile()
        self._refresh_plan_table()
        self.plan_changed.emit()

    def _on_max_runs_changed(self, value: int) -> None:
        if self._loading_ui:
            return
        self.ctx.profile.stamina.max_runs_per_session = value
        self.ctx.save_profile()
        self._refresh_plan_table()
        self.plan_changed.emit()

    def _on_stabilizer_toggled(self) -> None:
        if self._loading_ui:
            return
        enabled = self.stabilizer_cb.isChecked()
        self.ctx.profile.stamina.allow_stabilizer_refill = enabled
        self.ctx.profile.stamina.allow_crystal_refill = False
        self.ctx.save_profile()
        InfoBar.info(
            "精力补充设置已更新",
            "已开启稳定剂补充（仍严格禁止消耗反应釜晶体）" if enabled else "已关闭自动补充精力，精力不足时将自动跳过刷本",
            parent=self,
        )

    def _on_domain_row_changed(self, domain_id: str) -> None:
        if self._loading_ui:
            return
        ctrl = self.domain_controls.get(domain_id)
        if ctrl is None:
            return
        checked = ctrl.checkbox.isChecked()
        self.ctx.profile.stamina.set_custom_target(
            domain_id,
            enabled=checked,
            runs=ctrl.runs_spin.value(),
            reward_multiplier=self._row_multiplier(ctrl),
        )
        # Auto-link: checking a domain in the 26-domain checklist automatically activates custom mode & persists!
        if checked and self.selected_mode() == "character_growth":
            self._loading_ui = True
            try:
                self._select_mode_combo("custom")
                self.ctx.profile.stamina.mode = "custom"
            finally:
                self._loading_ui = False
            InfoBar.info(
                "已自动联动自定义队列",
                f"勾选「{ctrl.domain.name}」后已自动切为自定义模式并保存，首页点刷体力将立即生效",
                parent=self,
            )
        self.ctx.save_profile()
        self._update_enabled_summary()
        self._refresh_plan_table()
        self.plan_changed.emit()

    def _sync_all_custom_targets_from_ui(self) -> None:
        st = self.ctx.profile.stamina
        existing_ids = {t.domain_id for t in st.custom_targets}
        updated: list[CustomDomainTarget] = []
        for domain_id, ctrl in self.domain_controls.items():
            enabled = ctrl.checkbox.isChecked()
            if enabled or domain_id in existing_ids:
                updated.append(
                    CustomDomainTarget(
                        domain_id=domain_id,
                        runs=ctrl.runs_spin.value(),
                        reward_multiplier=self._row_multiplier(ctrl),
                        enabled=enabled,
                    )
                )
        st.custom_targets = updated

    def _update_enabled_summary(self) -> None:
        total = len(self.domain_controls)
        enabled = sum(1 for ctrl in self.domain_controls.values() if ctrl.checkbox.isChecked())
        self.enabled_count_label.setText(f"共 {total} 项历练副本 · 已勾选 {enabled} 项")

    def _add_char_goal(self) -> None:
        cid = self.char_combo.currentData()
        if not cid:
            return
        changed, _status = self.ctx.profile.stamina.add_character_goal(
            cid,
            action="append",
            reward_multiplier=self._current_multiplier(),
        )
        if not changed:
            InfoBar.warning("已存在", f"角色 {cid} 已在培养列表中", parent=self)
            return
        self._save_and_refresh()

    def _move_char_goal(self, character_id: str, direction: Literal["up", "down", "top"]) -> None:
        if self.ctx.profile.stamina.move_character_goal(character_id, direction):
            self.ctx.save_profile()
            self._refresh_goals_table()
            self._refresh_plan_table()
            self.plan_changed.emit()

    def _remove_char_goal(self, character_id: str) -> None:
        if self.ctx.profile.stamina.remove_character_goal(character_id):
            self.ctx.save_profile()
            self._refresh_goals_table()
            self._refresh_plan_table()
            self.plan_changed.emit()
            InfoBar.info("已移除", "已从角色培养目标列表中移除该角色", parent=self)

    def _clear_all_char_goals(self) -> None:
        removed = self.ctx.profile.stamina.clear_character_goals()
        if removed <= 0:
            InfoBar.info("列表已为空", "当前没有已添加的角色培养目标", parent=self)
            return
        self.ctx.save_profile()
        self._refresh_goals_table()
        self._refresh_plan_table()
        self.plan_changed.emit()
        InfoBar.success("已清空", f"已清空 {removed} 名角色培养目标", parent=self)

    def _refresh_goals_table(self) -> None:
        goals = sorted(self.ctx.profile.stamina.character_goals, key=lambda g: g.priority)
        self.goals_count_label.setText(f"共 {len(goals)} 名培养角色")
        self.btn_clear_goals.setEnabled(len(goals) > 0)
        self.goals_table.setRowCount(len(goals))
        for row, goal in enumerate(goals):
            ch = self.combat_repo.get_character(goal.character_id)
            char_label = f"{ch.name} ({goal.character_id})" if ch else goal.character_id
            domain_names: list[str] = []
            if ch and ch.growth_domains:
                for did in ch.growth_domains:
                    dom = self.catalog.get_domain(did)
                    domain_names.append(dom.name if dom else did)
            else:
                domain_names.append("实战锻炼")
            self.goals_table.setItem(row, 0, self._readonly_item(f"#{row + 1}"))
            self.goals_table.setItem(row, 1, self._readonly_item(char_label))
            self.goals_table.setItem(row, 2, self._readonly_item(" / ".join(domain_names)))
            self.goals_table.setItem(
                row,
                3,
                self._readonly_item("双倍 (2x)" if goal.reward_multiplier == 2 else "单倍 (1x)"),
            )

            ops_holder = QWidget()
            ops_layout = QHBoxLayout(ops_holder)
            ops_layout.setContentsMargins(4, 2, 4, 2)
            ops_layout.setSpacing(6)

            btn_top = PushButton("置顶")
            btn_top.setFixedHeight(30)
            btn_top.setEnabled(row > 0)
            btn_top.clicked.connect(lambda _c=False, cid=goal.character_id: self._move_char_goal(cid, "top"))

            btn_up = PushButton("上移")
            btn_up.setFixedHeight(30)
            btn_up.setEnabled(row > 0)
            btn_up.clicked.connect(lambda _c=False, cid=goal.character_id: self._move_char_goal(cid, "up"))

            btn_down = PushButton("下移")
            btn_down.setFixedHeight(30)
            btn_down.setEnabled(row < len(goals) - 1)
            btn_down.clicked.connect(lambda _c=False, cid=goal.character_id: self._move_char_goal(cid, "down"))

            btn_del = PushButton("删除")
            btn_del.setFixedHeight(30)
            btn_del.clicked.connect(lambda _c=False, cid=goal.character_id: self._remove_char_goal(cid))

            ops_layout.addWidget(btn_top)
            ops_layout.addWidget(btn_up)
            ops_layout.addWidget(btn_down)
            ops_layout.addWidget(btn_del)
            ops_layout.addStretch(1)
            self.goals_table.setCellWidget(row, 4, ops_holder)

        header = self.goals_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.goals_table.setColumnWidth(0, 68)
        self.goals_table.setColumnWidth(1, 180)
        self.goals_table.setColumnWidth(3, 96)
        self.goals_table.setColumnWidth(4, 260)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.goals_table.setMinimumHeight(max(120, min(260, 44 * max(1, len(goals)) + 44)))

    def refresh_from_profile(self) -> None:
        """Sync mode selector, character growth list, and resolved plan table after external updates."""
        self._loading_ui = True
        try:
            self._select_mode_combo(self.ctx.profile.stamina.mode)
            self.max_runs_spin.setValue(self.ctx.profile.stamina.max_runs_per_session)
            self.stabilizer_cb.setChecked(bool(getattr(self.ctx.profile.stamina, "allow_stabilizer_refill", False)))
        finally:
            self._loading_ui = False
        self._update_enabled_summary()
        self._refresh_goals_table()
        self._refresh_plan_table()

    def _apply_default_multiplier_to_all(self) -> None:
        mult = self._current_multiplier()
        self._loading_ui = True
        try:
            for ctrl in self.domain_controls.values():
                if not ctrl.single_only:
                    ctrl.mult_combo.setCurrentIndex(1 if mult == 2 else 0)
        finally:
            self._loading_ui = False
        for goal in self.ctx.profile.stamina.character_goals:
            goal.reward_multiplier = mult
        self._sync_all_custom_targets_from_ui()
        self._refresh_goals_table()
        self._refresh_plan_table()
        InfoBar.success("已应用", f"已将全部可切换副本与培养目标倍率设为 {'双倍 (2x)' if mult == 2 else '单倍 (1x)'}", parent=self)

    def _save_and_refresh(self) -> None:
        st = self.ctx.profile.stamina
        st.mode = self.selected_mode()
        st.default_reward_multiplier = self._current_multiplier()
        st.max_runs_per_session = self.max_runs_spin.value()
        st.allow_stabilizer_refill = self.stabilizer_cb.isChecked()
        st.allow_crystal_refill = False
        self._sync_all_custom_targets_from_ui()
        self.ctx.save_profile()
        self._update_enabled_summary()
        self._refresh_goals_table()
        self._refresh_plan_table()
        self.plan_changed.emit()
        InfoBar.success("已保存", "体力规划与历练勾选配置已更新并落盘", parent=self)

    def _refresh_plan_table(self) -> None:
        plan = build_stamina_plan(self.ctx.profile.stamina, self.catalog, self.combat_repo)
        total_stamina = sum(p.total_stamina for p in plan)
        mode_label = "培养目标模式" if self.ctx.profile.stamina.mode == "character_growth" else "自定义勾选模式"
        self.plan_header.setText(
            f"当前生效的体力刷本队列（{mode_label} · 共 {len(plan)} 项 · 预计消耗 {total_stamina} 体力）"
        )
        self.plan_table.setRowCount(len(plan))
        for row, item in enumerate(plan):
            self.plan_table.setItem(row, 0, self._readonly_item(item.domain_name))
            self.plan_table.setItem(row, 1, self._readonly_item(f"{item.runs} 次"))
            self.plan_table.setItem(
                row,
                2,
                self._readonly_item("双倍 (2x)" if item.reward_multiplier == 2 else "单倍 (1x)"),
            )
            self.plan_table.setItem(row, 3, self._readonly_item(str(item.total_stamina)))
            self.plan_table.setItem(row, 4, self._readonly_item(item.reason))
        self.plan_table.resizeColumnsToContents()
