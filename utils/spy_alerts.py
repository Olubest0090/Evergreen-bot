"""Espionage alert for the Evergreen alerts cog.

Detects a spy-count drop on an alliance member, then works out who could have done it:
nations in the real spy range, not in the victim's alliance or treaty partners, that
were active right before the loss AND fit what the size of the loss says about the
attacker (Spy Satellite, spy count). The best few are shown; everything else is counted
and kept in the incident snapshot.
"""

import logging
from datetime import datetime, timezone

import discord

from utils import database, embeds
from utils.spy_incidents_db import save_spy_incident
from utils.spy_history import (
    MAX_LINES,
    fetch_previous_incidents,
    find_repeat_suspects,
)
from utils.spy_friends import fetch_friendly_alliances
from utils.spy_suspects import (
    MAX_ASSUMED_OPS,
    OP_WINDOW_SECONDS,
    chunk_lines,
    find_spy_suspect_report,
    format_finalist_line,
    format_suspect_line,
    spy_kill_cap,
)

log = logging.getLogger("evergreen.spy_alerts")

# One compact list: the most recently active nations that fit in a single embed.
# Everything else is counted in the summary and kept in the incident snapshot.
LIST_MAX_CHARS = 3300

# When nobody passes the evidence checks, show this many of the most recently active
# nations as weak leads instead of an empty alert.
WEAK_LEADS = 5


async def _known_attackers() -> dict:
    """Nations Locutus named as the attacker in recent incidents. Never raises."""
    try:
        from utils.spy_incidents_db import fetch_known_attackers
        return await fetch_known_attackers()
    except Exception as exc:
        log.warning("Could not load Locutus-confirmed attackers: %s", exc)
        return {}


async def _remember_alert_message(incident_id, channel, sent) -> None:
    """Save which message was our alert, so Locutus' answer can be posted under it."""
    message_id = getattr(sent, "id", None)
    channel_id = getattr(channel, "id", None)
    if not (incident_id and message_id and channel_id):
        return
    try:
        from utils.spy_incidents_db import set_alert_message
        await set_alert_message(incident_id, channel_id, message_id)
    except Exception as exc:
        log.warning("Could not save the alert message for incident %s: %s", incident_id, exc)


def _summary_text(report) -> str:
    lines = [
        f"**Range:** {report.min_score:,.0f}–{report.max_score:,.0f} score · "
        f"**In range:** {report.in_range_total:,}",
        f"**Active ≤15 min:** {len(report.recent)} · "
        f"**15–60 min:** {len(report.earlier)} · "
        f"**Older:** {report.older_count:,}",
    ]

    excluded = []
    if report.excluded_same_alliance:
        excluded.append(f"{report.excluded_same_alliance} same alliance")
    if report.excluded_treaty:
        excluded.append(f"{report.excluded_treaty} treaty partners & allies")
    if report.no_activity_data:
        excluded.append(f"{report.no_activity_data} no activity data")
    if report.unreadable:
        excluded.append(f"{report.unreadable} unreadable")
    if excluded:
        lines.append("**Excluded:** " + " · ".join(excluded))

    if report.treaty_alliances:
        names = [
            f"{name or 'Unknown'} ({aid})"
            for aid, name in sorted(
                report.treaty_alliances.items(), key=lambda item: str(item[1])
            )
        ]
        shown = ", ".join(names[:10])
        if len(names) > 10:
            shown += f", +{len(names) - 10} more"
        lines.append(f"**Treaty partners & allies excluded:** {shown}")
    elif not report.treaty_lookup_failed:
        lines.append("**Treaty partners excluded:** none found")

    if report.treaty_lookup_failed:
        lines.append("⚠️ Treaty lookup failed, so no treaty partners were excluded.")

    return "\n".join(lines)


def _analysis_note(report) -> str:
    """One or two sentences on what the size of the loss says. Empty without analysis."""
    a = report.analysis
    if a is None:
        return ""
    if a.multi_op:
        ops = f"{a.ops_sat} operations" if a.ops_sat else "many operations"
        return (
            f"⚠️ **-{a.loss} is more than one operation can do** (at most "
            f"{spy_kill_cap(a.before, True)} even with Spy Satellite), so at least {ops} hit this member."
        )
    if a.needs_sat:
        return (
            f"-{a.loss} is more than a normal operation can do (at most "
            f"{spy_kill_cap(a.before, False)}), so the attacker needs Spy Satellite."
        )
    return ""


