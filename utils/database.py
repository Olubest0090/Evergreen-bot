"""
Database layer for the Evergreen MILCOM bot.

Talks to Supabase's REST API (PostgREST) over plain HTTPS instead of a
raw Postgres driver — no C extensions to compile, works fine on Termux.
"""

import os
import time
import aiohttp

_session: aiohttp.ClientSession | None = None
_base_url: str = ""


async def init_client(timeout: aiohttp.ClientTimeout | None = None) -> None:
    global _session, _base_url
    _base_url = os.environ["SUPABASE_URL"].rstrip("/")
    service_key = os.environ["SUPABASE_SERVICE_KEY"]
    _session = aiohttp.ClientSession(
        headers={
            "apikey": service_key,
            "Authorization": f"Bearer {service_key}",
            "Content-Type": "application/json",
        },
        timeout=timeout or aiohttp.ClientTimeout(total=15),
    )


async def close_client() -> None:
    if _session:
        await _session.close()


# ---- govrole (Phase 1) ----

async def set_guild_role(guild_id: int, role_type: str, role_id: int) -> None:
    url = f"{_base_url}/rest/v1/guild_roles"
    payload = {"guild_id": guild_id, "role_type": role_type, "role_id": role_id}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def get_guild_role(guild_id: int, role_type: str) -> int | None:
    url = f"{_base_url}/rest/v1/guild_roles"
    params = {"guild_id": f"eq.{guild_id}", "role_type": f"eq.{role_type}", "select": "role_id"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return data[0]["role_id"] if data else None


async def get_all_guild_roles(guild_id: int) -> dict[str, int]:
    url = f"{_base_url}/rest/v1/guild_roles"
    params = {"guild_id": f"eq.{guild_id}", "select": "role_type,role_id"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return {row["role_type"]: row["role_id"] for row in data}


# ---- alerts_config (Phase 2) ----

async def _upsert_alerts_config(guild_id: int, **fields) -> None:
    url = f"{_base_url}/rest/v1/alerts_config?on_conflict=guild_id"
    payload = {"guild_id": guild_id, **fields}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def set_alliance_id(guild_id: int, alliance_id: int) -> None:
    await _upsert_alerts_config(guild_id, alliance_id=alliance_id)


async def set_alert_channel(guild_id: int, column: str, channel_id: int) -> None:
    await _upsert_alerts_config(guild_id, **{column: channel_id})


async def get_alerts_config(guild_id: int) -> dict | None:
    url = f"{_base_url}/rest/v1/alerts_config"
    params = {"guild_id": f"eq.{guild_id}", "select": "*"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return data[0] if data else None


async def get_all_alerts_configs() -> list[dict]:
    url = f"{_base_url}/rest/v1/alerts_config"
    params = {"select": "*"}
    async with _session.get(url, params=params) as resp:
        return await resp.json()


# ---- nation_links (Phase 2) ----

async def _link_nation_raw(guild_id: int, discord_user_id: int, nation_id: int) -> None:
    url = f"{_base_url}/rest/v1/nation_links?on_conflict=discord_user_id"
    payload = {"discord_user_id": discord_user_id, "nation_id": nation_id, "guild_id": guild_id}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def _unlink_nation_raw(discord_user_id: int) -> None:
    url = f"{_base_url}/rest/v1/nation_links"
    params = {"discord_user_id": f"eq.{discord_user_id}"}
    async with _session.delete(url, params=params) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def get_nation_for_user(discord_user_id: int) -> int | None:
    url = f"{_base_url}/rest/v1/nation_links"
    params = {"discord_user_id": f"eq.{discord_user_id}", "select": "nation_id"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return data[0]["nation_id"] if data else None


async def _get_discord_id_for_nation_raw(nation_id: int) -> int | None:
    url = f"{_base_url}/rest/v1/nation_links"
    params = {"nation_id": f"eq.{nation_id}", "select": "discord_user_id"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return data[0]["discord_user_id"] if data else None


# ---- seen_wars (Phase 2, per-guild) ----
# IMPORTANT: keyed by (guild_id, war_id), NOT just war_id. Multiple
# guilds can monitor overlapping alliance data (e.g. a shared coalition
# server watching Evergreen + allies), and each guild needs its own
# independent "have I alerted this yet" state — otherwise whichever
# guild's poll runs first silently suppresses alerts for every other
# guild watching the same war.

async def _is_war_alerted_raw(guild_id: int, war_id: int, field: str) -> bool:
    url = f"{_base_url}/rest/v1/seen_wars"
    params = {"guild_id": f"eq.{guild_id}", "war_id": f"eq.{war_id}", "select": field}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return bool(data and data[0].get(field))


async def _mark_war_alerted_raw(guild_id: int, war_id: int, field: str) -> None:
    url = f"{_base_url}/rest/v1/seen_wars?on_conflict=guild_id,war_id"
    payload = {"guild_id": guild_id, "war_id": war_id, field: True}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


# ---- nation_spy_tracking (Phase 2, per-guild) ----
# Same reasoning as seen_wars above — spy-count baselines must be
# tracked separately per guild, or the second guild to poll never sees
# a delta because the first guild already updated the stored count.

async def _get_last_spies_raw(guild_id: int, nation_id: int) -> int | None:
    url = f"{_base_url}/rest/v1/nation_spy_tracking"
    params = {"guild_id": f"eq.{guild_id}", "nation_id": f"eq.{nation_id}", "select": "last_known_spies"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return data[0]["last_known_spies"] if data else None


async def _set_last_spies_raw(guild_id: int, nation_id: int, spies: int) -> None:
    url = f"{_base_url}/rest/v1/nation_spy_tracking?on_conflict=guild_id,nation_id"
    payload = {"guild_id": guild_id, "nation_id": nation_id, "last_known_spies": spies}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


# ---- dnr_settings (Phase 3) ----

async def _set_dnr_top_x_raw(guild_id: int, top_x: int) -> None:
    url = f"{_base_url}/rest/v1/dnr_settings?on_conflict=guild_id"
    payload = {"guild_id": guild_id, "top_x": top_x}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def _get_dnr_top_x_raw(guild_id: int) -> int:
    url = f"{_base_url}/rest/v1/dnr_settings"
    params = {"guild_id": f"eq.{guild_id}", "select": "top_x"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return data[0]["top_x"] if data else 0


# ---- coalitions (Phase 3) ----

async def _add_coalition_alliance_raw(
    guild_id: int, alliance_id: int, alliance_name: str, bloc_type: str, auto_synced: bool = False
) -> None:
    url = f"{_base_url}/rest/v1/coalitions?on_conflict=guild_id,alliance_id,bloc_type"
    payload = {
        "guild_id": guild_id,
        "alliance_id": alliance_id,
        "alliance_name": alliance_name,
        "bloc_type": bloc_type,
        "auto_synced": auto_synced,
    }
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def _remove_coalition_alliance_raw(guild_id: int, alliance_id: int, bloc_type: str) -> None:
    url = f"{_base_url}/rest/v1/coalitions"
    params = {
        "guild_id": f"eq.{guild_id}",
        "alliance_id": f"eq.{alliance_id}",
        "bloc_type": f"eq.{bloc_type}",
    }
    async with _session.delete(url, params=params) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def _list_coalitions_raw(guild_id: int, bloc_type: str | None = None) -> list[dict]:
    url = f"{_base_url}/rest/v1/coalitions"
    params = {"guild_id": f"eq.{guild_id}", "select": "*"}
    if bloc_type:
        params["bloc_type"] = f"eq.{bloc_type}"
    async with _session.get(url, params=params) as resp:
        return await resp.json()


async def _clear_auto_synced_coalitions_raw(guild_id: int) -> int:
    """Deletes every coalition row for this guild that was added by the
    treaty sync (auto_synced = true), across all bloc types. Manually
    added entries are untouched. Returns how many rows were removed."""
    url = f"{_base_url}/rest/v1/coalitions"
    params = {"guild_id": f"eq.{guild_id}", "auto_synced": "eq.true"}
    headers = {"Prefer": "return=representation"}
    async with _session.delete(url, params=params, headers=headers) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")
        try:
            data = await resp.json()
            return len(data) if isinstance(data, list) else 0
        except Exception:
            return 0


async def _is_alliance_in_bloc_raw(guild_id: int, alliance_id: int, bloc_type: str) -> bool:
    url = f"{_base_url}/rest/v1/coalitions"
    params = {
        "guild_id": f"eq.{guild_id}",
        "alliance_id": f"eq.{alliance_id}",
        "bloc_type": f"eq.{bloc_type}",
        "select": "alliance_id",
    }
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return bool(data)

# ---- bot_flags (one-time command tracking) ----

async def mark_flag_used(guild_id: int, flag_name: str) -> None:
    url = f"{_base_url}/rest/v1/bot_flags?on_conflict=guild_id,flag_name"
    payload = {"guild_id": guild_id, "flag_name": flag_name}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def is_flag_used(guild_id: int, flag_name: str) -> bool:
    url = f"{_base_url}/rest/v1/bot_flags"
    params = {"guild_id": f"eq.{guild_id}", "flag_name": f"eq.{flag_name}", "select": "flag_name"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return bool(data)

# ---- warroom_settings (Phase 4) ----

async def set_warroom_enabled(guild_id: int, enabled: bool) -> None:
    url = f"{_base_url}/rest/v1/warroom_settings?on_conflict=guild_id"
    payload = {"guild_id": guild_id, "enabled": enabled}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def get_warroom_settings(guild_id: int) -> dict | None:
    url = f"{_base_url}/rest/v1/warroom_settings"
    params = {"guild_id": f"eq.{guild_id}", "select": "*"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return data[0] if data else None


# ---- seen_attacks (Phase 4, per-guild) ----
# Keyed by (guild_id, attack_id), not just attack_id. Two servers can
# each have a war room for the same enemy nation, and each server's
# room needs its own independent "have I posted this attack yet" state.

async def _is_attack_seen_raw(guild_id: int, attack_id: int) -> bool:
    url = f"{_base_url}/rest/v1/seen_attacks"
    params = {"guild_id": f"eq.{guild_id}", "attack_id": f"eq.{attack_id}", "select": "attack_id"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return bool(data)


async def _mark_attack_seen_raw(guild_id: int, attack_id: int) -> None:
    url = f"{_base_url}/rest/v1/seen_attacks?on_conflict=guild_id,attack_id"
    payload = {"guild_id": guild_id, "attack_id": attack_id}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")

# ---- war_rooms (Phase 4, keyed by enemy nation) ----

async def get_war_room(guild_id: int, enemy_nation_id: int) -> dict | None:
    url = f"{_base_url}/rest/v1/war_rooms"
    params = {"guild_id": f"eq.{guild_id}", "enemy_nation_id": f"eq.{enemy_nation_id}", "select": "*"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return data[0] if data else None


async def get_war_room_by_channel(channel_id: int) -> dict | None:
    url = f"{_base_url}/rest/v1/war_rooms"
    params = {"channel_id": f"eq.{channel_id}", "select": "*"}
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return data[0] if data else None


async def create_war_room(guild_id: int, enemy_nation_id: int, channel_id: int, category_id: int) -> None:
    url = f"{_base_url}/rest/v1/war_rooms?on_conflict=guild_id,enemy_nation_id"
    payload = {
        "guild_id": guild_id,
        "enemy_nation_id": enemy_nation_id,
        "channel_id": channel_id,
        "category_id": category_id,
    }
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def get_all_war_rooms(guild_id: int) -> list[dict]:
    url = f"{_base_url}/rest/v1/war_rooms"
    params = {"guild_id": f"eq.{guild_id}", "select": "*"}
    async with _session.get(url, params=params) as resp:
        return await resp.json()


async def set_pin_message(guild_id: int, enemy_nation_id: int, message_id: int) -> None:
    url = f"{_base_url}/rest/v1/war_rooms"
    params = {"guild_id": f"eq.{guild_id}", "enemy_nation_id": f"eq.{enemy_nation_id}"}
    payload = {"pin_message_id": message_id}
    async with _session.patch(url, params=params, json=payload) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")




async def set_war_room_objective(guild_id: int, enemy_nation_id: int, objective: str) -> None:
    url = f"{_base_url}/rest/v1/war_rooms"
    params = {"guild_id": f"eq.{guild_id}", "enemy_nation_id": f"eq.{enemy_nation_id}"}
    payload = {"objective": objective}
    async with _session.patch(url, params=params, json=payload) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def get_war_room_objective(guild_id: int, enemy_nation_id: int) -> str | None:
    room = await get_war_room(guild_id, enemy_nation_id)
    if not room:
        return None
    return room.get("objective") or None



async def set_war_room_orders(guild_id: int, enemy_nation_id: int, orders_text: str, assignments: dict | None = None) -> None:
    """Store last MILCOM orders for this room (text + optional {nation_id: action})."""
    import json
    url = f"{_base_url}/rest/v1/war_rooms"
    params = {"guild_id": f"eq.{guild_id}", "enemy_nation_id": f"eq.{enemy_nation_id}"}
    payload = {
        "last_orders": orders_text[:8000],
        "order_assignments": json.dumps(assignments or {}),
    }
    async with _session.patch(url, params=params, json=payload) as resp:
        if resp.status not in (200, 204):
            # column may not exist yet — don't crash attack feed
            print(f"[db] set_war_room_orders {resp.status}: {await resp.text()}")


async def get_war_room_orders(guild_id: int, enemy_nation_id: int) -> dict:
    room = await get_war_room(guild_id, enemy_nation_id)
    if not room:
        return {}
    import json
    raw = room.get("order_assignments") or "{}"
    if isinstance(raw, str):
        try:
            assign = json.loads(raw)
        except Exception:
            assign = {}
    else:
        assign = raw or {}
    return {
        "text": room.get("last_orders") or "",
        "assignments": assign,
        "objective": room.get("objective"),
    }



async def schedule_war_room_delete(guild_id: int, enemy_nation_id: int, delete_at_iso: str | None) -> None:
    """Set or clear scheduled channel delete (ISO UTC). None clears."""
    url = f"{_base_url}/rest/v1/war_rooms"
    params = {"guild_id": f"eq.{guild_id}", "enemy_nation_id": f"eq.{enemy_nation_id}"}
    payload = {"delete_at": delete_at_iso}
    async with _session.patch(url, params=params, json=payload) as resp:
        if resp.status not in (200, 204):
            print(f"[db] schedule_war_room_delete {resp.status}: {await resp.text()}")


async def list_war_rooms_due_delete() -> list[dict]:
    """Rooms with delete_at <= now (UTC)."""
    from datetime import datetime, timezone
    url = f"{_base_url}/rest/v1/war_rooms"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {"delete_at": f"lte.{now}", "select": "*"}
    async with _session.get(url, params=params) as resp:
        if resp.status != 200:
            return []
        return await resp.json()


async def delete_war_room(guild_id: int, enemy_nation_id: int) -> None:
    url = f"{_base_url}/rest/v1/war_rooms"
    params = {"guild_id": f"eq.{guild_id}", "enemy_nation_id": f"eq.{enemy_nation_id}"}
    async with _session.delete(url, params=params) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


# ---- war_room_participants (Phase 4) ----

async def _add_room_participant_raw(channel_id: int, discord_user_id: int) -> None:
    url = f"{_base_url}/rest/v1/war_room_participants?on_conflict=channel_id,discord_user_id"
    payload = {"channel_id": channel_id, "discord_user_id": discord_user_id}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def _is_room_participant_raw(channel_id: int, discord_user_id: int) -> bool:
    url = f"{_base_url}/rest/v1/war_room_participants"
    params = {
        "channel_id": f"eq.{channel_id}",
        "discord_user_id": f"eq.{discord_user_id}",
        "select": "discord_user_id",
    }
    async with _session.get(url, params=params) as resp:
        data = await resp.json()
        return bool(data)


# ---- warroom_brackets (Phase 4) ----

async def add_bracket(guild_id: int, min_cities: int, max_cities: int, label: str) -> None:
    url = f"{_base_url}/rest/v1/warroom_brackets?on_conflict=guild_id,min_cities,max_cities"
    payload = {"guild_id": guild_id, "min_cities": min_cities, "max_cities": max_cities, "label": label}
    headers = {"Prefer": "resolution=merge-duplicates,return=minimal"}
    async with _session.post(url, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def remove_bracket(guild_id: int, min_cities: int, max_cities: int) -> None:
    url = f"{_base_url}/rest/v1/warroom_brackets"
    params = {"guild_id": f"eq.{guild_id}", "min_cities": f"eq.{min_cities}", "max_cities": f"eq.{max_cities}"}
    async with _session.delete(url, params=params) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


async def list_brackets(guild_id: int) -> list[dict]:
    url = f"{_base_url}/rest/v1/warroom_brackets"
    params = {"guild_id": f"eq.{guild_id}", "select": "*", "order": "min_cities.asc"}
    async with _session.get(url, params=params) as resp:
        return await resp.json()



async def update_war_room_missing_count(guild_id: int, enemy_nation_id: int, missing_count: int) -> None:
    url = f"{_base_url}/rest/v1/war_rooms"
    params = {"guild_id": f"eq.{guild_id}", "enemy_nation_id": f"eq.{enemy_nation_id}"}
    payload = {"missing_count": missing_count}
    headers = {"Prefer": "return=minimal"}
    async with _session.patch(url, params=params, json=payload, headers=headers) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")


# ---- ai_knowledge ----
async def add_ai_knowledge(guild_id: int, source: str, content: str, url: str | None = None) -> None:
    api = f"{_base_url}/rest/v1/ai_knowledge"
    payload = {"guild_id": guild_id, "source": source, "content": content, "url": url}
    headers = {"Prefer": "return=minimal"}
    async with _session.post(api, json=payload, headers=headers) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"add_ai_knowledge failed: {resp.status} {await resp.text()}")


async def list_ai_knowledge(guild_id: int, limit: int = 40) -> list[dict]:
    api = f"{_base_url}/rest/v1/ai_knowledge"
    params = {
        "guild_id": f"eq.{guild_id}",
        "select": "id,source,content,url,created_at",
        "order": "created_at.desc",
        "limit": str(limit),
    }
    async with _session.get(api, params=params) as resp:
        if resp.status != 200:
            return []
        return await resp.json()


# ======================================================================
# egress-reduction layer (added by egress_patch.py)
#
# The bot polls Supabase every 90-120 s and used to run one REST request
# per war / nation / alliance on every cycle. The wrappers below keep the
# SAME public names and return values, but answer repeat reads from memory.
#
# Rules that keep behaviour identical:
#   * "already alerted / already seen / already a participant" answers are
#     cached only when TRUE, so a cache can never hide a new alert.
#   * every write goes through to Supabase first, then updates/clears cache.
#   * short TTLs bound staleness if a row is edited outside the bot.
#   * a restart empties every cache (it only costs a few extra reads).
# ======================================================================

_TTL_COALITIONS = 300      # seconds
_TTL_DNR = 300
_TTL_LINK_POS = 600
_TTL_LINK_NEG = 60
_TTL_PARTICIPANT = 1800
_MAX_ENTRIES = 50000

_coalition_cache: dict = {}      # guild_id -> (ts, rows)
_dnr_cache: dict = {}            # guild_id -> (ts, top_x)
_link_cache: dict = {}           # nation_id -> (ts, discord_id | None)
_participant_cache: dict = {}    # (channel_id, user_id) -> expiry
_alerted_true: set = set()       # (guild_id, war_id, field)
_attack_seen_true: set = set()   # (guild_id, attack_id)
_spy_cache: dict = {}            # (guild_id, nation_id) -> last known spies


def _now() -> float:
    return time.monotonic()


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _remember(bucket: set, key) -> None:
    if len(bucket) >= _MAX_ENTRIES:
        bucket.clear()
    bucket.add(key)


# ---- coalitions + DNR top-X ----

async def _guild_coalition_rows(guild_id: int) -> list:
    gid = _as_int(guild_id)
    hit = _coalition_cache.get(gid)
    if hit and _now() - hit[0] < _TTL_COALITIONS:
        return hit[1]
    rows = await _list_coalitions_raw(guild_id, None)
    if not isinstance(rows, list):
        if hit:  # database hiccup: keep serving the last good copy
            return hit[1]
        raise RuntimeError(f"Could not load coalitions: {str(rows)[:200]}")
    _coalition_cache[gid] = (_now(), rows)
    return rows


async def list_coalitions(guild_id: int, bloc_type: str | None = None) -> list[dict]:
    rows = await _guild_coalition_rows(guild_id)
    if bloc_type:
        rows = [r for r in rows if r.get("bloc_type") == bloc_type]
    return [dict(r) for r in rows]


async def is_alliance_in_bloc(guild_id: int, alliance_id: int, bloc_type: str) -> bool:
    rows = await _guild_coalition_rows(guild_id)
    aid = _as_int(alliance_id)
    return any(
        r.get("bloc_type") == bloc_type and _as_int(r.get("alliance_id")) == aid
        for r in rows
    )


async def add_coalition_alliance(
    guild_id: int, alliance_id: int, alliance_name: str, bloc_type: str, auto_synced: bool = False
) -> None:
    try:
        await _add_coalition_alliance_raw(guild_id, alliance_id, alliance_name, bloc_type, auto_synced)
    finally:
        _coalition_cache.pop(_as_int(guild_id), None)


async def remove_coalition_alliance(guild_id: int, alliance_id: int, bloc_type: str) -> None:
    try:
        await _remove_coalition_alliance_raw(guild_id, alliance_id, bloc_type)
    finally:
        _coalition_cache.pop(_as_int(guild_id), None)


async def clear_auto_synced_coalitions(guild_id: int) -> int:
    try:
        return await _clear_auto_synced_coalitions_raw(guild_id)
    finally:
        _coalition_cache.pop(_as_int(guild_id), None)


async def get_dnr_top_x(guild_id: int) -> int:
    gid = _as_int(guild_id)
    hit = _dnr_cache.get(gid)
    if hit and _now() - hit[0] < _TTL_DNR:
        return hit[1]
    value = await _get_dnr_top_x_raw(guild_id)
    _dnr_cache[gid] = (_now(), value)
    return value


async def set_dnr_top_x(guild_id: int, top_x: int) -> None:
    try:
        await _set_dnr_top_x_raw(guild_id, top_x)
    finally:
        _dnr_cache.pop(_as_int(guild_id), None)


# ---- nation links (nation_id -> discord id) ----

async def get_discord_id_for_nation(nation_id: int) -> int | None:
    key = _as_int(nation_id)
    if key is None:
        return await _get_discord_id_for_nation_raw(nation_id)
    hit = _link_cache.get(key)
    if hit:
        ttl = _TTL_LINK_POS if hit[1] is not None else _TTL_LINK_NEG
        if _now() - hit[0] < ttl:
            return hit[1]
    value = await _get_discord_id_for_nation_raw(nation_id)
    if len(_link_cache) >= 5000:
        _link_cache.clear()
    _link_cache[key] = (_now(), value)
    return value


async def link_nation(guild_id: int, discord_user_id: int, nation_id: int) -> None:
    try:
        await _link_nation_raw(guild_id, discord_user_id, nation_id)
    finally:
        _link_cache.clear()


async def unlink_nation(discord_user_id: int) -> None:
    try:
        await _unlink_nation_raw(discord_user_id)
    finally:
        _link_cache.clear()


# ---- seen_wars / seen_attacks (only TRUE answers are cached) ----

async def is_war_alerted(guild_id: int, war_id: int, field: str) -> bool:
    key = (_as_int(guild_id), _as_int(war_id), str(field))
    if key in _alerted_true:
        return True
    result = await _is_war_alerted_raw(guild_id, war_id, field)
    if result:
        _remember(_alerted_true, key)
    return result


async def mark_war_alerted(guild_id: int, war_id: int, field: str) -> None:
    await _mark_war_alerted_raw(guild_id, war_id, field)
    _remember(_alerted_true, (_as_int(guild_id), _as_int(war_id), str(field)))


async def is_attack_seen(guild_id: int, attack_id: int) -> bool:
    key = (_as_int(guild_id), _as_int(attack_id))
    if key in _attack_seen_true:
        return True
    result = await _is_attack_seen_raw(guild_id, attack_id)
    if result:
        _remember(_attack_seen_true, key)
    return result


async def mark_attack_seen(guild_id: int, attack_id: int) -> None:
    await _mark_attack_seen_raw(guild_id, attack_id)
    _remember(_attack_seen_true, (_as_int(guild_id), _as_int(attack_id)))


# ---- spy baselines: write only when the count changed ----

async def get_last_spies(guild_id: int, nation_id: int) -> int | None:
    key = (_as_int(guild_id), _as_int(nation_id))
    if key in _spy_cache:
        return _spy_cache[key]
    value = await _get_last_spies_raw(guild_id, nation_id)
    if value is not None:
        if len(_spy_cache) >= _MAX_ENTRIES:
            _spy_cache.clear()
        _spy_cache[key] = value
    return value


async def set_last_spies(guild_id: int, nation_id: int, spies: int) -> None:
    key = (_as_int(guild_id), _as_int(nation_id))
    if _spy_cache.get(key) == spies:
        return  # database already holds this exact value
    await _set_last_spies_raw(guild_id, nation_id, spies)
    if len(_spy_cache) >= _MAX_ENTRIES:
        _spy_cache.clear()
    _spy_cache[key] = spies


# ---- war room participants (only TRUE answers are cached) ----

async def is_room_participant(channel_id: int, discord_user_id: int) -> bool:
    key = (_as_int(channel_id), _as_int(discord_user_id))
    expiry = _participant_cache.get(key)
    if expiry and _now() < expiry:
        return True
    result = await _is_room_participant_raw(channel_id, discord_user_id)
    if result:
        if len(_participant_cache) >= 20000:
            _participant_cache.clear()
        _participant_cache[key] = _now() + _TTL_PARTICIPANT
    return result


async def add_room_participant(channel_id: int, discord_user_id: int) -> None:
    await _add_room_participant_raw(channel_id, discord_user_id)
    key = (_as_int(channel_id), _as_int(discord_user_id))
    if len(_participant_cache) >= 20000:
        _participant_cache.clear()
    _participant_cache[key] = _now() + _TTL_PARTICIPANT
