"""A city and its derived metrics: pollution, commerce, disease, crime, population.

Port of link.locutus.discord.apiv1.enums.city.JavaCity (Metrics.recalculate) and the
ICity helpers from Locutus (AGPL-3.0, Copyright (c) xdnw and contributors,
https://github.com/xdnw/locutus). Translated from Java to Python for the Evergreen
MILCOM bot; formulas are kept identical. See NOTICE and LICENSE.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from utils.pw_revenue import buildings as B
from utils.pw_revenue.resources import HasProject


def java_round(x: float) -> int:
    """Java's Math.round (round half up), not Python's banker's rounding."""
    return int(math.floor(x + 0.5))


@dataclass
class City:
    buildings: dict = field(default_factory=dict)   # api_field -> count
    infra: float = 0.0
    land: float = 0.0
    age_days: int = 1
    nuke_pollution: int = 0   # PW.City.getNukePollution(nuke_turn), computed by the caller

    def get(self, building: B.Building) -> int:
        return int(self.buildings.get(building.api_field, 0) or 0)

    @property
    def num_buildings(self) -> int:
        return sum(int(v or 0) for v in self.buildings.values())

    @property
    def powered_infra(self) -> int:
        """JavaCity.getPoweredInfra: infra the power plants can supply."""
        return sum(self.get(b) * b.power_infra_max for b in B.POWER_BUILDINGS)

    @property
    def free_infra(self) -> float:
        return self.infra - self.num_buildings * 50


@dataclass
class Metrics:
    pollution: int
    commerce: int
    disease: float
    crime: float
    population: int


def calc_metrics(city: City, has_project: HasProject) -> Metrics:
    """JavaCity.Metrics.recalculate."""
    pollution = int(city.nuke_pollution)
    for b in B.BUILDINGS:
        if b.pollution_base == 0 and b.pollution(lambda _p: False) == 0:
            continue
        amt = city.get(b)
        if amt == 0:
            continue
        pollution += amt * b.pollution(has_project)

    commerce = 0
    for b in B.COMMERCE_BUILDINGS:
        amt = city.get(b)
        if amt == 0:
            continue
        commerce += amt * b.commerce
    if has_project("SPECIALIZED_POLICE_TRAINING_PROGRAM"):
        commerce += 4
    if commerce > 100:
        if has_project("INTERNATIONAL_TRADE_CENTER"):
            commerce += 1
            if has_project("TELECOMMUNICATIONS_SATELLITE"):
                commerce += 2
                max_commerce = 125
            else:
                max_commerce = 115
        else:
            max_commerce = 100
        if commerce > max_commerce:
            commerce = max_commerce

    pollution = max(0, pollution)

    base_population = city.infra * 100

    hospitals = city.get(B.HOSPITAL)
    hospital_modifier = 0.0
    if hospitals > 0:
        hospital_pct = 3.5 if has_project("CLINICAL_RESEARCH_CENTER") else 2.5
        hospital_modifier = hospitals * hospital_pct

    police = city.get(B.POLICE_STATION)
    police_mod = 0.0
    if police > 0:
        police_pct = 3.5 if has_project("SPECIALIZED_POLICE_TRAINING_PROGRAM") else 2.5
        police_mod = police * police_pct

    pollution_modifier = pollution * 0.05
    sqr = lambda v: v * v
    disease = max(0.0, ((0.01 * sqr((city.infra * 100) / (city.land + 0.001)) - 25) * 0.01)
                  + (city.infra * 0.001) - hospital_modifier + pollution_modifier)
    disease_deaths = (disease * 0.01) * base_population

    crime = max(0.0, ((sqr(103 - commerce) + (city.infra * 100)) * 0.000009 - police_mod))
    crime_deaths = max((crime * 0.1) * base_population - 25, 0)

    age_bonus = 1 + math.log(max(1, city.age_days)) * 0.0666666666666666666666666666666
    population = java_round(max(10, (base_population - disease_deaths - crime_deaths) * age_bonus))

    return Metrics(pollution=pollution, commerce=commerce, disease=disease, crime=crime, population=population)
