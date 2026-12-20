"""Stores one snapshot per detected spy loss so investigations can use the data
as it was at the time, not as it is days later.

Table: public.spy_incidents (see sql/003_spy_incidents.sql, plus sql/005_spy_locutus.sql
for the columns that remember our alert message and Locutus' answer).

Each candidate row is stored inside the existing `candidates` JSON, so the evidence keys
(spies, Spy Satellite, CIA, verdict, shortlist rank) need no SQL change.

Everything after save_spy_incident() is best effort: if the 005 columns do not exist yet the
calls fail quietly and the alert and snapshot are unaffected.
"""
from datetime import datetime, timedelta, timezone

from utils import database
from utils.locutus_spy import known_from_rows

MAX_STORED_CANDIDATES = 400
KNOWN_ATTACKER_DAYS = 14


def _candidate_row(nation: dict, ranks: dict | None = None) -> dict:
    last = nation.get("_last_active_dt")
    return {
        "id": nation.get("id"),
        "name": nation.get("nation_name"),
        "alliance_id": nation.get("alliance_id"),
        "alliance": (nation.get("alliance") or {}).get("name"),
        "score": nation.get("score"),
        "last_active": last.isoformat() if last else nation.get("last_active"),
        "tier": nation.get("_tier"),
        # Evidence at the time of the alert (None when the API did not give it).
        "spies": nation.get("spies"),
        "spy_satellite": nation.get("spy_satellite"),
        "cia": nation.get("central_intelligence_agency"),
        "verdict": nation.get("_verdict"),
        # Position on the shortlist that was shown (1 = first), None if not shown.
        "rank": (ranks or {}).get(str(nation.get("id"))),
    }


async def save_spy_incident(guild_id, victim: dict, report, spies_before: int, spies_after: int):
    """Save the snapshot. Returns the new incident's id, or None if the database did not say."""
    ranks = {
        str(n.get("id")): position
        for position, n in enumerate(getattr(report, "finalists", None) or [], start=1)
    }
    candidates = [
        _candidate_row(n, ranks)
        for n in (report.recent + report.earlier)[:MAX_STORED_CANDIDATES]
    ]

    payload = {
        "guild_id": int(guild_id),
        "victim_nation_id": int(victim["id"]),
        "victim_name": victim.get("nation_name"),
        "victim_alliance_id": victim.get("alliance_id"),
        "victim_score": report.victim_score,
        "spies_before": int(spies_before),
        "spies_after": int(spies_after),
        "detected_at": report.detected_at.isoformat(),
        "range_min": report.min_score,
        "range_max": report.max_score,
        "in_range_total": report.in_range_total,
        "candidates": candidates,
    }

    url = f"{database._base_url}/rest/v1/spy_incidents"
    headers = {"Prefer": "return=representation"}

    async with database._session.post(
        url, json=payload, headers=headers, params={"select": "id"}
    ) as resp:
        if resp.status not in (200, 201, 204):
            raise RuntimeError(f"Supabase error {resp.status}: {await resp.text()}")
        try:
            rows = await resp.json()
            return int(rows[0]["id"])
        except Exception:
            return None


async def _patch(incident_id, body: dict) -> None:
    url = f"{database._base_url}/rest/v1/spy_incidents"
    async with database._session.patch(
        url, params={"id": f"eq.{int(incident_id)}"}, json=body,
        headers={"Prefer": "return=minimal"},
    ) as resp:
        if resp.status not in (200, 204):
            raise RuntimeError(f"Database error {resp.status}: {(await resp.text())[:200]}")


async def set_alert_message(incident_id, channel_id, message_id) -> None:
    """Remember which Discord message was our alert, so Locutus' answer can reply under it."""
    await _patch(incident_id, {
        "alert_channel_id": int(channel_id),
        "alert_message_id": int(message_id),
    })


async def set_confirmed_attackers(incident_id, attackers: list) -> None:
    await _patch(incident_id, {
        "confirmed_attackers": attackers,
        "confirmed_at": datetime.now(timezone.utc).isoformat(),
    })


async def fetch_incidents_for_victim(victim_name: str, since: datetime) -> list:
    """Recent incidents for one member (exact nation name), newest first."""
    params = {
        "victim_name": f"eq.{victim_name}",
        "detected_at": f"gte.{since.astimezone(timezone.utc).isoformat()}",
        "select": "id,guild_id,victim_name,detected_at,candidates,"
                  "alert_channel_id,alert_message_id,confirmed_attackers",
        "order": "detected_at.desc",
        "limit": "10",
    }
    async with database._session.get(
        f"{database._base_url}/rest/v1/spy_incidents", params=params
    ) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Database error {resp.status}: {(await resp.text())[:200]}")
        return await resp.json()


async def fetch_known_attackers(days: int = KNOWN_ATTACKER_DAYS) -> dict:
    """Nations Locutus named as the attacker in the last `days` days.

    Returns {} (never raises) when the columns are missing or the database is unreachable, so
    an alert is never held up by this.
    """
    try:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        params = {
            "confirmed_attackers": "not.is.null",
            "detected_at": f"gte.{since.isoformat()}",
            "select": "confirmed_attackers",
            "limit": "500",
        }
        async with database._session.get(
            f"{database._base_url}/rest/v1/spy_incidents", params=params
        ) as resp:
            if resp.status != 200:
                return {}
            return known_from_rows(await resp.json())
    except Exception:
        return {}
