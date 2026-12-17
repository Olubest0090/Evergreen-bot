#!/usr/bin/env python3
"""
Evergreen bot — Supabase egress reduction patch.

Run from the ROOT of the Evergreen-bot repo:

    python egress_patch.py            # apply
    python egress_patch.py --check    # only test that every edit matches, write nothing

What it does (no Supabase / SQL changes, nothing is deleted or renamed publicly):
  utils/database.py   in-memory caches in front of hot reads (coalitions, DNR top-X,
                      nation links, alerted wars/attacks, spy baselines, war-room
                      participants). Public function names/signatures are unchanged.
  utils/sphere_db.py  batched war upsert (last_seen_at still refreshed every cycle)
                      and a cache for "was this war already alerted".
  cogs/sphere.py      one batched upsert per alliance instead of one POST per war.
  cogs/alerts.py      a guild whose alert channel is unreachable is retried every
                      3 minutes instead of every 90 s cycle.
  cogs/warroom.py     one war_rooms query per sync instead of one per enemy.

Safety:
  * every edit must match EXACTLY ONCE, otherwise nothing is written at all
  * originals are saved next to each file as <name>.bak_egress
  * every patched file is py_compile'd; on failure all files are restored
  * running it twice is harmless (already-patched files are skipped)
"""
import os
import py_compile
import shutil
import sys

CHECK_ONLY = "--check" in sys.argv

# ----------------------------------------------------------------------------
# utils/database.py
# ----------------------------------------------------------------------------

DB_RENAMES = [
    "async def link_nation(guild_id: int, discord_user_id: int, nation_id: int) -> None:",
    "async def unlink_nation(discord_user_id: int) -> None:",
    "async def get_discord_id_for_nation(nation_id: int) -> int | None:",
    "async def is_war_alerted(guild_id: int, war_id: int, field: str) -> bool:",
    "async def mark_war_alerted(guild_id: int, war_id: int, field: str) -> None:",
    "async def get_last_spies(guild_id: int, nation_id: int) -> int | None:",
    "async def set_last_spies(guild_id: int, nation_id: int, spies: int) -> None:",
    "async def set_dnr_top_x(guild_id: int, top_x: int) -> None:",
    "async def get_dnr_top_x(guild_id: int) -> int:",
    "async def add_coalition_alliance(",
    "async def remove_coalition_alliance(guild_id: int, alliance_id: int, bloc_type: str) -> None:",
    "async def list_coalitions(guild_id: int, bloc_type: str | None = None) -> list[dict]:",
    "async def clear_auto_synced_coalitions(guild_id: int) -> int:",
    "async def is_alliance_in_bloc(guild_id: int, alliance_id: int, bloc_type: str) -> bool:",
    "async def is_attack_seen(guild_id: int, attack_id: int) -> bool:",
    "async def mark_attack_seen(guild_id: int, attack_id: int) -> None:",
    "async def is_room_participant(channel_id: int, discord_user_id: int) -> bool:",
    "async def add_room_participant(channel_id: int, discord_user_id: int) -> None:",
]


def _rename(def_line):
    # "async def foo(" -> "async def _foo_raw("
    head, rest = def_line.split("async def ", 1)
    name, tail = rest.split("(", 1)
    return def_line, "async def _%s_raw(%s" % (name, tail)


DB_EDITS = [("import os\nimport aiohttp\n", "import os\nimport time\nimport aiohttp\n")]
DB_EDITS += [_rename(d) for d in DB_RENAMES]

DB_APPEND = '''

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
'''

# ----------------------------------------------------------------------------
# utils/sphere_db.py
# ----------------------------------------------------------------------------

SPHERE_DB_EDITS = [
    (
        "async def mark_war_alerted(guild_id: int, alliance_id: int, war_id: int, field: str):",
        "async def _mark_war_alerted_raw(guild_id: int, alliance_id: int, war_id: int, field: str):",
    ),
    (
        "async def was_war_alerted(guild_id: int, alliance_id: int, war_id: int, field: str) -> bool:",
        "async def _was_war_alerted_raw(guild_id: int, alliance_id: int, war_id: int, field: str) -> bool:",
    ),
]

