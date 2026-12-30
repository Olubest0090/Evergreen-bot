"""
/mydeposit and /mystockpile. Read-only; replies are public.

Who can check another member (same rules as the econ website):
  * Evergreen econ staff: holds a staff role set on the site, and if they
    have a custom permission list it must include "balances".
  * Protectorate gov: members of their own protectorate only.
"""
import logging

import discord
from discord import app_commands
from discord.ext import commands

from utils import bank_db

log = logging.getLogger("evergreen-bot")


class Refused(Exception):
    """A message that is safe to show to the user."""


class MyBank(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _is_evergreen_staff(self, user_id: int) -> bool:
        alliance = await bank_db.get_setting("alliance")
        staff_roles = await bank_db.get_setting("econ_staff_roles")
        role_ids = {str(r) for r in staff_roles.get("role_ids") or []}
        guild = self.bot.get_guild(int(alliance.get("guild_id") or 0))
        if guild is None or not role_ids:
            return False
        try:
            member = guild.get_member(user_id) or await guild.fetch_member(user_id)
        except discord.NotFound:
            return False
        if not any(str(role.id) in role_ids for role in member.roles):
            return False
        row = await bank_db.get_staff_row(user_id)
        if not row or row.get("role") == "head":
            return True
        return "balances" in (row.get("perms") or [])

    async def _resolve(self, caller_id: int, target_id: int) -> dict:
        """Return the target's website account, or raise Refused."""
        caller = await bank_db.get_member(caller_id)
        if caller is None:
            raise Refused("You have no active account on the econ website. Log in there first.")
        prot_id = caller.get("alliance_id")
        if prot_id and not await bank_db.is_prot(int(prot_id)):
            raise Refused("Your alliance is no longer registered as a protectorate.")
        if target_id == caller_id:
            return caller

        if prot_id:
            allowed = bool(caller.get("prot_gov") or caller.get("prot_leader"))
        else:
            allowed = await self._is_evergreen_staff(caller_id)
        if not allowed:
            raise Refused("Only econ gov can check another member.")

        target = await bank_db.get_member(target_id)
        if target is None:
            raise Refused("That member has no active account on the econ website.")
        if prot_id and str(target.get("alliance_id")) != str(prot_id):
            raise Refused("You can only check members of your own protectorate.")
        return target

    def _embed(self, title: str, account: dict, amounts: dict) -> discord.Embed:
        lines = [
            f"**{name.title()}:** {'$' if name == 'money' else ''}{amounts[name]:,.2f}"
            for name in bank_db.RESOURCES
            if amounts.get(name)
        ]
        nation_id = account["nation_id"]
        who = account.get("leader_name") or f"Nation {nation_id}"
        embed = discord.Embed(
            title=f"{title}: {who}",
            url=f"https://politicsandwar.com/nation/id={nation_id}",
            description="\n".join(lines) or "Nothing held.",
            color=0x22C55E,
        )
        embed.set_footer(text="Evergreen Tech")
        return embed

    async def _run(self, interaction: discord.Interaction, member, fetch, title: str) -> None:
        await interaction.response.defer(thinking=True)
        try:
            account = await self._resolve(interaction.user.id, (member or interaction.user).id)
            amounts = await fetch(account)
            await interaction.followup.send(embed=self._embed(title, account, amounts))
        except Refused as exc:
            await interaction.followup.send(str(exc))
        except Exception:
            log.exception("%s lookup failed", title)
            await interaction.followup.send("Could not load that right now. Try again shortly.")

    @app_commands.command(name="mydeposit", description="Show your deposit balance")
    @app_commands.describe(member="Gov only: check another member")
    @app_commands.guild_only()
    async def mydeposit(self, interaction: discord.Interaction, member: discord.User | None = None):
        async def fetch(account):
            return await bank_db.get_balances(account["id"])

        await self._run(interaction, member, fetch, "Deposit balance")

    @app_commands.command(name="mystockpile", description="Show the resources on your nation")
    @app_commands.describe(member="Gov only: check another member")
    @app_commands.guild_only()
    async def mystockpile(self, interaction: discord.Interaction, member: discord.User | None = None):
        async def fetch(account):
            stock = await bank_db.get_stockpile(self.bot.pw_client, account["nation_id"])
            if stock is None:
                raise Refused("The bot's API key cannot see that nation's resources.")
            return stock

        await self._run(interaction, member, fetch, "Stockpile")


async def setup(bot: commands.Bot):
    await bot.add_cog(MyBank(bot))
