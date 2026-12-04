"""Pure logic for conflict and war-performance statistics (no Discord, no network).

Everything here works on plain dicts so it can be unit-tested without the bot.

Data honesty rules used throughout:
  * A value is only ever summed from war records whose data_quality is 'api'
    (damage/loot read from the Politics & War attack log by the bot).
  * Wars with data_quality 'pending' or 'unavailable' are COUNTED as wars but add
    nothing to damage or money, and are reported as "without data".
  * Nothing is estimated in this module. Military replacement cost, resource loot
    (loot_info text) and rebuild cost are reported as not available.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Callable, Iterable, Optional

ROLES = ("friendly", "allied", "enemy", "neutral")
COALITION_ROLES = ("friendly", "allied")
SIDE_ATT, SIDE_DEF = "att", "def"
RESULTS = ("attacker_win", "defender_win", "peace", "expired", "unknown")

DEFAULT_MIN_WARS = 5  # minimum completed wars for percentage rankings


# --------------------------------------------------------------------------
# small helpers
# --------------------------------------------------------------------------
def _num(value) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return 0.0
    return f if f == f else 0.0  # NaN guard


def _id(value) -> Optional[int]:
    """Nation/alliance id as int; 0, None and junk all mean 'none'."""
    try:
        i = int(value)
    except (TypeError, ValueError):
        return None
    return i or None


to_id = _id  # public alias for other modules


def parse_dt(value) -> Optional[datetime]:
    """Parse the API's datetime strings into an aware UTC datetime (None if unreadable)."""
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_conflict_date(text: str) -> date:
    """Accept DD/MM/YYYY (also - or .) and ISO YYYY-MM-DD. Raises ValueError.

    '03/12/2026' is read as 3 December 2026 (day first). Callers should echo the
    parsed date back so a mix-up is visible straight away.
    """
    raw = (text or "").strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", raw)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})", raw)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    raise ValueError("Use DD/MM/YYYY (for example 03/12/2026) or YYYY-MM-DD.")


# --------------------------------------------------------------------------
# attack log -> war summary
# --------------------------------------------------------------------------
def summarise_attacks(attacks: Optional[Iterable[dict]], att_id, def_id) -> dict:
    """Aggregate a war's attack log for the war's attacker (att) and defender (def).

    In the attack log, att_id is the nation that PERFORMED the attack (it can be the
    war's defender) and def_id is the target. attcas* are the performer's own losses,
    defcas* the target's losses. So for a nation X:
        units destroyed by X = sum(defcas of X's attacks) + sum(attcas of attacks on X)
    No unit-type interpretation is made: counts are raw casualty numbers.
    """
    att_id, def_id = _id(att_id), _id(def_id)
    out = {
        "att_damage_dealt": 0.0, "def_damage_dealt": 0.0,
        "att_money_looted": 0.0, "def_money_looted": 0.0,
        "att_units_destroyed": 0.0, "def_units_destroyed": 0.0,
        "attack_count": 0, "ignored_attacks": 0,
        "first_attack_at": None, "last_attack_at": None,
        "has_victory": False, "victory_victor": None, "has_peace": False,
    }
    seen = set()
    for a in attacks or []:
        aid = a.get("id")
        if aid is not None:
            if aid in seen:
                continue
            seen.add(aid)
        actor, target = _id(a.get("att_id")), _id(a.get("def_id"))
        kind = str(a.get("type") or "").upper()
        when = parse_dt(a.get("date"))
        if when:
            if out["first_attack_at"] is None or when < out["first_attack_at"]:
                out["first_attack_at"] = when
            if out["last_attack_at"] is None or when > out["last_attack_at"]:
                out["last_attack_at"] = when
        if kind == "VICTORY":
            out["has_victory"] = True
            out["victory_victor"] = _id(a.get("victor"))
        elif kind == "PEACE":
            out["has_peace"] = True
        if actor not in (att_id, def_id) or actor is None:
            out["ignored_attacks"] += 1
            continue
        out["attack_count"] += 1
        damage = _num(a.get("infra_destroyed_value"))
        stolen = _num(a.get("moneystolen"))
        actor_losses = _num(a.get("attcas1")) + _num(a.get("attcas2"))
        target_losses = _num(a.get("defcas1")) + _num(a.get("defcas2"))
        mine, theirs = (SIDE_ATT, SIDE_DEF) if actor == att_id else (SIDE_DEF, SIDE_ATT)
        out[f"{mine}_damage_dealt"] += damage
        out[f"{mine}_money_looted"] += stolen
        out[f"{mine}_units_destroyed"] += target_losses
        out[f"{theirs}_units_destroyed"] += actor_losses
    for key in ("att_units_destroyed", "def_units_destroyed"):
        out[key] = int(round(out[key]))
    return out


