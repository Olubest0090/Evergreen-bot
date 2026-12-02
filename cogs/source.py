"""/source: where to get this bot's source code and license.

This bot includes code ported from Locutus (https://github.com/xdnw/locutus), which is
licensed under the GNU Affero General Public License v3.0. The AGPL requires that users
who interact with the bot over a network can obtain its source code; this command is how.
"""
import discord
from discord import app_commands
from discord.ext import commands

from utils import embeds

SOURCE_URL = "https://github.com/Olubest0090/Evergreen-bot"
LOCUTUS_URL = "https://github.com/xdnw/locutus"


class Source(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="source", description="Get this bot's source code and license")
    async def source(self, interaction: discord.Interaction):
        embed = embeds.info(
            "Source Code",
            "This bot is free software under the **GNU Affero General Public License v3.0**.\n"
            f"**Source code:** {SOURCE_URL}\n\n"
            "Its revenue calculation is a port of **Locutus** by xdnw and contributors "
            f"({LOCUTUS_URL}), also AGPL-3.0.",
        )
        await interaction.response.send_message(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(Source(bot))
