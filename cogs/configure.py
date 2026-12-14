"""
/configure — set multi-server and recruit URLs for this guild.

Keys:
  main_server_id         Discord ID of the main Evergreen server
  milcom_guild_id        Discord ID of the milcom server
  alliance_website_url   Alliance site (posted in new member rooms)
  milcom_invite_url      Permanent milcom invite (posted in new member rooms)
"""

from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands

from utils import embeds
from utils.guild_settings import SETTINGS_KEYS, get_settings, set_setting

KEY_CHOICES = [
    app_commands.Choice(name="main_server_id", value="main_server_id"),
    app_commands.Choice(name="milcom_guild_id", value="milcom_guild_id"),
    app_commands.Choice(name="alliance_website_url", value="alliance_website_url"),
    app_commands.Choice(name="milcom_invite_url", value="milcom_invite_url"),
]


class Configure(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    configure_group = app_commands.Group(
        name="configure",
        description="Bot multi-server and recruit settings",
        default_permissions=discord.Permissions(administrator=True),
        guild_only=True,
    )

    @configure_group.command(name="set", description="Set a configuration value")
    @app_commands.choices(key=KEY_CHOICES)
    @app_commands.describe(key="Which setting to change", value="New value (id or URL)")
    async def configure_set(
        self,
        interaction: discord.Interaction,
        key: app_commands.Choice[str],
        value: str,
    ):
        await interaction.response.defer(ephemeral=True)
        field = key.value
        raw = value.strip()
        if field.endswith("_id"):
            if not raw.isdigit():
                return await interaction.followup.send(
                    embed=embeds.error("Invalid ID", "Server IDs must be numeric."),
                    ephemeral=True,
                )
            payload = {field: int(raw)}
        else:
            payload = {field: raw}

        try:
            await set_setting(interaction.guild_id, **payload)
        except Exception as e:
            return await interaction.followup.send(
                embed=embeds.error("Configure failed", str(e)[:300]),
                ephemeral=True,
            )

        await interaction.followup.send(
            embed=embeds.success(
                "Setting saved",
                f"**{field}** = `{payload[field]}`",
            ),
            ephemeral=True,
        )

    @configure_group.command(name="list", description="Show current configuration")
    async def configure_list(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        settings = await get_settings(interaction.guild_id)
        lines = []
        for k in SETTINGS_KEYS:
            v = settings.get(k)
            lines.append(f"**{k}:** `{v if v is not None else 'not set'}`")
        await interaction.followup.send(
            embed=embeds.info("Guild configuration", "\n".join(lines)),
            ephemeral=True,
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Configure(bot))
