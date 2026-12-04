"""Pure helpers for recording wars (no Discord, no network), unit-tested in tests/test_war_records.py."""
from __future__ import annotations

from datetime import date, datetime, timezone

from utils import war_math

WAR_LINK = "https://politicsandwar.com/nation/war/timeline/war={}"

RESULT_TEXT = {
    "attacker_win": "attacker won", "defender_win": "defender won", "peace": "ended in peace",
    "expired": "expired", "unknown": "result unavailable",
}


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def clean(name, limit: int = 28) -> str:
    text = str(name or "Unknown").replace("[", "(").replace("]", ")")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def fmt_date(value) -> str:
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value[:10])
        except ValueError:
            return value
    return value.strftime("%d %b %Y") if value else "—"


def war_row_from_api(guild_id: int, war: dict, now: datetime | None = None) -> dict | None:
    """Build the war_records insert row from an active-war payload (None if ids are missing)."""
    attacker = war.get("attacker") or {}
    defender = war.get("defender") or {}
    war_id = war_math.to_id(war.get("id"))
    att_id = war_math.to_id(war.get("att_id") or attacker.get("id"))
    def_id = war_math.to_id(war.get("def_id") or defender.get("id"))
    if not (war_id and att_id and def_id):
        return None
    return {
        "guild_id": int(guild_id), "war_id": war_id, "war_type": war.get("war_type"),
        "att_nation_id": att_id, "att_nation_name": attacker.get("nation_name"),
        "att_alliance_id": war_math.to_id(attacker.get("alliance_id")),
        "att_alliance_name": (attacker.get("alliance") or {}).get("name"),
        "def_nation_id": def_id, "def_nation_name": defender.get("nation_name"),
        "def_alliance_id": war_math.to_id(defender.get("alliance_id")),
        "def_alliance_name": (defender.get("alliance") or {}).get("name"),
        "status": "active", "data_quality": "pending",
        "first_seen_at": (now or now_utc()).isoformat(),
    }


def pick_conflict(war_row: dict, roster: list, first_seen: datetime | None) -> int | None:
    """First active conflict (newest first) whose alliances and dates fit this war."""
    for conflict, roles in roster:
        try:
            start = date.fromisoformat(str(conflict["start_date"])[:10])
            end = date.fromisoformat(str(conflict["end_date"])[:10]) if conflict.get("end_date") else None
        except (KeyError, ValueError):
            continue
        if war_math.war_matches_conflict(war_row, roles, first_seen, start, end):
            return int(conflict["id"])
    return None


def finalize_fields(summary: dict, result: str, source: str, attacks_available: bool,
                    now: datetime | None = None) -> dict:
    now = now or now_utc()
    fields = {
        "status": "ended", "result": result, "result_source": source,
        "ended_observed_at": now.isoformat(),
        "first_attack_at": summary["first_attack_at"].isoformat() if summary.get("first_attack_at") else None,
        "data_quality": "api" if attacks_available else "unavailable",
    }
    if source in ("victory_attack", "peace_attack") and summary.get("last_attack_at"):
        fields["ended_at"] = summary["last_attack_at"].isoformat()
    if attacks_available:
        for key in ("att_damage_dealt", "def_damage_dealt", "att_money_looted", "def_money_looted",
                    "att_units_destroyed", "def_units_destroyed"):
            fields[key] = summary[key]
    return fields


def history_line(w: dict) -> str:
    att = f"{clean(w.get('att_nation_name'))} ({clean(w.get('att_alliance_name'), 18)})"
    dfn = f"{clean(w.get('def_nation_name'))} ({clean(w.get('def_alliance_name'), 18)})"
    if w.get("status") == "ended":
        state = RESULT_TEXT.get(w.get("result"), "ended")
        end = w.get("ended_at")
        when = fmt_date(end) if end else (fmt_date(w.get("ended_observed_at")) + " (observed)"
                                          if w.get("ended_observed_at") else "")
        state = f"{state} · {when}" if when else state
    else:
        state = "ongoing"
    return f"[War {w['war_id']}]({WAR_LINK.format(w['war_id'])}) {att} > {dfn} — {state}"
