"""Discord side of /simulate full: the embed and the swap-sides buttons."""
from __future__ import annotations

import discord

from utils import embeds
from utils.battle_report import Matchup, build_report


def build_embed(m: Matchup) -> discord.Embed:
    rep = build_report(m)
    description = (
        f"These are the results for when [{rep['attacker_name']}]({rep['attacker_url']}) attacks "
        f"[{rep['defender_name']}]({rep['defender_url']}).\n"
        "Odds only: casualty estimates are not included yet."
    )
    embed = embeds.info("Battle Odds", description)
    for title, text in rep["sections"]:
        embed.add_field(name=title, value=text, inline=False)
    embed.add_field(
        name="Forces",
        value=f"**{rep['attacker_name']}:** {rep['attacker_units']}\n"
              f"**{rep['defender_name']}:** {rep['defender_units']}",
        inline=False,
    )
    if rep["notes"]:
        embed.add_field(name="Assumptions", value="\n".join(f"• {n}" for n in rep["notes"]), inline=False)
    return embed


def _label(name: str) -> str:
    text = f"{name} attacks"
    return text if len(text) <= 80 else text[:77] + "..."


class BattleView(discord.ui.View):
    """Two buttons that flip who is attacking. Only the person who ran the command can use them."""

    def __init__(self, matchup: Matchup, owner_id: int, timeout: float = 900):
        super().__init__(timeout=timeout)
        self.base = matchup
        self.flipped = False
        self.owner_id = owner_id
        self.message = None
        self.first_btn = discord.ui.Button(label=_label(build_report(matchup)["attacker_name"]),
                                           style=discord.ButtonStyle.primary)
        self.second_btn = discord.ui.Button(label=_label(build_report(matchup)["defender_name"]),
                                            style=discord.ButtonStyle.primary)
        self.first_btn.callback = self._show_first
        self.second_btn.callback = self._show_second
        self.add_item(self.first_btn)
        self.add_item(self.second_btn)
        self._sync_buttons()

    @property
    def current(self) -> Matchup:
        return self.base.swapped() if self.flipped else self.base

    def _sync_buttons(self) -> None:
        # The button for the side that is currently attacking is greyed out.
        self.first_btn.disabled = not self.flipped
        self.second_btn.disabled = self.flipped

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message(
            "Only the person who ran the command can switch sides. Run `/simulate full` yourself.",
            ephemeral=True,
        )
        return False

    async def _flip(self, interaction: discord.Interaction, flipped: bool) -> None:
        self.flipped = flipped
        self._sync_buttons()
        await interaction.response.edit_message(embed=build_embed(self.current), view=self)

    async def _show_first(self, interaction: discord.Interaction) -> None:
        await self._flip(interaction, False)

    async def _show_second(self, interaction: discord.Interaction) -> None:
        await self._flip(interaction, True)

    async def on_timeout(self) -> None:
        self.first_btn.disabled = True
        self.second_btn.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


async def send_full_report(interaction: discord.Interaction, matchup: Matchup) -> None:
    view = BattleView(matchup, owner_id=interaction.user.id)
    view.message = await interaction.followup.send(embed=build_embed(matchup), view=view, wait=True)