def derive_result(att_id, def_id, summary: dict, turns_left) -> tuple:
    """(result, source) from evidence in the attack log, or (None, None) if the war
    has not provably ended. The bot never guesses a result."""
    att_id, def_id = _id(att_id), _id(def_id)
    if summary.get("has_victory"):
        victor = summary.get("victory_victor")
        if victor is not None and victor == att_id:
            return "attacker_win", "victory_attack"
        if victor is not None and victor == def_id:
            return "defender_win", "victory_attack"
        return "unknown", "victory_attack"
    if summary.get("has_peace"):
        return "peace", "peace_attack"
    try:
        if turns_left is not None and int(turns_left) <= 0:
            return "expired", "turns_left"
    except (TypeError, ValueError):
        pass
    return None, None


# --------------------------------------------------------------------------
# which side of a war is "ours"? (perspectives)
# --------------------------------------------------------------------------
def conflict_side_fn(roles: dict) -> Callable[[dict], Optional[str]]:
    """Side of the war fought by the coalition (friendly/allied) against an enemy.

    A war only belongs to a conflict when exactly one side is coalition and the other
    side is an enemy. Neutral, unlisted or coalition-vs-coalition wars return None,
    so damage and money are never attributed to the wrong side.
    """
    def side(war: dict) -> Optional[str]:
        a = roles.get(_id(war.get("att_alliance_id")))
        d = roles.get(_id(war.get("def_alliance_id")))
        if a in COALITION_ROLES and d == "enemy":
            return SIDE_ATT
        if d in COALITION_ROLES and a == "enemy":
            return SIDE_DEF
        return None
    return side


def alliances_side_fn(alliance_ids: Iterable[int]) -> Callable[[dict], Optional[str]]:
    """Side belonging to the given set of alliances. A war between two members of the
    set (or neither) returns None."""
    ours = {i for i in (_id(x) for x in alliance_ids) if i}

    def side(war: dict) -> Optional[str]:
        a = _id(war.get("att_alliance_id")) in ours
        d = _id(war.get("def_alliance_id")) in ours
        if a and not d:
            return SIDE_ATT
        if d and not a:
            return SIDE_DEF
        return None
    return side


def nation_side_fn(nation_id) -> Callable[[dict], Optional[str]]:
    nid = _id(nation_id)

    def side(war: dict) -> Optional[str]:
        if nid is None:
            return None
        if _id(war.get("att_nation_id")) == nid:
            return SIDE_ATT
        if _id(war.get("def_nation_id")) == nid:
            return SIDE_DEF
        return None
    return side


def war_matches_conflict(war: dict, roles: dict, first_seen: Optional[datetime],
                         start: Optional[date], end: Optional[date]) -> bool:
    """True if a war belongs to a conflict: right alliances and seen inside its dates."""
    if conflict_side_fn(roles)(war) is None:
        return False
    if first_seen is not None:
        seen_day = first_seen.astimezone(timezone.utc).date()
        if start and seen_day < start:
            return False
        if end and seen_day > end:
            return False
    return True


