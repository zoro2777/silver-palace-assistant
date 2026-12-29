"""Stamina & Growth Planner page: character growth mode vs custom targets + 1x/2x rewards."""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QTableWidgetItem, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    ComboBox,
    InfoBar,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SpinBox,
    SubtitleLabel,
    TableWidget,
    TitleLabel,
)

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.config import CharacterBuildGoal, CustomDomainTarget
from sp_assistant.core.context import SPContext
from sp_assistant.game.catalog import GameCatalog
from sp_assistant.game.planner import build_stamina_plan


class StaminaPage(ScrollArea):
    def __init__(self, ctx: SPContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        gd = ctx.assets_dir / "game_data"
        self.catalog = GameCatalog(gd)
        self.combat_repo = CombatAssetRepository(gd)

        self.setObjectName("stamina_page")
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        layout.addWidget(TitleLabel("体力规划与单/双倍领奖"))
        layout.addWidget(BodyLabel("支持「按角色培养目标自动拆解副本」与「自定义刷本清单」两种模式，每项目标均可切换单倍 (1x) 或双倍 (2x) 领奖"))

        # General stamina config card
        gen_card = CardWidget()
        gen_layout = QHBoxLayout(gen_card)
        gen_layout.setContentsMargins(16, 14, 16, 14)
        gen_layout.setSpacing(12)

        gen_layout.addWidget(BodyLabel("规划模式："))
        self.mode_combo = ComboBox()
        self.mode_combo.addItems(["character_growth", "custom"])
        self.mode_combo.setCurrentText(self.ctx.profile.stamina.mode)
        gen_layout.addWidget(self.mode_combo)

        gen_layout.addWidget(BodyLabel("默认领奖倍率："))
        self.mult_combo = ComboBox()
        self.mult_combo.addItems(["单倍 (1x)", "双倍 (2x)"])
        self.mult_combo.setCurrentIndex(1 if self.ctx.profile.stamina.default_reward_multiplier == 2 else 0)
        gen_layout.addWidget(self.mult_combo)

        gen_layout.addWidget(BodyLabel("单次最大刷本轮数："))
        self.max_runs_spin = SpinBox()
        self.max_runs_spin.setRange(1, 30)
        self.max_runs_spin.setValue(self.ctx.profile.stamina.max_runs_per_session)
        gen_layout.addWidget(self.max_runs_spin)

        btn_save = PrimaryPushButton("保存并刷新计划")
        btn_save.clicked.connect(self._save_and_refresh)
        gen_layout.addStretch(1)
        gen_layout.addWidget(btn_save)
        layout.addWidget(gen_card)

        # Quick add character goal or custom domain
        add_card = CardWidget()
        add_layout = QHBoxLayout(add_card)
        add_layout.setContentsMargins(16, 14, 16, 14)
        add_layout.setSpacing(10)

        self.char_combo = ComboBox()
        for ch in self.combat_repo.list_characters():
            self.char_combo.addItem(f"{ch.name} ({ch.character_id})", userData=ch.character_id)
        btn_add_char = PushButton("+ 添加培养角色")
        btn_add_char.clicked.connect(self._add_char_goal)

        self.domain_combo = ComboBox()
        for dm in self.catalog.list_domains():
            self.domain_combo.addItem(f"{dm.name} ({dm.domain_id})", userData=dm.domain_id)
        btn_add_domain = PushButton("+ 添加自定义副本")
        btn_add_domain.clicked.connect(self._add_custom_domain)

        add_layout.addWidget(BodyLabel("角色："))
        add_layout.addWidget(self.char_combo)
        add_layout.addWidget(btn_add_char)
        add_layout.addSpacing(16)
        add_layout.addWidget(BodyLabel("副本："))
        add_layout.addWidget(self.domain_combo)
        add_layout.addWidget(btn_add_domain)
        add_layout.addStretch(1)
        layout.addWidget(add_card)

        # Resolved execution plan preview table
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
        self.plan_table.setMinimumHeight(240)
        prev_layout.addWidget(self.plan_table)
        layout.addWidget(preview_card)
        layout.addStretch(1)

        self.setWidget(container)
        self._refresh_plan_table()

    def _current_multiplier(self) -> int:
        return 2 if self.mult_combo.currentIndex() == 1 else 1

    def _add_char_goal(self) -> None:
        cid = self.char_combo.currentData()
        if not cid:
            return
        goals = self.ctx.profile.stamina.character_goals
        if any(g.character_id == cid for g in goals):
            InfoBar.warning("已存在", f"角色 {cid} 已在培养列表中", parent=self)
            return
        goals.append(
            CharacterBuildGoal(
                character_id=cid,
                reward_multiplier=self._current_multiplier(),
                priority=len(goals) + 1,
            )
        )
        self._save_and_refresh()

    def _add_custom_domain(self) -> None:
        did = self.domain_combo.currentData()
        if not did:
            return
        self.ctx.profile.stamina.custom_targets.append(
            CustomDomainTarget(
                domain_id=did,
                runs=2,
                reward_multiplier=self._current_multiplier(),
            )
        )
        self._save_and_refresh()

    def _save_and_refresh(self) -> None:
        st = self.ctx.profile.stamina
        st.mode = self.mode_combo.currentText()  # type: ignore[assignment]
        st.default_reward_multiplier = self._current_multiplier()  # type: ignore[assignment]
        st.max_runs_per_session = self.max_runs_spin.value()
        for g in st.character_goals:
            g.reward_multiplier = st.default_reward_multiplier
        for c in st.custom_targets:
            c.reward_multiplier = st.default_reward_multiplier
        self.ctx.save_profile()
        self._refresh_plan_table()
        InfoBar.success("已保存", "体力规划已更新并落盘", parent=self)

    def _refresh_plan_table(self) -> None:
        plan = build_stamina_plan(self.ctx.profile.stamina, self.catalog, self.combat_repo)
        total_stamina = sum(p.total_stamina for p in plan)
        self.plan_header.setText(f"当前生效的体力刷本队列（共 {len(plan)} 项 · 预计消耗 {total_stamina} 体力）")
        self.plan_table.setRowCount(len(plan))
        for row, item in enumerate(plan):
            self.plan_table.setItem(row, 0, QTableWidgetItem(item.domain_name))
            self.plan_table.setItem(row, 1, QTableWidgetItem(f"{item.runs} 次"))
            self.plan_table.setItem(row, 2, QTableWidgetItem("双倍 (2x)" if item.reward_multiplier == 2 else "单倍 (1x)"))
            self.plan_table.setItem(row, 3, QTableWidgetItem(str(item.total_stamina)))
            self.plan_table.setItem(row, 4, QTableWidgetItem(item.reason))
        self.plan_table.resizeColumnsToContents()
