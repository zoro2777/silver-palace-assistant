"""Community-driven team rotation & real-time conditional state-machine combat engine."""

from sp_assistant.combat.engine import AutoBattleOperator, CombatRunSummary, CombatStepEvent
from sp_assistant.combat.loader import CombatAssetRepository
from sp_assistant.combat.schema import (
    CharacterProfile,
    CharacterSkillSpec,
    ConditionalRule,
    ReactiveRule,
    RotationAction,
    RuleCondition,
    TeamRotationConfig,
)
from sp_assistant.combat.state import BattleCueROIs, BattleStateTracker, StateEntry

__all__ = [
    "AutoBattleOperator",
    "BattleCueROIs",
    "BattleStateTracker",
    "CharacterProfile",
    "CharacterSkillSpec",
    "CombatAssetRepository",
    "CombatRunSummary",
    "CombatStepEvent",
    "ConditionalRule",
    "ReactiveRule",
    "RotationAction",
    "RuleCondition",
    "StateEntry",
    "TeamRotationConfig",
]
