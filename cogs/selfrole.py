"""
Self roles by emoji reaction.

/selfrole create posts an embed listing emoji -> role pairs and adds the
reactions. Reacting gives the role, removing the reaction takes it away.

No database: the pairs are read back from the bot's own message (the "Roles"
field), so it keeps working after restarts and redeploys.
"""
import logging
import re
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

log = logging.getLogger("evergreen-bot.selfrole")

FOOTER = "Self roles • Evergreen Tech"
FIELD = "Roles"
LINE = re.compile(r"^(\S+) <@&(\d+)>$")

# Roles carrying any of these can never be self-assigned.
DANGEROUS = (
    "administrator", "manage_guild", "manage_roles", "manage_channels",
    "manage_messages", "manage_webhooks", "manage_nicknames",
    "manage_expressions", "manage_threads", "manage_events",
    "kick_members", "ban_members", "moderate_members", "mention_everyone",
    "view_audit_log", "mute_members", "deafen_members", "move_members",
)


def emoji_key(emoji) -> str:
    """Comparable form of an emoji: custom by ID, unicode without FE0F."""
    partial = emoji if isinstance(emoji, discord.PartialEmoji) else discord.PartialEmoji.from_str(emoji)
    return str(partial.id) if partial.id else partial.name.replace("\ufe0f", "")


def is_dangerous(role: discord.Role) -> bool:
    return any(getattr(role.permissions, name, False) for name in DANGEROUS)


def role_problem(role: discord.Role, author: discord.Member) -> Optional[str]:
    guild = role.guild
    if role.is_default() or role.managed:
        return f"{role.mention} can't be given out by a bot."
    if is_dangerous(role):
        return f"{role.mention} has staff permissions, so it can't be a self role."
    if role >= guild.me.top_role:
        return f"Move my role above {role.mention} in Server Settings → Roles."
    if author.id != guild.owner_id and role >= author.top_role:
        return f"{role.mention} is not below your highest role."
    return None


