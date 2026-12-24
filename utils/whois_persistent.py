"""Permanent /whois buttons.

Before: the /whois buttons lived inside one in-memory View with a 3 minute timeout. After that
Discord showed "interaction failed" and /whois had to be run again.

Now: every button carries everything it needs in its own custom id,

    whois:<tab>:<nation id>:<discord user id or 0>:<page>

and is registered once at startup as a discord.py DynamicItem (discord.py 2.4). A click, however
late and even after a bot restart, matches that id, fetches fresh data for the nation and edits the
message. Nothing is kept in memory, so there is no timeout.

All seven buttons are tabs: they edit the same message and the open one turns blue.
Overview, Military, Cities and Wars are built here. Revenue, Timers and Projects reuse the existing
WhoisView handlers in cogs/link.py: those build an embed and send it privately, so it is captured
and shown in the message instead. Their output is unchanged.
"""
from __future__ import annotations

import logging
import re
import types

import discord

from utils import database, embeds, whois_tabs

log = logging.getLogger("evergreen.whois")

TABS = ("overview", "military", "cities", "wars", "revenue", "timers", "projects")
FIRST_ROW = ("overview", "military", "cities", "wars")      # the rest go on the second row
OLD_HANDLER_TABS = ("revenue", "timers", "projects")         # built by the existing WhoisView handlers
LABELS = {
    "overview": "Overview", "military": "Military", "cities": "Cities", "wars": "Wars",
    "revenue": "Revenue", "timers": "Timers", "projects": "Projects",
}
EMOJIS = {
    "overview": "🏠", "military": "🪖", "cities": "🏙️", "wars": "⚔️",
    "revenue": "💰", "timers": "⏱️", "projects": "🏗️",
}
TEMPLATE = r"whois:(?P<tab>[a-z]+):(?P<nation>\d+):(?P<user>\d+):(?P<page>\d+)"
OLD_HANDLERS = {"revenue": "revenue_button", "timers": "timers_button", "projects": "projects_button"}


def make_custom_id(tab: str, nation_id, user_id=0, page=0) -> str:
    return f"whois:{tab}:{int(nation_id)}:{int(user_id or 0)}:{max(0, int(page or 0))}"


class WhoisButton(discord.ui.DynamicItem[discord.ui.Button], template=TEMPLATE):
    """One /whois button. Rebuilt from its custom id when it is clicked after a restart."""

    def __init__(self, tab: str, nation_id: int, user_id: int = 0, page: int = 0, *,
                 label: str | None = None, style: discord.ButtonStyle | None = None,
                 emoji: str | None = None, no_emoji: bool = False, row: int | None = None,
                 disabled: bool = False):
        button = discord.ui.Button(
            label=label if label is not None else LABELS.get(tab, tab.title()),
            style=style or discord.ButtonStyle.secondary,
            emoji=None if no_emoji else (emoji if emoji is not None else EMOJIS.get(tab)),
            custom_id=make_custom_id(tab, nation_id, user_id, page),
            row=row,
            disabled=disabled,
        )
        super().__init__(button)
        if row is not None:
            self.row = row      # the grid position is read from the outer item, not the button inside
        self.tab, self.nation_id, self.user_id, self.page = tab, int(nation_id), int(user_id or 0), int(page or 0)

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button,
                             match: re.Match[str], /):
        return cls(match["tab"], int(match["nation"]), int(match["user"]), int(match["page"]))

    async def callback(self, interaction: discord.Interaction):
        try:
            await handle_click(interaction, self.tab, self.nation_id, self.user_id, self.page)
        except Exception as exc:
            log.exception("whois %s click failed for nation %s", self.tab, self.nation_id)
            await _report(interaction, exc)


# ---------------------------------------------------------------------------
# Building the view
# ---------------------------------------------------------------------------

def build_view(nation: dict, active: str = "overview", user_id: int = 0, page: int = 0,
               pages: int = 1) -> discord.ui.View:
    """The message's buttons: seven tabs on two rows (the open one is blue), city pages on a third."""
    nation_id = int(nation["id"])
    view = discord.ui.View(timeout=None)
    for tab in TABS:
        label = f"Wars ({whois_tabs.count_active_wars(nation)})" if tab == "wars" else None
        style = discord.ButtonStyle.primary if tab == active else discord.ButtonStyle.secondary
        view.add_item(WhoisButton(tab, nation_id, user_id, 0, label=label, style=style,
                                  row=0 if tab in FIRST_ROW else 1))
    if active == "cities" and pages > 1:
        page = max(0, min(page, pages - 1))
        view.add_item(WhoisButton("cities", nation_id, user_id, max(page - 1, 0), label="◀", no_emoji=True,
                                  row=2, disabled=page <= 0))
        view.add_item(WhoisButton("cities", nation_id, user_id, min(page + 1, pages - 1), label="▶", no_emoji=True,
                                  row=2, disabled=page >= pages - 1))
    return view


