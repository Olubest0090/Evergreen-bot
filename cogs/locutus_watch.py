"""Reads Locutus' spy-kill alerts and uses them to check and improve our own spy alerts.

When Locutus posts "N x SPIES killed ... Possible attackers: X" in any channel this bot can
read, the cog:

1. finds our own saved incident for that member (same nation name, close in time);
2. stores Locutus' answer on it (spy_incidents.confirmed_attackers), so nations that attack
   repeatedly are ranked first in future alerts;
3. replies under our alert with where the attacker stood on our shortlist.

Nothing here changes how alerts are detected or sent. If the bot cannot see the channel Locutus
posts in, or the database columns are missing, the cog simply does nothing (it logs why).

Optional env var LOCUTUS_BOT_IDS="123,456": only trust these Discord bot ids. Without it any
bot whose name is "Locutus" is trusted.
"""
import asyncio
import logging
import os
import re
from datetime import timedelta

import discord
from discord.ext import commands

from utils import embeds, spy_incidents_db
from utils.locutus_spy import (
    describe_standing,
    merge_attackers,
    message_text,
    new_attackers,
    parse_locutus_text,
    pick_incident,
    standing_of,
)

log = logging.getLogger("evergreen.locutus_watch")

LOCUTUS_BOT_IDS = {int(x) for x in re.findall(r"\d+", os.environ.get("LOCUTUS_BOT_IDS", ""))}
LOOKBACK = timedelta(minutes=60)


def _is_locutus(author) -> bool:
    if not getattr(author, "bot", False):
        return False
    if LOCUTUS_BOT_IDS:
        return getattr(author, "id", None) in LOCUTUS_BOT_IDS
    names = {
        str(getattr(author, attr, "") or "").casefold()
        for attr in ("name", "display_name")
    }
    return "locutus" in names


class LocutusWatch(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._locks: dict = {}
        self._seen_channels: set = set()

    def _lock(self, incident_id):
        return self._locks.setdefault(incident_id, asyncio.Lock())

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        try:
            if not message.guild or not _is_locutus(message.author):
                return
            alerts = parse_locutus_text(message_text(message))
            if not alerts:
                return
            if message.channel.id not in self._seen_channels:
                self._seen_channels.add(message.channel.id)
                log.info("Reading Locutus spy alerts in #%s (%s)", message.channel, message.guild)
            for alert in alerts:
                await self._handle_alert(message, alert)
        except Exception:
            log.exception("Locutus spy alert handling failed")

    async def _handle_alert(self, message: discord.Message, alert) -> None:
        if not alert.attackers:
            return  # Locutus could not name anyone, so there is nothing to learn

        try:
            rows = await spy_incidents_db.fetch_incidents_for_victim(
                alert.defender, message.created_at - LOOKBACK
            )
        except Exception as exc:
            log.warning("Could not load incidents for %s: %s", alert.defender, exc)
            return

        incident = pick_incident(rows, alert.defender, message.created_at)
        if incident is None:
            log.info("Locutus alert for %s matches no saved incident", alert.defender)
            return

        async with self._lock(incident["id"]):
            # Re-read inside the lock: two Locutus alerts for one incident can arrive together.
            try:
                fresh = await spy_incidents_db.fetch_incidents_for_victim(
                    alert.defender, message.created_at - LOOKBACK
                )
                incident = next((r for r in fresh if r["id"] == incident["id"]), incident)
            except Exception:
                pass

            existing = incident.get("confirmed_attackers") or []
            merged = merge_attackers(existing, alert.attackers)
            try:
                await spy_incidents_db.set_confirmed_attackers(incident["id"], merged)
            except Exception as exc:
                log.warning("Could not save Locutus' answer on incident %s: %s", incident["id"], exc)
                return

            fresh_names = new_attackers(existing, merged)
            if fresh_names:
                await self._reply_under_alert(incident, fresh_names)

    async def _reply_under_alert(self, incident: dict, attackers: list) -> None:
        channel_id, message_id = incident.get("alert_channel_id"), incident.get("alert_message_id")
        if not (channel_id and message_id):
            return
        candidates = incident.get("candidates") or []
        shortlist_size = sum(1 for c in candidates if c.get("rank"))
        lines = [
            describe_standing(a, standing_of(a, candidates), shortlist_size)
            for a in attackers
        ]
        embed = embeds.info("🎯 Locutus named the attacker", "\n".join(lines))
        try:
            channel = self.bot.get_channel(int(channel_id)) or await self.bot.fetch_channel(int(channel_id))
            await channel.get_partial_message(int(message_id)).reply(embed=embed, mention_author=False)
        except Exception as exc:
            log.warning("Could not reply under the alert for incident %s: %s", incident["id"], exc)


async def setup(bot):
    await bot.add_cog(LocutusWatch(bot))
