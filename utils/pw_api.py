"""
Thin wrapper around the Politics & War v3 GraphQL API.
"""

import os
import re
import time
import asyncio
from datetime import datetime, timezone

import aiohttp

PW_API_URL = "https://api.politicsandwar.com/graphql"

# Fields requested for each attack. Fields in OPTIONAL can disappear from the
# live API (several are marked deprecated); when that happens the client drops
# just that field and retries, so the war room feed keeps working.
ATTACK_REQUIRED_FIELDS = ("id", "date", "type", "att_id", "def_id")
ATTACK_OPTIONAL_FIELDS = (
    "success",
    "victor",
    "moneystolen",
    "loot_info",
    "infradestroyed",
    "infra_destroyed_value",
    "city_infra_before",
    "improvementslost",
    "resistance_eliminated",
    "attcas1",
    "attcas2",
    "defcas1",
    "defcas2",
)

_BAD_FIELD_RE = re.compile(r'Cannot query field \\?"(\w+)\\?" on type \\?"WarAttack')


class PWApiError(Exception):
    pass


def _attacks_query(fields: list[str]) -> str:
    body = "\n".join(f"                {name}" for name in fields)
    return (
        "query($id: [Int]) {\n"
        "  wars(id: $id, first: 1) {\n"
        "    data {\n"
        "      id\n"
        "      attacks {\n"
        f"{body}\n"
        "      }\n"
        "    }\n"
        "  }\n"
        "}"
    )


def _normalize_attack_date(value):
    """Always return an ISO timestamp WITH a timezone (UTC if the API sent none).

    Callers compare attack times against timezone-aware cutoffs; a naive
    timestamp would raise TypeError and silently kill the whole feed cycle.
    """
    if not isinstance(value, str):
        return value
    text = value.strip().replace("Z", "+00:00").replace(" ", "T", 1)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.isoformat()


