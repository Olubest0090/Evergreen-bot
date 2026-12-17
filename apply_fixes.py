#!/usr/bin/env python3
"""
Evergreen-bot fix pack (2026-11-05)

Run from the repo root (the folder that contains bot.py and cogs/):

    python3 apply_fixes.py --check   # dry run: tests every patch, changes nothing
    python3 apply_fixes.py           # apply

All-or-nothing: if any patch cannot find its place, or any patched file fails
to compile, NOTHING is written. Re-running is safe (applied patches are skipped).
To undo after applying:  git checkout -- .

What it fixes
  BUGS
   1. Auto-counter DMs never sent (now capped at 5 per war)  (alerts.py)
   2. "Active in 7 days" never filtered anyone         (pw_api.py)
   3. /waradvice crash on inactive enemies             (waradvisor.py)
   4. Objective buttons dying after a restart          (waradvisor.py)
   5. /bloc autosync false being ignored               (coalitions.py)
   6. /warroom delete planning:N never firing          (warroom.py)
  RISKS
   7. API call volume (shared 100s cache, fresh=True when it matters) (pw_api.py)
   8. Empty API answer treated as "no wars"            (pw_api.py)
   9. Dead-alliance cleanup needs 3 misses in a row    (coalitions.py)
  10. DNR top-X id type mismatch                       (coalitions.py)
  11. print() output missing from Render logs          (bot.py)
  12. "\\~" SyntaxWarnings                             (all .py)
  NEW / REWORKED COMMANDS
  13. /warroom cleanup  - safer, dry_run, also removes rooms whose enemy is
      inactive 7+ days
  14. /warroom sweep    - finds old war-room channels the bot no longer tracks
      (the ~40 orphans in Evergreen War Machine). Lists first; delete:True to remove.
"""

import re
import sys
import warnings
from pathlib import Path

CHECK_ONLY = "--check" in sys.argv
ROOT = Path.cwd()

texts: dict = {}
orig: dict = {}
report: list = []  # (status, file, name)


def load(path):
    if path not in texts:
        p = ROOT / path
        if not p.exists():
            print(f"ERROR: {path} not found. Run this from the repo root.")
            sys.exit(1)
        s = p.read_text(encoding="utf-8")
        orig[path] = s
        texts[path] = s
    return texts[path]


def patch(path, name, old, new, skip_if=None):
    s = load(path)
    already = skip_if(s) if skip_if else (new in s)
    if already:
        report.append(("skip", path, name))
        return
    n = s.count(old)
    if n != 1:
        report.append(("FAIL", path, f"{name}  (anchor found {n}x, need exactly 1)"))
        return
    texts[path] = s.replace(old, new, 1)
    report.append(("ok", path, name))


def rpatch(path, name, pattern, repl, skip_if, flags=re.M):
    s = load(path)
    if skip_if(s):
        report.append(("skip", path, name))
        return
    new, n = re.subn(pattern, repl, s, flags=flags)
    if n != 1:
        report.append(("FAIL", path, f"{name}  (pattern matched {n}x, need exactly 1)"))
        return
    texts[path] = new
    report.append(("ok", path, name))


# --------------------------------------------------------------------------
# utils/pw_api.py
# --------------------------------------------------------------------------
PW = "utils/pw_api.py"

rpatch(
    PW, "pw_api: import time",
    r"^import os$", "import os\nimport time",
    skip_if=lambda s: re.search(r"^import time$", s, re.M) is not None,
)

rpatch(
    PW, "pw_api: cache storage",
    r'^(?P<i>[ ]+)self\._api_key = os\.environ\["PNW_API_KEY"\]\n',
    lambda m: m.group(0)
    + f"{m.group('i')}self._cache: dict = {{}}\n"
    + f"{m.group('i')}self._locks: dict = {{}}\n",
    skip_if=lambda s: "self._cache" in s,
)

CACHED_HELPER = r'''    async def _cached(self, key, ttl: float, factory):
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

'''
GET_NATION = "    async def get_nation(self, nation_id: int) -> dict | None:\n"
patch(
    PW, "pw_api: _cached helper",
    GET_NATION, CACHED_HELPER + GET_NATION,
    skip_if=lambda s: "async def _cached(" in s,
)