SPHERE_DB_APPEND = '''

# ======================================================================
# egress-reduction layer (added by egress_patch.py)
# ======================================================================
import logging as _logging

_log = _logging.getLogger("evergreen.sphere_db")
_sphere_alerted_true: set = set()   # (guild_id, alliance_id, war_id, field) — TRUE answers only
_SPHERE_MAX_ENTRIES = 50000


def _sphere_key(guild_id, alliance_id, war_id, field):
    try:
        return (int(guild_id), int(alliance_id), int(war_id), str(field))
    except (TypeError, ValueError):
        return None


async def was_war_alerted(guild_id: int, alliance_id: int, war_id: int, field: str) -> bool:
    key = _sphere_key(guild_id, alliance_id, war_id, field)
    if key is not None and key in _sphere_alerted_true:
        return True
    result = await _was_war_alerted_raw(guild_id, alliance_id, war_id, field)
    if result and key is not None:
        if len(_sphere_alerted_true) >= _SPHERE_MAX_ENTRIES:
            _sphere_alerted_true.clear()
        _sphere_alerted_true.add(key)
    return result


async def mark_war_alerted(guild_id: int, alliance_id: int, war_id: int, field: str):
    await _mark_war_alerted_raw(guild_id, alliance_id, war_id, field)
    key = _sphere_key(guild_id, alliance_id, war_id, field)
    if key is not None:
        if len(_sphere_alerted_true) >= _SPHERE_MAX_ENTRIES:
            _sphere_alerted_true.clear()
        _sphere_alerted_true.add(key)


def _war_row(guild_id, alliance_id, alliance_name, war, now_iso):
    attacker = war.get("attacker") or {}
    defender = war.get("defender") or {}
    return {
        "guild_id": guild_id,
        "alliance_id": alliance_id,
        "alliance_name": alliance_name,
        "war_id": war["id"],
        "war_type": war.get("war_type"),
        "turns_left": war.get("turns_left"),
        "attacker_nation_id": attacker.get("id"),
        "attacker_name": attacker.get("nation_name"),
        "attacker_alliance_id": attacker.get("alliance_id"),
        "defender_nation_id": defender.get("id"),
        "defender_name": defender.get("nation_name"),
        "defender_alliance_id": defender.get("alliance_id"),
        "last_seen_at": now_iso,
    }


async def upsert_wars(guild_id: int, alliance_id: int, alliance_name: str, wars: list):
    """Record every war of one alliance in ONE request instead of one per war.

    Every war is still written every cycle, so last_seen_at stays fresh — the
    counter detection relies on it to tell active wars from ended ones.
    """
    if not wars:
        return
    from datetime import datetime, timezone
    now_iso = datetime.now(timezone.utc).isoformat()
    rows = {}
    for war in wars:
        try:
            rows[int(war["id"])] = _war_row(guild_id, alliance_id, alliance_name, war, now_iso)
        except Exception:
            _log.exception("Could not build sphere war row for %s", war.get("id"))
    batch = list(rows.values())
    url = _base() + "/sphere_wars?on_conflict=guild_id,alliance_id,war_id"
    headers = _headers("resolution=merge-duplicates,return=minimal")
    for start in range(0, len(batch), 100):
        chunk = batch[start:start + 100]
        try:
            async with database._session.post(url, json=chunk, headers=headers) as r:
                await _check(r)
        except Exception:
            _log.exception("Batched sphere war upsert failed; retrying one by one")
            for row in chunk:
                try:
                    async with database._session.post(url, json=row, headers=headers) as r:
                        await _check(r)
                except Exception:
                    _log.exception("Could not record sphere war %s", row.get("war_id"))
'''

# ----------------------------------------------------------------------------
# cogs/sphere.py
# ----------------------------------------------------------------------------

SPHERE_COG_EDITS = [
    (
        '''            for war in wars:
                try:
                    await sphere_db.upsert_war(guild_id,aid,alliance["alliance_name"],war)
                except Exception:
                    log.exception("Could not record sphere war %s",war.get("id"))
            snapshots.append((alliance,aid,members,wars))''',
        '''            # egress_patch: one batched request per alliance instead of one per war.
            try:
                await sphere_db.upsert_wars(guild_id,aid,alliance["alliance_name"],wars)
            except Exception:
                log.exception("Could not record sphere wars for alliance %s",aid)
            snapshots.append((alliance,aid,members,wars))''',
    ),
]

# ----------------------------------------------------------------------------
# cogs/alerts.py
# ----------------------------------------------------------------------------

