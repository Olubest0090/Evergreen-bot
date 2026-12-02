"""
Manual War Room commands requested by Kali.

/manualwar open — paste an enemy nation link/ID → create channel, pick 3 members, optionally ping + DM them
/manualwar mass — paste an enemy alliance → auto-assign members (max 2 wars each), create multiple rooms

Both commands have send_dm and ping options (default True) so members only get
DMed / pinged when you want them to be.

The group is named "manualwar" (not "warroom") because cogs/warroom.py already
owns the top-level /warroom group; two groups with the same name raise
CommandAlreadyRegistered and crash the bot on startup.

This lives in its own cog so it doesn't interfere with the existing auto warroom system.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from utils import database, embeds
from utils.formatting import nation_block

NATION_URL_RE = re.compile(r"nation[/=]id=(\d+)|nation/(\d+)", re.I)
ALLIANCE_URL_RE = re.compile(r"alliance[/=]id=(\d+)|alliance/(\d+)", re.I)

MAX_WARS_PER_MEMBER = 2
MEMBERS_PER_ROOM = 3


def extract_id(text: str, pattern: re.Pattern) -> int | None:
    text = text.strip()
    if text.isdigit():
        return int(text)
    m = pattern.search(text)
    if m:
        return int(m.group(1) or m.group(2))
    return None


async def get_linked_members(bot: commands.Bot, guild: discord.Guild, alliance_id: int) -> list[dict]:
    """
    Returns list of dicts:
    {
        "discord_id": int,
        "member": discord.Member,
        "nation": dict,          # full nation data
        "active_wars": int,
    }
    Only includes people who are linked + currently in the alliance.
    """
    try:
        members_data = await bot.pw_client.get_alliance_members(alliance_id)
    except Exception:
        return []

    result = []
    for nation in members_data:
        # Count active wars for this nation
        off = len([w for w in (nation.get("offensive_wars") or []) if (w.get("turns_left") or 0) > 0])
        deff = len([w for w in (nation.get("defensive_wars") or []) if (w.get("turns_left") or 0) > 0])
        active_wars = off + deff

        discord_id = await database.get_discord_id_for_nation(nation["id"])
        if not discord_id:
            continue

        member = guild.get_member(discord_id)
        if not member:
            try:
                member = await guild.fetch_member(discord_id)
            except Exception:
                continue

        result.append({
            "discord_id": discord_id,
            "member": member,
            "nation": nation,
            "active_wars": active_wars,
            "score": nation.get("score") or 0,
        })
    return result


def pick_best_members(
    candidates: list[dict],
    enemy_score: float,
    already_used: set[int],
    count: int = MEMBERS_PER_ROOM,
) -> list[dict]:
    """
    Prefer people who:
    - Have fewer than MAX_WARS_PER_MEMBER active wars
    - Are not already assigned in this run
    - Score is reasonably close to the enemy (within 0.75x – 2.5x range ideally)
    """
    eligible = [
        c for c in candidates
        if c["active_wars"] < MAX_WARS_PER_MEMBER
        and c["discord_id"] not in already_used
    ]

    def score_distance(c):
        s = c["score"]
        if s <= 0:
            return 999999
        # Prefer people who can actually hit the enemy
        low, high = enemy_score * 0.75, enemy_score * 2.5
        if low <= s <= high:
            return abs(s - enemy_score)
        return 100000 + abs(s - enemy_score)

    eligible.sort(key=lambda c: (c["active_wars"], score_distance(c)))
    return eligible[:count]


class ManualWarroom(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    warroom_group = app_commands.Group(
        name="manualwar",
        description="Manual war room tools",
        default_permissions=discord.Permissions(manage_channels=True),
    )

    # ------------------------------------------------------------------
    # /manualwar open  (single enemy nation)
    # ------------------------------------------------------------------

    @warroom_group.command(
        name="open",
        description="Create a war room for an enemy nation and assign 3 members",
    )
    @app_commands.describe(
        enemy="Enemy nation link, ID, or exact name",
        category="Optional category to put the channel in",
        members="How many members to assign (default 3)",
        send_dm="DM the assigned members (default True)",
        ping="Ping the assigned members in the war room channel (default True)",
    )
    async def open_room(
        self,
        interaction: discord.Interaction,
        enemy: str,
        category: discord.CategoryChannel | None = None,
        members: app_commands.Range[int, 1, 5] = 3,
        send_dm: bool = True,
        ping: bool = True,
    ):
        await interaction.response.defer()

        config = await database.get_alerts_config(interaction.guild_id)
        if not config or not config.get("alliance_id"):
            await interaction.followup.send(
                embed=embeds.error("Not Configured", "Set the alliance first with `/alerts alliance`.")
            )
            return

        alliance_id = config["alliance_id"]

        # Resolve enemy
        nation_id = extract_id(enemy, NATION_URL_RE)
        try:
            if nation_id:
                enemy_nation = await self.bot.pw_client.get_nation(nation_id)
            else:
                enemy_nation = await self.bot.pw_client.get_nation_by_name(enemy.strip())
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("API Error", str(e)))
            return

        if not enemy_nation:
            await interaction.followup.send(
                embed=embeds.error("Nation Not Found", f"Could not find `{enemy}` on Politics & War.")
            )
            return

        enemy_id = int(enemy_nation["id"])
        enemy_name = enemy_nation.get("nation_name", "Unknown")
        enemy_score = enemy_nation.get("score") or 0

        # Check if room already exists
        existing = await database.get_war_room(interaction.guild_id, enemy_id)
        if existing:
            ch = interaction.guild.get_channel(existing["channel_id"])
            if ch:
                await interaction.followup.send(
                    embed=embeds.info("Room Already Exists", f"War room already open: {ch.mention}")
                )
                return

        # Get eligible members
        candidates = await get_linked_members(self.bot, interaction.guild, alliance_id)
        chosen = pick_best_members(candidates, enemy_score, set(), count=members)

        if not chosen:
            await interaction.followup.send(
                embed=embeds.error(
                    "No Eligible Members",
                    "No linked members found who have fewer than 2 active wars.",
                )
            )
            return

        # Create the channel
        safe_name = re.sub(r"[^a-z0-9\-]", "", enemy_name.lower().replace(" ", "-"))[:20]
        channel_name = f"war-{safe_name}"

        overwrites = {
            interaction.guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.guild.me: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, manage_channels=True, manage_messages=True
            ),
        }

        # Give MA role access if configured
        ma_role_id = await database.get_guild_role(interaction.guild_id, "MA")
        if ma_role_id:
            role = interaction.guild.get_role(ma_role_id)
            if role:
                overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        # Give the assigned members access
        for c in chosen:
            overwrites[c["member"]] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

        try:
            channel = await interaction.guild.create_text_channel(
                name=channel_name,
                category=category,
                overwrites=overwrites,
                topic=f"War vs {enemy_name} (ID {enemy_id}) | Assigned by {interaction.user.display_name}",
            )
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Create Failed", str(e)))
            return

        # Save to database
        try:
            await database.create_war_room(
                interaction.guild_id,
                enemy_id,
                channel.id,
                category.id if category else 0,
            )
        except Exception:
            pass  # non-fatal

        # Build the pin embed
        our_blocks = "\n".join(
            f"• {c['member'].mention} — **{c['nation'].get('nation_name')}** "
            f"(score {c['score']:,.0f}, {c['active_wars']} wars)"
            for c in chosen
        )

        pin_embed = embeds.info(
            f"War Room — {enemy_name}",
            f"**Enemy:** [{enemy_name}](https://politicsandwar.com/nation/id={enemy_id})\n"
            f"**Leader:** {enemy_nation.get('leader_name', '?')}\n"
            f"**Score:** {enemy_score:,.2f}\n"
            f"**Alliance:** {(enemy_nation.get('alliance') or {}).get('name', 'None')}\n\n"
            f"**Assigned Members:**\n{our_blocks}\n\n"
            f"*Opened by {interaction.user.mention}*",
        )

        # Mentions inside an embed never ping, so only the message content matters here.
        mentions = " ".join(c["member"].mention for c in chosen) if ping else None
        pin_msg = await channel.send(content=mentions, embed=pin_embed)
        try:
            await pin_msg.pin()
        except Exception:
            pass

        # DM the assigned members
        dm_failed = 0
        if send_dm:
            dm_text = (
                f"**You have been assigned to a war room.**\n\n"
                f"**Enemy:** {enemy_name}\n"
                f"**Channel:** {channel.mention} in **{interaction.guild.name}**\n\n"
                f"Please check the channel for details."
            )
            for c in chosen:
                try:
                    await c["member"].send(embed=embeds.info("War Room Assignment", dm_text))
                except Exception:
                    dm_failed += 1  # DMs closed

        notes = []
        notes.append("DMs sent" if send_dm else "no DMs")
        notes.append("members pinged" if ping else "no ping")
        extra = f"\n*{', '.join(notes)}*"
        if send_dm and dm_failed:
            extra += f"\n⚠️ {dm_failed} member(s) have DMs closed."

        await interaction.followup.send(
            embed=embeds.success(
                "War Room Created",
                f"{channel.mention} created for **{enemy_name}**\n"
                f"Assigned: {', '.join(c['member'].mention for c in chosen)}{extra}",
            )
        )

    # ------------------------------------------------------------------
    # /manualwar mass  (entire enemy alliance)
    # ------------------------------------------------------------------

    @warroom_group.command(
        name="mass",
        description="Create war rooms against an entire enemy alliance (auto-assigns members)",
    )
    @app_commands.describe(
        alliance="Enemy alliance link, ID, or exact name",
        category="Category to put the channels in",
        max_rooms="Maximum number of rooms to create (default 10)",
        members_per_room="Members to assign per room (default 3)",
        send_dm="DM the assigned members (default True)",
        ping="Ping the assigned members in each war room channel (default True)",
    )
    async def mass_rooms(
        self,
        interaction: discord.Interaction,
        alliance: str,
        category: discord.CategoryChannel | None = None,
        max_rooms: app_commands.Range[int, 1, 25] = 10,
        members_per_room: app_commands.Range[int, 1, 5] = 3,
        send_dm: bool = True,
        ping: bool = True,
    ):
        await interaction.response.defer()

        config = await database.get_alerts_config(interaction.guild_id)
        if not config or not config.get("alliance_id"):
            await interaction.followup.send(
                embed=embeds.error("Not Configured", "Set the alliance first with `/alerts alliance`.")
            )
            return

        our_alliance_id = config["alliance_id"]

        # Resolve enemy alliance
        alliance_id = extract_id(alliance, ALLIANCE_URL_RE)
        try:
            if alliance_id:
                enemy_aa = await self.bot.pw_client.get_alliance_by_id_or_name(str(alliance_id))
            else:
                enemy_aa = await self.bot.pw_client.get_alliance_by_id_or_name(alliance.strip())
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("API Error", str(e)))
            return

        if not enemy_aa:
            await interaction.followup.send(
                embed=embeds.error("Alliance Not Found", f"Could not find `{alliance}`.")
            )
            return

        enemy_aa_id = int(enemy_aa["id"])
        enemy_aa_name = enemy_aa.get("name", "Unknown")

        # Get enemy nations
        try:
            enemy_members = await self.bot.pw_client.get_alliance_members(enemy_aa_id)
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("API Error", str(e)))
            return

        if not enemy_members:
            await interaction.followup.send(embed=embeds.error("Empty Alliance", "That alliance has no members."))
            return

        # Sort enemies by score descending (hit the bigger ones first)
        enemy_members.sort(key=lambda n: n.get("score") or 0, reverse=True)

        # Get our eligible people
        candidates = await get_linked_members(self.bot, interaction.guild, our_alliance_id)
        if not candidates:
            await interaction.followup.send(
                embed=embeds.error("No Linked Members", "No one is linked or everyone already has 2+ wars.")
            )
            return

        used_discord_ids: set[int] = set()
        created = []
        skipped = []

        for enemy_nation in enemy_members:
            if len(created) >= max_rooms:
                break

            enemy_id = int(enemy_nation["id"])
            enemy_name = enemy_nation.get("nation_name", "Unknown")
            enemy_score = enemy_nation.get("score") or 0

            # Skip if room already exists
            existing = await database.get_war_room(interaction.guild_id, enemy_id)
            if existing:
                skipped.append(f"{enemy_name} (room already exists)")
                continue

            chosen = pick_best_members(
                candidates, enemy_score, used_discord_ids, count=members_per_room
            )
            if len(chosen) < 1:
                skipped.append(f"{enemy_name} (no eligible members left)")
                continue

            # Mark them as used for this mass run
            for c in chosen:
                used_discord_ids.add(c["discord_id"])

            # Create channel
            safe_name = re.sub(r"[^a-z0-9\-]", "", enemy_name.lower().replace(" ", "-"))[:18]
            channel_name = f"war-{safe_name}"

            overwrites = {
                interaction.guild.default_role: discord.PermissionOverwrite(view_channel=False),
                interaction.guild.me: discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, manage_channels=True, manage_messages=True
                ),
            }
            ma_role_id = await database.get_guild_role(interaction.guild_id, "MA")
            if ma_role_id:
                role = interaction.guild.get_role(ma_role_id)
                if role:
                    overwrites[role] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

            for c in chosen:
                overwrites[c["member"]] = discord.PermissionOverwrite(view_channel=True, send_messages=True)

            try:
                channel = await interaction.guild.create_text_channel(
                    name=channel_name,
                    category=category,
                    overwrites=overwrites,
                    topic=f"War vs {enemy_name} ({enemy_aa_name}) | Mass assigned",
                )
            except Exception as e:
                skipped.append(f"{enemy_name} (create failed: {e})")
                continue

            try:
                await database.create_war_room(
                    interaction.guild_id,
                    enemy_id,
                    channel.id,
                    category.id if category else 0,
                )
            except Exception:
                pass

            our_blocks = "\n".join(
                f"• {c['member'].mention} — **{c['nation'].get('nation_name')}**"
                for c in chosen
            )
            pin_embed = embeds.info(
                f"War Room — {enemy_name}",
                f"**Enemy:** [{enemy_name}](https://politicsandwar.com/nation/id={enemy_id})\n"
                f"**Score:** {enemy_score:,.2f}\n"
                f"**Alliance:** {enemy_aa_name}\n\n"
                f"**Assigned:**\n{our_blocks}\n\n"
                f"*Mass opened by {interaction.user.mention}*",
            )
            mentions = " ".join(c["member"].mention for c in chosen) if ping else None
            pin_msg = await channel.send(content=mentions, embed=pin_embed)
            try:
                await pin_msg.pin()
            except Exception:
                pass

            # DM them
            if send_dm:
                for c in chosen:
                    try:
                        await c["member"].send(
                            embed=embeds.info(
                                "War Room Assignment",
                                f"You were assigned to fight **{enemy_name}**.\n"
                                f"Channel: {channel.mention} in **{interaction.guild.name}**",
                            )
                        )
                    except Exception:
                        pass

            created.append(f"{channel.mention} → **{enemy_name}** ({', '.join(c['member'].display_name for c in chosen)})")

            # Small delay so we don't hit Discord rate limits hard
            await asyncio.sleep(1.2)

        # Summary
        summary = [f"**Created {len(created)} war room(s)** against **{enemy_aa_name}**:\n"]
        summary.extend(created[:15])
        if len(created) > 15:
            summary.append(f"…and {len(created) - 15} more")

        summary.append(
            f"\n*{'DMs sent' if send_dm else 'no DMs'}, {'members pinged' if ping else 'no ping'}*"
        )

        if skipped:
            summary.append(f"\n**Skipped ({len(skipped)}):**")
            summary.extend(skipped[:8])
            if len(skipped) > 8:
                summary.append(f"…and {len(skipped) - 8} more")

        await interaction.followup.send(
            embed=embeds.success("Mass War Rooms", "\n".join(summary))
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(ManualWarroom(bot))