patch(
    PW, "pw_api: cache get_active_wars (fresh=True bypasses)",
    "    async def get_active_wars(self, alliance_id: int) -> list[dict]:\n",
    r'''    async def get_active_wars(self, alliance_id: int, fresh: bool = False) -> list[dict]:
        """Cached ~100s so the alert loop and war-room loops share one call.
        Pass fresh=True to force a live fetch."""
        key = ("wars", int(alliance_id))
        if fresh:
            self._cache.pop(key, None)
        wars = await self._cached(key, 100, lambda: self._get_active_wars_uncached(alliance_id))
        return list(wars)

    async def _get_active_wars_uncached(self, alliance_id: int) -> list[dict]:
''',
    skip_if=lambda s: "_get_active_wars_uncached" in s,
)

patch(
    PW, "pw_api: empty alliance answer raises instead of 'no wars'",
    "        if not alliances:\n            return []\n\n        wars = []\n",
    '        if not alliances:\n'
    '            # An empty answer is NOT "no wars": callers delete things based on this.\n'
    '            raise PWApiError(f"API returned no data for alliance {alliance_id}")\n\n'
    '        wars = []\n',
    skip_if=lambda s: "API returned no data for alliance" in s,
)

patch(
    PW, "pw_api: members query includes last_active",
    "                spies\n                discord\n                cities { id }\n",
    "                spies\n                discord\n                last_active\n                cities { id }\n",
    skip_if=lambda s: "                discord\n                last_active\n" in s,
)

# --------------------------------------------------------------------------
# cogs/alerts.py
# --------------------------------------------------------------------------
AL = "cogs/alerts.py"

rpatch(
    AL, "alerts: members store",
    r"^(?P<i>[ ]+)self\.bot = bot\n(?P=i)self\.poll_wars\.start\(\)",
    lambda m: f"{m.group('i')}self.bot = bot\n"
    f"{m.group('i')}self._members_by_guild: dict = {{}}\n"
    f"{m.group('i')}self.poll_wars.start()",
    skip_if=lambda s: "self._members_by_guild: dict" in s,
)

patch(
    AL, "alerts: remember members each poll",
    "        wars = list(wars_by_id.values())\n",
    "        wars = list(wars_by_id.values())\n"
    "        self._members_by_guild[int(guild_id)] = members\n",
    skip_if=lambda s: "self._members_by_guild[int(guild_id)] = members" in s,
)

rpatch(
    AL, "alerts: auto-counter reads the stored members",
    r'members = getattr\(self, "_cached_members", None\) or \[\]',
    "members = self._members_by_guild.get(int(guild_id), [])",
    skip_if=lambda s: '"_cached_members"' not in s,
)

rpatch(
    AL, "alerts: /alerts refresh forces a live fetch",
    r"(await self\.bot\.pw_client\.get_active_wars\(alliance_id)(\)\n[ ]+defense_count)",
    lambda m: m.group(1) + ", fresh=True" + m.group(2),
    skip_if=lambda s: "get_active_wars(alliance_id, fresh=True)" in s,
)

patch(
    AL, "alerts: constant MAX_COUNTER_DMS",
    "POLL_INTERVAL_SECONDS = 90\n",
    "POLL_INTERVAL_SECONDS = 90\n"
    "MAX_COUNTER_DMS = 5  # auto-counter DMs per new defensive war\n",
    skip_if=lambda s: "MAX_COUNTER_DMS" in s,
)

rpatch(
    AL, "alerts: cap auto-counter DMs (feature was dead, would otherwise DM everyone who qualifies)",
    r"^(?P<i>[ ]+)candidates\.sort\(key=military_total, reverse=True\)\n",
    lambda m: m.group(0) + f"{m.group('i')}candidates = candidates[:MAX_COUNTER_DMS]\n",
    skip_if=lambda s: "candidates[:MAX_COUNTER_DMS]" in s,
)

