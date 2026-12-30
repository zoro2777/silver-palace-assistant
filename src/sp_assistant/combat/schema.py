"""Schemas for Silver Palace characters, skills, community teams, and state-machine rotations."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def _coerce_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, (list, tuple, set)):
        return [str(v) for v in value if str(v)]
    return [str(value)]


class CharacterSkillSpec(BaseModel):
    key: str
    cooldown_sec: float = 0.0
    hold_sec: float = 0.06
    description: str = ""
    energy_gain: float | None = None


class CharacterProfile(BaseModel):
    character_id: str
    name: str
    role: Literal["main_dps", "sub_dps", "support", "sustain"] = "main_dps"
    combat_class: str = ""
    faction: str = ""
    reactor_element: str = "physical"
    rarity: int = 5
    normal_attack: CharacterSkillSpec = Field(
        default_factory=lambda: CharacterSkillSpec(key="lmb", hold_sec=0.08)
    )
    heavy_attack: CharacterSkillSpec = Field(
        default_factory=lambda: CharacterSkillSpec(key="lmb", hold_sec=0.45)
    )
    skill: CharacterSkillSpec = Field(
        default_factory=lambda: CharacterSkillSpec(key="e", cooldown_sec=6.0)
    )
    ultimate: CharacterSkillSpec = Field(
        default_factory=lambda: CharacterSkillSpec(key="q", cooldown_sec=15.0)
    )
    dodge: CharacterSkillSpec = Field(
        default_factory=lambda: CharacterSkillSpec(key="shift", cooldown_sec=0.6)
    )
    parry_or_ambush: CharacterSkillSpec = Field(
        default_factory=lambda: CharacterSkillSpec(key="rmb", cooldown_sec=1.0)
    )
    execution: CharacterSkillSpec = Field(
        default_factory=lambda: CharacterSkillSpec(key="f", cooldown_sec=2.0)
    )
    growth_domains: list[str] = Field(default_factory=list)
    favorite_gifts: list[str] = Field(default_factory=list)
    community_notes: str = ""
    title_alias: str = ""
    tier_rating: str = ""
    recommended_gear_sets: list[str] = Field(default_factory=list)
    recommended_main_stats: list[str] = Field(default_factory=list)
    recommended_weapons: list[str] = Field(default_factory=list)
    skill_priority: list[str] = Field(default_factory=list)
    combo_guide: str = ""
    combo_keys: list[str] = Field(default_factory=list)
    recommended_teams: list[str] = Field(default_factory=list)
    guide_sources: str = ""


class RotationAction(BaseModel):
    op: Literal[
        "switch",           # Switch active squad member (slot 1..4 or character_id)
        "attack",           # Basic attack combo (`repeat` hits)
        "heavy",            # Charged / heavy attack
        "skill",            # Tactical skill (E)
        "ultimate",         # Burst / Ultimate (Q)
        "dodge",            # Dodge / slide-cancel
        "parry",            # 化解 / 格挡
        "ambush",           # 奇袭
        "execute",          # 处决
        "lock_target",      # 锁定敌人 (middle click or configurable lock key)
        "camera_recenter",  # Gentle camera turn when no target is locked
        "set_state",        # Set custom named state flag with optional TTL (like zzz_o 设置状态)
        "clear_state",      # Clear custom named state flag (like zzz_o 清除状态)
        "wait",             # Delay in seconds
    ]
    target: str = ""        # character_id or slot "1".."4" for switch; optional key for lock_target
    repeat: int = 1
    hold_sec: float | None = None
    interval_sec: float = 0.14
    wait_after_sec: float = 0.08
    state_name: str = ""
    state_names: list[str] = Field(default_factory=list)
    ttl_sec: float | None = None
    state_value: int | None = None
    state_value_add: int | None = None
    comment: str = ""

    def resolved_state_names(self) -> list[str]:
        if self.state_names:
            return [s for s in self.state_names if s]
        if self.state_name:
            return [self.state_name]
        if self.target:
            return [self.target]
        return []


class RuleCondition(BaseModel):
    """Declarative condition block evaluated against BattleStateTracker (inspired by zzz_o)."""

    state_active: list[str] = Field(default_factory=list)
    state_missing: list[str] = Field(default_factory=list)
    any_state_active: list[str] = Field(default_factory=list)
    active_character: list[str] = Field(default_factory=list)
    not_active_character: list[str] = Field(default_factory=list)
    skill_ready: bool | str | None = None
    ultimate_ready: bool | str | None = None
    dodge_ready: bool | str | None = None
    cue_detected: list[str] = Field(default_factory=list)
    min_elapsed_sec: float | None = None
    max_elapsed_sec: float | None = None
    min_energy: float | None = None
    state_min_value: dict[str, int] = Field(default_factory=dict)

    @field_validator(
        "state_active",
        "state_missing",
        "any_state_active",
        "active_character",
        "not_active_character",
        "cue_detected",
        mode="before",
    )
    @classmethod
    def _normalize_list_fields(cls, value: Any) -> list[str]:
        return _coerce_str_list(value)


class ConditionalRule(BaseModel):
    """Priority-ordered state-machine rule evaluated before the fallback loop."""

    name: str
    priority: int = 0
    when: RuleCondition = Field(default_factory=RuleCondition)
    cooldown_sec: float = 0.0
    actions: list[RotationAction] = Field(default_factory=list)
    comment: str = ""


class ReactiveRule(BaseModel):
    """Highest-priority reactive interrupt (parry flash, execution prompt, low HP, burst cue)."""

    name: str
    trigger: Literal[
        "parry_flash",
        "red_flash",
        "execution_prompt",
        "low_hp",
        "reactor_ready",
        "skill_ready",
        "ultimate_ready",
    ]
    priority: int = 100
    cooldown_sec: float = 1.5
    when: RuleCondition | None = None
    actions: list[RotationAction] = Field(default_factory=list)
    comment: str = ""


class TeamRotationConfig(BaseModel):
    team_id: str
    name: str
    author: str = "Community Template"
    source_notes: str = ""
    members: list[str] = Field(min_length=1, max_length=4)  # character_ids in slot 1..4
    tick_interval_sec: float = 0.12
    auto_lock_interval_sec: float = 4.0
    lock_target_key: str = "mmb"
    camera_recenter_interval_sec: float = 8.0
    opener: list[RotationAction] = Field(default_factory=list)
    conditional_rules: list[ConditionalRule] = Field(default_factory=list)
    loop: list[RotationAction] = Field(default_factory=list)
    reactive_rules: list[ReactiveRule] = Field(default_factory=list)
