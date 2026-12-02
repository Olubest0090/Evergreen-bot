"""Probe for the P&W API's spy counters (spy_kills / spy_casualties), plus a
Locutus-style spy odds calculator used by /alerts spykills.

Locutus matches the attacker by watching their spy_kills counter rise by the same amount
the victim lost. Before building the same thing, this checks whether Evergreen's API key
can actually read those fields for a given nation.

Odds formula (P&W wiki, "Spies"):
    odds = safety * 25 + attacker_spies * 100 / (defender_spies * 3 + 1)
    odds = odds / operation_modifier
"""

import asyncio
from datetime import datetime, timezone

BASE_QUERY = """
query($id: [Int]) {
  nations(id: $id, first: 1) {
    data {
      id
      nation_name
      alliance_id
      alliance { name }
      score
      spies
      last_active
    }
  }
}
"""

COUNTER_QUERY = """
query($id: [Int]) {
  nations(id: $id, first: 1) {
    data {
      id
      spy_kills
      spy_casualties
    }
  }
}
"""

# Safety level multiplier used in the odds formula.
SAFETY_LEVELS = {"quick": 1, "normal": 2, "covert": 3}

# Odds are divided by this per operation (higher = harder). Order = display order
# before sorting; ties keep this order.
OP_MODIFIERS = {
    "MISSILE": 4.0,
    "SHIPS": 3.0,
    "AIRCRAFT": 2.0,
    "TANKS": 1.5,
    "SPIES": 1.5,
    "SOLDIER": 1.0,
}

MAX_DISPLAY_ODDS = 95.0   # Locutus shows 95% as the ceiling
DEFAULT_SPIES_USED = 60   # spy cap with the Intelligence Agency project


async def probe_spy_counters(pw_client, nation_id: int) -> dict:
    """Run the two queries separately so a denied field cannot hide the rest."""
    result = {"base": None, "base_error": None, "counters": None, "counter_error": None}

    try:
        data = await pw_client._query(BASE_QUERY, {"id": [int(nation_id)]})
        rows = (data.get("nations") or {}).get("data") or []
        result["base"] = rows[0] if rows else None
    except Exception as exc:
        result["base_error"] = str(exc)

    # Small gap so the second query does not land straight after the first.
    await asyncio.sleep(2)

    try:
        data = await pw_client._query(COUNTER_QUERY, {"id": [int(nation_id)]})
        rows = (data.get("nations") or {}).get("data") or []
        result["counters"] = rows[0] if rows else None
    except Exception as exc:
        result["counter_error"] = str(exc)

    return result


def _is_rate_limited(error) -> bool:
    return bool(error) and "rate limit" in str(error).lower()


def describe_spy_probe(result: dict) -> str:
    lines = []

    if _is_rate_limited(result.get("base_error")) or _is_rate_limited(result.get("counter_error")):
        return (
            "**Inconclusive: the Politics & War API rate limited this test.**\n"
            "That says nothing about whether spy_kills is readable. "
            "Wait a couple of minutes and run the command again."
        )

    base = result.get("base")
    if result.get("base_error"):
        lines.append(f"Basic lookup failed: `{result['base_error'][:300]}`")
    elif base is None:
        lines.append("Nation not found.")
    else:
        lines.append(
            f"**{base.get('nation_name')}** (`{base.get('id')}`) — "
            f"{(base.get('alliance') or {}).get('name') or 'No alliance'}"
        )
        lines.append(f"Score: {base.get('score')} | Spies field: `{base.get('spies')}`")

    counters = result.get("counters")
    if result.get("counter_error"):
        lines.append(
            f"\n**spy_kills / spy_casualties: NOT readable.**\n`{result['counter_error'][:400]}`"
        )
    elif counters is None:
        lines.append("\nCounter query returned no nation.")
    else:
        lines.append(
            f"\n**spy_kills:** `{counters.get('spy_kills')}` | "
            f"**spy_casualties:** `{counters.get('spy_casualties')}`"
        )
        if counters.get("spy_kills") is None and counters.get("spy_casualties") is None:
            lines.append("Both are null: the API accepts the fields but hides the values for this nation.")
        else:
            lines.append("Readable: attacker-side matching is possible for this nation.")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Locutus-style spy odds
# ---------------------------------------------------------------------------

def spy_odds(attacker_spies: int, defender_spies: int, safety: int, modifier: float) -> float:
    """Raw (uncapped) success odds in percent for one operation."""
    base = safety * 25 + (attacker_spies * 100) / (defender_spies * 3 + 1)
    return base / modifier


def recommend_spies(defender_spies: int, spies_used: int, safety: int, modifier: float) -> tuple[int, float]:
    """Fewest spies (up to spies_used) that reach full odds; if none do, spies_used.
    Returns (spies, displayed odds in percent)."""
    spies_used = max(1, int(spies_used))
    chosen = spies_used
    for s in range(1, spies_used + 1):
        if spy_odds(s, defender_spies, safety, modifier) >= 100:
            chosen = s
            break
    odds = min(spy_odds(chosen, defender_spies, safety, modifier), MAX_DISPLAY_ODDS)
    return chosen, odds


def _ago(iso: str | None) -> str | None:
    if not iso:
        return None
    try:
        last = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        secs = max(0, int((datetime.now(timezone.utc) - last).total_seconds()))
    except Exception:
        return None
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if days or hours:
        parts.append(f"{hours}h")
    parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")
    return "".join(parts) + " ago"


def describe_spy_odds(base: dict | None, spies_used: int = DEFAULT_SPIES_USED, safety: str = "covert") -> str:
    """Locutus-style block: how many spies the target has and the best spy count
    + success chance for each operation. Empty string if there is no nation data."""
    if not base:
        return ""

    name = base.get("nation_name") or "This nation"
    spies = base.get("spies")
    if spies is None:
        return f"**{name}**'s spy count is hidden by the API, so odds can't be calculated."

    spies = int(spies)
    level = SAFETY_LEVELS.get(safety, 3)
    ago = _ago(base.get("last_active"))
    header = f"**{name}** has **{spies}** spies"
    if ago:
        header += f" (last active: {ago})"

    rows = []
    for op, mod in OP_MODIFIERS.items():
        used, odds = recommend_spies(spies, spies_used, level, mod)
        rows.append((odds, op, used))
    rows.sort(key=lambda r: r[0])  # stable: weakest odds first, like Locutus

    lines = [header, "**Recommended:**"]
    for odds, op, used in rows:
        lines.append(f"• {op}: {used} spies on {safety} = {odds:.2f}%".replace(".00%", "%"))
    return "\n".join(lines)
