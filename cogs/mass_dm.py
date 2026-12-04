"""
Mass DM (Evergreen main server).

/massdm send [min_cities] [max_cities] [alliance_id]
    1. A pop-up box opens: type an optional title and the message.
    2. The bot shows a preview with the recipient count. Nothing is sent yet.
    3. Press Send and the bot DMs every matching alliance member one by one.
       Press Cancel to stop.

Default recipients are ALL alliance members. Fill min_cities and/or
max_cities to message only a city tier (for example 1 to 10).

No database is used.
"""

import asyncio
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from cogs.member_rooms import find_discord_member, real_members, resolve_alliance_id
from utils import embeds

SEND_DELAY_SECONDS = 1.5
PROGRESS_EVERY = 20
MAX_CONSECUTIVE_ERRORS = 5


def build_dm_embed(title: str, body: str, sender: discord.abc.User, guild: discord.Guild) -> discord.Embed:
    embed = discord.Embed(
        title=title or f"Message from {guild.name}",
        description=body,
        color=discord.Color.green(),
    )
    embed.set_footer(text=f"Sent by {sender.display_name} · {guild.name}")
    return embed


class MassDMModal(discord.ui.Modal, title="Mass DM"):
    subject = discord.ui.TextInput(
        label="Title (optional)",
        required=False,
        max_length=100,
        placeholder="e.g. Important announcement",
    )
    body = discord.ui.TextInput(
        label="Message",
        style=discord.TextStyle.paragraph,
        required=True,
        max_length=3500,
        placeholder="Type the message the bot will DM to members",
    )

    def __init__(self, cog, alliance_id, min_cities, max_cities):
        super().__init__()
        self.cog = cog
        self.alliance_id = alliance_id
        self.min_cities = min_cities
        self.max_cities = max_cities

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.cog.prepare(
                interaction,
                str(self.subject.value or "").strip(),
                str(self.body.value).strip(),
                self.alliance_id,
                self.min_cities,
                self.max_cities,
            )
        except Exception as e:
            import traceback

            traceback.print_exc()
            await interaction.followup.send(embed=embeds.error("Mass DM failed", str(e)[:300]), ephemeral=True)


