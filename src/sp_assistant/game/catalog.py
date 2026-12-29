"""Catalog loader for Silver Palace stamina domains and character affinity gifts."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field


class DomainEntry(BaseModel):
    domain_id: str
    name: str
    category: Literal["exp", "ascension", "skill", "motivation_card", "revelation", "currency"]
    stamina_cost_1x: int = 30
    stamina_cost_2x: int = 60
    screen_tab_text: str = ""
    category_tab_area: str = ""
    description: str = ""


class GiftEntry(BaseModel):
    gift_id: str
    name: str
    unit_price: int = 2000
    currency: str = "silver_coin"
    shop_tab_text: str = "礼仪杂货"
    preferred_by: list[str] = Field(default_factory=list)


class GameCatalog:
    def __init__(self, game_data_dir: Path) -> None:
        self.domains_path = game_data_dir / "domains.yml"
        self.gifts_path = game_data_dir / "gifts.yml"
        self.domains: dict[str, DomainEntry] = {}
        self.gifts: dict[str, GiftEntry] = {}
        self.reload()

    def reload(self) -> None:
        self.domains.clear()
        self.gifts.clear()
        if self.domains_path.exists():
            raw = yaml.safe_load(self.domains_path.read_text(encoding="utf-8")) or {}
            for item in raw.get("domains", []):
                entry = DomainEntry.model_validate(item)
                self.domains[entry.domain_id] = entry
        if self.gifts_path.exists():
            raw = yaml.safe_load(self.gifts_path.read_text(encoding="utf-8")) or {}
            for item in raw.get("gifts", []):
                entry = GiftEntry.model_validate(item)
                self.gifts[entry.gift_id] = entry

    def get_domain(self, domain_id: str) -> DomainEntry | None:
        return self.domains.get(domain_id)

    def get_gift(self, gift_id: str) -> GiftEntry | None:
        return self.gifts.get(gift_id)

    def list_domains(self) -> list[DomainEntry]:
        return list(self.domains.values())

    def list_gifts(self) -> list[GiftEntry]:
        return list(self.gifts.values())
