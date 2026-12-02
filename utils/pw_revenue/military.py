"""Military unit upkeep.

Port of the upkeep data and MilitaryUnit.addUpkeep from
link.locutus.discord.apiv1.enums.MilitaryUnit (Locutus, AGPL-3.0, Copyright (c) xdnw
and contributors, https://github.com/xdnw/locutus). Translated from Java to Python
for the Evergreen MILCOM bot. See NOTICE and LICENSE.

Modification: Locutus also applies military-research upkeep reductions inside
addUpkeep. Its research wiring pairs the peace and war reductions the opposite way
round and applies the reduction with a sign that increases the expense, so that part
is NOT ported blindly: it is left out until it is checked against the in-game revenue
page (see RESEARCH_UPKEEP below). Base upkeep is identical to Locutus.
"""
from __future__ import annotations

from utils.pw_revenue import resources as R

# unit api field -> (peace upkeep as {resource index: amount}, war upkeep multiplier)
# Wartime upkeep = peacetime upkeep x multiplier, for every resource of the unit.
UNITS = {
    "soldiers": ({R.MONEY: 1.25, R.FOOD: 1 / 750.0}, 1.5),
    "tanks": ({R.MONEY: 50.0}, 1.5),
    "aircraft": ({R.MONEY: 750.0}, 1.3333333333333333333333333333333),
    "ships": ({R.MONEY: 3300.0}, 1.5151515151515151515151515151515),
    "missiles": ({R.MONEY: 21000.0}, 1.5),
    "nukes": ({R.MONEY: 35000.0}, 1.5),
    "spies": ({R.MONEY: 2400.0}, 1),
}

# Research-based upkeep reductions are not applied until verified against the game.
RESEARCH_UPKEEP = False


def unit_upkeep(unit: str, war: bool) -> dict:
    peace, multiplier = UNITS[unit]
    if war and multiplier != 1:
        return {rss: amount * multiplier for rss, amount in peace.items()}
    return dict(peace)


def add_upkeep(buffer: list, unit: str, amt: int, war: bool, factor: float) -> list:
    """MilitaryUnit.addUpkeep (base upkeep only): buffer[rss] += cost x amt x factor."""
    for rss, cost_per in unit_upkeep(unit, war).items():
        buffer[rss] += cost_per * amt * factor
    return buffer


def add_all_upkeep(buffer: list, units: dict, war: bool, factor: float) -> list:
    """Add upkeep for every unit in `units` ({'soldiers': 480000, ...}); `factor` is negative
    for an expense (PW.getRevenue passes -(upkeepFactor x turns / 12))."""
    for unit in UNITS:
        amt = int(units.get(unit, 0) or 0)
        if amt:
            add_upkeep(buffer, unit, amt, war, factor)
    return buffer
