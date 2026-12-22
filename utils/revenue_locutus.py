"""Revenue for /whois using the Locutus-derived engine in utils/pw_revenue.

compute_revenue_locutus(nation, session) fetches the extra data the engine needs from the
Politics & War API (full city improvements, continent, radiation, color bonuses, treasures,
trade prices) and returns the same dict shape the /whois Revenue button already reads.
Anything that cannot be fetched degrades to a stated assumption in result["notes"] instead
of silently guessing.

The calculation itself is a port of Locutus (https://github.com/xdnw/locutus, AGPL-3.0,
Copyright (c) xdnw and contributors); see NOTICE and LICENSE.
"""
from __future__ import annotations

import asyncio
import os
from typing import Optional

from utils.pw_revenue import resources as R
from utils.pw_revenue.compute import CITY_BUILDING_FIELDS, compute_nation_revenue
from utils.pw_revenue.continent import Continent
from utils.pw_revenue.nation import PROJECT_API_FIELDS

PW_API_URL = "https://api.politicsandwar.com/graphql"
REQUEST_TIMEOUT = 25

RANKS = {"NOALLIANCE": 0, "REMOVED": 0, "NONE": 0, "APPLICANT": 1, "MEMBER": 2, "OFFICER": 3, "HEIR": 4, "LEADER": 5}
BEIGE_TURN_BONUS = 85_000      # NationColor.BEIGE in Locutus (fixed); gray is 0

# Resources shown on the button, in display order.
DISPLAY_KEYS = ("food", "coal", "oil", "uranium", "lead", "iron", "bauxite", "gasoline", "munitions", "steel", "aluminum")
FALLBACK_PRICES = {
    "food": 125.0, "coal": 3100.0, "oil": 3800.0, "uranium": 24000.0, "lead": 3000.0, "iron": 3100.0,
    "bauxite": 3500.0, "gasoline": 4200.0, "munitions": 3200.0, "steel": 4800.0, "aluminum": 3600.0,
}

_PROJECT_FIELDS = " ".join(sorted(set(PROJECT_API_FIELDS.values())))
_CITY_FIELDS = " ".join(CITY_BUILDING_FIELDS)
NATION_QUERY = f"""
query($id: [Int]) {{
  nations(id: $id, first: 1) {{
    data {{
      id nation_name color continent alliance_id alliance_position domestic_policy vacation_mode_turns
      soldiers tanks aircraft ships missiles nukes spies
      {_PROJECT_FIELDS}
      cities {{ id date infrastructure land powered nuke_date {_CITY_FIELDS} }}
      offensive_wars {{ turns_left }}
      defensive_wars {{ turns_left }}
    }}
  }}
}}
"""
RADIATION_QUERY = "{ game_info { radiation { north_america south_america europe africa asia australia antarctica } } }"
COLORS_QUERY = "{ colors { color turn_bonus } }"
RESEARCH_QUERY = ("query($id: [Int]) { nations(id: $id, first: 1) { data { military_research { "
                  "ground_capacity ground_cost air_capacity air_cost naval_capacity naval_cost } } } }")
TREASURES_QUERY = "{ treasures { bonus nation { id alliance_id } } }"
PRICES_QUERY = ("{ tradeprices(first: 1) { data { food coal oil uranium iron bauxite lead gasoline "
                "munitions steel aluminum } } }")

_CONTINENT_BY_RADIATION_KEY = {
    "north_america": Continent.NORTH_AMERICA, "south_america": Continent.SOUTH_AMERICA, "europe": Continent.EUROPE,
    "africa": Continent.AFRICA, "asia": Continent.ASIA, "australia": Continent.AUSTRALIA,
    "antarctica": Continent.ANTARCTICA,
}


async def _post(session, query: str, variables: Optional[dict] = None) -> dict:
    url = f"{PW_API_URL}?api_key={os.environ['PNW_API_KEY']}"

    async def call():
        async with session.post(url, json={"query": query, "variables": variables or {}}) as resp:
            return await resp.json()

    payload = await asyncio.wait_for(call(), REQUEST_TIMEOUT)
    errors = payload.get("errors") or []
    if errors:
        raise RuntimeError(str(errors)[:300])
    return payload["data"]


def projects_of(raw_nation: dict) -> set:
    return {name for name, api_field in PROJECT_API_FIELDS.items() if raw_nation.get(api_field)}


def _is_active_war(war: dict) -> bool:
    return (war.get("turns_left") or 0) > 0


