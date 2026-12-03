"""
/alerts — configures which alliance to monitor and which channels
receive defensive/offensive war alerts and espionage alerts. Also runs
the background loop that polls the P&W API and posts those alerts.
"""

import asyncio
import time
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands, tasks

from utils import counter_dm_db, database, embeds, watched_db
from cogs.counter import COUNTER_MAX_INACTIVE_HOURS, qualifies, military_total, rank_counter_candidates
from utils.formatting import format_duration, military_line, nation_block
from utils.spy_suspects import find_possible_spy_suspects
from utils.spy_alerts import handle_espionage_check
from utils.pw_spy import (
    DEFAULT_SPIES_USED,
    describe_spy_odds,
    describe_spy_probe,
    probe_spy_counters,
)

CHANNEL_TYPE_CHOICES = [
    app_commands.Choice(name="Defensive Wars", value="defense_channel_id"),
    app_commands.Choice(name="Offensive Wars", value="offensive_channel_id"),
    app_commands.Choice(name="Espionage", value="espionage_channel_id"),
    app_commands.Choice(name="MA Notifications", value="ma_notify_channel_id"),
]

SPY_SAFETY_CHOICES = [
    app_commands.Choice(name="Extremely Covert", value="covert"),
    app_commands.Choice(name="Normal Precautions", value="normal"),
    app_commands.Choice(name="Quick and Dirty", value="quick"),
]

POLL_INTERVAL_SECONDS = 90
MAX_COUNTER_DMS = 5  # auto-counter DMs per new defensive war
# egress_patch: when a guild's alert channel is unreachable, wait this long before trying again
# (each retry costs several Supabase requests, and it used to happen every 90 s cycle).
SEND_RETRY_PAUSE_SECONDS = 180


def is_inactive(last_active_iso: str | None, days: int = 7) -> bool:
    # Missing or unreadable data counts as active, so an alert is
    # never hidden because the API left a field out.
    if not last_active_iso:
        return False
    try:
        last = datetime.fromisoformat(last_active_iso.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - last).days >= days
    except Exception:
        return False


COUNTER_SKIP_DEFENDER_INACTIVE_HOURS = 48  # default; /alerts autocounter inactivity changes it per server


def is_inactive_hours(last_active_iso: str | None, hours: float) -> bool:
    """True if the nation has been idle for `hours` or more. Missing or unreadable
    data counts as active, so a counter request is never skipped by mistake."""
    if not last_active_iso:
        return False
    try:
        last = datetime.fromisoformat(last_active_iso.replace("Z", "+00:00"))
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - last).total_seconds() >= hours * 3600
    except Exception:
        return False


def counter_idle_hours(config: dict) -> int:
    """Hours of idleness after which an attacked member gets no counter DMs
    (0 = never skip). Falls back to the default when the server has not set one."""
    hours = config.get("auto_counter_inactive_hours")
    return COUNTER_SKIP_DEFENDER_INACTIVE_HOURS if hours is None else int(hours)


