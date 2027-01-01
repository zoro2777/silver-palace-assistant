"""Strongly-typed YAML configuration models for Silver Palace Assistant."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from sp_assistant.core.paths import get_bundle_root, get_config_root


class WindowSettings(BaseModel):
    window_keywords: list[str] = Field(default_factory=lambda: ["SilverPalace", "白银之城", "Silver Palace"])
    process_keywords: list[str] = Field(
        default_factory=lambda: [
            "silverpalaceclient-win64-shipping.exe",
            "silverpalaceclient",
            "silverpalace",
            "silver_palace",
            "baiyin",
        ]
    )
    base_width: int = 1920
    base_height: int = 1080
    auto_scale_resolution: bool = True
    require_foreground: bool = True
    background_2d_mode: bool = True
    enable_redline_guard: bool = True
    enable_audio_visual_flash: bool = True
    game_exe_path: str = ""


class PropertySettings(BaseModel):
    enabled: bool = True
    claim_income: bool = True
    reassign_assistants: bool = True


class CharacterBuildGoal(BaseModel):
    character_id: str
    target_level: int = 70
    target_skill_level: int = 8
    farm_motivation_card: bool = True
    farm_revelation_gear: bool = False
    reward_multiplier: Literal[1, 2] = 2
    priority: int = 1


class CustomDomainTarget(BaseModel):
    domain_id: str
    runs: int = 4
    reward_multiplier: Literal[1, 2] = 2
    enabled: bool = True


class StaminaSettings(BaseModel):
    enabled: bool = True
    mode: Literal["character_growth", "custom"] = "character_growth"
    default_reward_multiplier: Literal[1, 2] = 2
    min_stamina_reserve: int = 20
    allow_stabilizer_refill: bool = False
    allow_crystal_refill: bool = False
    max_runs_per_session: int = 12
    team_id: str = "auto"
    character_goals: list[CharacterBuildGoal] = Field(
        default_factory=lambda: [
            CharacterBuildGoal(character_id="cinderella", target_level=80, target_skill_level=8, reward_multiplier=2, priority=1),
            CharacterBuildGoal(character_id="afu", target_level=70, target_skill_level=7, reward_multiplier=2, priority=2),
        ]
    )
    custom_targets: list[CustomDomainTarget] = Field(
        default_factory=lambda: [
            CustomDomainTarget(domain_id="exp_domain", runs=2, reward_multiplier=2),
            CustomDomainTarget(domain_id="skill_domain", runs=2, reward_multiplier=2),
        ]
    )

    def get_custom_target(self, domain_id: str) -> CustomDomainTarget | None:
        for target in self.custom_targets:
            if target.domain_id == domain_id:
                return target
        return None

    def set_custom_target(
        self,
        domain_id: str,
        *,
        enabled: bool,
        runs: int = 2,
        reward_multiplier: Literal[1, 2] = 2,
    ) -> CustomDomainTarget:
        existing = self.get_custom_target(domain_id)
        if existing is not None:
            existing.enabled = enabled
            existing.runs = runs
            existing.reward_multiplier = reward_multiplier
            return existing
        target = CustomDomainTarget(
            domain_id=domain_id,
            runs=runs,
            reward_multiplier=reward_multiplier,
            enabled=enabled,
        )
        self.custom_targets.append(target)
        return target

    def _reindex_goal_priorities(self) -> None:
        for idx, goal in enumerate(self.character_goals, start=1):
            goal.priority = idx

    def add_character_goal(
        self,
        character_id: str,
        *,
        action: Literal["append", "pin", "replace"] = "append",
        reward_multiplier: Literal[1, 2] | None = None,
        switch_to_growth_mode: bool = False,
    ) -> tuple[bool, str]:
        """Add, pin to #1, or replace character growth goals; returns (changed, status_code)."""
        mult = reward_multiplier if reward_multiplier is not None else self.default_reward_multiplier
        self.character_goals.sort(key=lambda g: g.priority)

        if switch_to_growth_mode:
            self.mode = "character_growth"

        if action == "replace":
            existing = next((g for g in self.character_goals if g.character_id == character_id), None)
            if existing is not None:
                existing.priority = 1
                self.character_goals = [existing]
            else:
                self.character_goals = [
                    CharacterBuildGoal(character_id=character_id, reward_multiplier=mult, priority=1)
                ]
            self._reindex_goal_priorities()
            return True, "replaced"

        existing_idx = next(
            (i for i, g in enumerate(self.character_goals) if g.character_id == character_id),
            None,
        )
        if action == "pin":
            if existing_idx is not None:
                goal = self.character_goals.pop(existing_idx)
            else:
                goal = CharacterBuildGoal(character_id=character_id, reward_multiplier=mult, priority=1)
            self.character_goals.insert(0, goal)
            self._reindex_goal_priorities()
            return True, "pinned"

        # Default: append
        if existing_idx is not None:
            return False, "exists"
        self.character_goals.append(
            CharacterBuildGoal(
                character_id=character_id,
                reward_multiplier=mult,
                priority=len(self.character_goals) + 1,
            )
        )
        self._reindex_goal_priorities()
        return True, "appended"

    def remove_character_goal(self, character_id: str) -> bool:
        before = len(self.character_goals)
        self.character_goals = [g for g in self.character_goals if g.character_id != character_id]
        if len(self.character_goals) == before:
            return False
        self._reindex_goal_priorities()
        return True

    def move_character_goal(
        self,
        character_id: str,
        direction: Literal["up", "down", "top"],
    ) -> bool:
        self.character_goals.sort(key=lambda g: g.priority)
        idx = next(
            (i for i, g in enumerate(self.character_goals) if g.character_id == character_id),
            None,
        )
        if idx is None:
            return False
        if direction == "top":
            if idx == 0:
                return False
            item = self.character_goals.pop(idx)
            self.character_goals.insert(0, item)
        elif direction == "up":
            if idx <= 0:
                return False
            self.character_goals[idx - 1], self.character_goals[idx] = (
                self.character_goals[idx],
                self.character_goals[idx - 1],
            )
        elif direction == "down":
            if idx >= len(self.character_goals) - 1:
                return False
            self.character_goals[idx + 1], self.character_goals[idx] = (
                self.character_goals[idx],
                self.character_goals[idx + 1],
            )
        self._reindex_goal_priorities()
        return True

    def clear_character_goals(self) -> int:
        count = len(self.character_goals)
        self.character_goals.clear()
        return count