def _evidence_text(report) -> str:
    """How the candidate list was narrowed, for the second field of the alert."""
    a = report.analysis
    if a is None:
        return ""
    if not report.evidence_available:
        return (
            "⚠️ Spies / Spy Satellite / CIA could not be read this time, so nations are "
            f"only ranked by activity (last {OP_WINDOW_SECONDS // 60} min)."
        )
    steps = [f"Active ≤{OP_WINDOW_SECONDS // 60} min: **{report.window_count}**"]
    if report.excluded_no_sat:
        steps.append(f"no Spy Satellite: −{report.excluded_no_sat}")
    if report.excluded_few_spies:
        steps.append(f"too few spies: −{report.excluded_few_spies}")
    steps.append(f"left: **{report.finalists_total}**")
    text = " → ".join(steps)
    if a.hard_filters:
        text += (
            f"\nAssumes at most {MAX_ASSUMED_OPS} operations hit this member. "
            "If more did, the real attacker could have been left out (full list in the snapshot)."
        )
    else:
        text += "\nThe loss is too large to rule anyone out, so nations are only ranked."
    if report.unverified_count:
        text += f"\n{report.unverified_count} could not be checked (the API gave no spy data)."
    return text


def _list_embed(report):
    """Top of the 'active within 15 minutes' list, cut to one embed."""
    if not report.recent:
        return embeds.info(
            "🟢 Active within 15 min before the alert",
            "Nobody in range was active in the 15 minutes before this alert.",
        )

    lines = [format_suspect_line(n) for n in report.recent]
    first_page = next(chunk_lines(lines, LIST_MAX_CHARS))
    shown = first_page.count("\n") + 1
    hidden = len(lines) - shown

    if hidden > 0:
        first_page += f"\n… and {hidden} more active in that window (saved in the incident snapshot)"

    title = f"🟢 Active within 15 min before the alert (top {shown} of {len(lines)})"
    return embeds.info(title, first_page)


def _finalists_embed(report):
    """The shortlist: nations that fit the loss, best fit first."""
    shown = len(report.finalists)
    total = report.finalists_total
    legend = (
        "🔴 could have done all of it alone · 🟠 could have done part of it · "
        "⚪ not enough data to check"
    )
    if getattr(report, "known_on_list", 0):
        legend = "🎯 named by Locutus in earlier incidents · " + legend
    lines = [format_finalist_line(n) for n in report.finalists]
    body = legend + "\n\n" + "\n".join(lines)
    if total > shown:
        body += f"\n… and {total - shown} more that pass the checks (saved in the incident snapshot)"
    body += "\n\nThis is a shortlist, not proof."
    return embeds.info(f"🎯 Most likely attackers (top {shown} of {total})", body[:4000])


def _weak_leads_embed(report):
    """Nobody passed the checks: say so and show the most recently active nations."""
    if not report.recent:
        return _list_embed(report)
    lines = [format_suspect_line(n) for n in report.recent[:WEAK_LEADS]]
    body = (
        f"No nation active in the last {OP_WINDOW_SECONDS // 60} minutes fits this loss. "
        "That can mean the attacker was missed by the checks or the data was incomplete. "
        f"The {len(lines)} most recently active nations in range, as weak leads:\n\n"
        + "\n".join(lines)
    )
    return embeds.info("🟡 No nation fits all the checks", body[:4000])


def _repeat_lines(items) -> str:
    lines = [format_suspect_line(n) for n in items[:MAX_LINES]]
    if len(items) > MAX_LINES:
        lines.append(f"… and {len(items) - MAX_LINES} more")
    return "\n".join(lines)


def _repeat_embed(victim_name: str, repeat: dict, shortlist: bool = False):
    """Nations from this alert that also appeared in the member's earlier reports."""
    n = repeat["compared"]
    if n == 0:
        return embeds.info(
            "🔁 Repeat suspects",
            f"No earlier spy reports for **{victim_name}** to compare with yet.",
        )
    scope = "last report" if n == 1 else f"last {n} reports"
    both = "the earlier report" if n == 1 else "both earlier reports"
    parts = []
    if repeat["all"]:
        parts.append(
            f"**In this alert and {both}** ({len(repeat['all'])}):\n"
            + _repeat_lines(repeat["all"])
        )
    if repeat["some"]:
        some = [nation for nation, _ in repeat["some"]]
        parts.append(
            f"**In this alert and one earlier report** ({len(some)}):\n" + _repeat_lines(some)
        )
    if not parts:
        return embeds.info(
            "🔁 Repeat suspects",
            f"No nation active before this alert also appeared in **{victim_name}**'s {scope}.",
        )
    if shortlist:
        intro = (
            f"Nations on the shortlist above that also appeared in **{victim_name}**'s {scope}. "
            "A repeat is a lead, not proof."
        )
    else:
        intro = (
            f"Nations active within 15 min before this alert that also appeared in "
            f"**{victim_name}**'s {scope}. A repeat is a lead, not proof."
        )
    return embeds.info("🔁 Repeat suspects", (intro + "\n\n" + "\n\n".join(parts))[:4000])


