"""
/timezone set | online | ping

Uses the same ai_user_timezones table as reminders, so a member sets it once
and it applies in every server.
"""
import logging
from datetime import datetime, timezone as dt_timezone

import discord
from discord import app_commands
from discord.ext import commands

from utils import database, reminders_db, timezones
from utils.ai_actions import resolve_timezone

log = logging.getLogger("evergreen-bot.timezone")

AWAKE_FROM, AWAKE_UNTIL = 8, 23   # local hours: 08:00 up to 23:00
FOOTER = "Evergreen Tech"


def chunks(parts: list[str], limit: int, sep: str):
    block = ""
    for part in parts:
        if block and len(block) + len(sep) + len(part) > limit:
            yield block
            block = part
        else:
            block = f"{block}{sep}{part}" if block else part
    if block:
        yield block


class Timezone(commands.Cog):
    group = app_commands.Group(name="timezone", description="Member timezones", guild_only=True)

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _awake(self, members):
        """([(member, local time)], number without a timezone)."""
        members = [m for m in members if not m.bot]
        stored = await timezones.list_for_users([m.id for m in members])
        now = datetime.now(dt_timezone.utc)
        awake = []
        for member in members:
            resolved = resolve_timezone(stored.get(member.id, ""))
            if resolved is None:
                continue
            local = now.astimezone(resolved.tz)
            if AWAKE_FROM <= local.hour < AWAKE_UNTIL:
                awake.append((member, local))
        awake.sort(key=lambda pair: (pair[1].utcoffset(), pair[0].display_name.lower()))
        return awake, len(members) - len(stored)

    async def _is_ia(self, member) -> bool:
        ia_role = await database.get_guild_role(member.guild.id, "IA")
        return ia_role is not None and member.get_role(int(ia_role)) is not None

    @group.command(name="set", description="Set your timezone")
    @app_commands.describe(place="Type your country or city, then pick from the list")
    async def set_timezone(self, interaction: discord.Interaction, place: str):
        await interaction.response.defer()
        known = {zone for _, _, zone in timezones.entries()}
        resolved = resolve_timezone(place) if place in known else None
        if resolved is None:
            return await interaction.followup.send("❌ Pick a place from the list.")
        try:
            await reminders_db.set_timezone(interaction.user.id, resolved.name)
        except Exception:
            log.exception("Could not save timezone")
            return await interaction.followup.send("❌ I couldn't save that. Try again later.")

        reminders = self.bot.get_cog("Reminders")
        if reminders is not None:
            reminders._tz[interaction.user.id] = resolved   # refresh its cache

        local = datetime.now(dt_timezone.utc).astimezone(resolved.tz)
        await interaction.followup.send(
            f"✅ Timezone set to **{resolved.name}**. Your time is **{local:%H:%M}**."
        )

    @set_timezone.autocomplete("place")
    async def place_autocomplete(self, interaction: discord.Interaction, current: str):
        return [app_commands.Choice(name=label, value=zone) for label, zone in timezones.search(current)]

    @group.command(name="online", description="Who is in their waking hours right now (IA only)")
    async def online(self, interaction: discord.Interaction):
        await interaction.response.defer()
        try:
            if not await self._is_ia(interaction.user):
                return await interaction.followup.send("❌ Only the IA role can use this.")
            awake, unset = await self._awake(interaction.guild.members)
        except Exception:
            log.exception("Could not read timezones")
            return await interaction.followup.send("❌ I couldn't read timezones right now.")

        lines = [f"`{local:%H:%M}` {member.mention}" for member, local in awake]
        pages = list(chunks(lines, 4000, "\n")) or ["Nobody with a timezone set is in waking hours."]
        for number, page in enumerate(pages, start=1):
            embed = discord.Embed(title=f"🕒 Awake now: {len(awake)}", description=page,
                                  color=discord.Color.dark_green())
            embed.set_footer(text=f"{FOOTER} • {unset} without a timezone • page {number}/{len(pages)}")
            await interaction.followup.send(embed=embed)

    @group.command(name="ping", description="Ping members who are in their waking hours (IA / Manage Server)")
    @app_commands.describe(message="What to tell them")
    async def ping(self, interaction: discord.Interaction, message: app_commands.Range[str, 1, 1500]):
        await interaction.response.defer()

        async def reply(text: str):
            await interaction.followup.send(text)

        try:
            ia_role = await database.get_guild_role(interaction.guild_id, "IA")
            allowed = interaction.user.guild_permissions.manage_guild or (
                ia_role is not None and interaction.user.get_role(int(ia_role)) is not None
            )
            if not allowed:
                return await reply("❌ Only IA or members with Manage Server can use this.")
            channel = interaction.channel
            members = [m for m in interaction.guild.members
                       if m.id != interaction.user.id and channel.permissions_for(m).view_channel]
            awake, _ = await self._awake(members)
        except Exception:
            log.exception("Timezone ping failed")
            return await reply("❌ I couldn't read timezones right now.")

        if not awake:
            return await reply("Nobody who can see this channel is in waking hours.")

        only_users = discord.AllowedMentions(everyone=False, roles=False, users=True)
        try:
            await channel.send(
                f"📢 From {interaction.user.mention}: {message}",
                allowed_mentions=discord.AllowedMentions.none(),
            )
            for block in chunks([m.mention for m, _ in awake], 2000, " "):
                await channel.send(block, allowed_mentions=only_users)
        except discord.HTTPException:
            return await reply("❌ I couldn't send messages in this channel.")
        await reply(f"✅ Pinged {len(awake)} member(s).")


async def setup(bot: commands.Bot):
    await bot.add_cog(Timezone(bot))
