"""/warloot: cost, losses, damage and loot for one war, each side shown separately."""
from __future__ import annotations

import logging
import re

import discord
from discord import app_commands
from discord.ext import commands

from utils import embeds, war_math
from utils.pw_api import ATTACK_OPTIONAL_FIELDS, ATTACK_REQUIRED_FIELDS, PWApiError

log = logging.getLogger("evergreen-bot.warloot")

RESOURCES = {"gas_used": "gasoline", "mun_used": "munitions",
             "alum_used": "aluminum", "steel_used": "steel"}

# field suffix -> (label, cash per unit, {resource: amount per unit}); prices from the P&W wiki
UNITS = {
    "soldiers_lost": ("Soldiers", 5, {}),
    "tanks_lost": ("Tanks", 60, {"steel": 0.5}),
    "aircraft_lost": ("Aircraft", 4000, {"aluminum": 5}),
    "ships_lost": ("Ships", 50000, {"steel": 30}),
    "missiles_used": ("Missiles", 150000, {"aluminum": 100, "gasoline": 75, "munitions": 75}),
    "nukes_used": ("Nukes", 1750000, {"aluminum": 750, "gasoline": 500, "uranium": 250}),
}

# Requested only if the live API accepts them; rejected names are dropped and shown as n/a.
WAR_OPTIONAL = [f"{s}_{f}" for s in ("att", "def") for f in (*RESOURCES, *UNITS)]

_BAD = re.compile(r'Cannot query field \\*"(\w+)\\*" on type \\*"(War|WarAttack)\\*"')


async def fetch_war(pw, war_id: int) -> tuple[dict | None, set[str]]:
    war_fields = list(WAR_OPTIONAL)
    attack_fields = list(ATTACK_OPTIONAL_FIELDS)
    dropped: set[str] = set()
    while True:
        query = (
            "query($id: [Int]) { wars(id: $id, active: false, first: 1) { data { "
            "id turns_left att_id def_id attacker { nation_name } defender { nation_name } "
            + " ".join(war_fields)
            + " attacks { " + " ".join([*ATTACK_REQUIRED_FIELDS, *attack_fields]) + " } } } }"
        )
        try:
            data = await pw._query(query, {"id": [war_id]})
            break
        except PWApiError as exc:
            bad = _BAD.findall(str(exc))
            removed = False
            for name, kind in bad:
                fields = war_fields if kind == "War" else attack_fields
                if name in fields:
                    fields.remove(name)
                    dropped.add(name)
                    removed = True
            if not removed:
                raise
    rows = ((data.get("wars") or {}).get("data")) or []
    if dropped:
        log.warning("warloot: API rejected fields %s", sorted(dropped))
    return (rows[0] if rows else None), dropped


def num(value) -> float:
    return float(value or 0)


def money(value: float) -> str:
    return f"${value:,.0f}"


def side_report(war: dict, side: str, summary: dict, prices: dict) -> tuple[str, bool]:
    """Text for one side, and whether every cost input was available."""
    other = "def" if side == "att" else "att"
    complete = True

    used_value, used = 0.0, []
    for field, resource in RESOURCES.items():
        amount = war.get(f"{side}_{field}")
        if amount is None or prices.get(resource) is None:
            complete = False
            used.append(f"{resource.title()} n/a")
            continue
        used_value += num(amount) * num(prices[resource])
        used.append(f"{resource.title()} {num(amount):,.0f}")

    unit_value, lost = 0.0, []
    for field, (label, cash, resources) in UNITS.items():
        amount = war.get(f"{side}_{field}")
        if amount is None:
            complete = False
            lost.append(f"{label} n/a")
            continue
        if any(prices.get(r) is None for r in resources):
            complete = False
        unit_value += num(amount) * (cash + sum(q * num(prices.get(r)) for r, q in resources.items()))
        if num(amount) or not field.endswith("_used"):
            lost.append(f"{label} {num(amount):,.0f}")

    infra_lost = summary[f"{other}_damage_dealt"]
    looted = summary[f"{side}_money_looted"]
    stolen = summary[f"{other}_money_looted"]
    total = used_value + unit_value + infra_lost + stolen

    text = (
        f"**Used** ({money(used_value)}): {', '.join(used)}\n"
        f"**Lost** ({money(unit_value)}): {', '.join(lost)}\n"
        f"**Infra lost:** {money(infra_lost)}\n"
        f"**Money looted:** {money(looted)} · **stolen from them:** {money(stolen)}\n"
        f"**Total cost: {money(total)}**" + ("" if complete else " (incomplete)")
    )
    return text[:1024], complete


def loot_lines(war: dict, side: str) -> list[str]:
    """The game's own loot text for attacks won or made by this side."""
    nation_id = war_math.to_id(war.get(f"{side}_id"))
    out = []
    for attack in war.get("attacks") or []:
        kind = str(attack.get("type") or "").upper()
        actor = attack.get("victor") if kind in ("VICTORY", "ALLIANCELOOT") else None
        actor = war_math.to_id(actor) or war_math.to_id(attack.get("att_id"))
        text = (attack.get("loot_info") or "").strip()
        if text and actor == nation_id:
            out.append(text)
    return out


class WarLoot(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="warloot", description="Costs, losses, damage and loot for one war")
    @app_commands.describe(war_id="Politics & War war ID")
    async def warloot(self, interaction: discord.Interaction, war_id: app_commands.Range[int, 1]):
        await interaction.response.defer()
        try:
            war, _ = await fetch_war(self.bot.pw_client, war_id)
            if not war:
                return await interaction.followup.send(embed=embeds.error("War Not Found", f"War `{war_id}`."))
            prices = await self.bot.pw_client.get_trade_prices() or {}
        except Exception as exc:
            log.exception("warloot failed for war %s", war_id)
            return await interaction.followup.send(embed=embeds.error("Lookup Failed", str(exc)[:500]))

        summary = war_math.summarise_attacks(war.get("attacks"), war.get("att_id"), war.get("def_id"))
        result, _ = war_math.derive_result(war.get("att_id"), war.get("def_id"), summary, war.get("turns_left"))
        names = {s: (war.get(k) or {}).get("nation_name") or "Unknown"
                 for s, k in (("att", "attacker"), ("def", "defender"))}
        status = {
            "attacker_win": f"{names['att']} won",
            "defender_win": f"{names['def']} won",
            "peace": "Ended in peace",
            "expired": "Expired",
            "unknown": "Ended, winner unknown",
        }.get(result, "Still ongoing")

        embed = embeds.info(
            f"War #{war_id}: {names['att']} vs {names['def']}"[:256],
            f"[Open war](https://politicsandwar.com/nation/war/timeline/war={war_id}) · **{status}**\n"
            "Valued at current market prices.",
        )
        for side, label in (("att", "Attacker"), ("def", "Defender")):
            text, _ = side_report(war, side, summary, prices)
            embed.add_field(name=f"{label}: {names[side]}"[:256], value=text, inline=False)
        for side in ("att", "def"):
            lines = loot_lines(war, side)
            if lines:
                text = "\n".join(lines)
                if len(text) > 900:
                    text = text[:900] + "…"
                embed.add_field(name=f"Loot taken by {names[side]}"[:256], value=text, inline=False)
        await interaction.followup.send(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(WarLoot(bot))
