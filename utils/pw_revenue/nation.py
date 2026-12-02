"""Nation-level modifiers: gross income, military upkeep factor, radiation, treasure bonus.

Port of DBNation.getGrossModifier, getMilitaryUpkeepFactor, getRads and
getTreasureBonusPct from link.locutus.discord.db.entities.DBNation (Locutus, AGPL-3.0,
Copyright (c) xdnw and contributors, https://github.com/xdnw/locutus). Translated from
Java to Python for the Evergreen MILCOM bot. See NOTICE and LICENSE.
"""
from __future__ import annotations

import math

from utils.pw_revenue.continent import Continent

# Locutus project name -> field on the Politics & War API v3 Nation object.
PROJECT_API_FIELDS = {
    "MASS_IRRIGATION": "mass_irrigation",
    "URANIUM_ENRICHMENT_PROGRAM": "uranium_enrichment_program",
    "EMERGENCY_GASOLINE_RESERVE": "emergency_gasoline_reserve",
    "ARMS_STOCKPILE": "arms_stockpile",
    "IRON_WORKS": "iron_works",
    "BAUXITEWORKS": "bauxite_works",
    "FALLOUT_SHELTER": "fallout_shelter",
    "GREEN_TECHNOLOGIES": "green_tech",
    "INTERNATIONAL_TRADE_CENTER": "international_trade_center",
    "TELECOMMUNICATIONS_SATELLITE": "telecommunications_satellite",
    "CLINICAL_RESEARCH_CENTER": "clinical_research_center",
    "SPECIALIZED_POLICE_TRAINING_PROGRAM": "specialized_police_training_program",
    "RECYCLING_INITIATIVE": "recycling_initiative",
    "GOVERNMENT_SUPPORT_AGENCY": "government_support_agency",
    "BUREAU_OF_DOMESTIC_AFFAIRS": "bureau_of_domestic_affairs",
}


def normalize_policy(value) -> str:
    return str(value or "").strip().upper().replace(" ", "_")


def gross_modifier(no_food: bool, open_markets: bool, gsa: bool, bda: bool) -> float:
    """DBNation.getGrossModifier(noFood, openMarkets, gsa, bda)."""
    modifier = 1.0
    if open_markets:
        modifier += 0.01
        if gsa:
            modifier += 0.005
        if bda:
            modifier += 0.0025
    if no_food:
        modifier -= 0.33
    return modifier


def military_upkeep_factor(domestic_policy: str, gsa: bool, bda: bool) -> float:
    """DBNation.getMilitaryUpkeepFactor."""
    factor = 1.0
    if normalize_policy(domestic_policy) == "IMPERIALISM":
        factor -= 0.05
        if gsa:
            factor -= 0.025
        if bda:
            factor -= 0.0125
    return factor


def rads_multiplier(continent: Continent, radiation_by_continent: dict) -> float:
    """DBNation.getRads: food-production multiplier from radiation (1 = none).

    radIndex = this continent's radiation + (sum over all continents) / 5, capped at 1000.
    """
    if not radiation_by_continent:
        return 1.0   # unknown radiation: assume none rather than zeroing food production
    local = float(radiation_by_continent.get(continent, 0.0))
    total = sum(float(v) for v in radiation_by_continent.values())
    rad_index = local + total / 5.0
    return 1 + (min(1000.0, rad_index) / -1000.0)


def treasure_bonus_pct(*, alliance_id: int, rank_id: int, vm_turns: int,
                       alliance_treasures: int, nation_treasure_bonuses: list) -> float:
    """DBNation.getTreasureBonusPct. rank_id: 0 none, 1 applicant, 2 member, 3 officer, 4 heir, 5 leader."""
    if not alliance_id or rank_id < 1 or vm_turns > 0:
        return 0.0
    base = 0.0 if alliance_treasures == 0 else math.sqrt(alliance_treasures * 4)
    return (base + sum(float(b) for b in nation_treasure_bonuses)) * 0.01