class HilbertHotelSettings(BaseModel):
    enabled: bool = True
    strategy: Literal["floor1_speedrun", "full_clear"] = "full_clear"
    tier: str = "摩登时代层级"
    difficulty: int = Field(default=1, ge=1, le=5)
    discovered_tiers: list[str] = Field(
        default_factory=lambda: ["摩登时代层级", "窃语与秘辛层级", "辉煌岁月层级"]
    )
    target_weekly_points: int = 3000
    max_runs: int = 8
    team_id: str = "auto"
    preferred_catalysts: list[str] = Field(default_factory=lambda: ["暴击", "燃烧", "攻击", "高频", "技能"])
    claim_stamina_revelation: bool = False
    stamina_revelation_multiplier: Literal[1, 2] = 2
    reward_selection_mode: Literal["keep_existing", "auto_guide", "manual"] = "keep_existing"
    preferred_revelations: list[str] = Field(default_factory=list)


class DailyClaimsSettings(BaseModel):
    enabled: bool = True
    claim_agenda_activity: bool = True
    claim_mail: bool = True
    claim_battle_pass: bool = True


class GiftTarget(BaseModel):
    character_id: str
    gift_id: str
    daily_count: int = 3
    enabled: bool = True


class AffinityGiftSettings(BaseModel):
    enabled: bool = True
    daily_character_limit: int = 4
    gifts_per_character: int = 3
    gift_ratio_preset: Literal["P3G0", "G1P2", "G2P1", "G3P0", "P2G0", "P1G0", "G1P1"] = "P3G0"
    enable_silver_city_stroll: bool = True
    daily_stroll_limit: int = 2
    enable_priority_character: bool = False
    priority_character_id: str = ""
    auto_buy_when_empty: bool = False
    auto_buy_purple: bool = False
    auto_buy_gold: bool = False
    min_coin_reserve: int = 50000
    daily_budget_cap: int = 50000
    targets: list[GiftTarget] = Field(
        default_factory=lambda: [
            GiftTarget(character_id="cinderella", gift_id="silver_pocket_watch", daily_count=3),
            GiftTarget(character_id="cynthia_ii", gift_id="vintage_vinyl", daily_count=2),
        ]
    )


