"""
/warroom — one shared channel per ENEMY NATION (not per war), so if
multiple Evergreen members are fighting the same enemy, they all land
in the same room together. Categorized by the enemy's city count into
admin-configured brackets. Skips wars where the enemy has been inactive
7+ days. Every Evergreen member with an active war against that enemy
(offensive OR defensive) gets channel access automatically.

/warroom bracket — configure city-count brackets (e.g. C1-5, C10,
C20-30) to match your server's existing role naming.
/warroom config — enable/disable auto war rooms.
/warroom pin — manually (re)post the pinned info embed.
/admin syncwarrooms — force sync now.
"""

import asyncio
import re
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks
from datetime import datetime, timezone

from utils import database, embeds
from utils.formatting import nation_block

ATTACK_TRACK_INTERVAL_SECONDS = 120
INACTIVITY_CUTOFF_DAYS = 7

# After a failed attempt to give a member access, wait this long before retrying.
GRANT_RETRY_SECONDS = 600

# Names the bot gives war rooms: c12-enemyname (current) or enemyname-123456 (older)
ROOM_NAME_RE = re.compile(r"^(c\d+-.+|.+-\d{5,})$")


def find_bracket_label(brackets: list[dict], num_cities: int) -> str:
    for b in brackets:
        if b["min_cities"] <= num_cities <= b["max_cities"]:
            return b["label"]
    return f"WARCAT {num_cities}"


def is_inactive(last_active_iso: str | None, days: int = INACTIVITY_CUTOFF_DAYS) -> bool:
    if not last_active_iso:
        return False
    try:
        last = datetime.fromisoformat(last_active_iso.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - last).days >= days
    except Exception:
        return False


async def get_our_nations_for_enemy(bot: commands.Bot, guild_id: int, enemy_nation_id: int) -> list[dict]:
    """Re-derives, fresh each call, which Evergreen/ally nations are
    currently fighting this specific enemy — used both when creating a
    room and when the Update button is pressed, so it always reflects
    who's actually in the fight right now."""
    config = await database.get_alerts_config(guild_id)
    alliance_id = config.get("alliance_id") if config else None
    if not alliance_id:
        return []
    try:
        wars = await bot.pw_client.get_active_wars(alliance_id)
    except Exception:
        return []
    result = []
    for war in wars:
        enemy = war.get("attacker") if war.get("_side") == "defense" else war.get("defender")
        our_nation = war.get("defender") if war.get("_side") == "defense" else war.get("attacker")
        if enemy and str(enemy.get("id")) == str(enemy_nation_id) and our_nation:
            result.append(our_nation)
    return result