class PWApiClient:
    def __init__(self, session: aiohttp.ClientSession):
        self._session = session
        self._api_key = os.environ["PNW_API_KEY"]
        self._cache: dict = {}
        self._locks: dict = {}
        # Attack fields the live API rejected; remembered so we only learn once.
        self._dropped_attack_fields: set[str] = set()

    async def _query(self, query: str, variables: dict | None = None) -> dict:
        url = f"{PW_API_URL}?api_key={self._api_key}"
        payload = {"query": query, "variables": variables or {}}
        last_err = None
        for attempt in range(5):
            async with self._session.post(url, json=payload) as resp:
                data = await resp.json()
            errs = data.get("errors") or []
            if not errs:
                return data["data"]
            msg = str(errs)
            last_err = msg
            rate = (
                "rate limit" in msg.lower()
                or "rate limited" in msg.lower()
                or "too many" in msg.lower()
            )
            if rate and attempt < 4:
                wait = 2 ** attempt  # 1, 2, 4, 8s
                await asyncio.sleep(wait)
                continue
            raise PWApiError(msg)
        raise PWApiError(last_err or "PW API failed")

    async def _cached(self, key, ttl: float, factory):
        """Tiny TTL cache + de-dupe so overlapping loops share one API call."""
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            hit = self._cache.get(key)
            if hit and time.monotonic() - hit[0] < ttl:
                return hit[1]
            value = await factory()
            self._cache[key] = (time.monotonic(), value)
            return value

    async def get_nation(self, nation_id: int) -> dict | None:
        # Lighter query so /whois works again
        query = """
        query($id: [Int]) {
          nations(id: $id, first: 1) {
            data {
              id
              nation_name
              leader_name
              score
              color
              alliance_id
              alliance_position
              alliance { id name }
              cities {
                id
                date
                name
                infrastructure
                land
                powered
                coalmine
                oilwell
                uramine
                bauxitemine
                ironmine
                farm
                oilpower
                coalpower
                nuclearpower
                gasrefinery
                steelmill
                hangar
                drydock
                supermarket
                bank
                mall
                stadium
                subway
                hospital
                recyclingcenter
              }
              soldiers
              tanks
              aircraft
              ships
              missiles
              nukes
              spies
              vacation_mode_turns
              beige_turns
              last_active
              pirate_economy
              advanced_pirate_economy
              domestic_policy
              war_policy
              projects
              turns_since_last_city
              turns_since_last_project
              advanced_urban_planning
              arms_stockpile
              bauxite_works
              center_for_civil_engineering
              urban_planning
              emergency_gasoline_reserve
              central_intelligence_agency
              international_trade_center
              iron_dome
              iron_works
              mass_irrigation
              missile_launch_pad
              moon_landing
              nuclear_research_facility
              propaganda_bureau
              space_program
              spy_satellite
              uranium_enrichment_program
              vital_defense_system
              recycling_initiative
              pirate_economy
              green_tech
              telecommunications_satellite
              advanced_engineering_corps
              arable_land_agency
              clinical_research_center
              specialized_police_training_program
              research_and_development_center
              activity_center
              government_support_agency
              metropolitan_planning
              military_salvage
              fallout_shelter
              bureau_of_domestic_affairs
              advanced_pirate_economy
              mars_landing
              surveillance_network
              guiding_satellite
              nuclear_launch_facility
              military_research_center
              military_doctrine
              offensive_wars {
                id turns_left naval_blockade att_id def_id
                defender { id nation_name alliance_id }
              }
              defensive_wars {
                id turns_left naval_blockade att_id def_id
                attacker { id nation_name alliance_id }
              }
            }
          }
        }
        """
        data = await self._query(query, {"id": [nation_id]})
        nations = data["nations"]["data"]
        return nations[0] if nations else None

    async def get_nation_by_name(self, nation_name: str) -> dict | None:
        query = """
        query($name: [String]) {
          nations(nation_name: $name, first: 1) {
            data {
              id
              nation_name
              leader_name
              score
              alliance_id
              alliance { name }
              soldiers
              tanks
              aircraft
              ships
              missiles
              nukes
              spies
            }
          }
        }
        """
        data = await self._query(query, {"name": [nation_name]})
        nations = data["nations"]["data"]
        return nations[0] if nations else None

    async def get_alliance_members(self, alliance_id: int) -> list[dict]:
        query = """
        query($id: [Int]) {
          alliances(id: $id, first: 1) {
            data {
              id
              name
              nations {
                id
                nation_name
                alliance_id
                leader_name
                alliance_position
                score
                soldiers
                tanks
                aircraft
                ships
                spies
                discord
                last_active
                cities { id }
                pirate_economy
                advanced_pirate_economy
                offensive_wars { turns_left }
              }
            }
          }
        }
        """
        data = await self._query(query, {"id": [alliance_id]})
        alliances = data["alliances"]["data"]
        return alliances[0]["nations"] if alliances else []

    async def get_alliance_by_id_or_name(self, text: str) -> dict | None:
        text = text.strip()
        if text.isdigit():
            query = """
            query($id: [Int]) {
              alliances(id: $id, first: 1) { data { id name score } }
            }
            """
            data = await self._query(query, {"id": [int(text)]})
        else:
            query = """
            query($name: [String]) {
              alliances(name: $name, first: 1) { data { id name score } }
            }
            """
            data = await self._query(query, {"name": [text]})
        alliances = data["alliances"]["data"]
        return alliances[0] if alliances else None

    async def get_top_alliances(self, limit: int) -> list[dict]:
        query = """
        query($limit: Int) {
          alliances(first: $limit, orderBy: [{column: SCORE, order: DESC}]) {
            data { id name score }
          }
        }
        """
        data = await self._query(query, {"limit": limit})
        return data["alliances"]["data"]

    async def get_alliance_treaties(self, alliance_id: int) -> list[dict]:
        query = """
        query($id: [Int]) {
          alliances(id: $id, first: 1) {
            data {
              id
              treaties {
                id
                treaty_type
                turns_left
                alliance1 { id name }
                alliance2 { id name }
              }
            }
          }
        }
        """
        data = await self._query(query, {"id": [alliance_id]})
        alliances = data["alliances"]["data"]
        if not alliances:
            return []

        our_id_str = str(alliance_id)
        results = []
        for t in alliances[0].get("treaties") or []:
            a1 = t.get("alliance1") or {}
            a2 = t.get("alliance2") or {}
            other = a2 if str(a1.get("id")) == our_id_str else a1
            if other.get("id") and str(other["id"]) != our_id_str:
                results.append({
                    "treaty_type": t.get("treaty_type"),
                    "turns_left": t.get("turns_left"),
                    "other_alliance_id": int(other["id"]),
                    "other_alliance_name": other.get("name"),
                })
        return results

    async def get_war(self, war_id: int) -> dict | None:
        war_fields = """
              id
              war_type
              turns_left
              att_id
              def_id
              att_resistance
              def_resistance
              att_points
              def_points
              attacker {
                id nation_name alliance_id alliance_position alliance { name }
                last_active soldiers tanks aircraft ships spies
              }
              defender {
                id nation_name alliance_id alliance_position alliance { name }
                last_active soldiers tanks aircraft ships spies
              }
        """
        query = f"""
        query($id: [Int]) {{
          wars(id: $id, first: 1) {{
            data {{ {war_fields} }}
          }}
        }}
        """
        data = await self._query(query, {"id": [war_id]})
        wars = data["wars"]["data"]
        return wars[0] if wars else None

    async def get_war_attacks(self, war_id: int) -> list[dict]:
        """Attacks for one war, newest data from the API.

        If the API rejects an optional field ("Cannot query field X on type
        WarAttack"), that field is dropped and the query retried, so one removed
        field can never stop the war room attack feed.
        """
        fields = list(ATTACK_REQUIRED_FIELDS) + [
            name for name in ATTACK_OPTIONAL_FIELDS if name not in self._dropped_attack_fields
        ]
        data = None
        for _ in range(len(ATTACK_OPTIONAL_FIELDS) + 1):
            try:
                data = await self._query(_attacks_query(fields), {"id": [war_id]})
                break
            except PWApiError as exc:
                match = _BAD_FIELD_RE.search(str(exc))
                bad = match.group(1) if match else None
                if not bad or bad in ATTACK_REQUIRED_FIELDS or bad not in fields:
                    raise
                print(f"[pw_api] WarAttack field '{bad}' is not accepted by the API; dropping it")
                self._dropped_attack_fields.add(bad)
                fields = [name for name in fields if name != bad]
        if data is None:
            raise PWApiError("Could not build a valid war attacks query")

        wars = data["wars"]["data"]
        attacks = (wars[0].get("attacks") or []) if wars else []
        for attack in attacks:
            attack["date"] = _normalize_attack_date(attack.get("date"))
        return attacks


    async def get_trade_prices(self) -> dict | None:
        """Latest market averages from GraphQL tradeprices."""
        query = """
        {
          tradeprices(first: 1) {
            data {
              date
              food coal oil uranium iron bauxite lead gasoline munitions steel aluminum credits
            }
          }
        }
        """
        data = await self._query(query)
        rows = (data.get("tradeprices") or {}).get("data") or []
        return rows[0] if rows else None

    async def get_nations_in_score_range(self, min_score: float, max_score: float) -> list[dict]:
        """Fetch every non-vacation-mode nation within the supplied score range."""
        query = """
        query($min: Float, $max: Float, $page: Int) {
          nations(
            min_score: $min,
            max_score: $max,
            first: 500,
            page: $page,
            vmode: false
          ) {
            data {
              id
              nation_name
              alliance_id
              alliance { name }
              last_active
              score
            }
            paginatorInfo {
              currentPage
              lastPage
              hasMorePages
              total
            }
          }
        }
        """

        all_nations = []
        page = 1
        seen_pages = set()

        while True:
            if page in seen_pages:
                raise RuntimeError(
                    f"Nation pagination repeated page {page}; stopping to prevent an infinite loop."
                )

            seen_pages.add(page)

            data = await self._query(
                query,
                {
                    "min": min_score,
                    "max": max_score,
                    "page": page,
                },
            )

            result = data.get("nations") or {}
            batch = result.get("data") or []
            pagination = result.get("paginatorInfo")

            if pagination is None:
                raise RuntimeError(
                    "Politics & War API did not return paginatorInfo. "
                    "Cannot guarantee a complete nation search."
                )

            all_nations.extend(batch)

            if not pagination.get("hasMorePages"):
                break

            next_page = pagination.get("currentPage", page) + 1

            if next_page <= page:
                raise RuntimeError(
                    "Politics & War API returned invalid pagination information."
                )

            page = next_page

        return all_nations


    async def get_nations_for_raid(self, min_score: float, max_score: float) -> list[dict]:
        """Richer query used by /raid."""
        query = """
        query($min: Float, $max: Float) {
          nations(min_score: $min, max_score: $max, first: 500, vmode: false) {
            data {
              id
              nation_name
              leader_name
              score
              alliance_id
              alliance_position
              alliance { id name }
              last_active
              vacation_mode_turns
              beige_turns
              soldiers
              tanks
              aircraft
              ships
              num_cities
              cities { infrastructure }
              defensive_wars { turns_left }
            }
          }
        }
        """
        data = await self._query(query, {"min": min_score, "max": max_score})
        nations = data["nations"]["data"]
        # Pre-calculate total infra
        for n in nations:
            n["total_infra"] = sum(c.get("infrastructure", 0) or 0 for c in (n.get("cities") or []))
        return nations

    async def get_active_wars(self, alliance_id: int, fresh: bool = False) -> list[dict]:
        """Cached ~100s so the alert loop and war-room loops share one call.
        Pass fresh=True to force a live fetch."""
        key = ("wars", int(alliance_id))
        if fresh:
            self._cache.pop(key, None)
        wars = await self._cached(key, 100, lambda: self._get_active_wars_uncached(alliance_id))
        return list(wars)

    async def _get_active_wars_uncached(self, alliance_id: int) -> list[dict]:
        war_fields = """
              id
              war_type
              turns_left
              att_id
              def_id
              att_resistance
              def_resistance
              att_points
              def_points
              naval_blockade
              attacker {
                id nation_name alliance_id alliance_position alliance { name }
                last_active soldiers tanks aircraft ships spies cities { id }
              }
              defender {
                id nation_name alliance_id alliance_position alliance { name }
                last_active soldiers tanks aircraft ships spies cities { id }
              }
        """
        query = f"""
        query($id: [Int]) {{
          alliances(id: $id, first: 1) {{
            data {{
              id
              nations {{
                id
                alliance_position
                offensive_wars {{ {war_fields} }}
                defensive_wars {{ {war_fields} }}
              }}
            }}
          }}
        }}
        """
        data = await self._query(query, {"id": [alliance_id]})
        alliances = data["alliances"]["data"]
        if not alliances:
            # An empty answer is NOT "no wars": callers delete things based on this.
            raise PWApiError(f"API returned no data for alliance {alliance_id}")

        wars = []
        seen_ids = set()
        for nation in alliances[0]["nations"]:
            position = nation.get("alliance_position")
            for war in (nation.get("offensive_wars") or []):
                if (war.get("turns_left") or 0) <= 0 or war["id"] in seen_ids:
                    continue
                seen_ids.add(war["id"])
                war["_side"] = "offense"
                war["_our_position"] = position
                wars.append(war)
            for war in (nation.get("defensive_wars") or []):
                if (war.get("turns_left") or 0) <= 0 or war["id"] in seen_ids:
                    continue
                seen_ids.add(war["id"])
                war["_side"] = "defense"
                war["_our_position"] = position
                wars.append(war)
        return wars