class Alerts(commands.Cog):
    async def _get_channel(self, channel_id):
        """Cache lookup first, falls back to a direct API fetch. The
        cache can miss right after a restart before the gateway has
        finished syncing a server's channels, which previously caused
        alerts to silently vanish and get marked as sent anyway."""
        channel = self.bot.get_channel(channel_id)
        if channel:
            return channel
        try:
            return await self.bot.fetch_channel(channel_id)
        except Exception:
            return None

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._members_by_guild: dict = {}
        self._send_fail_until: dict = {}  # (guild_id, side) -> monotonic time to retry
        self.poll_wars.start()

    def cog_unload(self):
        self.poll_wars.cancel()

    alerts_group = app_commands.Group(
        name="alerts",
        description="Configure war and espionage alerts",
        default_permissions=discord.Permissions(administrator=True),
    )

    @alerts_group.command(name="alliance", description="Set the P&W alliance ID to monitor")
    @app_commands.describe(alliance_id="Evergreen's Politics & War alliance ID")
    async def set_alliance(self, interaction: discord.Interaction, alliance_id: int):
        await database.set_alliance_id(interaction.guild_id, alliance_id)
        await interaction.response.send_message(
            embed=embeds.success(
                "Alliance Set", f"Now monitoring alliance ID `{alliance_id}` for wars and espionage."
            )
        )

    @alerts_group.command(name="config", description="Set the channel for a type of alert")
    @app_commands.choices(alert_type=CHANNEL_TYPE_CHOICES)
    @app_commands.describe(alert_type="Which alert type this channel receives", channel="The channel to post alerts in")
    async def config(
        self,
        interaction: discord.Interaction,
        alert_type: app_commands.Choice[str],
        channel: discord.TextChannel,
    ):
        await database.set_alert_channel(interaction.guild_id, alert_type.value, channel.id)
        await interaction.response.send_message(
            embed=embeds.success(
                "Alert Channel Set", f"**{alert_type.name}** alerts will now be posted in {channel.mention}."
            )
        )

    @alerts_group.command(name="autocounter", description="Counter-request DMs on defensive wars: on/off and idle limit")
    @app_commands.describe(
        enabled="True = send counter DMs, False = disable them",
        inactivity="Hours: no counter DMs if the attacked member has been idle this long (0 = never skip)",
    )
    async def autocounter(self, interaction: discord.Interaction, enabled: bool, inactivity: int | None = None):
        if inactivity is not None and not 0 <= inactivity <= 720:
            await interaction.response.send_message(
                embed=embeds.error("Invalid Inactivity", "Use a whole number of hours from 0 to 720 (0 = never skip)."),
                ephemeral=True,
            )
            return
        fields = {"auto_counter_enabled": enabled}
        if inactivity is not None:
            fields["auto_counter_inactive_hours"] = inactivity
        await database._upsert_alerts_config(interaction.guild_id, **fields)
        config = await database.get_alerts_config(interaction.guild_id) or {}
        hours = counter_idle_hours(config)
        status = "enabled" if enabled else "disabled"
        text = f"Automatic counter-request DMs are now **{status}**."
        if enabled:
            if hours:
                text += f"\nNo DMs when the attacked member has been idle **{hours} hours** or more."
            else:
                text += "\nIdle members are **not** skipped (limit off)."
        await interaction.response.send_message(embed=embeds.success("Auto-Counter Updated", text))

    @alerts_group.command(
        name="retractcounter",
        description="Counter request was an error: tell members not to declare, or make peace if they did",
    )
    @app_commands.describe(
        war_id="The war the counter request was for (the number after war= in the war link)",
        nations="Optional: nation names to notify, separated by commas (for DMs the bot did not log)",
    )
    async def retract_counter(
        self,
        interaction: discord.Interaction,
        war_id: int,
        nations: str | None = None,
    ):
        await interaction.response.defer()
        guild_id = interaction.guild_id
        recipients: dict = {}  # discord id -> (nation name, log row id or None)
        problems: list = []

        try:
            for row in await counter_dm_db.list_unretracted(guild_id, war_id):
                recipients[int(row["discord_id"])] = (
                    row.get("nation_name") or f"Nation {row.get('nation_id')}",
                    row.get("id"),
                )
        except Exception as e:
            problems.append(f"Could not read the DM log ({str(e)[:80]})")

        for raw in (nations or "").split(","):
            name = raw.strip()
            if not name:
                continue
            try:
                nation = await self.bot.pw_client.get_nation_by_name(name)
            except Exception:
                nation = None
            if not nation:
                problems.append(f"{name} (nation not found)")
                continue
            discord_id = await database.get_discord_id_for_nation(nation["id"])
            if not discord_id:
                problems.append(f"{nation.get('nation_name', name)} (no linked Discord)")
                continue
            recipients.setdefault(int(discord_id), (nation.get("nation_name", name), None))

        if not recipients:
            text = f"No counter DMs are logged for war `{war_id}`. Add names with the `nations` option."
            if problems:
                text += "\n\n**Problems:**\n" + "\n".join(f"- {p}" for p in problems)
            await interaction.followup.send(embed=embeds.error("Nobody To Notify", text))
            return

        war = None
        try:
            war = await self.bot.pw_client.get_war(war_id)
        except Exception:
            pass
        attacker = (war or {}).get("attacker") or {}
        defender = (war or {}).get("defender") or {}
        att_name = attacker.get("nation_name")
        war_link = f"https://politicsandwar.com/nation/war/timeline/war={war_id}"
        if att_name:
            att_link = f"https://politicsandwar.com/nation/id={attacker.get('id')}"
            about = (
                f"The counter request I sent you for **{defender.get('nation_name', 'a member')}** vs "
                f"[{att_name}]({att_link}) was **sent in error**. That war is a counter-attack and one "
                f"of our members is already fighting {att_name}."
            )
        else:
            about = (
                "The counter request I sent you was **sent in error**. That war is a counter-attack "
                "and one of our members is already fighting the attacker."
            )
        description = (
            f"{about}\n\n"
            "**Do not declare on them.**\n"
            "**If you have already declared, request peace immediately.**\n\n"
            f"War link: [Click here]({war_link})"
        )

        sent, failed, done_rows = [], [], []
        for discord_id, (nation_name, row_id) in recipients.items():
            try:
                user = self.bot.get_user(discord_id) or await self.bot.fetch_user(discord_id)
                await user.send(embed=embeds.error("⛔ Counter Request Cancelled", description))
            except (discord.Forbidden, discord.HTTPException):
                failed.append(f"{nation_name} (<@{discord_id}>) — DMs closed or user not found")
                continue
            sent.append(f"✅ {nation_name} (<@{discord_id}>) — correction DM sent")
            if row_id:
                done_rows.append(row_id)

        if done_rows:
            try:
                await counter_dm_db.mark_retracted(done_rows)
            except Exception as e:
                print(f"[alerts] could not mark counter DMs retracted for war {war_id}: {e}")

        body = f"War `{war_id}`: **{len(sent)}** member(s) told to stand down.\n\n" + "\n".join(sent)
        if failed:
            body += "\n\n**Could not reach:**\n" + "\n".join(f"- {f}" for f in failed)
        if problems:
            body += "\n\n**Problems:**\n" + "\n".join(f"- {p}" for p in problems)
        make = embeds.warning if (failed or problems) else embeds.success
        await interaction.followup.send(embed=make("Counter Request Cancelled", body))

    @alerts_group.command(
        name="addalliance",
        description="Also watch another alliance (offshore, extension, training) for war and spy alerts",
    )
    @app_commands.describe(alliance_id="Politics & War alliance ID to add to this server's alerts")
    async def add_alliance(self, interaction: discord.Interaction, alliance_id: int):
        await interaction.response.defer()
        guild_id = interaction.guild_id
        config = await database.get_alerts_config(guild_id) or {}
        primary_id = config.get("alliance_id")
        if not primary_id:
            await interaction.followup.send(
                embed=embeds.error("No Alliance Set", "Set the main alliance first with /alerts alliance.")
            )
            return
        if int(alliance_id) == int(primary_id):
            await interaction.followup.send(
                embed=embeds.error("Already Watched", "That is this server's main alliance.")
            )
            return
        try:
            watched = await watched_db.list_watched(guild_id)
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Could Not Read List", str(e)[:400]))
            return
        if any(w["alliance_id"] == int(alliance_id) for w in watched):
            await interaction.followup.send(
                embed=embeds.error("Already Watched", f"Alliance `{alliance_id}` is already on the watch list.")
            )
            return
        if len(watched) >= watched_db.MAX_WATCHED:
            await interaction.followup.send(
                embed=embeds.error(
                    "Watch List Full",
                    f"You can watch up to {watched_db.MAX_WATCHED} extra alliances. "
                    "Remove one first with /alerts removealliance.",
                )
            )
            return
        try:
            alliance = await self.bot.pw_client.get_alliance_by_id_or_name(str(alliance_id))
        except Exception:
            alliance = None
        if not alliance:
            await interaction.followup.send(
                embed=embeds.error("Alliance Not Found", f"No alliance with ID `{alliance_id}`.")
            )
            return
        name = alliance.get("name")
        try:
            await watched_db.add_watched(guild_id, int(alliance_id), name)
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Could Not Save", str(e)[:400]))
            return
        await interaction.followup.send(
            embed=embeds.success(
                "Alliance Added",
                f"Now also watching **{name}** (`{alliance_id}`). Its members' wars and spy losses will "
                f"alert in the same channels. Takes effect on the next check (within about 90 seconds).\n"
                f"Stop with `/alerts removealliance alliance_id:{alliance_id}`.",
            )
        )

    @alerts_group.command(
        name="removealliance",
        description="Stop watching an alliance added with /alerts addalliance",
    )
    @app_commands.describe(alliance_id="Politics & War alliance ID to stop watching")
    async def remove_alliance(self, interaction: discord.Interaction, alliance_id: int):
        await interaction.response.defer()
        try:
            removed = await watched_db.remove_watched(interaction.guild_id, int(alliance_id))
            remaining = await watched_db.list_watched(interaction.guild_id)
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Could Not Update", str(e)[:400]))
            return
        if not removed:
            text = f"Alliance `{alliance_id}` is not on the watch list."
            if remaining:
                text += "\n\n**Currently watching:**\n" + "\n".join(
                    f"- {w.get('alliance_name') or 'Unknown'} (`{w['alliance_id']}`)" for w in remaining
                )
            await interaction.followup.send(embed=embeds.error("Not Watched", text))
            return
        await interaction.followup.send(
            embed=embeds.success(
                "Alliance Removed",
                f"No longer watching alliance `{alliance_id}`. Wars already alerted stay posted; "
                "no new alerts will come from it.",
            )
        )

    @alerts_group.command(name="list", description="Show current alert configuration")
    async def list_config(self, interaction: discord.Interaction):
        config = await database.get_alerts_config(interaction.guild_id)
        if not config:
            await interaction.response.send_message(
                embed=embeds.info("No Configuration", "Use `/alerts alliance` and `/alerts config` to get started.")
            )
            return

        def fmt_channel(cid):
            return f"<#{cid}>" if cid else "*not set*"

        lines = [
            f"**Alliance ID:** {config.get('alliance_id') or '*not set*'}",
            f"**Defensive War Alerts:** {fmt_channel(config.get('defense_channel_id'))}",
            f"**Offensive War Alerts:** {fmt_channel(config.get('offensive_channel_id'))}",
            f"**Espionage Alerts:** {fmt_channel(config.get('espionage_channel_id'))}",
            f"**Auto-Counter DMs:** {'ON' if config.get('auto_counter_enabled', True) else 'OFF'}"
            f" · skip attacked members idle: "
            f"{str(counter_idle_hours(config)) + 'h+' if counter_idle_hours(config) else 'never'}",
        ]
        try:
            watched = await watched_db.list_watched(interaction.guild_id)
        except Exception:
            watched = []
        if watched:
            names = ", ".join(f"{w.get('alliance_name') or 'Unknown'} (`{w['alliance_id']}`)" for w in watched)
            lines.append(f"**Also watching:** {names}")
        await interaction.response.send_message(
            embed=embeds.info("Alert Configuration", "\n".join(lines))
        )

    @alerts_group.command(
        name="spykills",
        description="Spy info for a nation: spy count and success odds for each operation",
    )
    @app_commands.choices(safety=SPY_SAFETY_CHOICES)
    @app_commands.describe(
        nation_id="Politics & War nation ID to check",
        spies_used="How many of your spies to use for the odds (default 60)",
        safety="Safety level for the odds (default Extremely Covert)",
    )
    async def spykills(
        self,
        interaction: discord.Interaction,
        nation_id: int,
        spies_used: app_commands.Range[int, 1, 60] = DEFAULT_SPIES_USED,
        safety: app_commands.Choice[str] | None = None,
    ):
        # Public reply (visible to everyone in the channel), as an embed like the other commands.
        await interaction.response.defer()
        safety_value = safety.value if safety else "covert"
        try:
            result = await probe_spy_counters(self.bot.pw_client, nation_id)
            odds_text = describe_spy_odds(result.get("base"), spies_used, safety_value)
            if odds_text:
                await interaction.followup.send(
                    embed=embeds.info("Spy Odds", odds_text[:3500])
                )
                return
            # No odds available (nation not found, API error, rate limit):
            # show the diagnostic so the reason is visible.
            await interaction.followup.send(
                embed=embeds.info("Spy Lookup", describe_spy_probe(result)[:3500])
            )
        except Exception as e:
            await interaction.followup.send(
                embed=embeds.error("Spy Lookup Failed", str(e)[:900])
            )

    @alerts_group.command(name="refresh", description="Force an immediate check for new wars/espionage")
    async def refresh(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            config = await database.get_alerts_config(interaction.guild_id)
            alliance_id = config.get("alliance_id") if config else None
            if not alliance_id:
                await interaction.followup.send(embed=embeds.error("No Alliance Set", "Set one with /alerts alliance."))
                return

            wars = await self.bot.pw_client.get_active_wars(alliance_id, fresh=True)
            defense_count = sum(1 for w in wars if w.get("_side") == "defense")
            offense_count = sum(1 for w in wars if w.get("_side") == "offense")

            self._send_fail_until.clear()  # a manual refresh retries right away
            await self._poll_guild(interaction.guild_id, config)

            await interaction.followup.send(
                embed=embeds.success(
                    "Refreshed",
                    f"Found **{len(wars)}** active wars for alliance `{alliance_id}`.\n"
                    f"Defense (our member is defender): **{defense_count}**\n"
                    f"Offense (our member is attacker): **{offense_count}**",
                )
            )
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Refresh Failed", str(e)))

    @tasks.loop(seconds=POLL_INTERVAL_SECONDS)
    async def poll_wars(self):
        try:
            configs = await database.get_all_alerts_configs()
            for config in configs:
                if config.get("alliance_id"):
                    await self._poll_guild(config["guild_id"], config)
        except Exception as e:
            print(f"[alerts] poll error: {e}")

    @poll_wars.before_loop
    async def before_poll(self):
        await self.bot.wait_until_ready()

    async def _poll_guild(self, guild_id: int, config: dict | None = None):
        config = config or await database.get_alerts_config(guild_id)
        if not config or not config.get("alliance_id"):
            return
        primary_alliance_id = config["alliance_id"]
        pw_client = self.bot.pw_client

        # Only expand to cover ALLIES-bloc alliances if this guild has
        # explicitly opted in (e.g. a shared coalition server). Every
        # other guild watches its own primary alliance only.
        alliance_ids = [primary_alliance_id]
        if config.get("include_allied_alliances"):
            ally_rows = await database.list_coalitions(guild_id, "ALLIES")
            alliance_ids += [r["alliance_id"] for r in ally_rows if r["alliance_id"] != primary_alliance_id]

        # Extra alliances this server watches (offshore, extension, training...),
        # added with /alerts addalliance. They are not allies, so they have their own list.
        try:
            for row in await watched_db.list_watched(guild_id):
                if row["alliance_id"] not in alliance_ids:
                    alliance_ids.append(row["alliance_id"])
        except Exception as e:
            print(f"[alerts] could not load watched alliances for guild {guild_id}: {e}")

        members = []
        wars_by_id: dict[int, dict] = {}
        for aid in alliance_ids:
            try:
                members.extend(await pw_client.get_alliance_members(aid))
                for w in await pw_client.get_active_wars(aid):
                    wars_by_id[w["id"]] = w  # last write wins on dupes, fine since data is identical
            except Exception as e:
                print(f"[alerts] failed to fetch alliance {aid} for guild {guild_id}: {e}")
        wars = list(wars_by_id.values())
        self._members_by_guild[int(guild_id)] = members

        # A defensive war is a "counter" if OUR member (the defender)
        # currently has an active offensive war against SOMEONE IN THE
        # SAME ALLIANCE as this new attacker.
        our_offense_by_member: dict[int, set[int]] = {}
        for w in wars:
            if w.get("_side") == "offense":
                our_nation_id = w.get("att_id")
                enemy_alliance_id = (w.get("defender") or {}).get("alliance_id")
                if our_nation_id and enemy_alliance_id:
                    our_offense_by_member.setdefault(our_nation_id, set()).add(enemy_alliance_id)

        for war in wars:
            is_counter = False
            if war.get("_side") == "defense":
                our_nation_id = war.get("def_id")
                enemy_alliance_id = (war.get("attacker") or {}).get("alliance_id")
                is_counter = enemy_alliance_id in our_offense_by_member.get(our_nation_id, set())
            await self._handle_war(guild_id, config, war, is_counter)

        await asyncio.gather(*[
            self._handle_espionage_check(guild_id, config, member, primary_alliance_id)
            for member in members
        ], return_exceptions=True)

    async def _handle_war(self, guild_id, config, war, is_counter=False):
        from cogs.coalitions import is_dnr_protected

        war_id = war["id"]
        side = war.get("_side")
        position = war.get("_our_position") or "APPLICANT"
        # egress_patch: skip a side whose channel was unreachable moments ago.
        if time.monotonic() < self._send_fail_until.get((int(guild_id), side), 0.0):
            return

        # Sphere Bloc only (servers that include allied alliances):
        # skip DEFENSIVE alerts for members inactive 7+ days. Not
        # marked as alerted, so it fires if they log back in mid-war.
        if side == "defense" and config.get("include_allied_alliances"):
            if is_inactive((war.get("defender") or {}).get("last_active")):
                return

        if side == "defense":
            if position == "APPLICANT":
                return
            if await database.is_war_alerted(guild_id, war_id, "alerted_defense"):
                return
            channel_id = config.get("defense_channel_id")
            if not channel_id:
                return
            sent = await self._send_war_alert(guild_id, channel_id, war, side="defense", is_counter=is_counter)
            if not sent:
                self._pause_sends(guild_id, side)
                return  # channel unreachable; retry in a few minutes instead of marking as done
            await database.mark_war_alerted(guild_id, war_id, "alerted_defense")
            # A counter-attack is already being fought by one of our members, so
            # asking more members to counter it would be an error: no DMs.
            if config.get("auto_counter_enabled", True) and not is_counter:
                limit_hours = counter_idle_hours(config)
                defender_last_active = (war.get("defender") or {}).get("last_active")
                if limit_hours and is_inactive_hours(defender_last_active, limit_hours):
                    # Nobody is around to defend: asking members to counter is pointless.
                    print(
                        f"[alerts] war {war_id}: defender idle "
                        f"{limit_hours}h+, counter DMs skipped"
                    )
                else:
                    await self._dispatch_counter_requests(guild_id, config, war)

        elif side == "offense":
            if await database.is_war_alerted(guild_id, war_id, "alerted_offensive"):
                return
            channel_id = config.get("offensive_channel_id")
            if not channel_id:
                return

            defender = war.get("defender") or {}
            defender_alliance_id = defender.get("alliance_id")
            defender_position = defender.get("alliance_position")
            is_violation = False
            if defender_alliance_id:
                try:
                    is_violation = await is_dnr_protected(self.bot, guild_id, defender_alliance_id, defender_position)
                except Exception:
                    pass

            sent = await self._send_war_alert(
                guild_id, channel_id, war, side="offense", is_dnr_violation=is_violation
            )
            if not sent:
                self._pause_sends(guild_id, side)
                return
            await database.mark_war_alerted(guild_id, war_id, "alerted_offensive")

    def _pause_sends(self, guild_id, side):
        """Alert channel could not be reached: stop retrying every cycle for a few minutes."""
        key = (int(guild_id), side)
        if key not in self._send_fail_until:
            print(
                f"[alerts] guild {guild_id}: {side} alert channel is unreachable, so alerts are not "
                f"being delivered. Retrying every {SEND_RETRY_PAUSE_SECONDS}s. Re-set it with /alerts config."
            )
        self._send_fail_until[key] = time.monotonic() + SEND_RETRY_PAUSE_SECONDS

    async def _send_war_alert(self, guild_id, channel_id, war, side, is_counter=False, is_dnr_violation=False):
        channel = await self._get_channel(channel_id)
        if not channel:
            return False

        attacker = war.get("attacker") or {}
        defender = war.get("defender") or {}
        our_nation = defender if side == "defense" else attacker

        pings = []

        if side == "defense":
            our_discord_id = await database.get_discord_id_for_nation(our_nation.get("id"))
            if our_discord_id:
                pings.append(f"<@{our_discord_id}>")
            ma_role_id = await database.get_guild_role(guild_id, "MA")
            if ma_role_id:
                pings.append(f"<@&{ma_role_id}>")
            if is_counter:
                embed = embeds.warning("↩️ COUNTER-ATTACK — Defensive War Started")
            else:
                embed = embeds.warning("🛡️ Defensive War Started")
        else:
            if is_dnr_violation:
                our_discord_id = await database.get_discord_id_for_nation(our_nation.get("id"))
                if our_discord_id:
                    pings.append(f"<@{our_discord_id}>")
                fa_role_id = await database.get_guild_role(guild_id, "FA")
                if fa_role_id:
                    pings.append(f"<@&{fa_role_id}>")
                embed = embeds.error("🚫 DNR VIOLATION — Offensive War Started")
            else:
                embed = embeds.info("⚔️ Offensive War Started")

        war_type = war.get("war_type", "Unknown")
        turns_left = war.get("turns_left", "?")
        war_link = f"https://politicsandwar.com/nation/war/timeline/war={war['id']}"

        att_block = nation_block(attacker, war.get("att_resistance"), war.get("att_points"))
        def_block = nation_block(defender, war.get("def_resistance"), war.get("def_points"))

        counter_note = (
            "\n⚠️ **This appears to be a counter-attack** — the attacker is "
            "currently being fought by one of our members in an offensive war.\n"
            if is_counter else ""
        )
        violation_note = (
            "\n🚫 **This is a DNR VIOLATION** — the target is protected.\n"
            if is_dnr_violation else ""
        )

        embed.description = (
            f"**{attacker.get('nation_name', 'Unknown')} > {defender.get('nation_name', 'Unknown')}** "
            f"— {war_type} — ACTIVE\n"
            f"{counter_note}{violation_note}\n"
            f"Link: [Click here]({war_link})\n\n"
            f"{att_block}\n\n"
            f"{def_block}\n\n"
            f"**Turns Left:** {turns_left}/60"
        )
        content = " ".join(pings) if pings else None
        await channel.send(content=content, embed=embed)
        return True

    async def _dispatch_counter_requests(self, guild_id, config, war):
        """DM the strongest eligible counters (same ranking as /counter nation)
        and tell MA who was reached. Keeps going down the ranked list until
        MAX_COUNTER_DMS members have actually received a DM."""
        attacker = war.get("attacker") or {}
        defender = war.get("defender") or {}
        members = self._members_by_guild.get(int(guild_id), [])

        # War alert data carries no nation score, which the range check needs.
        enemy = await self._attacker_with_score(attacker)
        ranked = (
            rank_counter_candidates(members, enemy, exclude_id=defender.get("id"))
            if enemy else None
        )

        war_link = f"https://politicsandwar.com/nation/war/timeline/war={war['id']}"
        att_name = attacker.get("nation_name", "Unknown")
        att_link = f"https://politicsandwar.com/nation/id={attacker.get('id')}"
        att_alliance = (attacker.get("alliance") or {}).get("name", "None")

        reached = []     # (member dict, discord id)
        unreached = []   # readable reasons, in ranking order
        for m in (ranked or []):
            if len(reached) >= MAX_COUNTER_DMS:
                break
            name = m.get("nation_name", "Unknown")
            discord_id = await database.get_discord_id_for_nation(m["id"])
            if not discord_id:
                unreached.append(f"{name} (no linked Discord)")
                continue
            try:
                member_obj = self.bot.get_user(discord_id) or await self.bot.fetch_user(discord_id)
            except discord.HTTPException:
                member_obj = None
            if not member_obj:
                unreached.append(f"{name} (Discord user not found)")
                continue

            embed = embeds.warning("🎯 Counter Request")
            embed.description = (
                f"**{defender.get('nation_name', 'Unknown')}** is under attack by "
                f"[{att_name}]({att_link}) ({att_alliance}).\n\n"
                f"You're one of our strongest members in range of them with a free offensive slot.\n\n"
                f"**Enemy:**\n"
                f"`{attacker.get('soldiers', 0):,} 💂 | {attacker.get('tanks', 0):,} ⚙️ | "
                f"{attacker.get('aircraft', 0):,} ✈️ | {attacker.get('ships', 0):,} 🚢`\n\n"
                f"**War reason:** Evergreen Counter\n\n"
                f"If you can declare on them, please do. If not, let MA know so someone else gets asked.\n\n"
                f"Enemy: [{att_name}]({att_link})\n"
                f"War link: [Click here]({war_link})"
            )
            try:
                await member_obj.send(embed=embed)
            except (discord.Forbidden, discord.HTTPException):
                unreached.append(f"{name} (DMs closed)")
                continue
            reached.append((m, discord_id))
            try:
                await counter_dm_db.log_sent(guild_id, war["id"], m["id"], name, discord_id)
            except Exception as e:
                print(f"[alerts] could not log counter DM for war {war['id']}: {e}")

        await self._post_counter_notice(guild_id, config, war, ranked, reached, unreached)

    async def _attacker_with_score(self, attacker):
        """Return the attacker dict with a 'score', looked up if missing (one
        tiny API call). None if the score can't be read."""
        if attacker.get("score"):
            return attacker
        try:
            data = await self.bot.pw_client._query(
                "query($id: [Int]) { nations(id: $id, first: 1) { data { id score } } }",
                {"id": [int(attacker["id"])]},
            )
            rows = data["nations"]["data"]
        except Exception as e:
            print(f"[alerts] could not read enemy score for counter check: {e}")
            return None
        if not rows or not rows[0].get("score"):
            return None
        return {**attacker, "score": rows[0]["score"]}

    async def _post_counter_notice(self, guild_id, config, war, ranked, reached, unreached):
        """Tell MA what happened with the counter DMs for this war."""
        channel_id = config.get("ma_notify_channel_id") or config.get("defense_channel_id")
        channel = await self._get_channel(channel_id) if channel_id else None
        if not channel:
            return

        attacker = war.get("attacker") or {}
        defender = war.get("defender") or {}
        att_name = attacker.get("nation_name", "Unknown")
        att_link = f"https://politicsandwar.com/nation/id={attacker.get('id')}"
        war_link = f"https://politicsandwar.com/nation/war/timeline/war={war['id']}"
        ma_role_id = await database.get_guild_role(guild_id, "MA")
        ping = f"<@&{ma_role_id}>" if ma_role_id else None

        header = (
            f"**{defender.get('nation_name', 'Unknown')}** was attacked by "
            f"[{att_name}]({att_link}) — [war link]({war_link})\n\n"
        )

        def listed(items, limit=10):
            lines = [f"- {x}" for x in items[:limit]]
            if len(items) > limit:
                lines.append(f"- …and {len(items) - limit} more")
            return "\n".join(lines)

        if ranked is None:
            embed = embeds.warning(
                "Counter Check Failed",
                header + "Could not read the enemy's score, so counters could not be checked. "
                "MA needs to find a counter manually.",
            )
            content = ping
        elif not ranked:
            embed = embeds.warning(
                "No Qualifying Counters",
                header + "No member is in range with a free offensive slot and activity in the last "
                f"{COUNTER_MAX_INACTIVE_HOURS} hours. MA needs to find a counter manually.",
            )
            content = ping
        elif not reached:
            embed = embeds.warning(
                "No Counters Reached",
                header + f"{len(ranked)} member(s) qualified but none could be DMed:\n"
                + listed(unreached),
            )
            content = ping
        else:
            lines = []
            for m, discord_id in reached:
                url = f"https://politicsandwar.com/nation/id={m.get('id')}"
                lines.append(
                    f"✅ [{m.get('nation_name', 'Unknown')}]({url}) (<@{discord_id}>) — DM sent successfully"
                )
            body = header + f"**DM sent successfully to {len(reached)} counter(s):**\n" + "\n".join(lines)
            if len(reached) < MAX_COUNTER_DMS:
                body += f"\n\nOnly {len(reached)} of {MAX_COUNTER_DMS} could be reached."
            if unreached:
                body += "\n\n**Could not reach:**\n" + listed(unreached)
                embed = embeds.warning("Counter DMs Sent (some not reached)", body)
                content = ping
            else:
                embed = embeds.success("Counter DMs Sent", body)
                content = None

        try:
            await channel.send(content=content, embed=embed)
        except discord.HTTPException as e:
            print(f"[alerts] could not post counter notice for guild {guild_id}: {e}")

    async def _handle_espionage_check(self, guild_id, config, member, our_alliance_id):
        await handle_espionage_check(self, guild_id, config, member, our_alliance_id)


async def setup(bot: commands.Bot):
    await bot.add_cog(Alerts(bot))
