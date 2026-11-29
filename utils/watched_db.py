"""Extra alliances a server watches for war + espionage alerts (table: watched_alliances).

For offshore, extension and training alliances that are part of the family but are
not allies, so they are not in the ALLIES coalition. Managed with
/alerts addalliance and /alerts removealliance.
"""
from __future__ import annotations

from utils import database

MAX_WATCHED = 10  # each watched alliance costs two P&W API calls every poll cycle


def _base() -> str:
    if database._session is None or not database._base_url:
        raise RuntimeError("Supabase database client has not been initialized")
    return database._base_url + "/rest/v1"


async def _check(resp, allowed=(200, 201, 204)):
    if resp.status not in allowed:
        raise RuntimeError(f"Supabase error {resp.status}: {(await resp.text())[:300]}")


async def list_watched(guild_id: int) -> list[dict]:
    """The server's watched alliances, oldest first. Ids are returned as ints."""
    params = {
        "guild_id": f"eq.{int(guild_id)}",
        "select": "alliance_id,alliance_name",
        "order": "added_at.asc",
    }
    async with database._session.get(_base() + "/watched_alliances", params=params) as r:
        await _check(r, (200,))
        rows = await r.json()
    return [
        {"alliance_id": int(row["alliance_id"]), "alliance_name": row.get("alliance_name")}
        for row in rows
    ]


async def add_watched(guild_id: int, alliance_id: int, alliance_name: str | None) -> None:
    payload = {
        "guild_id": int(guild_id),
        "alliance_id": int(alliance_id),
        "alliance_name": alliance_name,
    }
    async with database._session.post(
        _base() + "/watched_alliances?on_conflict=guild_id,alliance_id",
        json=payload,
        headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    ) as r:
        await _check(r)


async def remove_watched(guild_id: int, alliance_id: int) -> bool:
    """Stop watching. Returns True if the alliance was on the list."""
    params = {"guild_id": f"eq.{int(guild_id)}", "alliance_id": f"eq.{int(alliance_id)}"}
    async with database._session.delete(
        _base() + "/watched_alliances", params=params, headers={"Prefer": "return=representation"}
    ) as r:
        await _check(r)
        if r.status == 200:
            return bool(await r.json())
        return False
