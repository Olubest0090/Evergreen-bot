"""
/conflict and /warstats — conflict management and war performance tracking.

Also runs a background recorder that writes every war involving the tracked
alliances to war_records. The recorder adds NO new Politics & War API calls for
discovery: it reuses pw_client.get_active_wars(), which is cached and shared with
the alert loop. Extra calls happen only when a war has ended and its attack log is
read once (a few per cycle at most, with backoff).

Nothing here posts alerts, and nothing here touches the alert or war room loops.
"""
from __future__ import annotations

import logging
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils import conflict_db, database, embeds, watched_db, war_math
from utils.war_records import (
    clean, finalize_fields, fmt_date, history_line, pick_conflict, war_row_from_api, now_utc,
)

log = logging.getLogger("evergreen-bot.conflicts")

POLL_INTERVAL_SECONDS = 90
CONFIG_TTL = 300
LIST_TTL = 120
ROSTER_TTL = 60
BACKFILL_EVERY = 600
MISSING_CYCLES_BEFORE_CHECK = 2          # a war must be absent from the API twice in a row
MAX_FINALIZE_PER_CYCLE = 4               # bounds the extra API calls
FINALIZE_BACKOFF = (300, 900, 2700, 7200, 21600, 21600, 43200, 43200)  # seconds between failed tries
NOT_ENDED_RECHECK = 1800                 # war left our alliance list but is not over yet

ATTACK_FIELDS = (
    "id date type att_id def_id victor moneystolen infra_destroyed_value attcas1 attcas2 defcas1 defcas2"
)
WAR_QUERY = (
    "query($id: [Int]) { wars(id: $id, first: 1) { data { id turns_left att_id def_id "
    "attacks { " + ATTACK_FIELDS + " } } } }"
)
NATION_WARS_QUERY = (
    "query($id: [Int]) { nations(id: $id, first: 1) { data { id offensive_wars { id turns_left att_id def_id "
    "attacks { " + ATTACK_FIELDS + " } } } } }"
)

ROLE_CHOICES = [
    app_commands.Choice(name="Friendly (our alliance)", value="friendly"),
    app_commands.Choice(name="Allied", value="allied"),
    app_commands.Choice(name="Enemy", value="enemy"),
    app_commands.Choice(name="Neutral", value="neutral"),
]
STATUS_CHOICES = [
    app_commands.Choice(name="Draft", value="draft"),
    app_commands.Choice(name="Active", value="active"),
    app_commands.Choice(name="Completed", value="completed"),
    app_commands.Choice(name="Archived", value="archived"),
]
CATEGORY_CHOICES = [app_commands.Choice(name=label, value=key)
                    for key, label in war_math.LEADERBOARD_CATEGORIES.items()]

ROLE_ORDER = ("friendly", "allied", "enemy", "neutral")
ROLE_LABEL = {"friendly": "Friendly", "allied": "Allied", "enemy": "Enemy", "neutral": "Neutral"}