async def compute_revenue_locutus(nation: dict, session) -> dict:
    notes: list = []
    data = await _post(session, NATION_QUERY, {"id": [int(nation["id"])]})
    rows = data["nations"]["data"]
    if not rows:
        raise RuntimeError(f"nation {nation['id']} not found")
    raw = rows[0]

    # --- optional data: each failure becomes a visible assumption, never a silent guess
    radiation: dict = {}
    try:
        rad = (await _post(session, RADIATION_QUERY))["game_info"]["radiation"]
        radiation = {_CONTINENT_BY_RADIATION_KEY[k]: float(v or 0) for k, v in rad.items() if k in _CONTINENT_BY_RADIATION_KEY}
    except Exception as e:
        notes.append(f"radiation unavailable, assumed none ({str(e)[:60]})")

    color = str(raw.get("color") or "gray").lower()
    color_turn_bonus = 0.0
    if color == "beige":
        color_turn_bonus = BEIGE_TURN_BONUS
    elif color != "gray":
        try:
            colors = (await _post(session, COLORS_QUERY))["colors"]
            bonus = {str(c["color"]).lower(): float(c["turn_bonus"] or 0) for c in colors}
            if color in bonus:
                color_turn_bonus = bonus[color]
            else:
                notes.append(f"color bonus for {color} not found, trade bonus left out")
        except Exception as e:
            notes.append(f"color bonuses unavailable, trade bonus left out ({str(e)[:60]})")

    alliance_id = int(raw.get("alliance_id") or 0)
    alliance_treasures, nation_bonuses = 0, []
    if alliance_id:
        try:
            for t in (await _post(session, TREASURES_QUERY))["treasures"]:
                holder = t.get("nation") or {}
                if int(holder.get("alliance_id") or 0) == alliance_id:
                    alliance_treasures += 1
                if int(holder.get("id") or 0) == int(raw["id"]):
                    nation_bonuses.append(float(t.get("bonus") or 0))
        except Exception as e:
            notes.append(f"treasure data unavailable, treasure bonus left out ({str(e)[:60]})")

    # Military research levels: Locutus uses them in the unit upkeep.
    research: dict = {}
    try:
        research = (await _post(session, RESEARCH_QUERY, {"id": [int(raw["id"])]}))["nations"]["data"][0].get(
            "military_research") or {}
    except Exception as e:
        notes.append(f"military research unavailable, research upkeep left out ({str(e)[:60]})")

    wars = (raw.get("offensive_wars") or []) + (raw.get("defensive_wars") or [])
    at_war = any(_is_active_war(w) for w in wars)

    result = compute_nation_revenue({
        "continent": raw.get("continent") or "NA",
        "domestic_policy": raw.get("domestic_policy"),
        "color_turn_bonus": color_turn_bonus,
        "projects": projects_of(raw),
        "cities": raw.get("cities") or [],
        "units": {u: raw.get(u) or 0 for u in ("soldiers", "tanks", "aircraft", "ships", "missiles", "nukes", "spies")},
        "at_war": at_war,
        "radiation": radiation,
        "alliance_id": alliance_id,
        "rank_id": RANKS.get(str(raw.get("alliance_position") or "").upper(), 0),
        "vm_turns": int(raw.get("vacation_mode_turns") or 0),
        "alliance_treasures": alliance_treasures,
        "nation_treasure_bonuses": nation_bonuses,
        "research": research,
    })

    prices = dict(FALLBACK_PRICES)
    try:
        rows = (await _post(session, PRICES_QUERY))["tradeprices"]["data"]
        for key, value in (rows[0] if rows else {}).items():
            if key in prices and value:
                prices[key] = float(value)
    except Exception as e:
        notes.append(f"live prices unavailable, default prices used ({str(e)[:60]})")

    idx = {name: i for i, name in enumerate(R.NAMES)}
    production = {k: result.produced[idx[k]] for k in DISPLAY_KEYS}
    net = {k: result.total[idx[k]] for k in DISPLAY_KEYS}
    consumption = {k: max(0.0, production[k] - net[k]) if net[k] <= production[k] else 0.0 for k in DISPLAY_KEYS}
    net_money = result.total[R.MONEY]
    converted = net_money + sum(net[k] * prices.get(k, 0.0) for k in DISPLAY_KEYS)

    st = result.stats
    if st:
        notes.insert(0, (
            f"{st['cities']} cities, population {st['population']:,}, avg commerce {st['avg_commerce']:.0f}, "
            f"crime {st['avg_crime']:.1f}%, disease {st['avg_disease']:.1f}%, pollution {st['avg_pollution']:.0f}, "
            f"infra {st['avg_infra']:,.0f}, land {st['avg_land']:,.0f}, powered {st['powered']}/{st['cities']}, "
            f"income modifier x{result.gross_modifier + result.treasure_bonus_pct:.4f}"))
    return {
        "production": production,
        "consumption": consumption,
        "net": net,
        "gross_money": result.income,
        "building_upkeep": result.cities[R.MONEY] - result.income,
        "military_money": result.military[R.MONEY],
        "trade_bonus": result.trade_bonus,
        "net_money": net_money,
        "converted_total": converted,
        "at_war": at_war,
        "gross_modifier": result.gross_modifier,
        "treasure_bonus_pct": result.treasure_bonus_pct,
        "rads": result.rads,
        "engine": "locutus",
        "stats": st,
        "notes": notes,
    }