rpatch(
    AL, "alerts: unknown Discord user no longer aborts the poll",
    r"^(?P<i>[ ]+)member_obj = self\.bot\.get_user\(discord_id\) or await self\.bot\.fetch_user\(discord_id\)\n",
    lambda m: (
        f"{m.group('i')}try:\n"
        f"{m.group('i')}    member_obj = self.bot.get_user(discord_id) or await self.bot.fetch_user(discord_id)\n"
        f"{m.group('i')}except discord.HTTPException:\n"
        f"{m.group('i')}    member_obj = None\n"
    ),
    skip_if=lambda s: "    member_obj = None\n" in s,
)

patch(
    AL, "alerts: any DM failure is reported, not fatal",
    "            except discord.Forbidden:\n",
    "            except (discord.Forbidden, discord.HTTPException):\n",
    skip_if=lambda s: "except (discord.Forbidden, discord.HTTPException):" in s,
)

# --------------------------------------------------------------------------
# cogs/coalitions.py
# --------------------------------------------------------------------------
CO = "cogs/coalitions.py"

rpatch(
    CO, "coalitions: treaty loop respects /bloc autosync",
    r'(?P<head>for config in configs:\n(?P<i>[ ]+)alliance_id = config\.get\("alliance_id"\)\n'
    r"[ ]+if not alliance_id:\n[ ]+continue\n)(?P=i)await self\._sync_guild_treaties\(",
    lambda m: m.group("head")
    + f'{m.group("i")}if not config.get("auto_sync_treaties"):\n'
    + f'{m.group("i")}    continue  # respect /bloc autosync (default is off)\n'
    + f'{m.group("i")}await self._sync_guild_treaties(',
    skip_if=lambda s: 'config.get("auto_sync_treaties"):\n' in s and "respect /bloc autosync" in s,
)

rpatch(
    CO, "coalitions: strike counter storage",
    r"^(?P<i>[ ]+)self\.sync_treaties\.start\(\)\n",
    lambda m: f"{m.group('i')}self._dead_strikes: dict = {{}}\n" + m.group(0),
    skip_if=lambda s: "self._dead_strikes: dict" in s,
)

rpatch(
    CO, "coalitions: dead alliance needs 3 misses in a row",
    r"(?P<i>[ ]+)checked\[aid\] = result is not None\n(?P<j>[ ]+)if not checked\[aid\]:\n",
    lambda m: (
        f"{m.group('i')}checked[aid] = result is not None\n"
        f"{m.group('i')}if checked[aid]:\n"
        f"{m.group('i')}    self._dead_strikes.pop(aid, None)\n"
        f"{m.group('i')}else:\n"
        f"{m.group('i')}    self._dead_strikes[aid] = self._dead_strikes.get(aid, 0) + 1\n"
        f"{m.group('j')}if not checked[aid] and self._dead_strikes.get(aid, 0) >= 3:\n"
    ),
    skip_if=lambda s: "self._dead_strikes.get(aid, 0) >= 3" in s,
)

rpatch(
    CO, "coalitions: DNR top-X compares ids as text",
    r'any\(a\["id"\] == alliance_id for a in top_alliances\)',
    'any(str(a["id"]) == str(alliance_id) for a in top_alliances)',
    skip_if=lambda s: 'str(a["id"]) == str(alliance_id)' in s,
)

# --------------------------------------------------------------------------
# cogs/waradvisor.py
# --------------------------------------------------------------------------
WA = "cogs/waradvisor.py"

rpatch(
    WA, "waradvisor: /waradvice no longer crashes on inactive enemies",
    r"lines = _stack_orders\(fighters, def_n, objective\)\n[ \t]+if inactive:\n[ \t]+lines\.insert\([^\n]*\)\n",
    "lines = _stack_orders(fighters, def_n, objective)\n",
    skip_if=lambda s: "lines.insert(1" not in s,
)

