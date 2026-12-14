"""
Read/write guild_settings (main server, milcom, website, invite URLs).
Falls back to environment variables when a DB value is missing.
"""

from __future__ import annotations

import os
from typing import Any

from utils import database

SETTINGS_KEYS = (
    "main_server_id",
    "milcom_guild_id",
    "alliance_website_url",
    "milcom_invite_url",
)

ENV_FALLBACKS = {
    "main_server_id": ("GUILD_ID", "MAIN_SERVER_ID"),
    "milcom_guild_id": ("MILCOM_GUILD_ID",),
    "alliance_website_url": ("ALLIANCE_WEBSITE_URL",),
    "milcom_invite_url": ("MILCOM_INVITE_URL",),
}


def _env_value(key: str) -> str | None:
    for env_name in ENV_FALLBACKS.get(key, ()):
        val = (os.environ.get(env_name) or "").strip()
        if val:
            return val
    return None


async def get_settings(guild_id: int) -> dict[str, Any]:
    """Return settings for guild_id with env fallbacks filled in."""
    row: dict[str, Any] = {}
    try:
        url = f"{database._base_url}/rest/v1/guild_settings"
        params = {"guild_id": f"eq.{guild_id}", "select": "*"}
        async with database._session.get(url, params=params) as resp:
            data = await resp.json()
            if data:
                row = data[0]
    except Exception as e:
        print(f"[guild_settings] read failed: {e}")

    out: dict[str, Any] = {"guild_id": guild_id}
    for key in SETTINGS_KEYS:
        val = row.get(key)
        if val is None or val == "":
            env = _env_value(key)
            if env is not None:
                if key.endswith("_id"):
                    try:
                        val = int(env)
                    except ValueError:
                        val = env
                else:
                    val = env
        out[key] = val
    return out


async def set_setting(guild_id: int, **fields) -> None:
    """Upsert one or more settings for this guild."""
    allowed = {k: v for k, v in fields.items() if k in SETTINGS_KEYS}
    if not allowed:
        return
    url = f"{database._base_url}/rest/v1/guild_settings?on_conflict=guild_id"
    payload = {"guild_id": guild_id, **allowed}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with database._session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def main_guild_id(guild_id: int) -> int | None:
    s = await get_settings(guild_id)
    mid = s.get("main_server_id")
    if mid:
        return int(mid)
    return int(guild_id)


async def milcom_guild_id(guild_id: int) -> int | None:
    s = await get_settings(guild_id)
    mid = s.get("milcom_guild_id")
    return int(mid) if mid else None


async def _linked_guild_ids(guild_id: int) -> list[int]:
    ids: list[int] = []
    s = await get_settings(guild_id)
    for key in ("main_server_id", "milcom_guild_id"):
        try:
            v = int(s.get(key) or 0)
        except (TypeError, ValueError):
            v = 0
        if v and v != guild_id and v not in ids:
            ids.append(v)
    try:
        url = f"{database._base_url}/rest/v1/guild_settings"
        params = {
            "or": f"(main_server_id.eq.{guild_id},milcom_guild_id.eq.{guild_id})",
            "select": "guild_id",
        }
        async with database._session.get(url, params=params) as resp:
            data = await resp.json()
        if isinstance(data, list):
            for row in data:
                v = int(row.get("guild_id") or 0)
                if v and v != guild_id and v not in ids:
                    ids.append(v)
    except Exception as e:
        print(f"[guild_settings] linked lookup failed: {e}")
    return ids


async def resolve_alliance_id(guild_id: int) -> int | None:
    """This server -> linked server(s) -> env -> the only alliance in any config."""
    for gid in [guild_id, *await _linked_guild_ids(guild_id)]:
        try:
            cfg = await database.get_alerts_config(gid)
        except Exception:
            cfg = None
        if cfg and cfg.get("alliance_id"):
            return int(cfg["alliance_id"])
    env = (os.environ.get("EVERGREEN_ALLIANCE_ID") or "").strip()
    if env.isdigit():
        return int(env)
    try:
        rows = await database.get_all_alerts_configs()
        found = {
            int(r["alliance_id"])
            for r in rows
            if isinstance(r, dict) and r.get("alliance_id")
        }
        if len(found) == 1:
            return found.pop()
    except Exception:
        pass
    return None