ALERTS_EDITS = [
    (
        "import asyncio\nfrom datetime import datetime, timezone\n",
        "import asyncio\nimport time\nfrom datetime import datetime, timezone\n",
    ),
    (
        "MAX_COUNTER_DMS = 5  # auto-counter DMs per new defensive war",
        "MAX_COUNTER_DMS = 5  # auto-counter DMs per new defensive war\n"
        "# egress_patch: when a guild's alert channel is unreachable, wait this long before trying again\n"
        "# (each retry costs several Supabase requests, and it used to happen every 90 s cycle).\n"
        "SEND_RETRY_PAUSE_SECONDS = 180",
    ),
    (
        "        self._members_by_guild: dict = {}\n        self.poll_wars.start()",
        "        self._members_by_guild: dict = {}\n"
        "        self._send_fail_until: dict = {}  # (guild_id, side) -> monotonic time to retry\n"
        "        self.poll_wars.start()",
    ),
    (
        '        position = war.get("_our_position") or "APPLICANT"\n',
        '        position = war.get("_our_position") or "APPLICANT"\n'
        "        # egress_patch: skip a side whose channel was unreachable moments ago.\n"
        "        if time.monotonic() < self._send_fail_until.get((int(guild_id), side), 0.0):\n"
        "            return\n",
    ),
    (
        "            if not sent:\n"
        "                return  # channel unreachable this cycle, retry next time instead of marking as done",
        "            if not sent:\n"
        "                self._pause_sends(guild_id, side)\n"
        "                return  # channel unreachable; retry in a few minutes instead of marking as done",
    ),
    (
        "            if not sent:\n"
        "                return\n"
        '            await database.mark_war_alerted(guild_id, war_id, "alerted_offensive")',
        "            if not sent:\n"
        "                self._pause_sends(guild_id, side)\n"
        "                return\n"
        '            await database.mark_war_alerted(guild_id, war_id, "alerted_offensive")',
    ),
    (
        "    async def _send_war_alert(self, guild_id, channel_id, war, side, is_counter=False, is_dnr_violation=False):",
        "    def _pause_sends(self, guild_id, side):\n"
        '        """Alert channel could not be reached: stop retrying every cycle for a few minutes."""\n'
        "        key = (int(guild_id), side)\n"
        "        if key not in self._send_fail_until:\n"
        "            print(\n"
        '                f"[alerts] guild {guild_id}: {side} alert channel is unreachable, so alerts are not "\n'
        '                f"being delivered. Retrying every {SEND_RETRY_PAUSE_SECONDS}s. Re-set it with /alerts config."\n'
        "            )\n"
        "        self._send_fail_until[key] = time.monotonic() + SEND_RETRY_PAUSE_SECONDS\n"
        "\n"
        "    async def _send_war_alert(self, guild_id, channel_id, war, side, is_counter=False, is_dnr_violation=False):",
    ),
    (
        "            await self._poll_guild(interaction.guild_id, config)",
        "            self._send_fail_until.clear()  # a manual refresh retries right away\n"
        "            await self._poll_guild(interaction.guild_id, config)",
    ),
]

# ----------------------------------------------------------------------------
# cogs/warroom.py
# ----------------------------------------------------------------------------

WARROOM_EDITS = [
    (
        "        created = 0\n"
        "        for enemy_id, enemy in by_enemy.items():\n"
        "            room = await database.get_war_room(guild_id, enemy_id)\n",
        "        created = 0\n"
        "        # egress_patch: one query for every room instead of one per enemy.\n"
        "        rooms_now = None\n"
        "        try:\n"
        "            loaded = await database.get_all_war_rooms(guild_id)\n"
        "            if isinstance(loaded, list):\n"
        '                rooms_now = {int(r["enemy_nation_id"]): r for r in loaded}\n'
        "        except Exception:\n"
        "            rooms_now = None\n"
        "        for enemy_id, enemy in by_enemy.items():\n"
        "            if rooms_now is not None:\n"
        "                room = rooms_now.get(int(enemy_id))\n"
        "            else:\n"
        "                room = await database.get_war_room(guild_id, enemy_id)\n",
    ),
]

# ----------------------------------------------------------------------------
# runner
# ----------------------------------------------------------------------------

PLAN = [
    ("utils/database.py", DB_EDITS, DB_APPEND, "egress-reduction layer"),
    ("utils/sphere_db.py", SPHERE_DB_EDITS, SPHERE_DB_APPEND, "egress-reduction layer"),
    ("cogs/sphere.py", SPHERE_COG_EDITS, None, "egress_patch"),
    ("cogs/alerts.py", ALERTS_EDITS, None, "egress_patch"),
    ("cogs/warroom.py", WARROOM_EDITS, None, "egress_patch"),
]


def main():
    results = {}
    problems = []
    for path, edits, append, marker in PLAN:
        if not os.path.isfile(path):
            problems.append(f"{path}: file not found (run this from the repo root)")
            continue
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
        if marker in text:
            print(f"skip   {path}: already patched")
            continue
        new_text = text
        for i, (old, new) in enumerate(edits, 1):
            count = new_text.count(old)
            if count != 1:
                problems.append(
                    f"{path}: edit #{i} matched {count} times (expected 1): {old.strip().splitlines()[0][:90]}"
                )
                continue
            new_text = new_text.replace(old, new, 1)
        if append:
            new_text = new_text.rstrip("\n") + "\n" + append
        results[path] = new_text

    if problems:
        print("\nNOTHING WAS WRITTEN. These edits did not match your current files:")
        for p in problems:
            print("  -", p)
        print("\nThe repo has probably changed since this patch was made. Send me the output above.")
        sys.exit(1)

    if CHECK_ONLY:
        print("\nCheck passed: every edit matches exactly once. Nothing written.")
        return

    written = []
    try:
        for path, new_text in results.items():
            shutil.copyfile(path, path + ".bak_egress")
            written.append(path)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(new_text)
            py_compile.compile(path, doraise=True)
            print(f"patched {path}  (backup: {path}.bak_egress)")
    except Exception as exc:  # restore everything on any failure
        print(f"\nFAILED ({exc}). Restoring originals...")
        for path in written:
            shutil.copyfile(path + ".bak_egress", path)
        sys.exit(1)

    print("\nDone. Next: git diff, then commit and push the changed files.")
    print("Roll back any time with: cp <file>.bak_egress <file>")


if __name__ == "__main__":
    main()