class CoffeeWorkshopSettings(BaseModel):
    enabled: bool = False
    mode: Literal["daily", "peak"] = "daily"
    target_runs: int = 1
    claim_rewards: bool = True
    allow_schedule_refill: bool = False
    max_cups_per_run: int = 6


class ScarletGambitSettings(BaseModel):
    enabled: bool = False
    difficulty: int = 1
    auto_highest_difficulty: bool = False
    target_runs: int = 1
    claim_rewards: bool = True
    allow_schedule_refill: bool = False
    max_rounds_per_run: int = 20


class NotificationSettings(BaseModel):
    enabled: bool = False
    webhook_url: str = ""
    notify_on_success: bool = True
    notify_on_failure: bool = True


class OneDragonSettings(BaseModel):
    task_order: list[str] = Field(
        default_factory=lambda: [
            "property_income",
            "stamina_farm",
            "hilbert_hotel",
            "affinity_gift",
            "coffee_workshop",
            "scarlet_gambit",
            "daily_claims",
        ]
    )
    auto_start_on_launch: bool = False
    auto_start_delay_sec: int = 5
    auto_launch_game: bool = False
    show_overlay_hud: bool = True
    smart_daily_planner: bool = True
    auto_check_updates: bool = True
    after_finish: Literal["none", "close_game", "notify_only"] = "notify_only"


class AppProfile(BaseModel):
    profile_name: str = "默认账号 (01)"
    window: WindowSettings = Field(default_factory=WindowSettings)
    one_dragon: OneDragonSettings = Field(default_factory=OneDragonSettings)
    property_income: PropertySettings = Field(default_factory=PropertySettings)
    stamina: StaminaSettings = Field(default_factory=StaminaSettings)
    hilbert_hotel: HilbertHotelSettings = Field(default_factory=HilbertHotelSettings)
    daily_claims: DailyClaimsSettings = Field(default_factory=DailyClaimsSettings)
    affinity_gift: AffinityGiftSettings = Field(default_factory=AffinityGiftSettings)
    coffee_workshop: CoffeeWorkshopSettings = Field(default_factory=CoffeeWorkshopSettings)
    scarlet_gambit: ScarletGambitSettings = Field(default_factory=ScarletGambitSettings)
    notification: NotificationSettings = Field(default_factory=NotificationSettings)


class ConfigManager:
    """Loads/saves multi-instance YAML profiles with safe defaults (supports frozen .exe)."""

    def __init__(self, project_root: Path, instance_id: str = "01") -> None:
        self.project_root = project_root
        self.instance_id = instance_id
        bundle_template = get_bundle_root() / "config" / "profiles" / "default.yml"
        local_template = project_root / "config" / "profiles" / "default.yml"
        self.default_template = local_template if local_template.exists() else bundle_template
        cfg_root = get_config_root(project_root)
        self.profile_path = cfg_root / instance_id / "profile.yml"

    def load(self) -> AppProfile:
        if self.profile_path.exists():
            raw = yaml.safe_load(self.profile_path.read_text(encoding="utf-8")) or {}
            return AppProfile.model_validate(raw)
        if self.default_template.exists():
            raw = yaml.safe_load(self.default_template.read_text(encoding="utf-8")) or {}
            return AppProfile.model_validate(raw)
        return AppProfile()

    def save(self, profile: AppProfile) -> Path:
        self.profile_path.parent.mkdir(parents=True, exist_ok=True)
        dumped = yaml.safe_dump(
            profile.model_dump(mode="json"),
            allow_unicode=True,
            sort_keys=False,
        )
        self.profile_path.write_text(dumped, encoding="utf-8")
        return self.profile_path