# --------------------------------------------------------------------------
# aggregation
# --------------------------------------------------------------------------
def new_stats() -> dict:
    return {
        "total": 0, "offensive": 0, "defensive": 0, "ongoing": 0, "completed": 0,
        "victories": 0, "defeats": 0, "draws": 0, "result_unknown": 0,
        "data_wars": 0, "no_data_wars": 0, "excluded": 0,
        "damage_dealt": 0.0, "damage_received": 0.0,
        "money_looted": 0.0, "money_stolen_from_us": 0.0,
        "units_destroyed": 0, "units_lost": 0,
    }


def _accumulate(s: dict, war: dict, side: str) -> None:
    s["total"] += 1
    s["offensive" if side == SIDE_ATT else "defensive"] += 1
    if war.get("status") != "ended":
        s["ongoing"] += 1
        return
    s["completed"] += 1
    result = war.get("result")
    win = (result == "attacker_win" and side == SIDE_ATT) or (result == "defender_win" and side == SIDE_DEF)
    loss = (result == "defender_win" and side == SIDE_ATT) or (result == "attacker_win" and side == SIDE_DEF)
    if win:
        s["victories"] += 1
    elif loss:
        s["defeats"] += 1
    elif result in ("peace", "expired"):
        s["draws"] += 1
    else:
        s["result_unknown"] += 1
    if war.get("data_quality") != "api":
        s["no_data_wars"] += 1
        return
    s["data_wars"] += 1
    mine = side
    theirs = SIDE_DEF if side == SIDE_ATT else SIDE_ATT
    s["damage_dealt"] += _num(war.get(f"{mine}_damage_dealt"))
    s["damage_received"] += _num(war.get(f"{theirs}_damage_dealt"))
    s["money_looted"] += _num(war.get(f"{mine}_money_looted"))
    s["money_stolen_from_us"] += _num(war.get(f"{theirs}_money_looted"))
    s["units_destroyed"] += int(_num(war.get(f"{mine}_units_destroyed")))
    s["units_lost"] += int(_num(war.get(f"{theirs}_units_destroyed")))


def finish_stats(s: dict) -> dict:
    """Add derived figures. Net damage = dealt - received. The money result is
    PARTIAL: it only covers money looted, money stolen from us and infrastructure
    value destroyed. It is never a full profit figure."""
    s["net_damage"] = s["damage_dealt"] - s["damage_received"]
    s["net_money_partial"] = s["money_looted"] - s["money_stolen_from_us"] - s["damage_received"]
    known = s["victories"] + s["defeats"] + s["draws"]
    s["win_rate"] = (s["victories"] / known) if known else None
    return s


def aggregate(wars: Iterable[dict], side_fn: Callable[[dict], Optional[str]]) -> dict:
    s = new_stats()
    for war in wars:
        side = side_fn(war)
        if side is None:
            s["excluded"] += 1
            continue
        _accumulate(s, war, side)
    return finish_stats(s)


LEADERBOARD_CATEGORIES = {
    "net_damage": "Highest net damage",
    "damage_dealt": "Highest damage dealt",
    "damage_received": "Highest damage received",
    "victories": "Most victories",
    "win_rate": "Best win percentage",
    "net_money": "Best net money result (partial)",
    "units_destroyed": "Most enemy units destroyed (raw count)",
}
_NEEDS_DATA = {"net_damage", "damage_dealt", "damage_received", "net_money", "units_destroyed"}


def nation_stats(wars: Iterable[dict], side_fn: Callable[[dict], Optional[str]]) -> dict:
    """Per-nation stats for the nation on 'our' side of each war."""
    per: dict = {}
    for war in wars:
        side = side_fn(war)
        if side is None:
            continue
        nid = _id(war.get(f"{side}_nation_id"))
        if nid is None:
            continue
        entry = per.setdefault(nid, {"nation_id": nid, "name": None, "stats": new_stats()})
        entry["name"] = war.get(f"{side}_nation_name") or entry["name"]
        _accumulate(entry["stats"], war, side)
    for entry in per.values():
        finish_stats(entry["stats"])
    return per


