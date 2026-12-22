"""Military unit upkeep.

Port of the upkeep data and MilitaryUnit.addUpkeep from
link.locutus.discord.apiv1.enums.MilitaryUnit (Locutus, AGPL-3.0, Copyright (c) xdnw
and contributors, https://github.com/xdnw/locutus). Translated from Java to Python
for the Evergreen MILCOM bot. See NOTICE and LICENSE.

Modification: Locutus also applies military-research upkeep changes inside addUpkeep.
They are ported here exactly as Locutus applies them today so that the numbers match
Locutus (see add_research_upkeep and RESEARCH_UPKEEP below). Base upkeep is identical.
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

# Locutus' research upkeep, ported exactly as it behaves today so the numbers match Locutus.
# It looks like a Locutus quirk rather than the in-game rule, so know what it does:
#   * the LEVEL comes from the unit's efficiency research (ground_cost / air_cost / naval_cost),
#   * the AMOUNT comes from the matching capacity-research table, with the war and peace
#     columns swapped,
#   * and it is taken off a buffer that already holds a negative expense, so it ADDS upkeep.
# Set RESEARCH_UPKEEP = False to leave it out (base upkeep only).
RESEARCH_UPKEEP = True

# unit -> (level key in the nation's military_research, amount per level per unit at war, at peace)
RESEARCH_UPKEEP_TABLE = {
    "soldiers": ("ground_cost", 0.04, 0.06),
    "tanks": ("ground_cost", 2.0, 3.0),
    "aircraft": ("air_cost", 30.0, 20.0),
    "ships": ("naval_cost", 60.0, 100.0),
}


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


def add_research_upkeep(buffer: list, units: dict, war: bool, research: dict) -> list:
    """Locutus' research upkeep (MilitaryUnit.addUpkeep + Research), money only.

    `research` is the nation's API military_research, e.g. {"naval_cost": 1, "air_capacity": 10}.
    Like Locutus it is not scaled by the upkeep factor or the number of turns."""
    if not RESEARCH_UPKEEP:
        return buffer
    for unit, (level_key, at_war, at_peace) in RESEARCH_UPKEEP_TABLE.items():
        amt = int(units.get(unit, 0) or 0)
        level = int(research.get(level_key, 0) or 0)
        if amt and level:
            buffer[R.MONEY] -= (at_war if war else at_peace) * level * amt
    return buffer
