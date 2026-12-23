"""Cities and Wars tabs for /whois.

Pure helpers: fetch the extra data a tab needs and build its embed (Cities, Wars, Military). The buttons live in
cogs/link.py (WhoisView); this module never touches Discord interactions, so it is easy to test.

Why a separate fetch: the nation that /whois already loads has no barracks/factory per city and
no resistance / control fields on its wars. These tabs ask the P&W API for exactly what they show,
when the tab is opened, so utils/pw_api.py (shared by every other feature) is not changed.

Fields the live API may reject (names change over time) are dropped and the query is retried, so
one renamed field never breaks the tab; the row just shows less.
"""
from __future__ import annotations

import re

import discord

from utils import embeds

CITIES_PER_PAGE = 30
MAX_DEFENSIVE_SLOTS = 3
NATION_URL = "https://politicsandwar.com/nation/id={}"
WAR_URL = "https://politicsandwar.com/nation/war/timeline/war={}"
EMBED_COLOR = 0x2E7D32

_BAD_FIELD_RE = re.compile(r'Cannot query field \\?"(\w+)\\?" on type')

CITY_REQUIRED = ("id", "name", "infrastructure")
CITY_OPTIONAL = ("date", "land", "powered", "barracks", "factory", "hangar", "drydock")
WAR_OPTIONAL = (
    "war_type", "att_resistance", "def_resistance",
    "ground_control", "air_superiority", "naval_blockade", "acronym",
)

# Military tab: unit, API field, building, units per building, max buildings per city, research key,
# units added per research level. Numbers checked against the PoliticsAndWarBot Military tab for a
# 32-city nation (max 480,000 soldiers / 40,000 tanks / 2,550 aircraft / 485 ships).
MILITARY_UNITS = (
    ("Soldiers", "soldiers", "barracks", 3000, 5, "ground_capacity", 3000),
    ("Tanks", "tanks", "factory", 250, 5, "ground_capacity", 250),
    ("Aircraft", "aircraft", "hangar", 15, 5, "air_capacity", 15),
    ("Ships", "ships", "drydock", 5, 3, "naval_capacity", 5),
)
MILITARY_CITY_OPTIONAL = ("powered", "barracks", "factory", "hangar", "drydock")
MILITARY_RESEARCH_KEYS = ("ground_capacity", "air_capacity", "naval_capacity")
MILITARY_OPTIONAL = set(MILITARY_CITY_OPTIONAL) | set(MILITARY_RESEARCH_KEYS) | {"military_research"}


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

async def _query_dropping(pw_client, build_query, optional: set, variables: dict, required=()):
    """Run a query; if the API rejects an optional field, drop it and retry."""
    dropped: set = set()
    for _ in range(len(optional) + 1):
        try:
            return await pw_client._query(build_query(dropped), variables), dropped
        except Exception as exc:
            match = _BAD_FIELD_RE.search(str(exc))
            bad = match.group(1) if match else None
            if not bad or bad in required or bad not in optional or bad in dropped:
                raise
            dropped.add(bad)
    raise RuntimeError("Could not build a valid query")


async def fetch_cities(pw_client, nation_id: int) -> list[dict]:
    """Every city of a nation with infra, land, power and military buildings."""
    def build(dropped):
        fields = list(CITY_REQUIRED) + [f for f in CITY_OPTIONAL if f not in dropped]
        return (
            "query($id: [Int]) { nations(id: $id, first: 1) { data { id cities { "
            + " ".join(fields) + " } } } }"
        )

    data, _ = await _query_dropping(
        pw_client, build, set(CITY_OPTIONAL), {"id": [int(nation_id)]}, CITY_REQUIRED
    )
    nations = (data.get("nations") or {}).get("data") or []
    cities = (nations[0].get("cities") or []) if nations else []
    return sorted(cities, key=lambda c: (str(c.get("date") or ""), _to_int(c.get("id"))))


