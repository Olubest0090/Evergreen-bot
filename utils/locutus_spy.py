"""Read Locutus' spy-kill alerts and match them to our own spy incidents.

Locutus can see the attacker's own spy-kill counter, which the P&W API does not give us. It
posts the answer a few minutes after the operation:

    18 x SPIES killed
    Defender: Communism Republic of Dalieb | Evergreen
    Time: Friday, December 18, 2026 5:15 AM
    Possible attackers:
    • Ravenwatch PMC | Immaterium | SAT

(or "Attacker: Unknown" when it cannot tell). This module only reads text; it never talks to
Discord or the database, so it is easy to test.

Used by cogs/locutus_watch.py, which records the answer on our incident, replies under our
own alert with where the attacker stood on our shortlist, and feeds the "named by Locutus in
earlier incidents" ranking in utils/spy_suspects.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from utils.spy_suspects import known_key_id, known_key_name

# Locutus posts after the operation and our alert can come before or after it.
# message_time - our detected_at must fall inside this range for them to be the same incident.
MATCH_MAX_AFTER_US = timedelta(minutes=30)     # Locutus replied up to 30 min after our alert
MATCH_MAX_BEFORE_US = timedelta(minutes=10)    # ...or up to 10 min before it

_HEADER_RE = re.compile(r"(\d+)\s*x\s*SPIES?\s+killed", re.IGNORECASE)
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_NATION_ID_RE = re.compile(r"nation/id=(\d+)", re.IGNORECASE)
_BULLET_CHARS = "•*-–·▪◦‣"
_DEFENDER_RE = re.compile(r"^\W*Defender\s*:\s*(.+)$", re.IGNORECASE)
_ATTACKERS_HEADING_RE = re.compile(r"^\W*Possible\s+attackers?\s*:?\s*$", re.IGNORECASE)
_ATTACKER_INLINE_RE = re.compile(r"^\W*Attackers?\s*:\s*(.+)$", re.IGNORECASE)


@dataclass
class LocutusAlert:
    killed: int | None
    defender: str
    defender_alliance: str | None = None
    attackers: list = field(default_factory=list)   # [{"id", "name", "alliance", "sat"}]
    unknown: bool = False                           # Locutus said "Attacker: Unknown"


def normalize_name(name) -> str:
    return " ".join(str(name or "").casefold().split())


def _strip_markdown(text: str) -> str:
    return re.sub(r"[*_`~]+", "", text or "").strip()


def _piece(text: str):
    """One '|' separated piece -> (plain text, link url or None)."""
    text = (text or "").strip()
    match = _LINK_RE.search(text)
    if match:
        return _strip_markdown(match.group(1)), match.group(2)
    return _strip_markdown(text), None


def _split_pieces(line: str) -> list[str]:
    return [p for p in re.split(r"\s+\|\s+|\s*\|\s*(?=\[)", line) if p.strip()]


def _parse_attacker(line: str):
    """'• [Ravenwatch PMC](.../nation/id=1) | [Immaterium](...) | SAT' -> attacker dict, or None."""
    line = line.strip().lstrip(_BULLET_CHARS).strip()
    if not line or "unknown" in line.casefold():
        return None
    pieces = _split_pieces(line)
    if not pieces:
        return None
    name, url = _piece(pieces[0])
    if not name:
        return None
    nation_id = None
    if url:
        found = _NATION_ID_RE.search(url)
        if found:
            nation_id = int(found.group(1))
    alliance = _piece(pieces[1])[0] if len(pieces) > 1 else None
    rest = " ".join(_piece(p)[0] for p in pieces[2:]).upper()
    sat = bool(re.search(r"\bSAT\b", rest)) or (len(pieces) == 2 and alliance and alliance.upper() == "SAT")
    if alliance and alliance.upper() == "SAT":
        alliance = None
    return {"id": nation_id, "name": name, "alliance": alliance, "sat": sat}


def _parse_block(killed: int | None, text: str) -> LocutusAlert | None:
    defender, defender_alliance = None, None
    attackers: list = []
    unknown = False
    in_attackers = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        plain = _strip_markdown(line)
        m = _DEFENDER_RE.match(plain if "[" not in line else re.sub(r"[*_`~]+", "", line))
        if m:
            pieces = _split_pieces(m.group(1))
            if pieces:
                defender = _piece(pieces[0])[0]
                if len(pieces) > 1:
                    defender_alliance = _piece(pieces[1])[0]
            in_attackers = False
            continue
        if _ATTACKERS_HEADING_RE.match(plain):
            in_attackers = True
            continue
        inline = _ATTACKER_INLINE_RE.match(re.sub(r"[*_`~]+", "", line))
        if inline:
            if "unknown" in inline.group(1).casefold():
                unknown = True
            else:
                attacker = _parse_attacker(inline.group(1))
                if attacker:
                    attackers.append(attacker)
            in_attackers = False
            continue
        if in_attackers and (line[0] in _BULLET_CHARS or "|" in line or _LINK_RE.search(line)):
            attacker = _parse_attacker(re.sub(r"(?<!\\)[*_`~]+", "", line))
            if attacker:
                attackers.append(attacker)
    if not defender:
        return None
    return LocutusAlert(killed, defender, defender_alliance, attackers, unknown)


def parse_locutus_text(text: str) -> list[LocutusAlert]:
    """Every 'N x SPIES killed' alert found in the text (a message can hold several)."""
    text = text or ""
    headers = list(_HEADER_RE.finditer(text))
    alerts = []
    for i, match in enumerate(headers):
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        alert = _parse_block(int(match.group(1)), text[match.end():end])
        if alert:
            alerts.append(alert)
    return alerts


def message_text(message) -> str:
    """All readable text of a Discord message: its content plus every embed."""
    parts = [getattr(message, "content", "") or ""]
    for embed in getattr(message, "embeds", None) or []:
        for attr in ("title", "description"):
            value = getattr(embed, attr, None)
            if value:
                parts.append(str(value))
        for fld in getattr(embed, "fields", None) or []:
            name, value = getattr(fld, "name", ""), getattr(fld, "value", "")
            if name:
                parts.append(str(name))
            if value:
                parts.append(str(value))
    return "\n".join(p for p in parts if p)


def parse_time(value) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not value:
        return None
    try:
        text = str(value).strip().replace(" ", "T", 1)
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        text = re.sub(r"([+-]\d\d)$", r"\1:00", text)
        parsed = datetime.fromisoformat(text)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def pick_incident(incidents: list, defender: str, message_time) -> dict | None:
    """The saved incident this Locutus alert belongs to: same victim, closest in time."""
    message_time = parse_time(message_time)
    if message_time is None:
        return None
    best, best_gap = None, None
    for inc in incidents or []:
        if normalize_name(inc.get("victim_name")) != normalize_name(defender):
            continue
        detected = parse_time(inc.get("detected_at"))
        if detected is None:
            continue
        delta = message_time - detected
        if delta > MATCH_MAX_AFTER_US or delta < -MATCH_MAX_BEFORE_US:
            continue
        gap = abs(delta)
        if best_gap is None or gap < best_gap:
            best, best_gap = inc, gap
    return best


def _attacker_key(attacker: dict) -> str:
    if attacker.get("id") is not None:
        return f"id:{int(attacker['id'])}"
    return "name:" + normalize_name(attacker.get("name"))


def merge_attackers(existing, new) -> list:
    """Add Locutus' attackers to what the incident already has. `ops` counts how many of
    Locutus' alerts named the nation (two kill alerts in one incident = 2)."""
    merged: dict = {}
    for item in existing or []:
        merged[_attacker_key(item)] = dict(item, ops=int(item.get("ops") or 1))
    for item in new or []:
        key = _attacker_key(item)
        if key in merged:
            merged[key]["ops"] += 1
            merged[key]["sat"] = bool(merged[key].get("sat") or item.get("sat"))
            if merged[key].get("id") is None and item.get("id") is not None:
                merged[key]["id"] = item["id"]
        else:
            merged[key] = {
                "id": item.get("id"), "name": item.get("name"),
                "alliance": item.get("alliance"), "sat": bool(item.get("sat")), "ops": 1,
            }
    return list(merged.values())


