"""Per-city profit and whole-nation revenue.

Port of PW.City.profit, PW.City.getNukePollution and PW.getRevenue from
link.locutus.discord.util.PW (Locutus, AGPL-3.0, Copyright (c) xdnw and contributors,
https://github.com/xdnw/locutus). Translated from Java to Python for the Evergreen
MILCOM bot; formulas are kept identical. See NOTICE and LICENSE.

All amounts are per `turns` (12 turns = 1 game day) and live in a 13-slot list indexed
by utils.pw_revenue.resources (MONEY, CREDITS, FOOD, COAL, ...).
"""
from __future__ import annotations

import math
from typing import Callable, Optional

from utils.pw_revenue import buildings as B
from utils.pw_revenue import resources as R
from utils.pw_revenue.city import City, calc_metrics
from utils.pw_revenue.resources import HasProject

NUKE_TURN_MAX = 11 * 12
NUKE_POLLUTION_MAX = 400


def nuke_pollution(current_turn: int, nuke_turn: int) -> int:
    """PW.City.getNukePollution: leftover pollution from a nuke, fading over 132 turns."""
    pollution = 0
    turns = current_turn - nuke_turn
    if turns < NUKE_TURN_MAX:
        value = (NUKE_TURN_MAX - turns) * NUKE_POLLUTION_MAX / NUKE_TURN_MAX
        if value > 0:
            pollution += int(value)
    return pollution


def new_buffer() -> list:
    return [0.0] * R.NUM_RESOURCES


def city_profit(continent, rads: float, date: int, has_project: HasProject, buffer: Optional[list],
                num_cities: int, gross_modifier: float, force_unpowered: bool, turns: int,
                city: City, powered: Optional[bool] = None, details: Optional[dict] = None) -> list:
    """PW.City.profit. `powered` is the API's own flag for the city (None = unknown).

    `details` (optional) collects extra breakdowns without changing the result:
    details["income"] += citizen tax income, details["produced"][rss] += gross building output."""
    if buffer is None:
        buffer = new_buffer()

    if force_unpowered:
        is_powered = False
    else:
        is_powered = True
        if powered is not None:
            is_powered = powered
        if is_powered and city.powered_infra < city.infra:
            is_powered = False

    unpowered_infra = int(math.ceil(city.infra))
    for building in B.BUILDINGS:
        amt = city.get(building)
        if amt == 0:
            continue
        if not is_powered:
            if (building.kind in (B.COMMERCE, B.MILITARY)
                    or (building.is_resource_building and R.SPECS[building.resource].inputs)):
                continue
        buffer = building.profit(continent, rads, date, has_project, city.land, buffer, turns, amt,
                                 details.get("produced") if details is not None else None)
        if building.kind == B.POWER:
            for _ in range(amt):
                if unpowered_infra > 0:
                    buffer = building.power_consumption(unpowered_infra, buffer, turns)
                    unpowered_infra = unpowered_infra - building.power_infra_max

    metrics = calc_metrics(city, has_project)
    commerce = metrics.commerce
    new_player_bonus = 1 + max(1 - (num_cities - 1) * 0.05, 0)
    income = (((commerce * 0.02) * 0.725) + 0.725) * metrics.population * new_player_bonus * gross_modifier
    buffer[R.MONEY] += income * turns / 12
    if details is not None:
        details["income"] = details.get("income", 0.0) + income * turns / 12

    base_population = city.infra * 100
    food = ((base_population ** 2) / 125_000_000
            + ((base_population) * (1 + math.log(city.age_days) / 15.0) - base_population) / 850)
    buffer[R.FOOD] -= food * turns / 12.0
    return buffer


def nation_revenue(*, continent, rads: float, has_project: HasProject, cities: list, num_cities: int,
                   gross_modifier: float, turns: int = 12, date: int = -1, trade_bonus: float = 0.0,
                   color_turn_bonus: float = 0.0, military_upkeep: Optional[Callable[[list, float], None]] = None,
                   military_upkeep_factor: float = 1.0, bonus: bool = True, no_power: bool = False,
                   treasure_bonus: float = 0.0) -> list:
    """PW.getRevenue.

    cities: list of (City, powered_flag) pairs.
    color_turn_bonus: NationColor.getTurnBonus() for the nation's color (money per turn).
    military_upkeep(buffer, factor): adds (negative) unit upkeep into buffer, scaled by `factor`
        (= military_upkeep_factor * turns / 12), as MilitaryUnit.addUpkeep does.
    """
    buffer = new_buffer()
    gross = gross_modifier + treasure_bonus
    for city, powered in cities:
        n = num_cities if bonus else 21
        buffer = city_profit(continent, rads, date, has_project, buffer, n, gross, no_power, 12, city, powered)
    if trade_bonus:
        buffer[R.MONEY] += color_turn_bonus * turns * gross
    if military_upkeep is not None:
        factor = military_upkeep_factor * turns / 12
        military_upkeep(buffer, -factor)
    return buffer