OBJECTIVE_BLOCK = r'''OBJ_BUTTONS = {
    "abg": (OBJ_AIR_BLOCKADE_GROUND, "Air \u2192 Blockade \u2192 Ground", discord.ButtonStyle.primary),
    "ag": (OBJ_AIR_GROUND, "Air \u2192 Ground", discord.ButtonStyle.secondary),
    "bg": (OBJ_BLOCKADE_GROUND, "Blockade \u2192 Ground", discord.ButtonStyle.secondary),
    "g": (OBJ_GROUND, "Ground focus", discord.ButtonStyle.secondary),
}


class ObjectiveButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"wobj:(?P<code>[a-z]+):(?P<gid>[0-9]+):(?P<eid>[0-9]+)",
):
    """Objective button whose custom_id carries guild + enemy, so it keeps
    working after the bot restarts (registered via add_dynamic_items)."""

    def __init__(self, code: str, guild_id: int, enemy_id: int):
        _key, label, style = OBJ_BUTTONS[code]
        super().__init__(
            discord.ui.Button(
                label=label,
                style=style,
                custom_id=f"wobj:{code}:{guild_id}:{enemy_id}",
            )
        )
        self.code = code
        self.guild_id = guild_id
        self.enemy_id = enemy_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        return cls(match["code"], int(match["gid"]), int(match["eid"]))

    async def callback(self, interaction: discord.Interaction):
        key = OBJ_BUTTONS[self.code][0]
        await database.set_war_room_objective(self.guild_id, self.enemy_id, key)
        label = OBJ_LABELS.get(key, key)
        await interaction.response.send_message(
            f"Objective set: **{label}**\nRun `/waradvice` for stack orders."
        )


class ObjectiveView(discord.ui.View):
    def __init__(self, guild_id: int, enemy_nation_id: int):
        super().__init__(timeout=None)
        for code in OBJ_BUTTONS:
            self.add_item(ObjectiveButton(code, int(guild_id), int(enemy_nation_id)))


'''


def slice_objective_view():
    path = WA
    s = load(path)
    if "class ObjectiveButton(" in s:
        report.append(("skip", path, "waradvisor: persistent objective buttons"))
        return
    m = re.search(r"^class ObjectiveView\(discord\.ui\.View\):\n", s, re.M)
    if not m:
        report.append(("FAIL", path, "waradvisor: persistent objective buttons (class ObjectiveView not found)"))
        return
    end = re.search(r"\n(?=\S)", s[m.end():])
    if not end:
        report.append(("FAIL", path, "waradvisor: persistent objective buttons (end of class not found)"))
        return
    stop = m.end() + end.end()
    needed = ("OBJ_AIR_BLOCKADE_GROUND", "OBJ_AIR_GROUND", "OBJ_BLOCKADE_GROUND", "OBJ_GROUND", "OBJ_LABELS")
    missing = [n for n in needed if n not in s]
    if missing:
        report.append(("FAIL", path, f"waradvisor: persistent objective buttons (constants missing: {missing})"))
        return
    texts[path] = s[: m.start()] + OBJECTIVE_BLOCK + s[stop:]
    report.append(("ok", path, "waradvisor: persistent objective buttons"))


slice_objective_view()

rpatch(
    WA, "waradvisor: register dynamic buttons at startup",
    r"self\.bot\.add_view\(ObjectiveView\(0, 0\)\)[^\n]*",
    "self.bot.add_dynamic_items(ObjectiveButton)",
    skip_if=lambda s: "add_dynamic_items(ObjectiveButton)" in s,
)

# --------------------------------------------------------------------------
# cogs/warroom.py
# --------------------------------------------------------------------------
WR = "cogs/warroom.py"

rpatch(
    WR, "warroom: imports",
    r"^import discord\n",
    "import asyncio\nimport re\n\nimport discord\n",
    skip_if=lambda s: re.search(r"^import asyncio$", s, re.M) is not None
    and re.search(r"^import re$", s, re.M) is not None,
)

ROOM_RE_BLOCK = r'''INACTIVITY_CUTOFF_DAYS = 7

# Names the bot gives war rooms: c12-enemyname (current) or enemyname-123456 (older)
ROOM_NAME_RE = re.compile(r"^(c\d+-.+|.+-\d{5,})$")
'''
rpatch(
    WR, "warroom: room-name pattern",
    r"^INACTIVITY_CUTOFF_DAYS = 7\n",
    lambda m: ROOM_RE_BLOCK,
    skip_if=lambda s: "ROOM_NAME_RE" in s,
)