def new_attackers(existing, merged) -> list:
    """Attackers in `merged` that the incident did not have before."""
    have = {_attacker_key(a) for a in existing or []}
    return [a for a in merged if _attacker_key(a) not in have]


def known_from_rows(rows) -> dict:
    """Rows of {"confirmed_attackers": [...]} (one per incident) -> the `known` mapping used by
    spy_suspects.lookup_known. Each incident counts once per nation."""
    known: dict = {}
    for row in rows or []:
        seen = set()
        for attacker in (row or {}).get("confirmed_attackers") or []:
            keys = []
            if attacker.get("id") is not None:
                try:
                    keys.append(known_key_id(attacker["id"]))
                except (TypeError, ValueError):
                    pass
            if attacker.get("name"):
                keys.append(known_key_name(attacker["name"]))
            for key in keys:
                if key in seen:
                    continue
                seen.add(key)
                entry = known.setdefault(key, {"count": 0, "name": attacker.get("name")})
                entry["count"] += 1
    return known


def standing_of(attacker: dict, candidates) -> dict:
    """Where Locutus' attacker stood in OUR saved candidate list for that incident.

    Returns {"state": "shortlist"|"filtered"|"listed"|"missing", "rank": int|None, "verdict": str|None}.
    """
    for row in candidates or []:
        same_id = (
            attacker.get("id") is not None and row.get("id") is not None
            and str(row["id"]) == str(attacker["id"])
        )
        same_name = normalize_name(row.get("name")) == normalize_name(attacker.get("name"))
        if not (same_id or same_name):
            continue
        rank, verdict = row.get("rank"), row.get("verdict")
        if rank:
            return {"state": "shortlist", "rank": int(rank), "verdict": verdict}
        if verdict in ("no_sat", "few_spies", "stale"):
            return {"state": "filtered", "rank": None, "verdict": verdict}
        return {"state": "listed", "rank": None, "verdict": verdict}
    return {"state": "missing", "rank": None, "verdict": None}


_FILTER_REASON = {
    "no_sat": "it was filtered out because the loss needed Spy Satellite and the nation has none",
    "few_spies": "it was filtered out because the nation has too few spies for a loss this size",
    "stale": "it was filtered out because the nation had not been active in the minutes before the alert",
}


def describe_standing(attacker: dict, standing: dict, shortlist_size: int) -> str:
    """One short sentence on how our shortlist did against Locutus' answer."""
    who = attacker.get("name") or "that nation"
    if attacker.get("alliance"):
        who += f" ({attacker['alliance']})"
    state = standing["state"]
    if state == "shortlist":
        of = f" of {shortlist_size}" if shortlist_size else ""
        return f"**{who}** was on our shortlist, #{standing['rank']}{of}."
    if state == "filtered":
        return f"**{who}** was in our candidate list, but {_FILTER_REASON.get(standing['verdict'], 'the checks filtered it out')}."
    if state == "listed":
        return f"**{who}** was in our candidate list but did not make the shortlist."
    return (
        f"**{who}** was not in our candidate list at all (outside the spy range, "
        "a treaty partner, or not active in the last hour)."
    )
