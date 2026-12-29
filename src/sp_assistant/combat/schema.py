"""Schemas for Silver Palace characters, skills, community teams, and rotation steps."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class CharacterSkillSpec(BaseModel):
    key: str
    cooldown_sec: float = 0.0
    hold_sec: float = 0.06
    description: str = ""


class CharacterProfile(BaseModel):
    character_id: str
    name: str
    role: Literal["main_dps", "sub_dps", "support", "sustain"] = "main_dps"
    reactor_element: str = "physical"
    rarity: int = 5
    normal_attack: CharacterSkillSpec = Field(default_factory=lambda: CharacterSkillSpec(key="lmb", hold_sec=0.08))
    heavy_attack: CharacterSkillSpec = Field(default_factory=lambda: CharacterSkillSpec(key="lmb", hold_sec=0.45))
    skill: CharacterSkillSpec = Field(default_factory=lambda: CharacterSkillSpec(key="e", cooldown_sec=6.0))
    ultimate: CharacterSkillSpec = Field(default_factory=lambda: CharacterSkillSpec(key="q", cooldown_sec=15.0))
    dodge: CharacterSkillSpec = Field(default_factory=lambda: CharacterSkillSpec(key="shift", cooldown_sec=0.6))
    parry_or_ambush: CharacterSkillSpec = Field(default_factory=lambda: CharacterSkillSpec(key="rmb", cooldown_sec=1.0))
    execution: CharacterSkillSpec = Field(default_factory=lambda: CharacterSkillSpec(key="f", cooldown_sec=2.0))
    growth_domains: list[str] = Field(default_factory=list)
    favorite_gifts: list[str] = Field(default_factory=list)
    community_notes: str = ""


class RotationAction(BaseModel):
    op: Literal[
        "switch",        # Switch active squad member (slot 1..4 or character_id)
        "attack",        # Basic attack combo (`repeat` hits)
        "heavy",         # Charged / heavy attack
        "skill",         # Tactical skill (E)
        "ultimate",      # Burst / Ultimate (Q)
        "dodge",         # Dodge / slide-cancel
        "parry",         # 化解 / 格挡
        "ambush",        # 奇袭
        "execute",       # 处决
        "wait",          # Delay in seconds
    ]
    target: str = ""     # character_id or slot "1".."4" for switch
    repeat: int = 1
    hold_sec: float | None = None
    interval_sec: float = 0.14
    wait_after_sec: float = 0.08
    comment: str = ""


class ReactiveRule(BaseModel):
    """High-priority reactive interrupt (e.g., parry flash, execution cue, burst ready)."""

    name: str
    trigger: Literal["parry_flash", "execution_prompt", "low_hp", "reactor_ready"]
    cooldown_sec: float = 1.5
    actions: list[RotationAction] = Field(default_factory=list)


class TeamRotationConfig(BaseModel):
    team_id: str
    name: str
    author: str = "Community Template"
    source_notes: str = ""
    members: list[str] = Field(min_length=1, max_length=4)  # character_ids in slot 1..4
    tick_interval_sec: float = 0.12
    opener: list[RotationAction] = Field(default_factory=list)
    loop: list[RotationAction] = Field(default_factory=list)
    reactive_rules: list[ReactiveRule] = Field(default_factory=list)