CLEANUP_SWEEP = r'''    @warroom_group.command(
        name="cleanup",
        description="Delete war rooms with no active enemy (and rooms whose enemy is inactive 7+ days)",
    )
    @app_commands.describe(
        dry_run="Only list what would be deleted",
        include_inactive="Also delete rooms whose enemy has been inactive 7+ days (default: yes)",
        force="Go ahead even if the API reports zero active wars",
    )
    async def warroom_cleanup(
        self,
        interaction: discord.Interaction,
        dry_run: bool = False,
        include_inactive: bool = True,
        force: bool = False,
    ):
        await interaction.response.defer(thinking=True)
        try:
            guild = interaction.guild
            gid = interaction.guild_id
            config = await database.get_alerts_config(gid)
            alliance_id = config.get("alliance_id") if config else None
            if not alliance_id:
                return await interaction.followup.send(
                    embed=embeds.error("No alliance", "Set alliance in alerts config first.")
                )

            wars = await self.bot.pw_client.get_active_wars(alliance_id, fresh=True)
            if not wars and not force:
                return await interaction.followup.send(
                    embed=embeds.error(
                        "No wars returned",
                        "The API reports zero active wars, so I stopped instead of deleting "
                        "every room. If every war really ended, run again with force:True.",
                    )
                )

            active = set()
            for war in wars:
                enemy = war.get("attacker") if war.get("_side") == "defense" else war.get("defender")
                if not enemy or not enemy.get("id"):
                    continue
                if include_inactive and is_inactive(enemy.get("last_active")):
                    continue
                active.add(int(enemy["id"]))

            rooms = await database.get_all_war_rooms(gid)
            if not isinstance(rooms, list):
                raise RuntimeError(f"Database returned: {str(rooms)[:200]}")
            stale = [r for r in rooms if int(r["enemy_nation_id"]) not in active]

            if dry_run:
                names = []
                for r in stale:
                    ch = guild.get_channel(int(r["channel_id"]))
                    names.append(f"#{ch.name}" if ch else f"(channel gone, enemy {r['enemy_nation_id']})")
                text = "\n".join(names) or "Nothing to delete."
                return await interaction.followup.send(
                    embed=embeds.info(f"Dry run: {len(stale)} room(s) would be deleted", text[:3800])
                )

            closed = failed = 0
            for room in stale:
                eid = int(room["enemy_nation_id"])
                ch = guild.get_channel(int(room["channel_id"]))
                if ch:
                    try:
                        await ch.delete(reason=f"/warroom cleanup by {interaction.user}")
                    except discord.NotFound:
                        pass
                    except discord.HTTPException as e:
                        print(f"[warroom] cleanup could not delete #{ch.name}: {e}")
                        failed += 1
                        continue
                await database.delete_war_room(gid, eid)
                closed += 1
                await asyncio.sleep(1)

            msg = f"Deleted **{closed}** room(s). Rooms with a live, active enemy were left alone."
            if failed:
                msg += f"\n{failed} could not be deleted (check the bot's Manage Channels permission)."
            await interaction.followup.send(embed=embeds.success("War room cleanup", msg))
        except Exception as e:
            import traceback

            traceback.print_exc()
            await interaction.followup.send(embed=embeds.error("Cleanup failed", str(e)[:300]))

    @warroom_group.command(
        name="sweep",
        description="Find old war-room channels the bot no longer tracks (and optionally delete them)",
    )
    @app_commands.describe(delete="False = just list them (default). True = delete them.")
    async def warroom_sweep(self, interaction: discord.Interaction, delete: bool = False):
        await interaction.response.defer(thinking=True)
        try:
            guild = interaction.guild
            gid = interaction.guild_id
            brackets = await database.list_brackets(gid)
            rooms = await database.get_all_war_rooms(gid)
            if not isinstance(brackets, list) or not isinstance(rooms, list):
                raise RuntimeError("Database returned an unexpected answer.")
            labels = {str(b["label"]).strip().lower() for b in brackets}
            tracked = {int(r["channel_id"]) for r in rooms}

            categories, orphans = [], []
            for cat in guild.categories:
                name = cat.name.strip().lower()
                if name not in labels and not name.startswith("warcat"):
                    continue
                categories.append(cat)
                for ch in cat.text_channels:
                    if ch.id not in tracked and ROOM_NAME_RE.match(ch.name):
                        orphans.append(ch)

            if not delete:
                lines = [f"#{c.name}  ({c.category.name})" for c in orphans]
                text = "\n".join(lines) or "No untracked war-room channels found."
                tail = (
                    "\n\nRun again with delete:True to remove them. Any that belong to a live "
                    "war are re-created automatically within a couple of minutes."
                )
                return await interaction.followup.send(
                    embed=embeds.info(f"{len(orphans)} untracked war-room channel(s)", text[:3500] + tail)
                )

            deleted = failed = 0
            for ch in orphans:
                try:
                    await ch.delete(reason=f"/warroom sweep by {interaction.user}")
                    deleted += 1
                except discord.NotFound:
                    deleted += 1
                except discord.HTTPException as e:
                    print(f"[warroom] sweep could not delete #{ch.name}: {e}")
                    failed += 1
                await asyncio.sleep(1)

            removed_cats = 0
            for cat in categories:
                fresh = guild.get_channel(cat.id)
                if fresh and not fresh.channels:
                    try:
                        await fresh.delete(reason=f"/warroom sweep by {interaction.user}")
                        removed_cats += 1
                    except discord.HTTPException:
                        pass

            msg = f"Deleted **{deleted}** channel(s) and **{removed_cats}** empty categor(ies)."
            if failed:
                msg += f"\n{failed} failed (check the bot's Manage Channels permission)."
            await interaction.followup.send(embed=embeds.success("War room sweep", msg))
        except Exception as e:
            import traceback

            traceback.print_exc()
            await interaction.followup.send(embed=embeds.error("Sweep failed", str(e)[:300]))

'''


