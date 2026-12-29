"""Resolves character growth goals or custom targets into concrete stamina farm runs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.core.config import StaminaSettings
from sp_assistant.game.catalog import GameCatalog


@dataclass
class PlannedDomainRun:
    domain_id: str
    domain_name: str
    runs: int
    reward_multiplier: Literal[1, 2]
    stamina_per_run: int
    reason: str

    @property
    def total_stamina(self) -> int:
        return self.runs * self.stamina_per_run


def build_stamina_plan(
    settings: StaminaSettings,
    catalog: GameCatalog,
    combat_repo: CombatAssetRepository,
) -> list[PlannedDomainRun]:
    """Build ordered domain farming plan from either character growth goals or custom targets."""
    plan: list[PlannedDomainRun] = []
    remaining_cap = max(0, settings.max_runs_per_session)

    if settings.mode == "custom":
        for target in settings.custom_targets:
            if not target.enabled or target.runs <= 0 or remaining_cap <= 0:
                continue
            domain = catalog.get_domain(target.domain_id)
            if domain is None:
                continue
            runs = min(target.runs, remaining_cap)
            effective_mult: Literal[1, 2] = (
                1 if domain.stamina_cost_1x == domain.stamina_cost_2x else target.reward_multiplier
            )
            cost = domain.stamina_cost_2x if effective_mult == 2 else domain.stamina_cost_1x
            plan.append(
                PlannedDomainRun(
                    domain_id=domain.domain_id,
                    domain_name=domain.name,
                    runs=runs,
                    reward_multiplier=effective_mult,
                    stamina_per_run=cost,
                    reason=f"自定义目标（{domain.category_group}）",
                )
            )
            remaining_cap -= runs
        return plan

    # Character growth mode: expand each prioritized character goal into domain runs
    sorted_goals = sorted(settings.character_goals, key=lambda g: g.priority)
    for goal in sorted_goals:
        if remaining_cap <= 0:
            break
        char = combat_repo.get_character(goal.character_id)
        char_name = char.name if char else goal.character_id

        domain_candidates: list[tuple[str, int, str]] = []
        if char and char.growth_domains:
            for d_id in char.growth_domains:
                domain_candidates.append((d_id, 2, f"培养 {char_name} (突破/专属材料)"))
        else:
            domain_candidates.append(("exp_domain", 2, f"培养 {char_name} (等级经验 -> Lv.{goal.target_level})"))

        if goal.target_skill_level >= 6:
            domain_candidates.append(("skill_domain", 2, f"培养 {char_name} (技能 -> Lv.{goal.target_skill_level})"))
        if goal.farm_motivation_card:
            domain_candidates.append(("motivation_domain", 1, f"培养 {char_name} (动机卡强化)"))
        if goal.farm_revelation_gear:
            gear_domain_id = (
                "gear_wolf_hunt" if catalog.get_domain("gear_wolf_hunt") is not None else "revelation_domain"
            )
            domain_candidates.append((gear_domain_id, 1, f"培养 {char_name} (行装整顿/启示装备)"))

        for d_id, desired_runs, reason in domain_candidates:
            if remaining_cap <= 0:
                break
            domain = catalog.get_domain(d_id)
            if domain is None:
                continue
            runs = min(desired_runs, remaining_cap)
            raw_mult = goal.reward_multiplier or settings.default_reward_multiplier
            mult: Literal[1, 2] = 1 if domain.stamina_cost_1x == domain.stamina_cost_2x else raw_mult
            cost = domain.stamina_cost_2x if mult == 2 else domain.stamina_cost_1x
            plan.append(
                PlannedDomainRun(
                    domain_id=domain.domain_id,
                    domain_name=domain.name,
                    runs=runs,
                    reward_multiplier=mult,
                    stamina_per_run=cost,
                    reason=reason,
                )
            )
            remaining_cap -= runs

    return plan