async def fetch_wars(pw_client, nation_id: int) -> dict:
    """The nation's current wars with resistance and who holds ground / air / blockade.

    Returns {"offensive": [...], "defensive": [...]}, active wars only (turns left > 0).
    """
    def build(dropped):
        war = [f for f in ("id", "turns_left", "att_id", "def_id") ]
        war += [f for f in ("war_type", "att_resistance", "def_resistance", "ground_control",
                            "air_superiority", "naval_blockade") if f not in dropped]
        alliance = "alliance { name }" if "acronym" in dropped else "alliance { name acronym }"
        side = f"{{ id nation_name {alliance} }}"
        body = " ".join(war)
        return (
            "query($id: [Int]) { nations(id: $id, first: 1) { data { id "
            f"offensive_wars {{ {body} defender {side} }} "
            f"defensive_wars {{ {body} attacker {side} }} "
            "} } }"
        )

    data, _ = await _query_dropping(
        pw_client, build, set(WAR_OPTIONAL), {"id": [int(nation_id)]},
        required=("id", "turns_left", "att_id", "def_id"),
    )
    nations = (data.get("nations") or {}).get("data") or []
    nation = nations[0] if nations else {}
    return {
        "offensive": [w for w in (nation.get("offensive_wars") or []) if _active(w)],
        "defensive": [w for w in (nation.get("defensive_wars") or []) if _active(w)],
    }


async def fetch_military(pw_client, nation_id: int) -> dict:
    """Units, research levels and each city's military buildings for the Military tab.

    Returns {"units": {...}, "research": {...}, "cities": [...]}. Research is {} if the API will not give it.
    """
    def build(dropped):
        city = ["id"] + [f for f in MILITARY_CITY_OPTIONAL if f not in dropped]
        research = [f for f in MILITARY_RESEARCH_KEYS if f not in dropped]
        research_block = (
            "military_research { " + " ".join(research) + " } "
            if research and "military_research" not in dropped else ""
        )
        return (
            "query($id: [Int]) { nations(id: $id, first: 1) { data { id soldiers tanks aircraft ships "
            "missiles nukes spies " + research_block + "cities { " + " ".join(city) + " } } } }"
        )

    data, _ = await _query_dropping(
        pw_client, build, set(MILITARY_OPTIONAL), {"id": [int(nation_id)]}, required=("id",)
    )
    nations = (data.get("nations") or {}).get("data") or []
    nation = nations[0] if nations else {}
    return {
        "units": {k: _to_int(nation.get(k)) for k in
                  ("soldiers", "tanks", "aircraft", "ships", "missiles", "nukes", "spies")},
        "research": {k: _to_int(v) for k, v in (nation.get("military_research") or {}).items()},
        "cities": nation.get("cities") or [],
    }


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _to_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _to_float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _active(war: dict) -> bool:
    return _to_int(war.get("turns_left")) > 0


def count_active_wars(nation: dict) -> int:
    """Active wars on the nation /whois already loaded (for the 'Wars (3)' button label)."""
    return sum(
        1
        for key in ("offensive_wars", "defensive_wars")
        for war in (nation.get(key) or [])
        if _active(war)
    )


def war_slots(nation: dict) -> tuple[int, int]:
    """(max offensive, max defensive) slots, same rule as the /whois overview."""
    if nation.get("advanced_pirate_economy"):
        return 7, MAX_DEFENSIVE_SLOTS
    if nation.get("pirate_economy"):
        return 6, MAX_DEFENSIVE_SLOTS
    return 5, MAX_DEFENSIVE_SLOTS


