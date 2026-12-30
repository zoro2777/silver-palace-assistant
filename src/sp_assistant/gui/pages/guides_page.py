"""Character Guides & Build Recommendations page for 《白银之城》 (Silver Palace)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    InfoBar,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    TitleLabel,
)

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.combat.schema import CharacterProfile
from sp_assistant.core.context import SPContext
from sp_assistant.game.catalog import GameCatalog

ELEMENT_META: dict[str, tuple[str, str, str]] = {
    # element_key -> (zh_label, primary_hex, soft_bg_hex)
    "burn": ("燃烧", "#E2533E", "#FDECE8"),
    "condense": ("凝结", "#2B9ED8", "#E6F5FC"),
    "electric": ("电激", "#8B5CF6", "#F1EBFE"),
    "gravity": ("重力", "#D97706", "#FEF3C7"),
    "radiation": ("辐射", "#059669", "#E6F7F0"),
    "silver": ("纯化", "#4F6AE8", "#EBF0FE"),
    "corrupt": ("腐化", "#C0267D", "#FCE7F3"),
    "physical": ("物理", "#64748B", "#F1F5F9"),
    "pierce": ("穿刺", "#E11D48", "#FFE4E6"),
    "support": ("支援", "#4F6AE8", "#EBF0FE"),
    "shield": ("护盾", "#0EA5E9", "#E0F2FE"),
}

ROLE_LABELS: dict[str, str] = {
    "main_dps": "主C",
    "sub_dps": "副C·压制",
    "support": "辅助",
    "sustain": "生存",
}

ROLE_COLORS: dict[str, str] = {
    "main_dps": "#DC2626",
    "sub_dps": "#D97706",
    "support": "#2563EB",
    "sustain": "#059669",
}

_TIER_ORDER: dict[str, int] = {
    "T0": 0,
    "T0.5": 1,
    "T1": 2,
    "T2": 3,
}


def _tier_sort_key(ch: CharacterProfile) -> tuple[int, int, str]:
    tier_prefix = (ch.tier_rating or "").split("·")[0].strip().upper()
    tier_rank = _TIER_ORDER.get(tier_prefix, 9)
    return (tier_rank, -ch.rarity, ch.character_id)


def format_combo_token(raw: str) -> tuple[str, str]:
    """Return (display_label, accent_hex) for a machine-readable combo_keys token."""
    token = raw.strip().lower()
    repeat = 1
    if "*" in token:
        base, mult = token.split("*", 1)
        token = base.strip()
        try:
            repeat = max(1, int(mult.strip()))
        except ValueError:
            repeat = 1

    if token in ("e", "skill"):
        suffix = f"×{repeat}" if repeat > 1 else ""
        return (f"E 战技{suffix}", "#2563EB")
    if token in ("q", "ultimate"):
        return ("Q 绝技", "#DC2626")
    if token in ("lmb", "attack", "a"):
        suffix = f"×{repeat}" if repeat > 1 else ""
        return (f"普攻{suffix}", "#475569")
    if token in ("heavy", "hold_lmb", "hold_e", "charge"):
        return ("蓄力重击", "#D97706")
    if token in ("dodge", "shift", "slide"):
        return ("Shift 闪避", "#059669")
    if token in ("parry", "rmb", "ambush"):
        return ("右键 化解/奇袭", "#7C3AED")
    if token in ("execute", "f"):
        return ("F 破盾处决", "#BE123C")
    return (raw.strip(), "#64748B")


def format_combo_sequence_text(combo_keys: list[str]) -> str:
    if not combo_keys:
        return "E 战技 → 普攻×3 → Q 绝技"
    return " → ".join(format_combo_token(k)[0] for k in combo_keys)


def _avatar_glyph(name: str) -> str:
    cleaned = name.strip()
    if cleaned.startswith("主角"):
        return "探"
    return cleaned[0] if cleaned else "银"


class _RosterItemButton(PushButton):
    """Clickable character roster card with element-colored avatar badge and tier pill."""

    def __init__(self, ch: CharacterProfile, parent=None) -> None:
        super().__init__(parent)
        self.character = ch
        self._selected = False
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        el_name, el_color, _ = ELEMENT_META.get(
            ch.reactor_element, ("属性", "#4F6AE8", "#EBF0FE")
        )
        role_zh = ROLE_LABELS.get(ch.role, ch.role)
        tier_short = (ch.tier_rating or "").split("·")[0].strip() or f"{ch.rarity}★"
        stars = "★" * max(1, min(5, ch.rarity))

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 8, 10, 8)
        row.setSpacing(10)

        badge = QLabel(_avatar_glyph(ch.name))
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setFixedSize(40, 40)
        badge.setStyleSheet(
            f"background: {el_color}; color: #FFFFFF; font-size: 16px; font-weight: 700; "
            f"border-radius: 10px;"
        )
        row.addWidget(badge)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(2)

        top_line = QHBoxLayout()
        top_line.setContentsMargins(0, 0, 0, 0)
        top_line.setSpacing(6)
        name_lbl = StrongBodyLabel(ch.name)
        name_lbl.setStyleSheet("background: transparent;")
        star_lbl = QLabel(stars)
        star_color = "#D97706" if ch.rarity >= 5 else "#7C3AED"
        star_lbl.setStyleSheet(
            f"background: transparent; color: {star_color}; font-size: 11px; font-weight: 700;"
        )
        top_line.addWidget(name_lbl)
        top_line.addWidget(star_lbl)
        top_line.addStretch(1)

        meta_lbl = CaptionLabel(f"{role_zh} · {el_name} · {tier_short}")
        meta_lbl.setStyleSheet("background: transparent; color: #64748B;")

        text_col.addLayout(top_line)
        text_col.addWidget(meta_lbl)
        row.addLayout(text_col, 1)

        self._apply_style(False)

    def set_selected(self, selected: bool) -> None:
        self._selected = selected
        self.setChecked(selected)
        self._apply_style(selected)

    def _apply_style(self, selected: bool) -> None:
        _, el_color, soft_bg = ELEMENT_META.get(
            self.character.reactor_element, ("属性", "#4F6AE8", "#EBF0FE")
        )
        if selected:
            self.setStyleSheet(
                f"PushButton {{ text-align: left; border: 2px solid {el_color}; "
                f"border-radius: 10px; background: {soft_bg}; }}"
            )
        else:
            self.setStyleSheet(
                "PushButton { text-align: left; border: 1px solid rgba(148, 163, 184, 0.35); "
                "border-radius: 10px; background: rgba(255, 255, 255, 0.72); } "
                "PushButton:hover { border: 1px solid rgba(79, 106, 232, 0.55); "
                "background: rgba(241, 245, 249, 0.92); }"
            )


class CharacterGuidesPage(QWidget):
    """Interactive character encyclopedia & build guide viewer with 1-click growth goal sync."""

    goal_added = Signal(str)

    def __init__(self, ctx: SPContext, parent=None) -> None:
        super().__init__(parent)
        self.ctx = ctx
        gd = ctx.assets_dir / "game_data"
        self.repo = CombatAssetRepository(gd)
        self.catalog = GameCatalog(gd)

        # Showcase all real playable characters (excluding generic fallback template)
        self.characters: list[CharacterProfile] = sorted(
            [c for c in self.repo.list_characters() if c.character_id != "sustain_generic"],
            key=_tier_sort_key,
        )
        self._char_by_id: dict[str, CharacterProfile] = {
            c.character_id: c for c in self.characters
        }
        self.roster_buttons: dict[str, _RosterItemButton] = {}
        self.selected_character_id: str | None = None

        self.setObjectName("guides_page")
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        # Header
        header_row = QHBoxLayout()
        header_col = QVBoxLayout()
        header_col.setSpacing(4)
        header_col.addWidget(TitleLabel("全角色攻略与养成推荐"))
        header_col.addWidget(
            BodyLabel(
                f"收录《白银之城》当前版本全部 {len(self.characters)} 名可玩角色的行装套装、动机专武、技能加点、实战连招与主流配队"
            )
        )
        header_row.addLayout(header_col, 1)
        root.addLayout(header_row)

        # Split layout: left roster + right detail scroll area
        body_row = QHBoxLayout()
        body_row.setSpacing(16)

        # ---- Left Roster Panel ----
        roster_card = CardWidget()
        roster_card.setFixedWidth(308)
        roster_layout = QVBoxLayout(roster_card)
        roster_layout.setContentsMargins(12, 12, 12, 12)
        roster_layout.setSpacing(10)

        self.search_input = LineEdit()
        self.search_input.setPlaceholderText("搜索角色名 / 别称 / 属性...")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._apply_filters)
        roster_layout.addWidget(self.search_input)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.role_filter = ComboBox()
        self.role_filter.addItem("全部定位", userData="all")
        self.role_filter.addItem("主C输出", userData="main_dps")
        self.role_filter.addItem("副C·压制", userData="sub_dps")
        self.role_filter.addItem("增伤辅助", userData="support")
        self.role_filter.addItem("护盾·生存", userData="sustain")
        self.role_filter.currentIndexChanged.connect(self._apply_filters)
        filter_row.addWidget(self.role_filter, 1)

        self.roster_count_label = CaptionLabel(f"{len(self.characters)} 名")
        filter_row.addWidget(self.roster_count_label)
        roster_layout.addLayout(filter_row)

        roster_scroll = QScrollArea()
        roster_scroll.setWidgetResizable(True)
        roster_scroll.setFrameShape(QFrame.Shape.NoFrame)
        roster_scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        self._roster_container = QWidget()
        self._roster_container.setStyleSheet("background: transparent;")
        self._roster_list_layout = QVBoxLayout(self._roster_container)
        self._roster_list_layout.setContentsMargins(0, 0, 4, 0)
        self._roster_list_layout.setSpacing(8)

        for ch in self.characters:
            btn = _RosterItemButton(ch)
            btn.clicked.connect(lambda _checked=False, cid=ch.character_id: self.select_character(cid))
            self.roster_buttons[ch.character_id] = btn
            self._roster_list_layout.addWidget(btn)
        self._roster_list_layout.addStretch(1)

        roster_scroll.setWidget(self._roster_container)
        roster_layout.addWidget(roster_scroll, 1)
        body_row.addWidget(roster_card)

        # ---- Right Detail Panel ----
        detail_scroll = ScrollArea()
        detail_scroll.setWidgetResizable(True)
        detail_scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        detail_container = QWidget()
        detail_container.setStyleSheet("background: transparent;")
        detail_layout = QVBoxLayout(detail_container)
        detail_layout.setContentsMargins(2, 0, 8, 12)
        detail_layout.setSpacing(14)

        # 1. Hero overview card
        hero_card = CardWidget()
        hero_layout = QHBoxLayout(hero_card)
        hero_layout.setContentsMargins(18, 16, 18, 16)
        hero_layout.setSpacing(16)

        self.hero_avatar = QLabel("厄")
        self.hero_avatar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hero_avatar.setFixedSize(68, 68)
        hero_layout.addWidget(self.hero_avatar)

        hero_info = QVBoxLayout()
        hero_info.setSpacing(6)
        title_line = QHBoxLayout()
        title_line.setSpacing(10)
        self.detail_name_label = TitleLabel("")
        self.detail_tier_badge = QLabel("")
        title_line.addWidget(self.detail_name_label)
        title_line.addWidget(self.detail_tier_badge)
        title_line.addStretch(1)
        hero_info.addLayout(title_line)

        self.detail_alias_label = BodyLabel("")
        self.detail_alias_label.setStyleSheet("color: #64748B;")
        hero_info.addWidget(self.detail_alias_label)

        self.detail_pills_layout = QHBoxLayout()
        self.detail_pills_layout.setSpacing(8)
        self.detail_pills_layout.setContentsMargins(0, 2, 0, 0)
        hero_info.addLayout(self.detail_pills_layout)
        hero_layout.addLayout(hero_info, 1)

        goal_action_col = QVBoxLayout()
        goal_action_col.setSpacing(6)
        goal_btn_row = QHBoxLayout()
        goal_btn_row.setSpacing(6)

        self.btn_add_goal = PrimaryPushButton("追加培养")
        self.btn_add_goal.setFixedHeight(34)
        self.btn_add_goal.clicked.connect(lambda: self._apply_goal_action("append"))

        self.btn_pin_goal = PushButton("置顶培养")
        self.btn_pin_goal.setFixedHeight(34)
        self.btn_pin_goal.clicked.connect(lambda: self._apply_goal_action("pin"))

        self.btn_replace_goal = PushButton("替换为主培养")
        self.btn_replace_goal.setFixedHeight(34)
        self.btn_replace_goal.clicked.connect(lambda: self._apply_goal_action("replace"))

        goal_btn_row.addWidget(self.btn_add_goal)
        goal_btn_row.addWidget(self.btn_pin_goal)
        goal_btn_row.addWidget(self.btn_replace_goal)
        goal_action_col.addLayout(goal_btn_row)

        self.auto_switch_growth_cb = CheckBox("加入时自动切为「培养目标」刷本模式")
        self.auto_switch_growth_cb.setChecked(True)
        goal_action_col.addWidget(self.auto_switch_growth_cb, alignment=Qt.AlignmentFlag.AlignRight)

        hero_layout.addLayout(goal_action_col)
        detail_layout.addWidget(hero_card)

        # 2. Combo & Rotation Flow card
        combo_card = CardWidget()
        combo_layout = QVBoxLayout(combo_card)
        combo_layout.setContentsMargins(18, 14, 18, 14)
        combo_layout.setSpacing(10)
        combo_layout.addWidget(SubtitleLabel("实战手法与连招按键流"))

        self.combo_chips_widget = QWidget()
        self.combo_chips_widget.setStyleSheet("background: transparent;")
        self.combo_chips_layout = QHBoxLayout(self.combo_chips_widget)
        self.combo_chips_layout.setContentsMargins(0, 0, 0, 0)
        self.combo_chips_layout.setSpacing(6)
        combo_layout.addWidget(self.combo_chips_widget)

        self.combo_flow_label = StrongBodyLabel("")
        self.combo_flow_label.setWordWrap(True)
        combo_layout.addWidget(self.combo_flow_label)

        self.combo_guide_label = BodyLabel("")
        self.combo_guide_label.setWordWrap(True)
        combo_layout.addWidget(self.combo_guide_label)

        self.skill_cd_label = CaptionLabel("")
        self.skill_cd_label.setWordWrap(True)
        self.skill_cd_label.setStyleSheet("color: #64748B;")
        combo_layout.addWidget(self.skill_cd_label)
        detail_layout.addWidget(combo_card)

        # 3. Gear sets & Stats card
        gear_card = CardWidget()
        gear_layout = QVBoxLayout(gear_card)
        gear_layout.setContentsMargins(18, 14, 18, 14)
        gear_layout.setSpacing(8)
        gear_layout.addWidget(SubtitleLabel("推荐行装套装与主副词条"))
        self.gear_sets_label = BodyLabel("")
        self.gear_sets_label.setWordWrap(True)
        gear_layout.addWidget(self.gear_sets_label)

        gear_layout.addWidget(StrongBodyLabel("主/副词条优先级"))
        self.main_stats_label = BodyLabel("")
        self.main_stats_label.setWordWrap(True)
        gear_layout.addWidget(self.main_stats_label)

        self.growth_domains_label = CaptionLabel("")
        self.growth_domains_label.setWordWrap(True)
        self.growth_domains_label.setStyleSheet("color: #475569;")
        gear_layout.addWidget(self.growth_domains_label)
        detail_layout.addWidget(gear_card)

        # 4. Weapons & Skill Priority card
        build_row = QHBoxLayout()
        build_row.setSpacing(14)

        weapon_card = CardWidget()
        weapon_layout = QVBoxLayout(weapon_card)
        weapon_layout.setContentsMargins(18, 14, 18, 14)
        weapon_layout.setSpacing(8)
        weapon_layout.addWidget(SubtitleLabel("推荐动机 / 武器"))
        self.weapons_label = BodyLabel("")
        self.weapons_label.setWordWrap(True)
        weapon_layout.addWidget(self.weapons_label)
        weapon_layout.addStretch(1)

        skill_card = CardWidget()
        skill_layout = QVBoxLayout(skill_card)
        skill_layout.setContentsMargins(18, 14, 18, 14)
        skill_layout.setSpacing(8)
        skill_layout.addWidget(SubtitleLabel("技能加点顺序"))
        self.skill_priority_label = BodyLabel("")
        self.skill_priority_label.setWordWrap(True)
        skill_layout.addWidget(self.skill_priority_label)
        skill_layout.addStretch(1)

        build_row.addWidget(weapon_card, 1)
        build_row.addWidget(skill_card, 1)
        detail_layout.addLayout(build_row)

        # 5. Teams & Community Notes card
        team_card = CardWidget()
        team_layout = QVBoxLayout(team_card)
        team_layout.setContentsMargins(18, 14, 18, 14)
        team_layout.setSpacing(8)
        team_layout.addWidget(SubtitleLabel("推荐配队与社区心得"))
        self.teams_label = BodyLabel("")
        self.teams_label.setWordWrap(True)
        team_layout.addWidget(self.teams_label)

        self.notes_label = BodyLabel("")
        self.notes_label.setWordWrap(True)
        team_layout.addWidget(self.notes_label)

        self.sources_label = CaptionLabel("")
        self.sources_label.setWordWrap(True)
        self.sources_label.setStyleSheet("color: #64748B;")
        team_layout.addWidget(self.sources_label)
        detail_layout.addWidget(team_card)
        detail_layout.addStretch(1)

        detail_scroll.setWidget(detail_container)
        body_row.addWidget(detail_scroll, 1)
        root.addLayout(body_row, 1)

        if self.characters:
            self.select_character(self.characters[0].character_id)

    @staticmethod
    def _clear_layout(layout: QHBoxLayout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    @staticmethod
    def _make_pill(text: str, fg_hex: str, bg_hex: str) -> QLabel:
        pill = QLabel(text)
        pill.setStyleSheet(
            f"background: {bg_hex}; color: {fg_hex}; font-size: 12px; font-weight: 600; "
            f"padding: 3px 10px; border-radius: 10px;"
        )
        return pill

    def _apply_filters(self) -> None:
        query = self.search_input.text().strip().lower()
        role_val = str(self.role_filter.currentData() or "all")
        visible_count = 0
        for ch in self.characters:
            btn = self.roster_buttons[ch.character_id]
            el_name = ELEMENT_META.get(ch.reactor_element, (ch.reactor_element, "", ""))[0]
            searchable = " ".join(
                [ch.name, ch.title_alias, ch.character_id, ch.combat_class, el_name, ch.faction, ch.tier_rating]
            ).lower()
            match_text = not query or query in searchable
            match_role = role_val == "all" or ch.role == role_val
            visible = match_text and match_role
            btn.setVisible(visible)
            if visible:
                visible_count += 1
        self.roster_count_label.setText(f"{visible_count} 名")

    def select_character(self, character_id: str) -> None:
        ch = self._char_by_id.get(character_id)
        if ch is None:
            return
        self.selected_character_id = character_id
        for cid, btn in self.roster_buttons.items():
            btn.set_selected(cid == character_id)
        self._render_character_detail(ch)

    def _render_character_detail(self, ch: CharacterProfile) -> None:
        el_name, el_color, el_soft = ELEMENT_META.get(
            ch.reactor_element, (ch.reactor_element, "#4F6AE8", "#EBF0FE")
        )
        role_zh = ROLE_LABELS.get(ch.role, ch.role)
        role_color = ROLE_COLORS.get(ch.role, "#475569")

        self.hero_avatar.setText(_avatar_glyph(ch.name))
        self.hero_avatar.setStyleSheet(
            f"background: {el_color}; color: #FFFFFF; font-size: 28px; font-weight: 800; "
            f"border-radius: 16px;"
        )
        self.detail_name_label.setText(ch.name)

        tier_text = ch.tier_rating or f"{ch.rarity}★ 推荐"
        self.detail_tier_badge.setText(tier_text)
        self.detail_tier_badge.setStyleSheet(
            "background: #FEF3C7; color: #B45309; font-size: 12px; font-weight: 700; "
            "padding: 4px 10px; border-radius: 10px;"
        )

        alias_parts = [p for p in [ch.title_alias, f"所属：{ch.faction}" if ch.faction else ""] if p]
        self.detail_alias_label.setText("  |  ".join(alias_parts))

        # Rebuild pills
        self._clear_layout(self.detail_pills_layout)
        star_bg = "#FEF3C7" if ch.rarity >= 5 else "#F3E8FF"
        star_fg = "#B45309" if ch.rarity >= 5 else "#7E22CE"
        self.detail_pills_layout.addWidget(self._make_pill(f"{ch.rarity}★", star_fg, star_bg))
        self.detail_pills_layout.addWidget(self._make_pill(f"属性：{el_name}", el_color, el_soft))
        if ch.combat_class:
            self.detail_pills_layout.addWidget(
                self._make_pill(f"身份：{ch.combat_class}", "#334155", "#F1F5F9")
            )
        self.detail_pills_layout.addWidget(
            self._make_pill(f"定位：{role_zh}", role_color, "#F8FAFC")
        )
        self.detail_pills_layout.addStretch(1)

        # Rebuild combo chips
        self._clear_layout(self.combo_chips_layout)
        keys = ch.combo_keys or ["e", "lmb*3", "q"]
        for idx, token in enumerate(keys):
            if idx > 0:
                arrow = QLabel("→")
                arrow.setStyleSheet("color: #94A3B8; font-weight: 700; background: transparent;")
                self.combo_chips_layout.addWidget(arrow)
            label, accent = format_combo_token(token)
            chip = QLabel(label)
            chip.setStyleSheet(
                f"background: {accent}; color: #FFFFFF; font-size: 12px; font-weight: 700; "
                f"padding: 4px 10px; border-radius: 8px;"
            )
            self.combo_chips_layout.addWidget(chip)
        self.combo_chips_layout.addStretch(1)

        self.combo_flow_label.setText(f"连招顺序：{format_combo_sequence_text(keys)}")
        self.combo_guide_label.setText(ch.combo_guide or ch.community_notes or "按角色战技与绝技循环衔接输出。")
        self.skill_cd_label.setText(
            f"技能参考冷却：战技 E ({ch.skill.cooldown_sec:g}s) · "
            f"绝技 Q ({ch.ultimate.cooldown_sec:g}s) · "
            f"闪避 Shift ({ch.dodge.cooldown_sec:g}s) · "
            f"化解/奇袭 RMB ({ch.parry_or_ambush.cooldown_sec:g}s)"
        )

        # Gear & stats
        gear_lines = [f"• {s}" for s in ch.recommended_gear_sets] or ["• 依角色定位搭配对应行装 4件套"]
        self.gear_sets_label.setText("\n".join(gear_lines))

        stat_lines = [f"• {s}" for s in ch.recommended_main_stats] or ["• 优先堆叠暴击/暴伤/攻击% 或 充能/生命%"]
        self.main_stats_label.setText("\n".join(stat_lines))

        domain_names: list[str] = []
        for did in ch.growth_domains:
            entry = self.catalog.get_domain(did)
            domain_names.append(f"{entry.name}({entry.category_group})" if entry else did)
        self.growth_domains_label.setText(
            f"对应历练养成副本：{' / '.join(domain_names) if domain_names else '实战锻炼'}"
        )

        # Weapons & skill priority
        weapon_lines = [f"• {w}" for w in ch.recommended_weapons] or ["• 优先装备对应身份的专属动机"]
        self.weapons_label.setText("\n".join(weapon_lines))

        prio_lines = [f"• {p}" for p in ch.skill_priority] or ["• 战技 (E) = 绝技 (Q) > 普攻 > 奇袭"]
        self.skill_priority_label.setText("\n".join(prio_lines))

        # Teams & notes
        team_lines = [f"• {t}" for t in ch.recommended_teams] or ["• 1 主C + 1 破韧副C + 1 增伤辅助 + 1 生存位"]
        self.teams_label.setText("\n".join(team_lines))
        self.notes_label.setText(f"社区简评：{ch.community_notes}" if ch.community_notes else "")
        self.sources_label.setText(f"攻略来源：{ch.guide_sources}" if ch.guide_sources else "")

    def _apply_goal_action(self, action: str) -> None:
        cid = self.selected_character_id
        if not cid:
            return
        ch = self._char_by_id.get(cid)
        ch_name = ch.name if ch else cid
        switch_mode = self.auto_switch_growth_cb.isChecked()
        changed, status = self.ctx.profile.stamina.add_character_goal(
            cid,
            action=action,  # type: ignore[arg-type]
            reward_multiplier=self.ctx.profile.stamina.default_reward_multiplier,
            switch_to_growth_mode=switch_mode,
        )
        if not changed and status == "exists":
            InfoBar.warning(
                "已在培养目标中",
                f"「{ch_name}」已在培养列表中；如需优先刷取，可点击「置顶培养」或「替换为主培养」",
                parent=self,
            )
            return
        self.ctx.save_profile()
        self.goal_added.emit(cid)
        mode_hint = "（已切为培养目标刷本模式）" if switch_mode else ""
        if status == "replaced":
            InfoBar.success("已替换为主培养", f"已将培养目标替换为「{ch_name}」{mode_hint}", parent=self)
        elif status == "pinned":
            InfoBar.success("已置顶培养", f"已将「{ch_name}」置顶为 #1 优先培养目标{mode_hint}", parent=self)
        else:
            InfoBar.success("已追加培养目标", f"已将「{ch_name}」追加到培养目标队列{mode_hint}", parent=self)

    def _add_selected_to_growth_goals(self) -> None:
        """Backwards-compatible alias for appending selected character to growth goals."""
        self._apply_goal_action("append")
