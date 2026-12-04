"""Database access for conflicts and war records (migration 004).

Uses the shared Supabase session from utils.database, so there is one connection
pool and one set of credentials. Every request is checked: a failed request raises
DbError instead of looking like an empty result.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from utils import database

PAGE_SIZE = 1000
MAX_PAGES = 30  # safety stop: 30,000 rows


class DbError(RuntimeError):
    def __init__(self, status: int, text: str):
        super().__init__(f"Supabase error {status}: {text}")
        self.status = status


class ConflictNameTaken(Exception):
    pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def _request(method: str, table: str, *, params: dict | None = None, body=None,
                   prefer: str | None = None):
    session = database._session
    if session is None:
        raise RuntimeError("Database client is not initialised")
    url = f"{database._base_url}/rest/v1/{table}"
    headers = {"Prefer": prefer} if prefer else None
    async with session.request(method, url, params=params, json=body, headers=headers) as resp:
        text = await resp.text()
        if resp.status not in (200, 201, 204):
            raise DbError(resp.status, text[:300])
        if not text:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return None


async def _get_all(table: str, params: dict) -> list:
    rows: list = []
    for page in range(MAX_PAGES):
        page_params = dict(params, limit=str(PAGE_SIZE), offset=str(page * PAGE_SIZE))
        chunk = await _request("GET", table, params=page_params)
        if not isinstance(chunk, list):
            raise DbError(0, f"unexpected response from {table}")
        rows.extend(chunk)
        if len(chunk) < PAGE_SIZE:
            break
    return rows


# --------------------------------------------------------------------------
# conflicts
# --------------------------------------------------------------------------
async def create_conflict(guild_id: int, name: str, start_date, description: str | None,
                          status: str, created_by: int) -> dict:
    body = {
        "guild_id": guild_id, "name": name, "start_date": start_date.isoformat(),
        "description": description, "status": status, "created_by": created_by,
    }
    try:
        rows = await _request("POST", "conflicts", body=body, prefer="return=representation")
    except DbError as e:
        if e.status == 409:
            raise ConflictNameTaken(name) from e
        raise
    return rows[0]


async def list_conflicts(guild_id: int, statuses: list | None = None) -> list:
    params = {"guild_id": f"eq.{guild_id}", "select": "*", "order": "created_at.desc"}
    if statuses:
        params["status"] = "in.(" + ",".join(statuses) + ")"
    return await _get_all("conflicts", params)


async def get_conflict(guild_id: int, conflict_id: int) -> dict | None:
    params = {"guild_id": f"eq.{guild_id}", "id": f"eq.{conflict_id}", "select": "*"}
    rows = await _request("GET", "conflicts", params=params)
    return rows[0] if rows else None


async def get_conflict_by_name(guild_id: int, name: str) -> dict | None:
    # ilike without wildcards = case-insensitive exact match; escape LIKE wildcards in the name
    safe = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    params = {"guild_id": f"eq.{guild_id}", "name": f"ilike.{safe}", "select": "*"}
    rows = await _request("GET", "conflicts", params=params)
    # '*' is a wildcard in PostgREST patterns, so confirm the match is exact
    for row in rows or []:
        if str(row.get("name", "")).lower() == name.lower():
            return row
    return None


async def update_conflict(guild_id: int, conflict_id: int, fields: dict) -> dict | None:
    params = {"guild_id": f"eq.{guild_id}", "id": f"eq.{conflict_id}"}
    rows = await _request("PATCH", "conflicts", params=params,
                          body=dict(fields, updated_at=_now_iso()), prefer="return=representation")
    return rows[0] if rows else None


# --------------------------------------------------------------------------
# conflict_alliances
# --------------------------------------------------------------------------
async def set_conflict_alliance(conflict_id: int, alliance_id: int, alliance_name: str | None, role: str) -> None:
    body = {"conflict_id": conflict_id, "alliance_id": alliance_id,
            "alliance_name": alliance_name, "role": role}
    await _request("POST", "conflict_alliances?on_conflict=conflict_id,alliance_id", body=body,
                   prefer="resolution=merge-duplicates,return=minimal")


async def remove_conflict_alliance(conflict_id: int, alliance_id: int) -> bool:
    params = {"conflict_id": f"eq.{conflict_id}", "alliance_id": f"eq.{alliance_id}"}
    rows = await _request("DELETE", "conflict_alliances", params=params, prefer="return=representation")
    return bool(rows)


async def list_conflict_alliances(conflict_id: int) -> list:
    params = {"conflict_id": f"eq.{conflict_id}", "select": "*", "order": "role.asc,alliance_name.asc"}
    return await _get_all("conflict_alliances", params)


# --------------------------------------------------------------------------
# war_records
# --------------------------------------------------------------------------
WAR_COLUMNS = (
    "guild_id,war_id,conflict_id,war_type,att_nation_id,att_nation_name,att_alliance_id,att_alliance_name,"
    "def_nation_id,def_nation_name,def_alliance_id,def_alliance_name,status,result,result_source,"
    "first_seen_at,first_attack_at,ended_at,ended_observed_at,att_damage_dealt,def_damage_dealt,"
    "att_money_looted,def_money_looted,att_units_destroyed,def_units_destroyed,data_quality"
)


async def insert_war_if_new(row: dict) -> None:
    """Insert a war once. A war already on file is left exactly as it is."""
    await _request("POST", "war_records?on_conflict=guild_id,war_id", body=row,
                   prefer="resolution=ignore-duplicates,return=minimal")


async def list_active_wars(guild_id: int) -> list:
    params = {"guild_id": f"eq.{guild_id}", "status": "eq.active", "select": WAR_COLUMNS,
              "order": "war_id.asc"}
    return await _get_all("war_records", params)


async def finalize_war(guild_id: int, war_id: int, fields: dict) -> bool:
    """Close an ACTIVE war record. Returns False if it was already closed (so a
    repeated finalisation can never change or double-count a finished war)."""
    params = {"guild_id": f"eq.{guild_id}", "war_id": f"eq.{war_id}", "status": "eq.active"}
    rows = await _request("PATCH", "war_records", params=params,
                          body=dict(fields, updated_at=_now_iso()), prefer="return=representation")
    return bool(rows)


async def list_wars(guild_id: int, *, conflict_id: int | None = None, alliance_id: int | None = None,
                    nation_id: int | None = None) -> list:
    params = {"guild_id": f"eq.{guild_id}", "select": WAR_COLUMNS, "order": "first_seen_at.desc,war_id.desc"}
    if conflict_id is not None:
        params["conflict_id"] = f"eq.{conflict_id}"
    if alliance_id is not None:
        params["or"] = f"(att_alliance_id.eq.{alliance_id},def_alliance_id.eq.{alliance_id})"
    if nation_id is not None:
        params["or"] = f"(att_nation_id.eq.{nation_id},def_nation_id.eq.{nation_id})"
    return await _get_all("war_records", params)


async def list_unassigned_wars(guild_id: int, limit: int = 2000) -> list:
    params = {"guild_id": f"eq.{guild_id}", "conflict_id": "is.null", "select": WAR_COLUMNS,
              "order": "war_id.asc", "limit": str(limit)}
    rows = await _request("GET", "war_records", params=params)
    return rows or []


async def set_war_conflict(guild_id: int, war_id: int, conflict_id: int) -> None:
    """Attach a war to a conflict, only if it has no conflict yet."""
    params = {"guild_id": f"eq.{guild_id}", "war_id": f"eq.{war_id}", "conflict_id": "is.null"}
    await _request("PATCH", "war_records", params=params,
                   body={"conflict_id": conflict_id, "updated_at": _now_iso()}, prefer="return=minimal")