class ConfirmView(discord.ui.View):
    def __init__(self, cog, author_id, embed, recipients, missing, scope):
        super().__init__(timeout=600)
        self.cog = cog
        self.author_id = author_id
        self.embed = embed
        self.recipients = recipients
        self.missing = missing
        self.scope = scope

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.author_id:
            await interaction.response.send_message("Only the person who started this can use these buttons.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Send to everyone listed", style=discord.ButtonStyle.success)
    async def send(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Sending…", embed=None, view=None)
        try:
            await self.cog.deliver(interaction, self.embed, self.recipients, self.missing, self.scope)
        except Exception as e:
            import traceback

            traceback.print_exc()
            await interaction.edit_original_response(content=f"Mass DM stopped with an error: `{str(e)[:200]}`")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.stop()
        await interaction.response.edit_message(content="Cancelled. Nothing was sent.", embed=None, view=None)


class MassDM(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._locks: dict[int, asyncio.Lock] = {}

    massdm_group = app_commands.Group(
        name="massdm",
        description="Send a DM to alliance members through the bot",
        default_permissions=discord.Permissions(manage_guild=True),
        guild_only=True,
    )

    @massdm_group.command(name="send", description="Write a message and DM it to alliance members")
    @app_commands.describe(
        min_cities="Only members with at least this many cities (leave empty for everyone)",
        max_cities="Only members with at most this many cities (leave empty for everyone)",
        alliance_id="Alliance ID (only if I can't find it)",
    )
    async def send(
        self,
        interaction: discord.Interaction,
        min_cities: Optional[app_commands.Range[int, 1, 100]] = None,
        max_cities: Optional[app_commands.Range[int, 1, 100]] = None,
        alliance_id: Optional[int] = None,
    ):
        if min_cities and max_cities and min_cities > max_cities:
            return await interaction.response.send_message(
                "min_cities can't be higher than max_cities.", ephemeral=True
            )
        lock = self._locks.get(interaction.guild_id)
        if lock and lock.locked():
            return await interaction.response.send_message(
                "A mass DM is already being sent in this server. Wait for it to finish.", ephemeral=True
            )
        await interaction.response.send_modal(MassDMModal(self, alliance_id, min_cities, max_cities))

    async def prepare(self, interaction, title, body, alliance_override, min_cities, max_cities):
        guild = interaction.guild
        if not body:
            return await interaction.followup.send("The message was empty.", ephemeral=True)

        aid = await resolve_alliance_id(guild, alliance_override)
        if not aid:
            return await interaction.followup.send(
                embed=embeds.error(
                    "Mass DM",
                    "I don't know the alliance ID for this server yet. Run again with `alliance_id:<id>`.",
                ),
                ephemeral=True,
            )

        nations = real_members(await self.bot.pw_client.get_alliance_members(aid))
        if not nations:
            return await interaction.followup.send(
                embed=embeds.error("Mass DM", "The API returned no members. Try again shortly."),
                ephemeral=True,
            )

        picked = []
        for n in nations:
            cities = len(n.get("cities") or [])
            if min_cities and cities < min_cities:
                continue
            if max_cities and cities > max_cities:
                continue
            picked.append(n)
        if not picked:
            return await interaction.followup.send(
                embed=embeds.error("Mass DM", "No members match that city range."), ephemeral=True
            )

        recipients = []
        missing = []
        seen = set()
        for n in picked:
            member = await find_discord_member(guild, n)
            if member is None or member.bot:
                missing.append(n.get("nation_name", "?"))
                continue
            if member.id in seen:
                continue
            seen.add(member.id)
            recipients.append((member, n))

        if not recipients:
            return await interaction.followup.send(
                embed=embeds.error("Mass DM", "None of the matching members could be found in this server."),
                ephemeral=True,
            )

        if min_cities or max_cities:
            scope = f"cities {min_cities or 1}-{max_cities or '∞'}"
        else:
            scope = "all alliance members"

        dm_embed = build_dm_embed(title, body, interaction.user, guild)
        lines = [
            f"**Recipients:** {len(recipients)} ({scope})",
            f"**Not reachable (no Discord found):** {len(missing)}",
            "",
            "This is exactly what they will receive. Nothing has been sent yet.",
        ]
        info = embeds.info("Mass DM preview", "\n".join(lines))
        view = ConfirmView(self, interaction.user.id, dm_embed, recipients, missing, scope)
        await interaction.followup.send(embeds=[info, dm_embed], view=view, ephemeral=True)

    async def deliver(self, interaction, dm_embed, recipients, missing, scope):
        guild = interaction.guild
        lock = self._locks.setdefault(guild.id, asyncio.Lock())
        if lock.locked():
            return await interaction.edit_original_response(
                content="Another mass DM is already running here. Nothing was sent."
            )

        async with lock:
            sent = 0
            closed = []
            errors = []
            consecutive = 0
            stopped_early = False
            total = len(recipients)

            for index, (member, nation) in enumerate(recipients, start=1):
                try:
                    await member.send(embed=dm_embed)
                    sent += 1
                    consecutive = 0
                except discord.Forbidden:
                    closed.append(nation.get("nation_name") or member.display_name)
                    consecutive = 0
                except discord.HTTPException as e:
                    errors.append(f"{member.display_name} ({e.status})")
                    consecutive += 1
                    if consecutive >= MAX_CONSECUTIVE_ERRORS:
                        stopped_early = True
                        break

                if index % PROGRESS_EVERY == 0:
                    try:
                        await interaction.edit_original_response(content=f"Sending… {index}/{total}")
                    except discord.HTTPException:
                        pass
                await asyncio.sleep(SEND_DELAY_SECONDS)

        lines = [
            f"**Sent:** {sent} of {total} ({scope})",
            f"**DMs closed:** {len(closed)}",
            f"**No Discord found in this server:** {len(missing)}",
        ]
        if errors:
            lines.append(f"**Errors:** {len(errors)}")
        if stopped_early:
            lines.append(
                "\n⚠️ Stopped early after repeated Discord errors. Wait a while before trying again."
            )
        if closed:
            shown = ", ".join(closed[:30])
            more = f" (+{len(closed) - 30} more)" if len(closed) > 30 else ""
            lines.append(f"\n**DMs closed:** {shown}{more}")
        if missing:
            shown = ", ".join(missing[:30])
            more = f" (+{len(missing) - 30} more)" if len(missing) > 30 else ""
            lines.append(f"\n**Not found:** {shown}{more}")

        await interaction.edit_original_response(
            content=None, embed=embeds.success("Mass DM finished", "\n".join(lines)[:4000])
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(MassDM(bot))