def leaderboard(per_nation: dict, category: str, min_wars: int = DEFAULT_MIN_WARS, top: int = 10) -> list:
    """Ranked [(nation_id, name, value, stats)] for a category.

    Percentage rankings need at least min_wars COMPLETED wars. Money/damage rankings
    only include nations that have at least one war with API data.
    """
    if category not in LEADERBOARD_CATEGORIES:
        raise ValueError(f"unknown category {category!r}")
    rows = []
    for entry in per_nation.values():
        s = entry["stats"]
        if category in _NEEDS_DATA and s["data_wars"] == 0:
            continue
        if category == "win_rate":
            if s["completed"] < min_wars or s["win_rate"] is None:
                continue
            value = s["win_rate"]
        elif category == "net_damage":
            value = s["net_damage"]
        elif category == "damage_dealt":
            value = s["damage_dealt"]
        elif category == "damage_received":
            value = s["damage_received"]
        elif category == "victories":
            value = s["victories"]
        elif category == "net_money":
            value = s["net_money_partial"]
        else:
            value = s["units_destroyed"]
        rows.append((entry["nation_id"], entry["name"], value, s))
    rows.sort(key=lambda r: (-r[2], r[0]))
    return rows[:top]


# --------------------------------------------------------------------------
# formatting
# --------------------------------------------------------------------------
def fmt_int(n) -> str:
    return f"{int(round(_num(n))):,}"


def fmt_money(n) -> str:
    v = _num(n)
    sign = "-" if v < 0 else ""
    return f"{sign}${abs(v):,.0f}"


def fmt_signed_money(n) -> str:
    v = _num(n)
    return f"+${v:,.0f}" if v > 0 else fmt_money(v)


def fmt_pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def stats_fields(s: dict) -> list:
    """[(heading, text)] for a stats embed, every figure tagged with where it came from."""
    activity = [
        f"Total wars: **{s['total']}**  (offensive {s['offensive']} · defensive {s['defensive']})",
        f"Victories: **{s['victories']}** · Defeats: **{s['defeats']}** · "
        f"Peace/expired: **{s['draws']}** · Ongoing: **{s['ongoing']}**",
    ]
    if s["result_unknown"]:
        activity.append(f"Result unavailable: {s['result_unknown']}")
    activity.append(f"Win rate: **{fmt_pct(s['win_rate'])}** (victories ÷ completed wars with a known outcome)")

    damage = [
        f"Dealt: **{fmt_money(s['damage_dealt'])}** · Received: **{fmt_money(s['damage_received'])}**",
        f"Net damage: **{fmt_signed_money(s['net_damage'])}**",
        f"Units destroyed: {fmt_int(s['units_destroyed'])} · lost: {fmt_int(s['units_lost'])} (raw casualty counts)",
        "_Damage = value of infrastructure destroyed, from the API attack log (completed wars only)._",
    ]
    money = [
        f"Money looted: **{fmt_money(s['money_looted'])}** `API`",
        f"Money stolen from us: {fmt_money(s['money_stolen_from_us'])} `API`",
        f"Infrastructure value lost: {fmt_money(s['damage_received'])} `API`",
        f"**Net money result (partial): {fmt_signed_money(s['net_money_partial'])}**",
        "_Not available: military replacement cost, resource loot, rebuild cost beyond infrastructure "
        "value. This is not a full profit figure and nothing here is estimated._",
    ]
    coverage = [
        f"{s['data_wars']} completed wars with API data · {s['no_data_wars']} completed without data",
        f"{s['ongoing']} ongoing wars are counted above but add no damage or money until they end",
    ]
    if s["excluded"]:
        coverage.append(f"{s['excluded']} recorded wars not attributable to this view were left out")
    return [
        ("War activity", "\n".join(activity)),
        ("Damage", "\n".join(damage)),
        ("Money (partial)", "\n".join(money)),
        ("Data coverage", "\n".join(coverage)),
    ]