class WarRoomUpdateView(discord.ui.View):
    def __init__(self, bot: commands.Bot, guild_id: int, enemy_nation_id):
        super().__init__(timeout=None)
        self.bot = bot
        self.guild_id = int(guild_id)
        # The P&W API returns nation IDs as text in some responses (and
        # as numbers in others). Casting here, once, guarantees every
        # downstream query gets a real int no matter where this came from.
        self.enemy_nation_id = int(enemy_nation_id)

        # custom_id must be unique per room (it embeds guild+enemy IDs)
        # so that re-registering this view after every bot restart does
        # not collide with every other room's Update button. A single
        # shared custom_id would mean only the LAST registered room's
        # button actually works.
        button = discord.ui.Button(
            label="Update",
            style=discord.ButtonStyle.primary,
            custom_id=f"warroom_update:{self.guild_id}:{self.enemy_nation_id}",
        )
        button.callback = self.update
        self.add_item(button)

    async def update(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            enemy = await self.bot.pw_client.get_nation(self.enemy_nation_id)
        except Exception as e:
            await interaction.followup.send(f"Error refreshing: `{e}`", ephemeral=True)
            return
        if not enemy:
            await interaction.followup.send("This nation no longer exists.", ephemeral=True)
            return

        our_nations = await get_our_nations_for_enemy(self.bot, self.guild_id, self.enemy_nation_id)
        embed = build_room_pin_embed(enemy, our_nations)
        await interaction.message.edit(embed=embed, view=self)
        await interaction.followup.send("Updated.", ephemeral=True)


def build_room_pin_embed(enemy: dict, our_nations: list[dict] = None) -> discord.Embed:
    our_nations = our_nations or []
    embed = embeds.info(f"War Room: {enemy.get('nation_name', 'Unknown')}")
    embed.url = f"https://politicsandwar.com/nation/id={enemy.get('id')}"

    parts = [f"**Enemy:**\n{nation_block(enemy, None, None)}"]

    if our_nations:
        our_blocks = "\n\n".join(nation_block(n, None, None) for n in our_nations)
        parts.append(f"**Our Members In This Fight:**\n{our_blocks}")
    else:
        parts.append("*No members currently tracked in this fight.*")

    parts.append("*Tap Update for the latest figures.*")
    embed.description = "\n\n".join(parts)
    return embed


ATTACK_TYPE_LABELS = {
    "GROUND": "⚔️ GROUND",
    "AIRSTRIKE_INFRASTRUCTURE": "✈️ AIRSTRIKE (Infra)",
    "AIRSTRIKE_SOLDIERS": "✈️ AIRSTRIKE (Soldiers)",
    "AIRSTRIKE_TANKS": "✈️ AIRSTRIKE (Tanks)",
    "AIRSTRIKE_MONEY": "✈️ AIRSTRIKE (Money)",
    "AIRSTRIKE_SHIPS": "✈️ AIRSTRIKE (Ships)",
    "AIRSTRIKE_AIRCRAFT": "✈️ AIRSTRIKE (Dogfight)",
    "NAVAL": "🚢 NAVAL",
    "MISSILE": "🚀 MISSILE",
    "NUKE": "☢️ NUKE",
    "FORTIFY": "🛡️ FORTIFY",
    "PEACE": "🕊️ PEACE OFFER",
}


ATTACK_FEED_MAX_AGE_MINUTES = 60
ATTACK_FEED_MAX_PER_CYCLE = 15

ATTACK_LABELS = {
    "GROUND": "⚔️ Ground Attack",
    "AIRVAIR": "✈️ Airstrike (Aircraft)",
    "AIRVINFRA": "✈️ Airstrike (Infrastructure)",
    "AIRVMONEY": "✈️ Airstrike (Money)",
    "AIRVSHIPS": "✈️ Airstrike (Ships)",
    "AIRVSOLDIERS": "✈️ Airstrike (Soldiers)",
    "AIRVTANKS": "✈️ Airstrike (Tanks)",
    "NAVAL": "🚢 Naval Attack",
    "NAVALVINFRA": "🚢 Naval Attack (Infrastructure)",
    "MISSILE": "🚀 Missile Strike",
    "MISSILEFAIL": "🚀 Missile Strike (Failed)",
    "NUKE": "☢️ Nuclear Strike",
    "NUKEFAIL": "☢️ Nuclear Strike (Failed)",
    "FORTIFY": "🛡️ Fortify",
    "PEACE": "🕊️ Peace Offer",
    "VICTORY": "🏁 Victory",
    "ALLIANCELOOT": "💰 Alliance Loot",
}

ATTACK_RESULTS = {
    0: "Utter Failure",
    1: "Pyrrhic Victory",
    2: "Moderate Success",
    3: "Immense Triumph",
}


ATTACK_LABELS.update({
    "NAVALVAIR": "🚢 Naval Attack (Aircraft)",
    "NAVALVGROUND": "🚢 Naval Attack (Ground)",
    "NAVALVSHIPS": "🚢 Naval Attack (Ships)",
})

# Fortify / Peace stay non-combat. Victory & Alliance Loot must show loot.
NON_COMBAT_ATTACKS = {"FORTIFY", "PEACE"}
LOOT_ATTACKS = {"VICTORY", "ALLIANCELOOT"}


def build_attack_embed(war: dict, attack: dict, when) -> discord.Embed:
    attacker = war.get("attacker") or {}
    defender = war.get("defender") or {}

    if str(attack.get("att_id")) == str(attacker.get("id")):
        actor, target = attacker, defender
    else:
        actor, target = defender, attacker

    our_nation = attacker if war.get("_side") == "offense" else defender
    ours = str(actor.get("id")) == str(our_nation.get("id"))

    def link(n):
        return f"[{n.get('nation_name', '?')}](https://politicsandwar.com/nation/id={n.get('id')})"

    def ally(n):
        return (n.get("alliance") or {}).get("name") or "No alliance"

    attack_type = (attack.get("type") or "Attack").upper()
    label = ATTACK_LABELS.get(attack_type, f"⚔️ {attack.get('type') or 'Attack'}")

    lines = [f"{link(actor)} of **{ally(actor)}** → {link(target)} of **{ally(target)}**"]

    # Money loot (API may use moneystolen or money_looted)
    loot = float(attack.get("moneystolen") or attack.get("money_looted") or 0)

    if attack_type in LOOT_ATTACKS:
        if loot > 0:
            if attack_type == "ALLIANCELOOT":
                lines.append(f"**Alliance loot:** **${loot:,.0f}**")
            else:
                lines.append(f"**Victory loot:** **${loot:,.0f}**")
        loot_info = (attack.get("loot_info") or "").strip()
        if loot_info:
            if len(loot_info) > 900:
                loot_info = loot_info[:900] + "…"
            lines.append(f"**Loot details:** {loot_info}")
        if loot <= 0 and not loot_info:
            lines.append("*No loot amount on this API row.*")
    elif attack_type not in NON_COMBAT_ATTACKS:
        result = ATTACK_RESULTS.get(attack.get("success"), attack.get("success", "Unknown"))
        lines.append(f"**Result:** {result}")
        if loot > 0:
            lines.append(f"**Cash looted:** **${loot:,.0f}**")
        loot_info = (attack.get("loot_info") or "").strip()
        if loot_info:
            if len(loot_info) > 500:
                loot_info = loot_info[:500] + "…"
            lines.append(f"**Loot/details:** {loot_info}")

        # Military lost (GraphQL attcas1/2, defcas1/2 — meaning depends on type)
        atype = attack_type
        a1 = int(attack.get("attcas1") or 0)
        a2 = int(attack.get("attcas2") or 0)
        d1 = int(attack.get("defcas1") or 0)
        d2 = int(attack.get("defcas2") or 0)
        our_loss, their_loss = [], []
        if atype == "GROUND":
            if a1: our_loss.append(f"{a1:,} soldiers")
            if a2: our_loss.append(f"{a2:,} tanks")
            if d1: their_loss.append(f"{d1:,} soldiers")
            if d2: their_loss.append(f"{d2:,} tanks")
        elif atype.startswith("AIR"):
            if a1: our_loss.append(f"{a1:,} aircraft")
            if d1: their_loss.append(f"{d1:,} aircraft")
            # second def cas = targeted unit for non-dogfight
            if atype == "AIRVTANKS" and d2:
                their_loss.append(f"{d2:,} tanks")
            elif atype == "AIRVSOLDIERS" and d2:
                their_loss.append(f"{d2:,} soldiers")
            elif atype == "AIRVSHIPS" and d2:
                their_loss.append(f"{d2:,} ships")
        elif atype.startswith("NAVAL"):
            if a1: our_loss.append(f"{a1:,} ships")
            if d1: their_loss.append(f"{d1:,} ships")
        else:
            if a1 or a2:
                our_loss.append(f"cas {a1}/{a2}")
            if d1 or d2:
                their_loss.append(f"cas {d1}/{d2}")
        if our_loss:
            lines.append("**We lost:** " + ", ".join(our_loss))
        if their_loss:
            lines.append("**They lost:** " + ", ".join(their_loss))

        infra = attack.get("infradestroyed") or 0
        if infra:
            value = attack.get("infra_destroyed_value") or 0
            before = attack.get("city_infra_before") or 0
            bit = f"**Infra:** {float(infra):,.2f}"
            if value:
                bit += f" (${float(value):,.0f})"
            if before:
                bit += f" · city was {float(before):,.0f}"
            lines.append(bit)
        lost = attack.get("improvementslost") or 0
        if lost:
            lines.append(f"**Improvements lost:** {int(lost)}")
        res = attack.get("resistance_eliminated")
        if res:
            lines.append(f"**Resistance:** −{res}")

    when_str = when.strftime("%H:%M UTC") if hasattr(when, "strftime") else str(when)
    lines.append(f"_Time: {when_str}_")

    color = discord.Color.green() if ours else discord.Color.red()
    embed = discord.Embed(title=label, description="\n".join(lines), color=color)
    embed.set_footer(text=f"{embeds.FOOTER_TEXT} · {'our attack' if ours else 'enemy attack'}")
    return embed


class WarRoom(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._missing_cycles: dict[tuple[int, int], int] = {}
        # Remember war IDs per (guild, enemy) so we can still pull
        # Victory / Alliance Loot after the war leaves the active list.
        self._last_war_ids: dict[tuple[int, int], list[int]] = {}
        # (channel_id, discord_user_id) -> monotonic time before which a failed
        # access grant is not retried (keeps Discord API calls bounded).
        self._grant_retry_after: dict[tuple[int, int], float] = {}
        self.warroom_loop.start()

    async def cog_load(self):
        # Discord buttons stop working after every restart unless the
        # bot re-registers a matching view for each one still posted.
        # Without this, every Update button silently dies on redeploy.
        try:
            configs = await database.get_all_alerts_configs()
            count = 0
            for config in configs:
                rooms = await database.get_all_war_rooms(config["guild_id"])
                for room in rooms:
                    view = WarRoomUpdateView(self.bot, config["guild_id"], room["enemy_nation_id"])
                    self.bot.add_view(view)
                    count += 1
            print(f"[warroom] re-registered {count} Update button(s) after restart")
        except Exception as e:
            print(f"[warroom] failed to re-register Update buttons: {e}")

    def cog_unload(self):
        self.warroom_loop.cancel()

    warroom_group = app_commands.Group(
        name="warroom",
        description="War room configuration and controls",
        default_permissions=discord.Permissions(administrator=True),
    )
    bracket_group = app_commands.Group(
        name="bracket", description="Configure city-count brackets for war room categories", parent=warroom_group
    )
    admin_group = app_commands.Group(
        name="admin", description="Admin utilities", default_permissions=discord.Permissions(administrator=True)
    )

    @warroom_group.command(name="config", description="Enable or disable automatic war room creation")
    @app_commands.describe(enable_war_rooms="Whether to auto-create/manage war room channels")
    async def config(self, interaction: discord.Interaction, enable_war_rooms: bool):
        await database.set_warroom_enabled(interaction.guild_id, enable_war_rooms)
        await interaction.response.send_message(
            embed=embeds.success(
                "War Room Setting Updated",
                f"Automatic war rooms are now **{'enabled' if enable_war_rooms else 'disabled'}**.",
            )
        )

    @bracket_group.command(name="add", description="Add or update a city-count bracket")
    @app_commands.describe(min_cities="Lowest city count in this bracket", max_cities="Highest city count in this bracket", label="Category name, e.g. 'C1-5' or 'C20-30'")
    async def bracket_add(self, interaction: discord.Interaction, min_cities: int, max_cities: int, label: str):
        await database.add_bracket(interaction.guild_id, min_cities, max_cities, label)
        await interaction.response.send_message(
            embed=embeds.success("Bracket Saved", f"Cities {min_cities}-{max_cities} → **{label}**")
        )

    @bracket_group.command(name="remove", description="Remove a city-count bracket")
    @app_commands.describe(min_cities="Lowest city count of the bracket to remove", max_cities="Highest city count of the bracket to remove")
    async def bracket_remove(self, interaction: discord.Interaction, min_cities: int, max_cities: int):
        await database.remove_bracket(interaction.guild_id, min_cities, max_cities)
        await interaction.response.send_message(
            embed=embeds.success("Bracket Removed", f"Removed the {min_cities}-{max_cities} bracket.")
        )

    @bracket_group.command(name="list", description="Show configured city-count brackets")
    async def bracket_list(self, interaction: discord.Interaction):
        brackets = await database.list_brackets(interaction.guild_id)
        if not brackets:
            await interaction.response.send_message(
                embed=embeds.info("No Brackets Configured", "Add one with `/warroom bracket add`.")
            )
            return
        lines = [f"**{b['label']}** — cities {b['min_cities']}-{b['max_cities']}" for b in brackets]
        await interaction.response.send_message(embed=embeds.info("City-Count Brackets", "\n".join(lines)))

    @warroom_group.command(name="pin", description="Refresh the pinned info embed in the current war room")
    async def pin(self, interaction: discord.Interaction):
        await interaction.response.defer()
        room = await database.get_war_room_by_channel(interaction.channel_id)
        if not room:
            await interaction.followup.send(
                embed=embeds.error("Not a War Room", "This only works inside an auto-created war room channel.")
            )
            return

        try:
            enemy = await self.bot.pw_client.get_nation(room["enemy_nation_id"])
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Lookup Failed", f"P&W API error: `{e}`"))
            return
        if not enemy:
            await interaction.followup.send(embed=embeds.error("Nation Not Found", "This nation no longer exists."))
            return

        our_nations = await get_our_nations_for_enemy(self.bot, interaction.guild_id, room["enemy_nation_id"])
        embed = build_room_pin_embed(enemy, our_nations)
        view = WarRoomUpdateView(self.bot, interaction.guild_id, room["enemy_nation_id"])
        msg = await interaction.followup.send(embed=embed, view=view)
        try:
            await msg.pin()
        except discord.HTTPException:
            pass
        await database.set_pin_message(interaction.guild_id, room["enemy_nation_id"], msg.id)



    @warroom_group.command(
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

    @warroom_group.command(name="delete", description="Delete this room now (0) or after N hours. Finished wars auto-delete in 6h.")
    @app_commands.describe(planning="Hours before delete (0 = now)")
    async def warroom_delete(self, interaction: discord.Interaction, planning: float = 0.0):
        from datetime import datetime, timezone, timedelta
        room = await database.get_war_room_by_channel(interaction.channel_id)
        if not room:
            return await interaction.response.send_message(
                "Use this inside a war room channel.", ephemeral=True
            )
        guild_id = interaction.guild_id
        enemy_id = int(room["enemy_nation_id"])
        channel = interaction.channel
        hours = max(0.0, float(planning))
        if hours <= 0:
            await interaction.response.send_message("Deleting this war room now…")
            try:
                await database.delete_war_room(guild_id, enemy_id)
            except Exception as e:
                print(f"[warroom] db delete: {e}")
            try:
                await channel.delete(reason=f"/warroom delete by {interaction.user}")
            except discord.HTTPException as e:
                await interaction.followup.send(f"Failed: {e}")
            return
        delete_at = datetime.now(timezone.utc) + timedelta(hours=hours)
        if not hasattr(self, "_scheduled_deletes"):
            self._scheduled_deletes = {}
        self._scheduled_deletes[(guild_id, enemy_id)] = (delete_at, int(channel.id))
        await interaction.response.send_message(
            f"Scheduled delete in **{hours:g}h** (<t:{int(delete_at.timestamp())}:R>). "
            f"`/warroom delete planning:0` to delete now."
        )


    @admin_group.command(name="syncwarrooms", description="Force-sync war rooms now")
    async def sync_warrooms(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            created, closed = await self._sync_guild_warrooms(interaction.guild_id, interaction.guild)
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Sync Failed", str(e)))
            return
        await interaction.followup.send(
            embed=embeds.success("War Rooms Synced", f"Created: {created} | Closed: {closed}")
        )

    async def _get_or_create_category(self, guild: discord.Guild, name: str) -> discord.CategoryChannel:
        for cat in guild.categories:
            if cat.name == name:
                return cat
        return await guild.create_category(name)

    async def _grant_access(self, channel: discord.TextChannel, discord_user_id: int) -> str:
        """Give a member access to the room.

        Returns "already", "granted", "no_member" or "failed". A member is only
        recorded as a participant AFTER access was really granted, so a failed
        attempt is retried on a later cycle instead of being lost forever.
        """
        if await database.is_room_participant(channel.id, discord_user_id):
            return "already"

        retry_key = (int(channel.id), int(discord_user_id))
        if time.monotonic() < self._grant_retry_after.get(retry_key, 0.0):
            return "failed"

        guild = channel.guild
        member = guild.get_member(discord_user_id)
        if member is None:
            try:
                member = await guild.fetch_member(discord_user_id)
            except discord.HTTPException:
                member = None
        if member is None:
            self._grant_retry_after[retry_key] = time.monotonic() + GRANT_RETRY_SECONDS
            return "no_member"

        try:
            await channel.set_permissions(member, view_channel=True, send_messages=True)
        except discord.HTTPException as e:
            print(f"[warroom] could not give {member} access to #{channel.name}: {e}")
            self._grant_retry_after[retry_key] = time.monotonic() + GRANT_RETRY_SECONDS
            return "failed"

        await database.add_room_participant(channel.id, discord_user_id)
        self._grant_retry_after.pop(retry_key, None)
        try:
            await channel.send(f"{member.mention} you're now in this war room — coordinate here.")
        except discord.HTTPException:
            pass
        return "granted"

    async def _create_room_for_enemy(self, guild: discord.Guild, guild_id: int, enemy: dict, brackets: list[dict]) -> discord.TextChannel:
        num_cities = len(enemy.get("cities") or [])
        category_name = find_bracket_label(brackets, num_cities)
        category = await self._get_or_create_category(guild, category_name)

        enemy_name = enemy.get("nation_name", "unknown").lower().replace(" ", "")
        channel_name = f"c{num_cities}-{enemy_name}"[:90]

        overwrites = {guild.default_role: discord.PermissionOverwrite(view_channel=False)}
        ma_role_id = await database.get_guild_role(guild_id, "MA")
        if ma_role_id:
            ma_role = guild.get_role(ma_role_id)
            if ma_role:
                overwrites[ma_role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        channel = await guild.create_text_channel(channel_name, category=category, overwrites=overwrites)
        await database.create_war_room(guild_id, enemy["id"], channel.id, category.id)

        our_nations = await get_our_nations_for_enemy(self.bot, guild_id, enemy["id"])
        embed = build_room_pin_embed(enemy, our_nations)
        view = WarRoomUpdateView(self.bot, guild_id, enemy["id"])
        msg = await channel.send(embed=embed, view=view)
        try:
            await msg.pin()
        except discord.HTTPException:
            pass
        await database.set_pin_message(guild_id, enemy["id"], msg.id)
        return channel

    async def _sync_guild_warrooms(self, guild_id: int, guild: discord.Guild) -> tuple[int, int]:
        settings = await database.get_warroom_settings(guild_id)
        if not settings or not settings.get("enabled"):
            return 0, 0

        config = await database.get_alerts_config(guild_id)
        alliance_id = config.get("alliance_id") if config else None
        if not alliance_id:
            return 0, 0

        wars = await self.bot.pw_client.get_active_wars(alliance_id)
        brackets = await database.list_brackets(guild_id)

        # Keyed by int so the same enemy is never split in two when the API
        # sends its ID as text in one place and as a number in another.
        by_enemy: dict[int, dict] = {}
        by_enemy_wars: dict[int, list] = {}
        for war in wars:
            enemy = war.get("attacker") if war.get("_side") == "defense" else war.get("defender")
            our_nation = war.get("defender") if war.get("_side") == "defense" else war.get("attacker")
            if not enemy or not enemy.get("id"):
                continue
            enemy_key = int(enemy["id"])
            by_enemy.setdefault(enemy_key, enemy)
            by_enemy_wars.setdefault(enemy_key, []).append((war, our_nation))

        created = 0
        # egress_patch: one query for every room instead of one per enemy.
        rooms_now = None
        try:
            loaded = await database.get_all_war_rooms(guild_id)
            if isinstance(loaded, list):
                rooms_now = {int(r["enemy_nation_id"]): r for r in loaded}
        except Exception:
            rooms_now = None
        for enemy_id, enemy in by_enemy.items():
            if rooms_now is not None:
                room = rooms_now.get(enemy_id)
            else:
                room = await database.get_war_room(guild_id, enemy_id)
            if not room:
                # Only NEW rooms skip enemies idle 7+ days. A room that already
                # exists (for example one made with /manualwar) keeps getting
                # every member who is fighting that enemy.
                if is_inactive(enemy.get("last_active")):
                    continue
                channel = await self._create_room_for_enemy(guild, guild_id, enemy, brackets)
                created += 1
            else:
                channel = guild.get_channel(int(room["channel_id"]))
                if not channel:
                    continue

            # Everyone fighting this enemy gets access, whether they attacked
            # it (offensive war) or it attacked them (defensive war).
            stats = {"granted": 0, "already": 0, "no_member": 0, "failed": 0, "no_link": 0}
            offense = defense = 0
            for war, our_nation in by_enemy_wars[enemy_id]:
                if war.get("_side") == "offense":
                    offense += 1
                else:
                    defense += 1
                if not our_nation:
                    continue
                discord_id = await database.get_discord_id_for_nation(our_nation["id"])
                if not discord_id:
                    stats["no_link"] += 1
                    continue
                stats[await self._grant_access(channel, discord_id)] += 1

            if stats["granted"] or stats["no_member"] or stats["failed"] or stats["no_link"]:
                print(
                    f"[warroom] #{channel.name}: wars offense/defense {offense}/{defense}, "
                    f"granted {stats['granted']}, already {stats['already']}, "
                    f"no Discord link {stats['no_link']}, not in server {stats['no_member']}, "
                    f"failed {stats['failed']}"
                )

        # Auto-close: an enemy with no active wars for ~6 hours has its room
        # deleted. The loop runs every 120s, so 180 missed cycles = ~6 hours.
        # Counting consecutive misses also stops rooms flapping closed and
        # re-created on a one-off API hiccup.
        MISSING_THRESHOLD = 180
        closed = 0
        existing_rooms = await database.get_all_war_rooms(guild_id)
        active_enemy_ids = set(by_enemy.keys())

        for room in existing_rooms:
            enemy_id = int(room["enemy_nation_id"])

            if enemy_id in active_enemy_ids:
                if room.get("missing_count", 0) > 0:
                    await database.update_war_room_missing_count(guild_id, enemy_id, 0)
                continue

            current_missing = int(room.get("missing_count") or 0) + 1
            if current_missing < MISSING_THRESHOLD:
                await database.update_war_room_missing_count(guild_id, enemy_id, current_missing)
                continue

            channel = guild.get_channel(int(room["channel_id"]))
            if channel:
                try:
                    await channel.delete(
                        reason="War(s) finished — auto-delete after 6h grace"
                    )
                except discord.HTTPException:
                    pass
            await database.delete_war_room(guild_id, enemy_id)
            closed += 1

        return created, closed

    @tasks.loop(seconds=ATTACK_TRACK_INTERVAL_SECONDS)
    async def warroom_loop(self):
        try:
            configs = await database.get_all_alerts_configs()
            for config in configs:
                guild = self.bot.get_guild(config["guild_id"])
                if not guild:
                    continue
                try:
                    await self._sync_guild_warrooms(config["guild_id"], guild)
                except Exception as e:
                    print(f"[warroom] sync error: {e}")

                try:
                    await self._track_attacks_for_guild(config["guild_id"], guild, config.get("alliance_id"))
                except Exception as e:
                    print(f"[warroom] attack tracking error: {e}")
                try:
                    await self._run_scheduled_deletes(guild)
                except Exception as e:
                    print(f"[warroom] scheduled delete: {e}")
        except Exception as e:
            print(f"[warroom] loop error: {e}")

    async def _run_scheduled_deletes(self, guild: discord.Guild) -> None:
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

    @warroom_loop.before_loop
    async def before_loop(self):
        await self.bot.wait_until_ready()

    async def _track_attacks_for_guild(self, guild_id: int, guild: discord.Guild, alliance_id: int | None):
        from datetime import datetime, timezone, timedelta

        if not alliance_id:
            return
        rooms = await database.get_all_war_rooms(guild_id)
        if not rooms:
            return

        wars = await self.bot.pw_client.get_active_wars(alliance_id)

        wars_by_enemy: dict[int, list] = {}
        for war in wars:
            enemy = war.get("attacker") if war.get("_side") == "defense" else war.get("defender")
            if enemy and enemy.get("id"):
                eid = int(enemy["id"])
                wars_by_enemy.setdefault(eid, []).append(war)
                # Keep a durable list of war IDs for this enemy so we can
                # still fetch Victory/AllianceLoot after the war ends.
                key = (guild_id, eid)
                ids = self._last_war_ids.setdefault(key, [])
                wid = int(war["id"])
                if wid not in ids:
                    ids.append(wid)

        cutoff = datetime.now(timezone.utc) - timedelta(minutes=ATTACK_FEED_MAX_AGE_MINUTES)

        for room in rooms:
            channel = guild.get_channel(int(room["channel_id"]))
            if not channel:
                continue

            enemy_id = int(room["enemy_nation_id"])
            key = (guild_id, enemy_id)
            active = wars_by_enemy.get(enemy_id, [])

            # Prefer live war objects; fall back to last known war IDs
            # (needed for Victory / Alliance Loot on finished wars).
            war_jobs: list[tuple[dict | None, int]] = []
            if active:
                for war in active:
                    war_jobs.append((war, int(war["id"])))
            else:
                for wid in self._last_war_ids.get(key, []):
                    war_jobs.append((None, wid))

            if not war_jobs:
                continue

            fresh = []
            for war_obj, war_id in war_jobs:
                try:
                    attacks = await self.bot.pw_client.get_war_attacks(war_id)
                except Exception as e:
                    print(f"[warroom] get_war_attacks failed for war {war_id}: {e}")
                    continue

                # If we only have a war id (ended war), load the war once
                # so build_attack_embed still has attacker/defender names.
                if war_obj is None and attacks:
                    try:
                        war_obj = await self.bot.pw_client.get_war(war_id)
                    except Exception as e:
                        print(f"[warroom] get_war failed for war {war_id}: {e}")
                        war_obj = {"id": war_id, "attacker": {}, "defender": {}, "_side": "defense"}
                    if not war_obj:
                        war_obj = {"id": war_id, "attacker": {}, "defender": {}, "_side": "defense"}
                    # Best-effort side tag for colouring embeds
                    if "_side" not in war_obj:
                        war_obj["_side"] = "defense"

                for attack in attacks:
                    try:
                        when = datetime.fromisoformat(attack["date"].replace("Z", "+00:00"))
                    except Exception:
                        continue
                    if when < cutoff and (attack.get("type") or "").upper() not in LOOT_ATTACKS:
                        continue
                    # Victory / AllianceLoot: allow up to 48h so we don't miss war-end posts
                    if (attack.get("type") or "").upper() in LOOT_ATTACKS:
                        from datetime import timedelta as _td
                        if when < datetime.now(timezone.utc) - _td(hours=48):
                            continue
                    if await database.is_attack_seen(guild_id, int(attack["id"])):
                        continue
                    fresh.append((when, war_obj or {"id": war_id, "attacker": {}, "defender": {}, "_side": "defense"}, attack))

            if not fresh:
                continue

            fresh.sort(key=lambda item: item[0])
            batch = fresh[:ATTACK_FEED_MAX_PER_CYCLE]
            embeds_to_send = [build_attack_embed(war, attack, when) for when, war, attack in batch]
            try:
                await channel.send(embeds=embeds_to_send)
            except discord.HTTPException as e:
                print(f"[warroom] failed to post attack batch in {channel.name}: {e}")
                continue
            for _, _, attack in batch:
                await database.mark_attack_seen(guild_id, int(attack["id"]))
            try:
                await _check_order_violations(self.bot, guild_id, channel, enemy_id, batch)
            except Exception as e:
                print(f"[warroom] violation check: {e}")
            try:
                await post_stack_advice_for_room(self.bot, guild_id, channel, enemy_id)
            except Exception as e:
                print(f"[warroom] advice after attacks: {e}")




async def post_stack_advice_for_room(bot, guild_id: int, channel: discord.TextChannel, enemy_id: int) -> None:
    """After live attacks, refresh sequential MILCOM orders in the room."""
    try:
        from cogs.waradvisor import (
            _load_fighter,
            _stack_orders,
            OBJ_AIR_BLOCKADE_GROUND,
        )
        from cogs.warroom import get_our_nations_for_enemy
    except Exception as e:
        print(f"[warroom] advice import failed: {e}")
        return
    try:
        enemy = await bot.pw_client.get_nation(int(enemy_id))
        if not enemy:
            return
        our_list = await get_our_nations_for_enemy(bot, guild_id, int(enemy_id))
        if not our_list:
            return
        fighters = []
        for n in our_list:
            try:
                fighters.append(await _load_fighter(bot.pw_client, n, enemy))
            except Exception as e:
                print(f"[warroom] fighter load: {e}")
        if not fighters:
            return
        room = await database.get_war_room(guild_id, int(enemy_id))
        objective = (room or {}).get("objective") or OBJ_AIR_BLOCKADE_GROUND
        body = _stack_orders(fighters, enemy, objective)
        if len(body) > 1900:
            body = body[:1900] + "\n…"

        assignments = {}
        for f in fighters:
            name = (f.get("name") or "").lower()
            nid = str(f.get("id"))
            if not name:
                continue
            action = "hold"
            for line in body.splitlines():
                if name in line.lower():
                    ll = line.lower()
                    if "naval" in ll and "no naval" not in ll and "not naval" not in ll:
                        action = "naval"
                    elif "airstrike" in ll or ("aircraft" in ll and "dogfight" in ll):
                        action = "air"
                    elif "ground now" in ll or ("**ground**" in ll and "hold" not in ll):
                        action = "ground"
                    elif "hold" in ll or "wait" in ll or "bank" in ll or "no naval" in ll:
                        action = "hold"
            assignments[nid] = {"name": f.get("name"), "action": action}

        try:
            await database.set_war_room_orders(guild_id, int(enemy_id), body, assignments)
        except Exception as e:
            print(f"[warroom] save orders: {e}")

        await channel.send("**Updated orders** (after latest attack)\n" + body)
    except Exception as e:
        print(f"[warroom] post_stack_advice failed: {e}")


async def _check_order_violations(bot, guild_id, channel, enemy_id, batch):
    return



async def setup(bot: commands.Bot):
    await bot.add_cog(WarRoom(bot))