async def handle_espionage_check(cog, guild_id, config, member, our_alliance_id):
    """Check one alliance member for a spy loss and post the alert if there was one."""
    channel_id = config.get("espionage_channel_id")
    if not channel_id:
        return

    nation_id = int(member["id"])
    current_spies = int(member.get("spies") or 0)
    last_spies = await database.get_last_spies(guild_id, nation_id)

    if last_spies is None or current_spies >= last_spies:
        await database.set_last_spies(guild_id, nation_id, current_spies)
        return

    channel = await cog._get_channel(channel_id)
    if not channel:
        return

    detected_at = datetime.now(timezone.utc)
    name = member.get("nation_name", "Unknown")

    discord_id = await database.get_discord_id_for_nation(nation_id)
    ping = f"<@{discord_id}> " if discord_id else ""

    report = None
    search_error = None

    try:
        # The server's own ALLIES / EXTENSION lists can name friendly alliances
        # that the in-game treaty lookup does not return.
        try:
            friends = await fetch_friendly_alliances(guild_id)
        except Exception as exc:
            friends = {}
            log.warning("Could not load allies coalition for spy report: %s", exc)
        known = await _known_attackers()
        report = await find_spy_suspect_report(
            cog.bot.pw_client,
            member,
            detected_at,
            extra_excluded=friends,
            spies_before=last_spies,
            spies_after=current_spies,
            known_attackers=known,
        )
    except Exception as exc:
        search_error = str(exc) or exc.__class__.__name__
        log.exception("Spy suspect search failed for nation %s", nation_id)

    description = (
        f"**{name}** lost spies: {last_spies} → {current_spies}.\n"
        f"**Change:** -{last_spies - current_spies} spies.\n"
    )
    note = _analysis_note(report) if report is not None else ""
    if note:
        description += note + "\n"
    description += (
        "Candidates are nations in spy range that fit the loss, best fit first. "
        "This does not prove who did it."
    )
    header = embeds.warning("🕵️ Possible Espionage Loss", description)

    if report is None:
        header.add_field(
            name="Possible Suspects",
            value=f"Could not complete suspect search: `{search_error[:900]}`",
            inline=False,
        )
    else:
        header.add_field(
            name="Search summary",
            value=_summary_text(report)[:1024],
            inline=False,
        )
        evidence = _evidence_text(report)
        if evidence:
            header.add_field(name="How the list was narrowed", value=evidence[:1024], inline=False)

    list_embed = None
    if report is not None:
        if report.analysis is not None and report.finalists:
            list_embed = _finalists_embed(report)
        elif report.analysis is not None:
            list_embed = _weak_leads_embed(report)
        else:
            list_embed = _list_embed(report)

    sent = None
    try:
        sent = await channel.send(
            content=ping or None,
            embeds=[header] + ([list_embed] if list_embed else []),
        )
    except discord.HTTPException:
        log.exception("Combined espionage alert failed for nation %s; trying header only", nation_id)
        try:
            sent = await channel.send(content=ping or None, embeds=[header])
        except discord.HTTPException:
            # Keep the old baseline so the loss is retried next cycle.
            log.exception(
                "Espionage alert for nation %s could not be delivered; retrying next cycle",
                nation_id,
            )
            return

    # The alert is out: move the baseline now so a later failure never re-alerts.
    await database.set_last_spies(guild_id, nation_id, current_spies)

    if report is None:
        return

    # Repeat suspects: separate message, best effort, never blocks the alert.
    # Runs before the snapshot below, so "earlier reports" never include this one.
    try:
        previous = await fetch_previous_incidents(guild_id, nation_id)
        shortlist = report.finalists if (report.analysis is not None and report.finalists) else None
        repeat = find_repeat_suspects(report, previous, nations=shortlist)
        await channel.send(embed=_repeat_embed(name, repeat, shortlist=shortlist is not None))
    except Exception as exc:
        log.warning("Repeat-suspect message failed for nation %s: %s", nation_id, exc)

    # Incident snapshot: best effort, never blocks the alert.
    incident_id = None
    try:
        incident_id = await save_spy_incident(
            guild_id,
            member,
            report,
            spies_before=last_spies,
            spies_after=current_spies,
        )
    except Exception as exc:
        log.warning("Could not save spy incident snapshot: %s", exc)

    # Remember our alert message so Locutus' answer can be replied under it (best effort).
    await _remember_alert_message(incident_id, channel, sent)