# --------------------------------------------------------------------------
# conflict picker (dropdown) for /warstats conflict
# --------------------------------------------------------------------------
class ConflictPicker(discord.ui.View):
    def __init__(self, cog: "Conflicts", user_id: int, conflicts: list):
        super().__init__(timeout=120)
        self.cog = cog
        self.user_id = user_id
        options = [
            discord.SelectOption(label=c["name"][:100], value=str(c["id"]),
                                 description=f"{c['status']} · from {fmt_date(c['start_date'])}"[:100])
            for c in conflicts[:25]
        ]
        self.select = discord.ui.Select(placeholder="Choose a conflict to analyse", options=options)
        self.select.callback = self._picked
        self.add_item(self.select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("This menu belongs to someone else.", ephemeral=True)
            return False
        return True

    async def _picked(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            conflict = await conflict_db.get_conflict(interaction.guild_id, int(self.select.values[0]))
            if not conflict:
                await interaction.edit_original_response(
                    embed=embeds.error("Conflict Not Found", "It may have been removed."), view=None)
                return
            embed = await self.cog.conflict_stats_embed(interaction.guild_id, conflict)
            await interaction.edit_original_response(embed=embed, view=None)
        except Exception as e:
            log.exception("conflict picker failed")
            await interaction.edit_original_response(embed=embeds.error("Could Not Load Stats", str(e)[:400]), view=None)


# --------------------------------------------------------------------------
# cog
# --------------------------------------------------------------------------
class Conflicts(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._init_state()
        self.record_wars.start()

    def _init_state(self):
        self._cfg_cache: tuple = (0.0, [])
        self._watched_cache: dict = {}
        self._roster_cache: dict = {}
        self._ac_cache: dict = {}
        self._active: dict = {}        # guild_id -> {war_id: {"att": id, "def": id}}
        self._missing: dict = {}       # (guild_id, war_id) -> consecutive cycles absent
        self._pending: dict = {}       # (guild_id, war_id) -> {"next": monotonic, "tries": n}
        self._last_backfill: dict = {}

    def cog_unload(self):
        self.record_wars.cancel()

    # ---- permissions ------------------------------------------------------
    async def _is_officer(self, interaction: discord.Interaction) -> bool:
        member = interaction.user
        if not interaction.guild or not isinstance(member, discord.Member):
            return False
        if member.guild_permissions.administrator:
            return True
        ma_role = await database.get_guild_role(interaction.guild_id, "MA")
        return bool(ma_role and any(r.id == ma_role for r in member.roles))

    async def _deny(self, interaction: discord.Interaction):
        await interaction.response.send_message(
            embed=embeds.error("Officers Only", "This needs the Military Affairs role or administrator permission."),
            ephemeral=True,
        )

    # ---- caches -------------------------------------------------------------
    def _invalidate(self, guild_id: int):
        self._roster_cache.pop(guild_id, None)
        self._ac_cache.pop(guild_id, None)

    async def _configs(self) -> list:
        ts, rows = self._cfg_cache
        if time.monotonic() - ts < CONFIG_TTL and rows:
            return rows
        rows = await database.get_all_alerts_configs()
        if isinstance(rows, list):
            self._cfg_cache = (time.monotonic(), rows)
            return rows
        return self._cfg_cache[1]

    async def tracked_alliance_ids(self, guild_id: int, config: dict) -> list:
        """Same alliance set the alert loop watches (main + opted-in allies + /alerts addalliance)."""
        primary = config.get("alliance_id")
        if not primary:
            return []
        ids = [int(primary)]
        if config.get("include_allied_alliances"):
            try:
                for row in await database.list_coalitions(guild_id, "ALLIES"):
                    if int(row["alliance_id"]) not in ids:
                        ids.append(int(row["alliance_id"]))
            except Exception:
                log.exception("could not load allied alliances for guild %s", guild_id)
        hit = self._watched_cache.get(guild_id)
        if hit and time.monotonic() - hit[0] < LIST_TTL:
            watched = hit[1]
        else:
            try:
                watched = [int(r["alliance_id"]) for r in await watched_db.list_watched(guild_id)]
            except Exception:
                log.exception("could not load watched alliances for guild %s", guild_id)
                watched = hit[1] if hit else []
            self._watched_cache[guild_id] = (time.monotonic(), watched)
        for aid in watched:
            if aid not in ids:
                ids.append(aid)
        return ids

    async def _roster(self, guild_id: int) -> list:
        """[(conflict, {alliance_id: role})] for ACTIVE conflicts, newest first."""
        hit = self._roster_cache.get(guild_id)
        if hit and time.monotonic() - hit[0] < ROSTER_TTL:
            return hit[1]
        roster = []
        for conflict in await conflict_db.list_conflicts(guild_id, ["active"]):
            alliances = await conflict_db.list_conflict_alliances(conflict["id"])
            roster.append((conflict, {int(a["alliance_id"]): a["role"] for a in alliances}))
        self._roster_cache[guild_id] = (time.monotonic(), roster)
        return roster

    # ---- recorder -----------------------------------------------------------
    @tasks.loop(seconds=POLL_INTERVAL_SECONDS)
    async def record_wars(self):
        try:
            for config in await self._configs():
                if not config.get("alliance_id"):
                    continue
                try:
                    await self._record_guild(int(config["guild_id"]), config)
                except Exception:
                    log.exception("war recorder failed for guild %s", config.get("guild_id"))
            await self._process_pending()
        except Exception:
            log.exception("war recorder cycle failed")

    @record_wars.before_loop
    async def _before_record(self):
        await self.bot.wait_until_ready()

    async def _record_guild(self, guild_id: int, config: dict):
        if guild_id not in self._active:
            rows = await conflict_db.list_active_wars(guild_id)  # raises on failure: nothing is guessed
            self._active[guild_id] = {
                int(r["war_id"]): {"att": r["att_nation_id"], "def": r["def_nation_id"]} for r in rows
            }
        known = self._active[guild_id]

        active_now: dict = {}
        all_ok = True
        for aid in await self.tracked_alliance_ids(guild_id, config):
            try:
                for war in await self.bot.pw_client.get_active_wars(aid):
                    active_now[int(war["id"])] = war
            except Exception as e:
                all_ok = False  # an empty or failed answer is NOT "the wars ended"
                log.warning("war recorder: alliance %s fetch failed for guild %s: %s", aid, guild_id, e)

        new_ids = [wid for wid in active_now if wid not in known]
        if new_ids:
            try:
                roster = await self._roster(guild_id)
            except Exception:
                log.exception("could not load conflicts; new wars are recorded unassigned for now")
                roster = []
            for wid in new_ids:
                row = war_row_from_api(guild_id, active_now[wid])
                if row is None:
                    continue
                row["conflict_id"] = pick_conflict(row, roster, now_utc())
                try:
                    await conflict_db.insert_war_if_new(row)
                except Exception:
                    log.exception("could not record war %s", wid)
                    continue  # retried next cycle
                known[wid] = {"att": row["att_nation_id"], "def": row["def_nation_id"]}

        for wid in list(known):
            key = (guild_id, wid)
            if wid in active_now:
                self._missing.pop(key, None)
                self._pending.pop(key, None)
            elif all_ok:
                self._missing[key] = self._missing.get(key, 0) + 1
                if self._missing[key] >= MISSING_CYCLES_BEFORE_CHECK and key not in self._pending:
                    self._pending[key] = {"next": 0.0, "tries": 0}

        if time.monotonic() - self._last_backfill.get(guild_id, 0.0) >= BACKFILL_EVERY:
            self._last_backfill[guild_id] = time.monotonic()
            try:
                await self.assign_unassigned(guild_id)
            except Exception:
                log.exception("backfill failed for guild %s", guild_id)

    async def assign_unassigned(self, guild_id: int) -> int:
        roster = await self._roster(guild_id)
        if not roster:
            return 0
        count = 0
        for war in await conflict_db.list_unassigned_wars(guild_id):
            cid = pick_conflict(war, roster, war_math.parse_dt(war.get("first_seen_at")))
            if cid:
                await conflict_db.set_war_conflict(guild_id, int(war["war_id"]), cid)
                count += 1
        return count

    async def _fetch_war(self, war_id: int, attacker_id: int) -> dict | None:
        pw = self.bot.pw_client
        data = await pw._query(WAR_QUERY, {"id": [war_id]})
        rows = ((data.get("wars") or {}).get("data")) or []
        if rows:
            return rows[0]
        # fallback: the attacker's own war list also keeps recently ended wars
        data = await pw._query(NATION_WARS_QUERY, {"id": [attacker_id]})
        for nation in ((data.get("nations") or {}).get("data")) or []:
            for war in nation.get("offensive_wars") or []:
                if war_math.to_id(war.get("id")) == war_id:
                    return war
        return None

    async def _process_pending(self):
        now = time.monotonic()
        due = sorted((k for k, v in self._pending.items() if v["next"] <= now),
                     key=lambda k: self._pending[k]["next"])[:MAX_FINALIZE_PER_CYCLE]
        for guild_id, war_id in due:
            try:
                await self._finalize(guild_id, war_id)
            except Exception:
                log.exception("finalising war %s failed", war_id)

    async def _finalize(self, guild_id: int, war_id: int):
        key = (guild_id, war_id)
        state = self._pending.get(key)
        meta = self._active.get(guild_id, {}).get(war_id)
        if state is None or meta is None:
            self._pending.pop(key, None)
            return
        try:
            data = await self._fetch_war(war_id, meta["att"])
            if data is None:
                raise LookupError("war not returned by the API")
        except Exception as e:
            state["tries"] += 1
            if state["tries"] > len(FINALIZE_BACKOFF):
                log.warning("war %s: giving up, data unavailable (%s)", war_id, e)
                await self._close_unavailable(guild_id, war_id)
            else:
                state["next"] = time.monotonic() + FINALIZE_BACKOFF[state["tries"] - 1]
                log.warning("war %s: attack log not available yet (%s); retry %s", war_id, e, state["tries"])
            return

        attacks = data.get("attacks")
        summary = war_math.summarise_attacks(attacks, meta["att"], meta["def"])
        result, source = war_math.derive_result(meta["att"], meta["def"], summary, data.get("turns_left"))
        if result is None:
            state["next"] = time.monotonic() + NOT_ENDED_RECHECK  # not over: keep it active
            return
        fields = finalize_fields(summary, result, source, attacks_available=attacks is not None)
        await conflict_db.finalize_war(guild_id, war_id, fields)  # False = already closed: also fine
        self._active[guild_id].pop(war_id, None)
        self._pending.pop(key, None)
        self._missing.pop(key, None)

    async def _close_unavailable(self, guild_id: int, war_id: int):
        fields = {"status": "ended", "result": "unknown", "result_source": "unavailable",
                  "data_quality": "unavailable", "ended_observed_at": now_utc().isoformat()}
        await conflict_db.finalize_war(guild_id, war_id, fields)
        self._active[guild_id].pop(war_id, None)
        self._pending.pop((guild_id, war_id), None)
        self._missing.pop((guild_id, war_id), None)

    # ---- lookups ------------------------------------------------------------
    async def _resolve(self, guild_id: int, value: str) -> dict | None:
        value = (value or "").strip()
        if value.isdigit():
            found = await conflict_db.get_conflict(guild_id, int(value))
            if found:
                return found
        return await conflict_db.get_conflict_by_name(guild_id, value) if value else None

    async def conflict_ac(self, interaction: discord.Interaction, current: str):
        if not await self._is_officer(interaction):
            return []
        gid = interaction.guild_id
        hit = self._ac_cache.get(gid)
        if hit and time.monotonic() - hit[0] < 20:
            rows = hit[1]
        else:
            try:
                rows = await conflict_db.list_conflicts(gid)
            except Exception:
                rows = hit[1] if hit else []
            self._ac_cache[gid] = (time.monotonic(), rows)
        needle = (current or "").lower()
        return [app_commands.Choice(name=f"{c['name']} [{c['status']}]"[:100], value=str(c["id"]))
                for c in rows if needle in c["name"].lower()][:25]

    async def _need_conflict(self, interaction, value):
        conflict = await self._resolve(interaction.guild_id, value)
        if not conflict:
            await interaction.followup.send(
                embed=embeds.error("Conflict Not Found", "Use `/conflict list` to see registered conflicts."))
        return conflict

    # ======================================================================
    # /conflict
    # ======================================================================
    conflict_group = app_commands.Group(name="conflict", description="Register and manage conflicts (officers)")

    @conflict_group.command(name="create", description="Register a new conflict")
    @app_commands.describe(
        name="Conflict name, e.g. Operation Shadowfall",
        start_date="Start date, day first: DD/MM/YYYY (e.g. 03/12/2026)",
        description="Optional description",
        draft="Create as a draft: wars are not attached until you activate it",
    )
    async def create(self, interaction: discord.Interaction, name: str, start_date: str,
                     description: str | None = None, draft: bool = False):
        if not await self._is_officer(interaction):
            return await self._deny(interaction)
        name = name.strip()
        if not 1 <= len(name) <= 80:
            return await interaction.response.send_message(
                embed=embeds.error("Invalid Name", "Use 1 to 80 characters."), ephemeral=True)
        try:
            start = war_math.parse_conflict_date(start_date)
        except ValueError as e:
            return await interaction.response.send_message(embed=embeds.error("Invalid Date", str(e)), ephemeral=True)
        await interaction.response.defer()
        try:
            row = await conflict_db.create_conflict(
                interaction.guild_id, name, start, (description or "").strip()[:500] or None,
                "draft" if draft else "active", interaction.user.id)
        except conflict_db.ConflictNameTaken:
            return await interaction.followup.send(
                embed=embeds.error("Name Already Used", f"A conflict called **{name}** already exists."))
        except Exception as e:
            log.exception("create conflict failed")
            return await interaction.followup.send(embed=embeds.error("Could Not Save", str(e)[:400]))
        self._invalidate(interaction.guild_id)
        await interaction.followup.send(embed=embeds.success(
            "Conflict Registered",
            f"**{row['name']}** (#{row['id']})\nStart date: **{fmt_date(start)}**\nStatus: **{row['status']}**\n\n"
            "Next: add the participating alliances with `/conflict addalliance`. "
            "Wars between a friendly/allied alliance and an enemy alliance are attached automatically."))

    @conflict_group.command(name="addalliance", description="Add or change an alliance's role in a conflict")
    @app_commands.describe(conflict="The conflict", alliance_id="Politics & War alliance ID", role="Its role")
    @app_commands.choices(role=ROLE_CHOICES)
    @app_commands.autocomplete(conflict=conflict_ac)
    async def addalliance(self, interaction: discord.Interaction, conflict: str, alliance_id: int,
                          role: app_commands.Choice[str]):
        if not await self._is_officer(interaction):
            return await self._deny(interaction)
        await interaction.response.defer()
        c = await self._need_conflict(interaction, conflict)
        if not c:
            return
        if c["status"] == "archived":
            return await interaction.followup.send(embed=embeds.error("Archived", "Archived conflicts are read-only."))
        try:
            alliance = await self.bot.pw_client.get_alliance_by_id_or_name(str(alliance_id))
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("API Error", f"Could not look up the alliance: {str(e)[:300]}"))
        if not alliance:
            return await interaction.followup.send(embed=embeds.error("Alliance Not Found", f"No alliance with ID `{alliance_id}`."))
        try:
            await conflict_db.set_conflict_alliance(c["id"], int(alliance_id), alliance.get("name"), role.value)
            self._invalidate(interaction.guild_id)
            attached = await self.assign_unassigned(interaction.guild_id)
        except Exception as e:
            log.exception("addalliance failed")
            return await interaction.followup.send(embed=embeds.error("Could Not Save", str(e)[:400]))
        extra = f"\n{attached} previously recorded war(s) were attached to a conflict." if attached else ""
        await interaction.followup.send(embed=embeds.success(
            "Alliance Added",
            f"**{alliance.get('name')}** (`{alliance_id}`) is **{role.name}** in **{c['name']}**.{extra}"))

    @conflict_group.command(name="removealliance", description="Remove an alliance from a conflict")
    @app_commands.describe(conflict="The conflict", alliance_id="Politics & War alliance ID")
    @app_commands.autocomplete(conflict=conflict_ac)
    async def removealliance(self, interaction: discord.Interaction, conflict: str, alliance_id: int):
        if not await self._is_officer(interaction):
            return await self._deny(interaction)
        await interaction.response.defer()
        c = await self._need_conflict(interaction, conflict)
        if not c:
            return
        try:
            removed = await conflict_db.remove_conflict_alliance(c["id"], int(alliance_id))
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("Could Not Save", str(e)[:400]))
        self._invalidate(interaction.guild_id)
        if not removed:
            return await interaction.followup.send(embed=embeds.error("Not In Conflict", f"`{alliance_id}` is not in **{c['name']}**."))
        await interaction.followup.send(embed=embeds.success(
            "Alliance Removed",
            f"`{alliance_id}` removed from **{c['name']}**. Wars already recorded keep their conflict."))

    @conflict_group.command(name="list", description="List registered conflicts")
    @app_commands.describe(status="Only show this status (archived conflicts are hidden by default)")
    @app_commands.choices(status=STATUS_CHOICES)
    async def list_conflicts(self, interaction: discord.Interaction, status: app_commands.Choice[str] | None = None):
        if not await self._is_officer(interaction):
            return await self._deny(interaction)
        await interaction.response.defer()
        try:
            rows = await conflict_db.list_conflicts(interaction.guild_id, [status.value] if status else None)
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("Could Not Read", str(e)[:400]))
        if not status:
            rows = [r for r in rows if r["status"] != "archived"]
        if not rows:
            return await interaction.followup.send(embed=embeds.info("No Conflicts", "Register one with `/conflict create`."))
        lines = [f"**#{r['id']} {clean(r['name'], 50)}** — {r['status']} · from {fmt_date(r['start_date'])}"
                 for r in rows[:25]]
        if len(rows) > 25:
            lines.append(f"…and {len(rows) - 25} more")
        await interaction.followup.send(embed=embeds.info("Conflicts", "\n".join(lines)))

    @conflict_group.command(name="info", description="Show a conflict, its alliances and war counts")
    @app_commands.describe(conflict="The conflict")
    @app_commands.autocomplete(conflict=conflict_ac)
    async def info(self, interaction: discord.Interaction, conflict: str):
        if not await self._is_officer(interaction):
            return await self._deny(interaction)
        await interaction.response.defer()
        c = await self._need_conflict(interaction, conflict)
        if not c:
            return
        try:
            alliances = await conflict_db.list_conflict_alliances(c["id"])
            wars = await conflict_db.list_wars(interaction.guild_id, conflict_id=c["id"])
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("Could Not Read", str(e)[:400]))
        embed = embeds.info(f"{c['name']} (#{c['id']})", c.get("description") or "")
        embed.add_field(name="Status", value=c["status"], inline=True)
        embed.add_field(name="Start", value=fmt_date(c["start_date"]), inline=True)
        embed.add_field(name="End", value=fmt_date(c["end_date"]) if c.get("end_date") else "—", inline=True)
        for role in ROLE_ORDER:
            names = [f"{clean(a.get('alliance_name'), 30)} (`{a['alliance_id']}`)" for a in alliances if a["role"] == role]
            if names:
                embed.add_field(name=ROLE_LABEL[role], value="\n".join(names)[:1024], inline=False)
        if not alliances:
            embed.add_field(name="Alliances", value="None yet. Use `/conflict addalliance`.", inline=False)
        ongoing = sum(1 for w in wars if w["status"] == "active")
        embed.add_field(name="Recorded wars", value=f"{len(wars)} total · {ongoing} ongoing · {len(wars) - ongoing} ended", inline=False)
        await interaction.followup.send(embed=embed)

    async def _set_status(self, interaction, conflict, allowed_from, new_status, extra=None, note=""):
        if not await self._is_officer(interaction):
            return await self._deny(interaction)
        await interaction.response.defer()
        c = await self._need_conflict(interaction, conflict)
        if not c:
            return
        if c["status"] not in allowed_from:
            return await interaction.followup.send(embed=embeds.error(
                "Not Allowed", f"**{c['name']}** is {c['status']}; this needs it to be {' or '.join(allowed_from)}."))
        try:
            await conflict_db.update_conflict(interaction.guild_id, c["id"], dict(extra or {}, status=new_status))
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("Could Not Save", str(e)[:400]))
        self._invalidate(interaction.guild_id)
        await interaction.followup.send(embed=embeds.success(f"Conflict {new_status.title()}", f"**{c['name']}** is now **{new_status}**.{note}"))

    @conflict_group.command(name="activate", description="Start recording wars for a draft conflict")
    @app_commands.autocomplete(conflict=conflict_ac)
    async def activate(self, interaction: discord.Interaction, conflict: str):
        await self._set_status(interaction, conflict, ("draft",), "active")

    @conflict_group.command(name="close", description="Mark a conflict completed (all records are kept)")
    @app_commands.describe(conflict="The conflict", end_date="End date DD/MM/YYYY (default: today)")
    @app_commands.autocomplete(conflict=conflict_ac)
    async def close(self, interaction: discord.Interaction, conflict: str, end_date: str | None = None):
        try:
            end = war_math.parse_conflict_date(end_date) if end_date else now_utc().date()
        except ValueError as e:
            return await interaction.response.send_message(embed=embeds.error("Invalid Date", str(e)), ephemeral=True)
        await self._set_status(
            interaction, conflict, ("draft", "active"), "completed",
            extra={"end_date": end.isoformat(), "closed_at": now_utc().isoformat()},
            note=f"\nEnd date: **{fmt_date(end)}**. Wars still in progress stay attached and finish recording normally.")

    @conflict_group.command(name="archive", description="Archive a completed conflict (read-only)")
    @app_commands.autocomplete(conflict=conflict_ac)
    async def archive(self, interaction: discord.Interaction, conflict: str):
        await self._set_status(interaction, conflict, ("completed",), "archived")

    @conflict_group.command(name="stats", description="War statistics for a conflict")
    @app_commands.describe(conflict="The conflict (leave empty to choose from a list)")
    @app_commands.autocomplete(conflict=conflict_ac)
    async def conflict_stats(self, interaction: discord.Interaction, conflict: str | None = None):
        await self._stats_for_conflict(interaction, conflict)

    # ======================================================================
    # /warstats
    # ======================================================================
    warstats_group = app_commands.Group(name="warstats", description="War performance statistics (officers)")

    @warstats_group.command(name="conflict", description="Statistics for one conflict")
    @app_commands.describe(conflict="The conflict (leave empty to choose from a list)")
    @app_commands.autocomplete(conflict=conflict_ac)
    async def ws_conflict(self, interaction: discord.Interaction, conflict: str | None = None):
        await self._stats_for_conflict(interaction, conflict)

    async def _stats_for_conflict(self, interaction, conflict):
        if not await self._is_officer(interaction):
            return await self._deny(interaction)
        await interaction.response.defer()
        if conflict:
            c = await self._need_conflict(interaction, conflict)
            if not c:
                return
            try:
                return await interaction.followup.send(embed=await self.conflict_stats_embed(interaction.guild_id, c))
            except Exception as e:
                log.exception("conflict stats failed")
                return await interaction.followup.send(embed=embeds.error("Could Not Load Stats", str(e)[:400]))
        try:
            rows = [r for r in await conflict_db.list_conflicts(interaction.guild_id) if r["status"] != "archived"]
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("Could Not Read", str(e)[:400]))
        if not rows:
            return await interaction.followup.send(embed=embeds.info("No Conflicts", "Register one with `/conflict create`."))
        note = "\nShowing the 25 newest. Use the `conflict` option for older ones." if len(rows) > 25 else ""
        await interaction.followup.send(
            embed=embeds.info("War Statistics", "Choose a conflict to analyse." + note),
            view=ConflictPicker(self, interaction.user.id, rows))

    async def conflict_stats_embed(self, guild_id: int, conflict: dict) -> discord.Embed:
        alliances = await conflict_db.list_conflict_alliances(conflict["id"])
        roles = {int(a["alliance_id"]): a["role"] for a in alliances}
        wars = await conflict_db.list_wars(guild_id, conflict_id=conflict["id"])
        stats = war_math.aggregate(wars, war_math.conflict_side_fn(roles))
        header = [f"Status: **{conflict['status']}** · from **{fmt_date(conflict['start_date'])}**"]
        if not roles:
            header.append("⚠️ No alliances registered yet, so no wars can be attributed. Use `/conflict addalliance`.")
        return self._stats_embed(f"War Statistics — {conflict['name']}", header, stats, wars)

    def _stats_embed(self, title: str, header: list, stats: dict, wars: list) -> discord.Embed:
        seen = [war_math.parse_dt(w.get("first_seen_at")) for w in wars]
        seen = [s for s in seen if s]
        if seen:
            header.append(f"Bot-recorded wars since **{fmt_date(min(seen).date())}** (the bot only counts wars it saw).")
        header.append("Locutus historical data is not integrated yet and is never mixed into these figures.")
        embed = embeds.info(title, "\n".join(header))
        for name, value in war_math.stats_fields(stats):
            embed.add_field(name=name, value=value[:1024], inline=False)
        return embed

    async def _wars_scope(self, guild_id: int, conflict: dict | None, **kw) -> list:
        wars = await conflict_db.list_wars(guild_id, **kw)
        if conflict:
            wars = [w for w in wars if w.get("conflict_id") == conflict["id"]]
        return wars

    @warstats_group.command(name="alliance", description="Performance of one alliance across recorded wars")
    @app_commands.describe(alliance_id="Politics & War alliance ID", conflict="Only this conflict (optional)")
    @app_commands.autocomplete(conflict=conflict_ac)
    async def ws_alliance(self, interaction: discord.Interaction, alliance_id: int, conflict: str | None = None):
        if not await self._is_officer(interaction):
            return await self._deny(interaction)
        await interaction.response.defer()
        c = await self._need_conflict(interaction, conflict) if conflict else None
        if conflict and not c:
            return
        try:
            wars = await self._wars_scope(interaction.guild_id, c, alliance_id=alliance_id)
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("Could Not Read", str(e)[:400]))
        name = next((w.get("att_alliance_name") for w in wars if w.get("att_alliance_id") == alliance_id and w.get("att_alliance_name")), None) \
            or next((w.get("def_alliance_name") for w in wars if w.get("def_alliance_id") == alliance_id and w.get("def_alliance_name")), None)
        stats = war_math.aggregate(wars, war_math.alliances_side_fn([alliance_id]))
        header = [f"Alliance `{alliance_id}`" + (f" · conflict **{c['name']}**" if c else " · all recorded wars")]
        await interaction.followup.send(embed=self._stats_embed(f"War Statistics — {clean(name or alliance_id, 40)}", header, stats, wars))

    @warstats_group.command(name="nation", description="Performance of one nation across recorded wars")
    @app_commands.describe(nation_id="Politics & War nation ID", conflict="Only this conflict (optional)")
    @app_commands.autocomplete(conflict=conflict_ac)
    async def ws_nation(self, interaction: discord.Interaction, nation_id: int, conflict: str | None = None):
        if not await self._is_officer(interaction):
            return await self._deny(interaction)
        await interaction.response.defer()
        c = await self._need_conflict(interaction, conflict) if conflict else None
        if conflict and not c:
            return
        try:
            wars = await self._wars_scope(interaction.guild_id, c, nation_id=nation_id)
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("Could Not Read", str(e)[:400]))
        name = next((w.get("att_nation_name") for w in wars if w.get("att_nation_id") == nation_id and w.get("att_nation_name")), None) \
            or next((w.get("def_nation_name") for w in wars if w.get("def_nation_id") == nation_id and w.get("def_nation_name")), None)
        stats = war_math.aggregate(wars, war_math.nation_side_fn(nation_id))
        header = [f"Nation `{nation_id}`" + (f" · conflict **{c['name']}**" if c else " · all recorded wars")]
        await interaction.followup.send(embed=self._stats_embed(f"War Statistics — {clean(name or nation_id, 40)}", header, stats, wars))

    @warstats_group.command(name="history", description="Most recent recorded wars")
    @app_commands.describe(conflict="Only this conflict (optional)", limit="How many wars to show (1-20)")
    @app_commands.autocomplete(conflict=conflict_ac)
    async def ws_history(self, interaction: discord.Interaction, conflict: str | None = None,
                         limit: app_commands.Range[int, 1, 20] = 10):
        if not await self._is_officer(interaction):
            return await self._deny(interaction)
        await interaction.response.defer()
        c = await self._need_conflict(interaction, conflict) if conflict else None
        if conflict and not c:
            return
        try:
            wars = await conflict_db.list_wars(interaction.guild_id, conflict_id=c["id"] if c else None)
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("Could Not Read", str(e)[:400]))
        if not wars:
            return await interaction.followup.send(embed=embeds.info("No Wars Recorded", "Nothing has been recorded yet."))
        lines = [history_line(w) for w in wars[:limit]]
        title = "War History" + (f" — {c['name']}" if c else "")
        await interaction.followup.send(embed=embeds.info(title, "\n".join(lines)[:4000]))

    @warstats_group.command(name="leaderboard", description="Top nations by a war statistic")
    @app_commands.describe(category="What to rank by", conflict="Only this conflict (optional)",
                           min_wars="Minimum completed wars for win percentage (default 5)")
    @app_commands.choices(category=CATEGORY_CHOICES)
    @app_commands.autocomplete(conflict=conflict_ac)
    async def ws_leaderboard(self, interaction: discord.Interaction, category: app_commands.Choice[str],
                             conflict: str | None = None, min_wars: app_commands.Range[int, 1, 100] = war_math.DEFAULT_MIN_WARS):
        if not await self._is_officer(interaction):
            return await self._deny(interaction)
        await interaction.response.defer()
        c = await self._need_conflict(interaction, conflict) if conflict else None
        if conflict and not c:
            return
        try:
            if c:
                alliances = await conflict_db.list_conflict_alliances(c["id"])
                side_fn = war_math.conflict_side_fn({int(a["alliance_id"]): a["role"] for a in alliances})
                wars = await conflict_db.list_wars(interaction.guild_id, conflict_id=c["id"])
            else:
                config = await database.get_alerts_config(interaction.guild_id) or {}
                ids = await self.tracked_alliance_ids(interaction.guild_id, config)
                if not ids:
                    return await interaction.followup.send(embed=embeds.error("No Alliance Set", "Set one with /alerts alliance."))
                side_fn = war_math.alliances_side_fn(ids)
                wars = await conflict_db.list_wars(interaction.guild_id)
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("Could Not Read", str(e)[:400]))
        rows = war_math.leaderboard(war_math.nation_stats(wars, side_fn), category.value, min_wars=min_wars)
        if not rows:
            return await interaction.followup.send(embed=embeds.info(
                "Nothing To Rank", "No nation qualifies yet. Rankings need completed wars with API data"
                + (f" and at least {min_wars} completed wars for win percentage." if category.value == "win_rate" else ".")))
        lines = []
        for i, (nid, name, value, s) in enumerate(rows, 1):
            if category.value == "win_rate":
                shown = f"{war_math.fmt_pct(value)} ({s['victories']}/{s['victories'] + s['defeats'] + s['draws']})"
            elif category.value in ("victories", "units_destroyed"):
                shown = war_math.fmt_int(value)
            else:
                shown = war_math.fmt_signed_money(value) if category.value in ("net_damage", "net_money") else war_math.fmt_money(value)
            lines.append(f"**{i}.** [{clean(name or nid)}](https://politicsandwar.com/nation/id={nid}) — {shown}")
        footer = "\n\n_Bot-recorded completed wars only. Net money is partial (see /warstats conflict)._"
        title = f"{war_math.LEADERBOARD_CATEGORIES[category.value]}" + (f" — {c['name']}" if c else "")
        await interaction.followup.send(embed=embeds.info(title, "\n".join(lines) + footer))


async def setup(bot: commands.Bot):
    await bot.add_cog(Conflicts(bot))