def slice_cleanup():
    path = WR
    s = load(path)
    if 'name="sweep"' in s:
        report.append(("skip", path, "warroom: hardened /warroom cleanup + /warroom sweep"))
        return
    m = re.search(r'^    @warroom_group\.command\(\s*name="cleanup"', s, re.M)
    d = s.find("    async def warroom_cleanup(", m.start()) if m else -1
    if not m or d < 0:
        report.append(("FAIL", path, "warroom: hardened /warroom cleanup (original command not found)"))
        return
    nxt = re.search(r"\n(?=    (?:@|async def |def ))", s[d + 10:])
    if not nxt:
        report.append(("FAIL", path, "warroom: hardened /warroom cleanup (end of command not found)"))
        return
    stop = d + 10 + nxt.end()
    for needed in ("is_inactive", "embeds", "database"):
        if needed not in s:
            report.append(("FAIL", path, f"warroom: hardened /warroom cleanup ({needed} missing)"))
            return
    texts[path] = s[: m.start()] + CLEANUP_SWEEP + s[stop:]
    report.append(("ok", path, "warroom: hardened /warroom cleanup + /warroom sweep"))


slice_cleanup()

SCHEDULED = r'''    async def _run_scheduled_deletes(self, guild: discord.Guild) -> None:
        """Runs each loop cycle: delete rooms whose /warroom delete timer is up."""
        sched = getattr(self, "_scheduled_deletes", None)
        if not sched:
            return
        now = datetime.now(timezone.utc)
        for key, (when, channel_id) in list(sched.items()):
            if key[0] != guild.id or when > now:
                continue
            sched.pop(key, None)
            ch = guild.get_channel(int(channel_id))
            if ch:
                try:
                    await ch.delete(reason="Scheduled /warroom delete")
                except discord.NotFound:
                    pass
                except discord.HTTPException as e:
                    print(f"[warroom] scheduled delete failed: {e}")
                    continue
            try:
                await database.delete_war_room(guild.id, int(key[1]))
            except Exception as e:
                print(f"[warroom] scheduled delete db error: {e}")

'''


