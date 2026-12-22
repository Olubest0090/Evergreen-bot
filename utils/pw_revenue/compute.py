"""Assemble a nation's daily revenue from API-shaped data.

Port of the flow in DBNation.getRevenue / PW.getRevenue (Locutus, AGPL-3.0,
Copyright (c) xdnw and contributors, https://github.com/xdnw/locutus). Translated from
Java to Python for the Evergreen MILCOM bot. See NOTICE and LICENSE.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from utils.pw_revenue import military, nation
from utils.pw_revenue import resources as R
from utils.pw_revenue.city import City, calc_metrics
from utils.pw_revenue.continent import Continent
from utils.pw_revenue.profit import city_profit, new_buffer, nuke_pollution

TURN_MS = 2 * 60 * 60 * 1000   # one game turn = 2 hours

# The 27 improvement counts on the API's City object (same names the bot already queries).
CITY_BUILDING_FIELDS = (
    "coalpower", "oilpower", "nuclearpower", "windpower", "coalmine", "oilwell", "bauxitemine", "ironmine",
    "leadmine", "uramine", "farm", "gasrefinery", "steelmill", "aluminumrefinery", "munitionsfactory",
    "subway", "mall", "stadium", "bank", "supermarket", "policestation", "hospital", "recyclingcenter",
    "barracks", "factory", "hangar", "drydock",
)


def turn_of(epoch_ms: float) -> int:
    return int(epoch_ms // TURN_MS)


def parse_epoch_ms(value) -> Optional[float]:
    """API timestamp ('2026-11-28 12:00:00' or ISO) -> epoch milliseconds, or None."""
    if not value:
        return None
    text = str(value).strip().replace(" ", "T").replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp() * 1000


def city_from_api(raw: dict, now_ms: float) -> tuple:
    """Build (City, powered_flag) from a P&W API v3 City object."""
    created = parse_epoch_ms(raw.get("date"))
    age_days = max(1, int((now_ms - created) // 86_400_000)) if created else 1
    nuked = parse_epoch_ms(raw.get("nuke_date"))
    # The API fills never-nuked cities with junk dates (years 2122-2130, or -0001). A nuke can only
    # have landed in the past, so a date later than now means "never nuked".
    if nuked is not None and nuked > now_ms:
        nuked = None
    nuke_pol = nuke_pollution(turn_of(now_ms), turn_of(nuked)) if nuked else 0
    buildings = {k: int(raw.get(k) or 0) for k in CITY_BUILDING_FIELDS}
    city = City(buildings=buildings, infra=float(raw.get("infrastructure") or 0),
                land=float(raw.get("land") or 0), age_days=age_days, nuke_pollution=nuke_pol)
    powered = raw.get("powered")
    return city, (None if powered is None else bool(powered))


@dataclass
class RevenueResult:
    total: list                       # daily resources after everything (money slot included)
    cities: list                      # city profit only
    military: list                    # military upkeep only (negative = expense)
    trade_bonus: float                # money from the color bonus
    gross_modifier: float
    treasure_bonus_pct: float
    rads: float
    num_cities: int
    income: float = 0.0               # citizen tax income (before any upkeep)
    produced: list = field(default_factory=list)   # gross output of resource buildings
    stats: dict = field(default_factory=dict)      # city summary for the "details" line
    notes: list = field(default_factory=list)


def compute_nation_revenue(data: dict, *, now_ms: Optional[float] = None, turns: int = 12) -> RevenueResult:
    """`data` keys (all from the P&W API):
    continent, domestic_policy, color, color_turn_bonus (money per turn for that color),
    projects (set of Locutus project names the nation has), cities (list of raw API city dicts),
    units (soldiers/tanks/aircraft/ships/missiles/nukes/spies), at_war (bool),
    radiation (Continent -> index), alliance_id, rank_id, vm_turns,
    alliance_treasures (int), nation_treasure_bonuses (list)."""
    now_ms = now_ms if now_ms is not None else datetime.now(timezone.utc).timestamp() * 1000
    projects = set(data.get("projects") or ())
    has_project = projects.__contains__
    continent = data["continent"] if isinstance(data["continent"], Continent) else Continent.parse_v3(data["continent"])
    policy = data.get("domestic_policy")
    gsa, bda = has_project("GOVERNMENT_SUPPORT_AGENCY"), has_project("BUREAU_OF_DOMESTIC_AFFAIRS")

    gross = nation.gross_modifier(False, nation.normalize_policy(policy) == "OPEN_MARKETS", gsa, bda)
    treasure = nation.treasure_bonus_pct(
        alliance_id=int(data.get("alliance_id") or 0), rank_id=int(data.get("rank_id") or 0),
        vm_turns=int(data.get("vm_turns") or 0), alliance_treasures=int(data.get("alliance_treasures") or 0),
        nation_treasure_bonuses=list(data.get("nation_treasure_bonuses") or ()))
    rads = nation.rads_multiplier(continent, data.get("radiation") or {})

    cities = [city_from_api(c, now_ms) for c in data.get("cities") or ()]
    num_cities = len(cities)

    # PW.getRevenue with cities, military upkeep, trade bonus and new-nation bonus all on.
    city_buf = new_buffer()
    details = {"income": 0.0, "produced": new_buffer()}
    for city, powered in cities:
        city_buf = city_profit(continent, rads, -1, has_project, city_buf, num_cities,
                               gross + treasure, False, 12, city, powered, details)

    trade = float(data.get("color_turn_bonus") or 0) * turns * (gross + treasure)

    stats = {}
    if cities:
        all_metrics = [calc_metrics(c, has_project) for c, _ in cities]
        n = len(cities)
        stats = {
            "cities": n,
            "population": sum(m.population for m in all_metrics),
            "avg_commerce": sum(m.commerce for m in all_metrics) / n,
            "avg_crime": sum(m.crime for m in all_metrics) / n,
            "avg_disease": sum(m.disease for m in all_metrics) / n,
            "avg_pollution": sum(m.pollution for m in all_metrics) / n,
            "avg_infra": sum(c.infra for c, _ in cities) / n,
            "avg_land": sum(c.land for c, _ in cities) / n,
            "avg_age_days": sum(c.age_days for c, _ in cities) / n,
            "powered": sum(1 for c, p in cities if (p is not False) and c.powered_infra >= c.infra),
        }

    mil_buf = new_buffer()
    factor = nation.military_upkeep_factor(policy, gsa, bda) * turns / 12
    military.add_all_upkeep(mil_buf, data.get("units") or {}, bool(data.get("at_war")), -factor)
    military.add_research_upkeep(mil_buf, data.get("units") or {}, bool(data.get("at_war")),
                                 data.get("research") or {})

    total = [c + m for c, m in zip(city_buf, mil_buf)]
    total[R.MONEY] += trade
    return RevenueResult(total=total, cities=city_buf, military=mil_buf, trade_bonus=trade,
                         gross_modifier=gross, treasure_bonus_pct=treasure, rads=rads, num_cities=num_cities,
                         income=details["income"], produced=details["produced"], stats=stats)