# ---------------------------------------------------------------------------
# Handling a click
# ---------------------------------------------------------------------------

async def render_tab(interaction: discord.Interaction, tab: str, nation_id: int, user_id: int, page: int):
    """Fetch fresh data and return (embed, view) for one tab."""
    pw = interaction.client.pw_client
    nation = await pw.get_nation(nation_id)
    if not nation:
        raise RuntimeError("that nation no longer exists")
    pages = 1
    if tab == "military":
        embed = whois_tabs.build_military_embed(nation, await whois_tabs.fetch_military(pw, nation_id))
    elif tab == "cities":
        cities = await whois_tabs.fetch_cities(pw, nation_id)
        pages = whois_tabs.page_count(cities)
        page = max(0, min(page, pages - 1))
        embed = whois_tabs.build_cities_embed(nation, cities, page)
    elif tab == "wars":
        embed = whois_tabs.build_wars_embed(nation, await whois_tabs.fetch_wars(pw, nation_id))
    elif tab in OLD_HANDLER_TABS:
        embed = await capture_old_handler(interaction, tab, nation)
    else:
        from cogs import link as link_cog       # imported late: cogs.link imports this module
        offensive = sum(1 for w in (nation.get("offensive_wars") or []) if (w.get("turns_left") or 0) > 0)
        defensive = sum(1 for w in (nation.get("defensive_wars") or []) if (w.get("turns_left") or 0) > 0)
        member = interaction.guild.get_member(user_id) if (user_id and interaction.guild) else None
        embed = link_cog.build_nation_embed(nation, offensive, defensive, member)
        tab = "overview"
    return embed, build_view(nation, tab, user_id, page, pages)


class _Captured:
    """What an old handler tried to send."""

    def __init__(self):
        self.embeds, self.texts = [], []

    def add(self, *args, embed=None, embeds=None, content=None, **kwargs):
        if embed is not None:
            self.embeds.append(embed)
        if embeds:
            self.embeds.extend(embeds)
        text = content if content is not None else (args[0] if args and isinstance(args[0], str) else None)
        if text:
            self.texts.append(text)


class _CapturingInteraction:
    """Stands in for the interaction while an old WhoisView handler runs. The real interaction has
    already been deferred for the message edit, so defer() does nothing, and whatever the handler
    would have sent is collected instead of posted."""

    def __init__(self, interaction):
        self._interaction = interaction
        self.captured = _Captured()
        captured = self.captured

        async def defer(**kwargs):
            return None

        async def send(*args, **kwargs):
            captured.add(*args, **kwargs)

        self.response = types.SimpleNamespace(defer=defer, send_message=send)
        self.followup = types.SimpleNamespace(send=send)

    def __getattr__(self, name):
        return getattr(self._interaction, name)


async def capture_old_handler(interaction: discord.Interaction, tab: str, nation: dict):
    """Run the existing Revenue / Timers / Projects handler and return the embed it built."""
    from cogs import link as link_cog
    handler = getattr(link_cog.WhoisView, OLD_HANDLERS[tab])
    fake = _CapturingInteraction(interaction)
    await handler(link_cog.WhoisView(nation), fake, None)
    if fake.captured.embeds:
        return fake.captured.embeds[0]
    # the revenue handler reports a failure as plain text
    raise RuntimeError(fake.captured.texts[0] if fake.captured.texts else f"{tab} gave no result")


async def handle_click(interaction: discord.Interaction, tab: str, nation_id: int, user_id: int, page: int) -> None:
    await interaction.response.defer()
    embed, view = await render_tab(interaction, tab, nation_id, user_id, page)
    await interaction.edit_original_response(embed=embed, view=view)


async def _report(interaction: discord.Interaction, exc: Exception) -> None:
    """Tell the person privately; never leave the click unanswered."""
    message = embeds.error("Could Not Load", f"`{exc}`")
    try:
        if interaction.response.is_done():
            await interaction.followup.send(embed=message, ephemeral=True)
        else:
            await interaction.response.send_message(embed=message, ephemeral=True)
    except Exception:
        log.exception("could not report a whois error")