def add_scheduled_deletes():
    path = WR
    s = load(path)
    if "async def _run_scheduled_deletes" in s:
        report.append(("skip", path, "warroom: _run_scheduled_deletes"))
        return
    m = re.search(r"^    @warroom_loop\.before_loop", s, re.M)
    if not m:
        report.append(("FAIL", path, "warroom: _run_scheduled_deletes (before_loop anchor not found)"))
        return
    texts[path] = s[: m.start()] + SCHEDULED + s[m.start():]
    report.append(("ok", path, "warroom: _run_scheduled_deletes"))


add_scheduled_deletes()

# --------------------------------------------------------------------------
# bot.py
# --------------------------------------------------------------------------
rpatch(
    "bot.py", "bot: line-buffer stdout so print() reaches Render logs",
    r"^load_dotenv\(\)\n",
    "load_dotenv()\n\nimport sys  # noqa: E402\n\n"
    "sys.stdout.reconfigure(line_buffering=True)  # print() shows up in Render logs right away\n",
    skip_if=lambda s: "sys.stdout.reconfigure" in s,
)

# --------------------------------------------------------------------------
# "\~" SyntaxWarnings: only touch lines Python itself warns about.
# "\~" -> "\\~" produces the identical string, so behaviour does not change.
# --------------------------------------------------------------------------
def fix_tildes():
    files = ["bot.py"]
    for folder in ("cogs", "utils"):
        d = ROOT / folder
        if d.exists():
            files += [f"{folder}/{p.name}" for p in sorted(d.glob("*.py"))]
    fixed = 0
    for path in files:
        if not (ROOT / path).exists():
            continue
        s = load(path)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                compile(s, path, "exec")
            except SyntaxError:
                continue
        bad = sorted({
            w.lineno for w in caught
            if "escape sequence" in str(w.message) and w.lineno
        })
        if not bad:
            continue
        lines = s.split("\n")
        changed = 0
        for ln in bad:
            new = re.sub(r"(?<!\\)\\~", lambda _m: "\\\\~", lines[ln - 1])
            if new != lines[ln - 1]:
                lines[ln - 1] = new
                changed += 1
        if changed:
            texts[path] = "\n".join(lines)
            fixed += changed
            report.append(("ok", path, f"escape-sequence warnings fixed on {changed} line(s)"))
    if not fixed:
        report.append(("skip", "(all files)", "escape-sequence warnings"))


fix_tildes()

# --------------------------------------------------------------------------
# Verify + write
# --------------------------------------------------------------------------
failures = [r for r in report if r[0] == "FAIL"]
for status, path, name in report:
    mark = {"ok": "[ok]  ", "skip": "[skip]", "FAIL": "[FAIL]"}[status]
    print(f"{mark} {path}: {name}")

if failures:
    print("\nNothing was written. Fix the FAIL lines above (send them to Claude) and re-run.")
    sys.exit(1)

compile_errors = []
for path, text in texts.items():
    if text == orig.get(path):
        continue
    try:
        compile(text, path, "exec")
    except SyntaxError as e:
        compile_errors.append(f"{path}: line {e.lineno}: {e.msg}")

if compile_errors:
    print("\nA patched file would not compile. Nothing was written:")
    for line in compile_errors:
        print("  " + line)
    sys.exit(1)

changed_files = [p for p, t in texts.items() if t != orig.get(p)]
if CHECK_ONLY:
    print(f"\n--check passed. {len(changed_files)} file(s) would change: {', '.join(changed_files) or 'none'}")
    sys.exit(0)

for path in changed_files:
    (ROOT / path).write_text(texts[path], encoding="utf-8")

print(f"\nDone. {len(changed_files)} file(s) changed: {', '.join(changed_files) or 'none'}")
if changed_files:
    print("Review with:  git diff --stat")
    print("Then:         git add -A && git commit -m 'Fix pack: bugs, API caching, cleanup + sweep' && git push origin main")
