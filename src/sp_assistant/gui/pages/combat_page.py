"""Auto-Battle & Community Team Rotations page (inspired by zzz_o)."""

from __future__ import annotations

from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    ComboBox,
    InfoBar,
    PlainTextEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SubtitleLabel,
    TitleLabel,
)

from sp_assistant.combat.engine import AutoBattleOperator
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext


class CombatPage(ScrollArea):
    def __init__(self, ctx: SPContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.repo = CombatAssetRepository(ctx.assets_dir / "game_data")

        self.setObjectName("combat_page")
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        layout.addWidget(TitleLabel("自动战斗与社区排轴"))
        layout.addWidget(BodyLabel("参考 zzz_o 状态机排轴设计，从 assets/game_data/teams/*.yml 加载社区配队、技能循环与化解/处决触发规则"))

        select_card = CardWidget()
        sel_layout = QHBoxLayout(select_card)
        sel_layout.setContentsMargins(16, 14, 16, 14)
        sel_layout.setSpacing(12)

        sel_layout.addWidget(BodyLabel("当前出战配队："))
        self.team_combo = ComboBox()
        for t in self.repo.list_teams():
            self.team_combo.addItem(f"{t.name} ({t.team_id})", userData=t.team_id)
        for i in range(self.team_combo.count()):
            if self.team_combo.itemData(i) == self.ctx.profile.stamina.team_id:
                self.team_combo.setCurrentIndex(i)
                break
        self.team_combo.currentIndexChanged.connect(self._render_team_detail)

        btn_apply = PrimaryPushButton("设为默认出战配队")
        btn_apply.clicked.connect(self._apply_team)
        btn_sim = PushButton("离线仿真 15s 排轴")
        btn_sim.clicked.connect(self._run_sim)

        sel_layout.addWidget(self.team_combo)
        sel_layout.addWidget(btn_apply)
        sel_layout.addWidget(btn_sim)
        sel_layout.addStretch(1)
        layout.addWidget(select_card)

        detail_card = CardWidget()
        det_layout = QVBoxLayout(detail_card)
        det_layout.setContentsMargins(16, 14, 16, 14)
        det_layout.setSpacing(8)
        det_layout.addWidget(SubtitleLabel("配队与排轴明细"))
        self.detail_box = PlainTextEdit()
        self.detail_box.setReadOnly(True)
        self.detail_box.setMinimumHeight(200)
        det_layout.addWidget(self.detail_box)
        layout.addWidget(detail_card)

        sim_card = CardWidget()
        sim_layout = QVBoxLayout(sim_card)
        sim_layout.setContentsMargins(16, 14, 16, 14)
        sim_layout.setSpacing(8)
        sim_layout.addWidget(SubtitleLabel("排轴仿真输出（Dry-Run 校验）"))
        self.sim_box = PlainTextEdit()
        self.sim_box.setReadOnly(True)
        self.sim_box.setMinimumHeight(180)
        sim_layout.addWidget(self.sim_box)
        layout.addWidget(sim_card)
        layout.addStretch(1)

        self.setWidget(container)
        self._render_team_detail()

    def _selected_team_id(self) -> str:
        return str(self.team_combo.currentData() or "burn_break_afu")

    def _render_team_detail(self) -> None:
        tid = self._selected_team_id()
        team = self.repo.get_team(tid)
        member_names = []
        for cid in team.members:
            ch = self.repo.get_character(cid)
            member_names.append(f"{ch.name}[{ch.role}]" if ch else cid)
        lines = [
            f"配队名称：{team.name}",
            f"来源说明：{team.source_notes}",
            f"四人小队：{' / '.join(member_names)}",
            f"起手轴步骤数：{len(team.opener)} | 主循环步骤数：{len(team.loop)} | 反应规则：{len(team.reactive_rules)}",
            "",
            "--- 起手轴 (Opener) ---",
        ]
        for idx, act in enumerate(team.opener, start=1):
            lines.append(f"{idx:02d}. {act.op} {act.target} (×{act.repeat})  # {act.comment}")
        lines.append("\n--- 主循环 (Loop) ---")
        for idx, act in enumerate(team.loop, start=1):
            lines.append(f"{idx:02d}. {act.op} {act.target} (×{act.repeat})  # {act.comment}")
        self.detail_box.setPlainText("\n".join(lines))

    def _apply_team(self) -> None:
        tid = self._selected_team_id()
        self.ctx.profile.stamina.team_id = tid
        self.ctx.profile.hilbert_hotel.team_id = tid
        self.ctx.save_profile()
        InfoBar.success("已应用", f"已将体力本与希尔伯特旅馆出战配队设为 {tid}", parent=self)

    def _run_sim(self) -> None:
        tid = self._selected_team_id()
        sim_ctx = SPContext(project_root=self.ctx.project_root, dry_run=True)
        op = AutoBattleOperator(sim_ctx, self.repo, team_id=tid)
        summary = op.simulate(max_seconds=15.0)
        lines = [
            f"仿真完成：时长 {summary.duration_sec}s | 完成循环 {summary.loops_completed} 轮 | 发出指令 {summary.total_inputs} 次",
            "",
        ]
        for ev in summary.events[:30]:
            lines.append(f"t={ev.sim_time_sec:5.2f}s | {ev.active_character:<15} | {ev.op:<15} | key={ev.key_sent:<5} | {ev.comment}")
        self.sim_box.setPlainText("\n".join(lines))
