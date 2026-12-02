"""Resource production and input formulas.

Port of link.locutus.discord.apiv1.enums.ResourceType (Locutus, AGPL-3.0,
Copyright (c) xdnw and contributors, https://github.com/xdnw/locutus).
Translated from Java to Python for the Evergreen MILCOM bot; behaviour is kept
identical. See NOTICE and LICENSE in the repository root.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

# Ordinal order matters: it is the index into every resource array.
MONEY, CREDITS, FOOD, COAL, OIL, URANIUM, LEAD, IRON, BAUXITE, GASOLINE, MUNITIONS, STEEL, ALUMINUM = range(13)
NAMES = ("money", "credits", "food", "coal", "oil", "uranium", "lead", "iron", "bauxite",
         "gasoline", "munitions", "steel", "aluminum")
NUM_RESOURCES = len(NAMES)

HasProject = Callable[[str], bool]


@dataclass(frozen=True)
class ResourceSpec:
    """Mirrors the ResourceType enum constructor:
    (upkeep, pollution, baseProduction, cap, boostFactor, project, baseInput, inputs)."""
    index: int
    upkeep: int = 0
    pollution: int = 0
    base_production: float = 0
    cap: int = 0
    boost_factor: float = 1
    project: Optional[str] = None
    base_input: int = 0
    inputs: tuple = ()

    @property
    def name(self) -> str:
        return NAMES[self.index]

    @property
    def is_raw(self) -> bool:
        return not self.inputs and self.cap > 0

    def _has_project(self, has_project: HasProject) -> bool:
        return self.project is not None and has_project(self.project)

    def base_production_value(self, continent, rads: float, has_project: HasProject, land: float, date: int) -> float:
        """ResourceType.getBaseProduction (food overrides it with a land-based formula)."""
        if self.index == FOOD:
            factor = 400 if self._has_project(has_project) else 500
            if has_project("FALLOUT_SHELTER"):
                rads = max(0.0, min(1.0, 0.15 + 0.85 * rads))
            else:
                rads = max(0.0, rads)
            season = continent.season_modifier() if date <= 0 else continent.season_modifier_date(date)
            return max(0.0, (land / factor) * 12 * season * rads)
        factor = self.boost_factor if self._has_project(has_project) else 1
        return self.base_production * factor

    def production(self, continent, rads: float, has_project: HasProject, land: float, improvements: int, date: int) -> float:
        """ResourceType.getProduction: output per 12 turns (one day) for `improvements` buildings."""
        base = self.base_production_value(continent, rads, has_project, land, date)
        if self.index == FOOD:
            return improvements * (1 + ((0.5 * (improvements - 1)) / (20 - 1))) * base
        cap_inverse = 1.0 / (self.cap - 1.0)
        return base * (1 + 0.5 * ((improvements - 1) * cap_inverse)) * improvements

    def input_amount(self, continent, rads: float, has_project: HasProject, land: float, improvements: int) -> float:
        """ResourceType.getInput: amount of EACH input resource consumed per 12 turns."""
        if not self.inputs:
            return 0.0
        cap_inverse = 1.0 / (self.cap - 1.0)
        base = self.base_production_value(continent, rads, has_project, land, -1)
        base = (base * (1.0 / self.base_production)) * self.base_input
        return base * (1 + 0.5 * ((improvements - 1.0) * cap_inverse)) * improvements

    @property
    def manufacturing_multiplier(self) -> float:
        return self.base_production / self.base_input


SPECS = {
    FOOD: ResourceSpec(FOOD, 400, 2, 0, 20, 1.25, "MASS_IRRIGATION", 0),
    COAL: ResourceSpec(COAL, 600, 12, 3, 10),
    OIL: ResourceSpec(OIL, 600, 12, 3, 10),
    URANIUM: ResourceSpec(URANIUM, 5000, 20, 3, 5, 2, "URANIUM_ENRICHMENT_PROGRAM", 0),
    LEAD: ResourceSpec(LEAD, 1500, 12, 3, 10),
    IRON: ResourceSpec(IRON, 1600, 12, 3, 10),
    BAUXITE: ResourceSpec(BAUXITE, 1600, 12, 3, 10),
    GASOLINE: ResourceSpec(GASOLINE, 4000, 32, 6, 5, 2, "EMERGENCY_GASOLINE_RESERVE", 3, (OIL,)),
    MUNITIONS: ResourceSpec(MUNITIONS, 3500, 32, 18, 5, 1.2, "ARMS_STOCKPILE", 6, (LEAD,)),
    STEEL: ResourceSpec(STEEL, 4000, 40, 9, 5, 1.36, "IRON_WORKS", 3, (IRON, COAL)),
    ALUMINUM: ResourceSpec(ALUMINUM, 2500, 40, 9, 5, 1.36, "BAUXITEWORKS", 3, (BAUXITE,)),
}