def page_count(cities: list) -> int:
    return max(1, -(-len(cities) // CITIES_PER_PAGE))


def _footer(nation: dict, extra: str = "") -> str:
    text = f"Nation ID {nation.get('id')}"
    if extra:
        text += f" · {extra}"
    return f"{text} · {embeds.FOOTER_TEXT}"


def _title(nation: dict, suffix: str) -> str:
    return f"{nation.get('nation_name', 'Unknown')} · {suffix}"


# ---------------------------------------------------------------------------
# Cities tab
# ---------------------------------------------------------------------------

def city_summary(cities: list) -> dict:
    infra = [_to_float(c.get("infrastructure")) for c in cities]
    return {
        "count": len(cities),
        "avg_infra": (sum(infra) / len(infra)) if infra else 0.0,
        "max_infra": max(infra) if infra else 0.0,
        "unpowered": sum(1 for c in cities if c.get("powered") is False),
    }


def _building(city: dict, key: str) -> str:
    value = city.get(key)
    return "?" if value is None else str(_to_int(value))


def format_cities_table(cities: list, page: int = 0) -> str:
    """The monospace table for one page, two lines per city."""
    page = max(0, min(page, page_count(cities) - 1))
    start = page * CITIES_PER_PAGE
    lines = [
        f"{'#':>2} {'City':<15} {'Infra':>6} {'Land':>6}",
        "⚡ B/F/H/D",
    ]
    for offset, city in enumerate(cities[start:start + CITIES_PER_PAGE], start=1):
        name = str(city.get("name") or "?").replace("`", "'")[:15]
        lines.append(
            f"{start + offset:>2} {name:<15} "
            f"{_to_float(city.get('infrastructure')):>6,.0f} {_to_float(city.get('land')):>6,.0f}"
        )
        mark = {True: "✓", False: "✗"}.get(city.get("powered"), "?")
        lines.append(
            f"{mark} {_building(city, 'barracks')}/{_building(city, 'factory')}/"
            f"{_building(city, 'hangar')}/{_building(city, 'drydock')}"
        )
    return "\n".join(lines)


def build_cities_embed(nation: dict, cities: list, page: int = 0):
    embed = discord.Embed(
        title=_title(nation, "Cities"),
        url=NATION_URL.format(nation.get("id")),
        color=EMBED_COLOR,
    )
    pages = page_count(cities)
    page = max(0, min(page, pages - 1))
    if not cities:
        embed.description = "No cities found."
    else:
        embed.description = "```\n" + format_cities_table(cities, page) + "\n```"
        summary = city_summary(cities)
        embed.add_field(name="Cities", value=str(summary["count"]), inline=False)
        embed.add_field(
            name="Avg. infra",
            value=f"{summary['avg_infra']:,.0f} (max {summary['max_infra']:,.0f})",
            inline=False,
        )
        embed.add_field(name="Unpowered", value=str(summary["unpowered"]), inline=False)
    embed.set_footer(text=_footer(nation, f"Page {page + 1}/{pages}" if pages > 1 else ""))
    return embed


# ---------------------------------------------------------------------------
# Wars tab
# ---------------------------------------------------------------------------

def _war_type(value) -> str:
    return str(value).replace("_", " ").title() if value else "War"


def _control_tags(war: dict, nation_id) -> str:
    """GC / AS / NB tags: ✅ held by this nation, ❌ held by the enemy, left out if nobody holds it."""
    tags = []
    for label, key in (("GC", "ground_control"), ("AS", "air_superiority"), ("NB", "naval_blockade")):
        holder = war.get(key)
        if holder in (None, "", 0, "0"):
            continue
        tags.append(f"{label}{'✅' if str(holder) == str(nation_id) else '❌'}")
    return " ".join(tags)


def _war_lines(war: dict, nation_id, offensive: bool) -> str:
    enemy = (war.get("defender") if offensive else war.get("attacker")) or {}
    alliance = enemy.get("alliance") or {}
    tag = alliance.get("acronym") or alliance.get("name")
    enemy_name = str(enemy.get("nation_name") or "Unknown").replace("[", "(").replace("]", ")")
    enemy_text = f"[{enemy_name}]({NATION_URL.format(enemy.get('id'))})"
    if tag:
        enemy_text += f" ({tag})"
    own_key, their_key = ("att_resistance", "def_resistance") if offensive else ("def_resistance", "att_resistance")
    detail = [_war_type(war.get("war_type")), f"{_to_int(war.get('turns_left'))} turns left"]
    if war.get(own_key) is not None and war.get(their_key) is not None:
        detail.append(f"resistance {_to_int(war[own_key])} vs {_to_int(war[their_key])}")
    controls = _control_tags(war, nation_id)
    if controls:
        detail.append(controls)
    return (
        f"[#{war.get('id')}]({WAR_URL.format(war.get('id'))}) vs {enemy_text}\n"
        f"└ " + " · ".join(detail)
    )


def build_wars_embed(nation: dict, wars: dict):
    max_off, max_def = war_slots(nation)
    nation_id = nation.get("id")
    off, dfn = wars.get("offensive") or [], wars.get("defensive") or []

    def section(title, items, offensive):
        body = "\n".join(_war_lines(w, nation_id, offensive) for w in items) if items else "*None*"
        return f"{title}\n{body}"

    embed = discord.Embed(
        title=_title(nation, "Wars"),
        url=NATION_URL.format(nation_id),
        color=EMBED_COLOR,
    )
    embed.description = (
        section(f"⚔️ **Offensive ({len(off)}/{max_off})**", off, True)
        + "\n\n"
        + section(f"🛡️ **Defensive ({len(dfn)}/{max_def})**", dfn, False)
    )[:4000]
    embed.add_field(
        name="Legend",
        value="GC ground control · AS air superiority · NB blockade · "
              "✅ held by this nation · ❌ held by the enemy",
        inline=False,
    )
    embed.set_footer(text=_footer(nation))
    return embed


# ---------------------------------------------------------------------------
# Military tab
# ---------------------------------------------------------------------------

def military_rows(data: dict) -> list[dict]:
    """One row per unit: count, cap (buildings in POWERED cities + research), max (every city at
    5/5/5/3 + research) and percent of max."""
    cities = data.get("cities") or []
    research = data.get("research") or {}
    units = data.get("units") or {}
    rows = []
    for label, unit, building, per_building, max_per_city, research_key, per_level in MILITARY_UNITS:
        level = _to_int(research.get(research_key))
        bonus = level * per_level
        powered_buildings = sum(
            _to_int(c.get(building)) for c in cities if c.get("powered") is not False
        )
        cap = powered_buildings * per_building + bonus
        maximum = len(cities) * max_per_city * per_building + bonus
        count = _to_int(units.get(unit))
        rows.append({
            "label": label, "count": count, "cap": cap, "max": maximum,
            "pct": (round(100 * count / maximum) if maximum else None),
        })
    return rows


def format_military_table(rows: list[dict]) -> str:
    """Two lines per unit so no row wraps on a phone."""
    lines = [f"{'Unit':<9}{'Count':>8}{'Cap':>10}", f"{'':<9}{'Max':>8}{'%':>10}"]
    for r in rows:
        pct = "-" if r["pct"] is None else f"{r['pct']}%"
        lines.append(f"{r['label']:<9}{r['count']:>8,}{r['cap']:>10,}")
        lines.append(f"{'':<9}{r['max']:>8,}{pct:>10}")
    return "\n".join(lines)


def military_build(cities: list) -> dict:
    """Average military buildings per city and the MMR[Build] string (rounded averages, max 5553)."""
    n = len(cities)
    if not n:
        return {"avg": (0.0, 0.0, 0.0, 0.0), "mmr": "0000"}
    avg = tuple(sum(_to_int(c.get(b)) for c in cities) / n
                for b in ("barracks", "factory", "hangar", "drydock"))
    return {"avg": avg, "mmr": "".join(str(int(a + 0.5)) for a in avg)}


def build_military_embed(nation: dict, data: dict):
    rows = military_rows(data)
    build = military_build(data.get("cities") or [])
    units = data.get("units") or {}
    research = data.get("research") or {}
    embed = discord.Embed(
        title=_title(nation, "Military"),
        url=NATION_URL.format(nation.get("id")),
        color=EMBED_COLOR,
    )
    embed.description = (
        "```\n" + format_military_table(rows) + "\n```\n"
        "*Cap = buildings in powered cities + research. "
        "Max = every city at 5/5/5/3 + research.*"
    )
    b, f, h, d = build["avg"]
    embed.add_field(
        name="Build (per city)",
        value=f"`{b:.1f}/{f:.1f}/{h:.1f}/{d:.1f}` barracks/factory/hangar/drydock\n"
              f"MMR[Build] `{build['mmr']}`",
        inline=False,
    )
    embed.add_field(name="Missiles", value=f"{units.get('missiles', 0):,}", inline=True)
    embed.add_field(name="Nukes", value=f"{units.get('nukes', 0):,}", inline=True)
    embed.add_field(name="Spies", value=f"{units.get('spies', 0):,}", inline=True)
    embed.add_field(
        name="Research (capacity)",
        value=(f"Ground {_to_int(research.get('ground_capacity'))} · "
               f"Air {_to_int(research.get('air_capacity'))} · "
               f"Naval {_to_int(research.get('naval_capacity'))}"),
        inline=False,
    )
    embed.set_footer(text=_footer(nation))
    return embed
