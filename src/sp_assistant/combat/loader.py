"""Loaders for character skill profiles and community team rotation YAML assets."""

from __future__ import annotations

from pathlib import Path

import yaml

from sp_assistant.combat.schema import CharacterProfile, TeamRotationConfig


class CombatAssetRepository:
    def __init__(self, game_data_dir: Path) -> None:
        self.characters_dir = game_data_dir / "characters"
        self.teams_dir = game_data_dir / "teams"
        self.characters: dict[str, CharacterProfile] = {}
        self.teams: dict[str, TeamRotationConfig] = {}
        self.reload()

    def reload(self) -> None:
        self.characters.clear()
        self.teams.clear()
        if self.characters_dir.exists():
            for path in sorted(self.characters_dir.glob("*.yml")):
                raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                profile = CharacterProfile.model_validate(raw)
                self.characters[profile.character_id] = profile
        if self.teams_dir.exists():
            for path in sorted(self.teams_dir.glob("*.yml")):
                raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
                team = TeamRotationConfig.model_validate(raw)
                self.teams[team.team_id] = team

    def get_character(self, character_id: str) -> CharacterProfile | None:
        return self.characters.get(character_id)

    def get_team(self, team_id: str) -> TeamRotationConfig:
        if team_id not in self.teams:
            raise KeyError(f"Unknown combat team rotation: {team_id}")
        return self.teams[team_id]

    def list_teams(self) -> list[TeamRotationConfig]:
        return list(self.teams.values())

    def list_characters(self) -> list[CharacterProfile]:
        return list(self.characters.values())
