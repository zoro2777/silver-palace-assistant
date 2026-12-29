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

from sp_assistant.combat.auto_planner import detect_live_squad, synthesize_team_rotation
from sp_assistant.combat.engine import AutoBattleOperator
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.context import SPContext


class CombatPage(ScrollArea):
    def __init__(self, ctx: SPContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        self.repo = CombatAssetRepository(ctx.assets_dir / "game_data")
        self._live_members: list[str] = ["cinderella", "kaodilai", "cynthia_ii", "kulaidi"]

        self.setObjectName("combat_page")
        self.setWidgetResizable(True)
        self.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        layout.addWidget(TitleLabel("自动战斗与社区排轴"))
        layout.addWidget(
            BodyLabel(
                "支持「自动识别当前搭档配队并动态合成排轴」及社区手工排轴（参考 zzz_o 条件状态机与化解/处决触发规则）"
            )
        )

        select_card = CardWidget()
        sel_layout = QHBoxLayout(select_card)
        sel_layout.setContentsMargins(16, 14, 16, 14)
        sel_layout.setSpacing(12)

        sel_layout.addWidget(BodyLabel("当前出战配队："))
        self.team_combo = ComboBox()
        self.team_combo.addItem("✨ 自动识别当前「搭档」并动态排轴 (auto)", userData="auto")
        for t in self.repo.list_teams():
            self.team_combo.addItem(f"{t.name} ({t.team_id})", userData=t.team_id)
        for i in range(self.team_combo.count()):
            if self.team_combo.itemData(i) == self.ctx.profile.stamina.team_id:
                self.team_combo.setCurrentIndex(i)
                break
        self.team_combo.currentIndexChanged.connect(self._render_team_detail)

        btn_detect = PushButton("🔍 读取当前游戏配队")
        btn_detect.clicked.connect(self._detect_live_squad)
        btn_apply = PrimaryPushButton("设为默认出战配队")
        btn_apply.clicked.connect(self._apply_team)
        btn_sim = PushButton("离线仿真 15s 排轴")
        btn_sim.clicked.connect(self._run_sim)

        sel_layout.addWidget(self.team_combo)
        sel_layout.addWidget(btn_detect)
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
        return str(self.team_combo.currentData() or "auto")

    def _resolve_team_for_display(self):
        tid = self._selected_team_id()
        if tid == "auto":
            return synthesize_team_rotation(self._live_members, self.repo)
        return self.repo.get_team(tid)

    def _detect_live_squad(self) -> None:
        if self.ctx.dry_run:
            self._live_members = ["cinderella", "kaodilai", "cynthia_ii", "kulaidi"]
            self.team_combo.setCurrentIndex(0)
            self._render_team_detail()
            InfoBar.info("演练模式", "已使用示例阵容生成自动排轴预览", parent=self)
            return
        try:
            self.ctx.controller.bring_to_foreground()
            members = detect_live_squad(self.ctx, self.repo)
            if members:
                self._live_members = members
                self.ctx.detected_squad = members
                self.team_combo.setCurrentIndex(0)
                self._render_team_detail()
                InfoBar.success("识别成功", f"已读取当前出战阵容：{', '.join(members)}", parent=self)
            else:
                InfoBar.warning("未识别到角色", "请先打开游戏并停在主菜单或搭档界面", parent=self)
        except Exception as exc:
            InfoBar.error("识别失败", str(exc), parent=self)

    @staticmethod
    def _format_actions(actions: object) -> str:
        if not actions or not isinstance(actions, list):
            return ""
        parts: list[str] = []
        for act in actions:
            if isinstance(act, dict):
                op = act.get("op", "")
                target = act.get("target", "")
                repeat = act.get("repeat", 1)
            else:
                op = getattr(act, "op", str(act))
                target = getattr(act, "target", "")
                repeat = getattr(act, "repeat", 1)
            token = f"{op} {target}".strip()
            if repeat and repeat != 1:
                token = f"{token}(×{repeat})"
            parts.append(token)
        return " -> ".join(parts)

    @staticmethod
    def _format_condition(cond: object) -> str:
        if not cond:
            return ""
        if hasattr(cond, "model_dump"):
            data = cond.model_dump(exclude_defaults=True)
            if not data:
                return "always"
            return ", ".join(f"{k}={v}" for k, v in data.items())
        if isinstance(cond, dict):
            non_empty = {k: v for k, v in cond.items() if v not in (None, "", [], False)}
            return ", ".join(f"{k}={v}" for k, v in non_empty.items()) if non_empty else "always"
        if isinstance(cond, list):
            return " & ".join(str(c) for c in cond)
        return str(cond)

    @classmethod
    def _format_conditional_rule(cls, idx: int, rule: object) -> str:
        get = rule.get if isinstance(rule, dict) else lambda k, d=None: getattr(rule, k, d)
        name = get("name", None) or get("rule_name", None) or f"规则#{idx}"
        priority = get("priority", None)
        cond = (
            get("condition", None)
            or get("when", None)
            or get("conditions", None)
            or get("trigger", None)
            or ""
        )
        cond_str = cls._format_condition(cond)
        cooldown = get("cooldown_sec", None)
        actions_str = cls._format_actions(get("actions", []))
        meta: list[str] = []
        if priority is not None:
            meta.append(f"P{priority}")
        if cond_str:
            meta.append(f"if {cond_str}")
        if cooldown is not None and cooldown != 0:
            meta.append(f"CD {cooldown}s")
        meta_txt = f" [{' | '.join(meta)}]" if meta else ""
        return f"{idx:02d}. {name}{meta_txt} => {actions_str or '(无动作)'}"

    def _render_team_detail(self) -> None:
        team = self._resolve_team_for_display()
        conditional_rules = list(getattr(team, "conditional_rules", []) or [])
        member_names = []
        for cid in team.members:
            ch = self.repo.get_character(cid)
            member_names.append(f"{ch.name}[{ch.role}]" if ch else cid)
        lines = [
            f"配队名称：{team.name}",
            f"来源说明：{team.source_notes}",
            f"四人小队：{' / '.join(member_names)}",
            (
                f"起手轴步骤数：{len(team.opener)} | 主循环步骤数：{len(team.loop)} | "
                f"反应规则：{len(team.reactive_rules)} | 条件规则：{len(conditional_rules)}"
            ),
            "",
            "--- 起手轴 (Opener) ---",
        ]
        for idx, act in enumerate(team.opener, start=1):
            lines.append(f"{idx:02d}. {act.op} {act.target} (×{act.repeat})  # {act.comment}")
        lines.append("\n--- 主循环 (Loop) ---")
        for idx, act in enumerate(team.loop, start=1):
            lines.append(f"{idx:02d}. {act.op} {act.target} (×{act.repeat})  # {act.comment}")
        lines.append("\n--- 反应触发规则 (Reactive Rules) ---")
        if team.reactive_rules:
            for idx, rr in enumerate(team.reactive_rules, start=1):
                lines.append(
                    f"{idx:02d}. {rr.name} [trigger={rr.trigger} | CD {rr.cooldown_sec}s] => "
                    f"{self._format_actions(rr.actions)}"
                )
        else:
            lines.append("（无）")
        lines.append("\n--- 条件优先级规则 (Conditional Rules) ---")
        if conditional_rules:
            for idx, cr in enumerate(conditional_rules, start=1):
                lines.append(self._format_conditional_rule(idx, cr))
        else:
            lines.append("（当前配队未配置额外条件规则）")
        self.detail_box.setPlainText("\n".join(lines))

    def _apply_team(self) -> None:
        tid = self._selected_team_id()
        self.ctx.profile.stamina.team_id = tid
        self.ctx.profile.hilbert_hotel.team_id = tid
        self.ctx.save_profile()
        InfoBar.success("已应用", f"已将体力本与希尔伯特旅馆出战配队设为 {tid}", parent=self)

    def _run_sim(self) -> None:
        team = self._resolve_team_for_display()
        sim_ctx = SPContext(project_root=self.ctx.project_root, dry_run=True)
        op = AutoBattleOperator(sim_ctx, self.repo, team_id=team.team_id, team_override=team)
        summary = op.simulate(max_seconds=15.0)
        lines = [
            f"仿真完成：时长 {summary.duration_sec}s | 完成循环 {summary.loops_completed} 轮 | 发出指令 {summary.total_inputs} 次",
            "",
        ]
        for ev in summary.events[:30]:
            lines.append(f"t={ev.sim_time_sec:5.2f}s | {ev.active_character:<15} | {ev.op:<15} | key={ev.key_sent:<5} | {ev.comment}")
        self.sim_box.setPlainText("\n".join(lines))