class SelfRole(commands.Cog):
    selfrole = app_commands.Group(
        name="selfrole",
        description="Reaction self roles",
        guild_only=True,
        default_permissions=discord.Permissions(manage_roles=True),
    )

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @selfrole.command(name="create", description="Post a message where members react to get roles")
    @app_commands.describe(
        title="Heading of the message",
        description="Text under the heading (type \\n for a new line)",
        emoji1="First emoji", role1="Role for the first emoji",
        emoji2="Second emoji", role2="Role for the second emoji",
        emoji3="Third emoji", role3="Role for the third emoji",
        emoji4="Fourth emoji", role4="Role for the fourth emoji",
        emoji5="Fifth emoji", role5="Role for the fifth emoji",
        emoji6="Emoji 6", role6="Role for emoji 6",
        emoji7="Emoji 7", role7="Role for emoji 7",
        emoji8="Emoji 8", role8="Role for emoji 8",
        emoji9="Emoji 9", role9="Role for emoji 9",
        emoji10="Emoji 10", role10="Role for emoji 10",
        emoji11="Emoji 11", role11="Role for emoji 11",
    )
    async def create(
        self,
        interaction: discord.Interaction,
        title: app_commands.Range[str, 1, 256],
        description: app_commands.Range[str, 1, 4000],
        emoji1: str,
        role1: discord.Role,
        emoji2: Optional[str] = None,
        role2: Optional[discord.Role] = None,
        emoji3: Optional[str] = None,
        role3: Optional[discord.Role] = None,
        emoji4: Optional[str] = None,
        role4: Optional[discord.Role] = None,
        emoji5: Optional[str] = None,
        role5: Optional[discord.Role] = None,
        emoji6: Optional[str] = None,
        role6: Optional[discord.Role] = None,
        emoji7: Optional[str] = None,
        role7: Optional[discord.Role] = None,
        emoji8: Optional[str] = None,
        role8: Optional[discord.Role] = None,
        emoji9: Optional[str] = None,
        role9: Optional[discord.Role] = None,
        emoji10: Optional[str] = None,
        role10: Optional[discord.Role] = None,
        emoji11: Optional[str] = None,
        role11: Optional[discord.Role] = None,
    ):
        async def fail(text: str):
            await interaction.followup.send(f"❌ {text}", ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        if not interaction.user.guild_permissions.manage_roles:
            return await fail("You need the Manage Roles permission.")
        if not interaction.guild.me.guild_permissions.manage_roles:
            return await fail("I need the Manage Roles permission.")

        perms = interaction.channel.permissions_for(interaction.guild.me)
        if not (perms.view_channel and perms.embed_links and perms.add_reactions and perms.read_message_history):
            return await fail("Here I need: View Channel, Embed Links, Add Reactions, Read Message History.")

        pairs, seen_emojis, seen_roles = [], set(), set()
        raw = ((emoji1, role1), (emoji2, role2), (emoji3, role3), (emoji4, role4), (emoji5, role5),
               (emoji6, role6), (emoji7, role7), (emoji8, role8), (emoji9, role9), (emoji10, role10), (emoji11, role11))
        for number, (emoji, role) in enumerate(raw, start=1):
            if emoji is None and role is None:
                continue
            if emoji is None or role is None:
                return await fail(f"Fill in both emoji{number} and role{number}.")
            emoji = emoji.strip()
            if not emoji or " " in emoji:
                return await fail(f"emoji{number} must be a single emoji.")
            problem = role_problem(role, interaction.user)
            if problem:
                return await fail(problem)
            key = emoji_key(emoji)
            if key in seen_emojis or role.id in seen_roles:
                return await fail("Each emoji and each role can only be used once.")
            seen_emojis.add(key)
            seen_roles.add(role.id)
            pairs.append((emoji, role))

        embed = discord.Embed(
            title=title,
            description=description.replace("\\n", "\n"),
            color=discord.Color.dark_green(),
        )
        embed.add_field(name=FIELD, value="\n".join(f"{e} <@&{r.id}>" for e, r in pairs), inline=False)
        embed.set_footer(text=FOOTER)

        try:
            message = await interaction.channel.send(embed=embed)
        except discord.HTTPException:
            return await fail("I couldn't send the message in this channel.")
        try:
            for emoji, _ in pairs:
                await message.add_reaction(emoji)
        except (discord.HTTPException, TypeError, ValueError):
            await message.delete()
            return await fail("One of those emojis didn't work. Use a normal emoji or one from this server.")

        await interaction.followup.send(f"✅ Posted: {message.jump_url}", ephemeral=True)

    async def _apply(self, payload: discord.RawReactionActionEvent, give: bool):
        if payload.guild_id is None or payload.user_id == self.bot.user.id:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        channel = guild.get_channel_or_thread(payload.channel_id)
        if channel is None:
            return
        try:
            message = discord.utils.get(self.bot.cached_messages, id=payload.message_id)
            if message is None:
                message = await channel.fetch_message(payload.message_id)
            if message.author.id != self.bot.user.id or not message.embeds:
                return
            embed = message.embeds[0]
            if embed.footer.text != FOOTER:
                return
            listing = next((f.value for f in embed.fields if f.name == FIELD), "")
            wanted = emoji_key(payload.emoji)
            role_id = None
            for line in listing.splitlines():
                match = LINE.match(line)
                if match and emoji_key(match.group(1)) == wanted:
                    role_id = int(match.group(2))
                    break
            role = guild.get_role(role_id) if role_id else None
            if role is None or (give and is_dangerous(role)):
                return
            member = guild.get_member(payload.user_id) or await guild.fetch_member(payload.user_id)
            if member.bot:
                return
            if give:
                await member.add_roles(role, reason="Self role reaction")
            else:
                await member.remove_roles(role, reason="Self role reaction removed")
        except discord.HTTPException:
            log.warning("Self role update failed (message %s, user %s)",
                        payload.message_id, payload.user_id, exc_info=True)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        await self._apply(payload, give=True)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        await self._apply(payload, give=False)


async def setup(bot: commands.Bot):
    await bot.add_cog(SelfRole(bot))
