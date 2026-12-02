"""Continents: available resources, seasons and the food/radiation modifier.

Port of link.locutus.discord.apiv1.enums.Continent (Locutus, AGPL-3.0,
Copyright (c) xdnw and contributors, https://github.com/xdnw/locutus).
Translated from Java to Python for the Evergreen MILCOM bot. See NOTICE and LICENSE.
"""
from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum

from utils.pw_revenue import resources as R


class Continent(Enum):
    # (north hemisphere?, resources available on the continent)
    NORTH_AMERICA = (True, (R.COAL, R.IRON, R.URANIUM, R.FOOD))
    SOUTH_AMERICA = (False, (R.OIL, R.BAUXITE, R.LEAD, R.FOOD))
    EUROPE = (True, (R.COAL, R.IRON, R.LEAD, R.FOOD))
    AFRICA = (False, (R.OIL, R.BAUXITE, R.URANIUM, R.FOOD))
    ASIA = (True, (R.OIL, R.IRON, R.URANIUM, R.FOOD))
    AUSTRALIA = (False, (R.COAL, R.BAUXITE, R.LEAD, R.FOOD))
    ANTARCTICA = (None, (R.COAL, R.OIL, R.URANIUM, R.FOOD))

    @property
    def north(self):
        return self.value[0]

    @property
    def resources(self) -> tuple:
        return self.value[1]

    def has_resource(self, resource_index: int) -> bool:
        return resource_index in self.resources

    @classmethod
    def parse_v3(cls, text: str) -> "Continent":
        """Continent from the API's value: either the acronym (NA) or the full name."""
        key = str(text).strip().upper()
        short = {"NA": cls.NORTH_AMERICA, "SA": cls.SOUTH_AMERICA, "EU": cls.EUROPE,
                 "AF": cls.AFRICA, "AS": cls.ASIA, "AU": cls.AUSTRALIA, "AN": cls.ANTARCTICA}
        if key in short:
            return short[key]
        key = key.replace(" ", "_")
        if key in cls.__members__:
            return cls[key]
        raise ValueError(f"No continent found for: {text}")

    def season_modifier_date(self, instant_ms: float) -> float:
        """Food season multiplier for the month of `instant_ms` (epoch milliseconds, UTC)."""
        month = datetime.fromtimestamp(instant_ms / 1000, tz=timezone.utc).month
        season = 1.0
        if month in (12, 1, 2):
            if self in (Continent.NORTH_AMERICA, Continent.EUROPE, Continent.ASIA):
                season = 0.8
            elif self is Continent.ANTARCTICA:
                season = 0.5
            else:
                season = 1.2
        elif month in (6, 7, 8):
            if self in (Continent.NORTH_AMERICA, Continent.EUROPE, Continent.ASIA):
                season = 1.2
            elif self is Continent.ANTARCTICA:
                season = 0.5
            else:
                season = 0.8
        return season

    def season_modifier(self) -> float:
        """Season multiplier right now."""
        return self.season_modifier_date(datetime.now(timezone.utc).timestamp() * 1000)


def food_ratio(continent: Continent, radiation_by_continent: dict) -> float:
    """Continent.getFoodRatio: season x (1 - (local + global) / 1000).

    `radiation_by_continent` maps Continent -> that continent's radiation index.
    Locutus averages the sum of all continents' radiation over 5 (not 7), kept as is.
    """
    global_rads = 0.0
    local = 0.0
    for c in Continent:
        rads = float(radiation_by_continent.get(c, 0.0))
        if c is continent:
            local = rads
        global_rads += rads
    global_rads /= 5
    modifier = continent.season_modifier()
    modifier *= (1 - (local + global_rads) / 1000.0)
    return modifier
