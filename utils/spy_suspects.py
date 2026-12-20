"""Shared spy-loss suspect detection for Evergreen and Federal Sphere.

Game rule (the same numbers Locutus uses): a spy op can only target a nation whose
score is between 0.4x and 2.5x of the ATTACKER's own score. Turned around, for a
victim with score D the attacker's score must lie between D / 2.5 and D / 0.4.

Nothing here proves who ran an operation. It builds a ranked candidate list and says
how many nations were left out and why.

EVIDENCE FILTER (new)
---------------------
The attacker's own spy-kill counter is not readable through the API, so Locutus-style
"kill counter went up by exactly N" matching is not possible for us. What IS readable
for every nation is its spy count and whether it owns Spy Satellite and the Central
Intelligence Agency. The size of the loss says a lot about the attacker (formulas ported
from Locutus' SpyCount.java):

* one spy op kills at most  0.25 x defender spies + 4  (x1.5 with the attacker's Spy
  Satellite). A bigger loss means Spy Satellite, or several ops;
* the kill count also needs a minimum number of attacker spies.

When the caller passes the member's spy count before and after the loss, the report
gets `analysis` and `finalists`: the few nations that could really have done it, best
fit first. Without those two numbers (the Federal Sphere path) nothing changes.
"""

import asyncio
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

log = logging.getLogger("evergreen.spy_suspects")

SPY_RANGE_MIN_MODIFIER = 0.4
SPY_RANGE_MAX_MODIFIER = 2.5

# Scores move a little between the op and the moment the loss is noticed.
RANGE_PADDING = 0.02

# "Recent" = active within this long before the alert. This used to be a hard cutoff;
# it is now only the boundary between two displayed tiers.
RECENT_WINDOW_SECONDS = 15 * 60
EARLIER_WINDOW_SECONDS = 60 * 60

# Kept so older imports keep working.
ONLINE_WINDOW_SECONDS = RECENT_WINDOW_SECONDS

# --- Evidence filter settings -------------------------------------------------------
# The op happened between the last two polls (about 90 s apart) and the attacker's
# last_active can only be later than the op, so only nations active this recently
# before we noticed the loss can be the attacker. Generous on purpose.
OP_WINDOW_SECONDS = 5 * 60

# Spy kill formulas (Locutus SpyCount.java).
KILL_CAP_FRACTION = 0.25
KILL_CAP_BASE = 4
SPY_SAT_FACTOR = 1.5
KILL_RATE = 0.335
KILL_RATE_BEST = 1.05          # best case roll, gives the LOWEST attacker spy count needed
DEFENDER_SPY_WEIGHT = 0.4

# One nation does at most 1 op a day, 2 with the Central Intelligence Agency.
OPS_PER_DAY = 1
OPS_PER_DAY_WITH_CIA = 2

# The exclusion rules assume the loss came from at most this many operations. A bigger
# loss than that switches the hard exclusions off (nations are only ranked).
MAX_ASSUMED_OPS = 2

# Be lenient: a nation is only dropped for too few spies if it is clearly short.
SPIES_SLACK = 0.9
# The member may have bought spies between the last poll and the op.
DEFENDER_SPIES_TOLERANCE = 2

MAX_FINALISTS = 8

# The P&W API answers "You are being rate limited" now and then. Wait and retry that page a
# couple of times before giving up on the evidence (seconds to wait before each retry).
RATE_LIMIT_WAITS = (3, 8)

VERDICT_ORDER = {"fit": 0, "partial": 1, "unverified": 2}


# --- Nations Locutus has named as the attacker in earlier incidents -----------------------
# `known` maps a key to {"count": incidents it was named in, "name": str}. Keys are built with
# known_key_id / known_key_name so a nation is found by its id, or by name if the id was missing.

def known_key_id(nation_id) -> str:
    return f"id:{int(nation_id)}"


def known_key_name(name) -> str:
    return "name:" + " ".join(str(name or "").casefold().split())


def lookup_known(known, nation: dict) -> int:
    """How many earlier incidents Locutus named this nation in (0 if never)."""
    if not known:
        return 0
    keys = []
    try:
        keys.append(known_key_id(nation.get("id")))
    except (TypeError, ValueError):
        pass
    if nation.get("nation_name"):
        keys.append(known_key_name(nation.get("nation_name")))
    for key in keys:
        entry = known.get(key)
        if entry:
            return int(entry.get("count") or 0)
    return 0


def parse_last_active(value):
    if not value:
        return None

    try:
        value = str(value).strip()

        if value.endswith("Z"):
            value = value[:-1] + "+00:00"

        result = datetime.fromisoformat(value)

        if result.tzinfo is None:
            result = result.replace(tzinfo=timezone.utc)

        return result.astimezone(timezone.utc)

    except (TypeError, ValueError):
        return None


def format_activity_age(value):
    last_active = parse_last_active(value)

    if not last_active:
        return "Unknown activity time"

    seconds = max(
        0,
        int((datetime.now(timezone.utc) - last_active).total_seconds())
    )

    if seconds < 60:
        return f"{seconds}s ago"

    if seconds < 3600:
        return f"{seconds // 60}m ago"

    if seconds < 86400:
        return f"{seconds // 3600}h ago"

    return f"{seconds // 86400}d ago"


def attacker_score_bounds(defender_score: float) -> tuple[float, float]:
    """Lowest and highest attacker score that could spy on this defender."""
    low = defender_score / SPY_RANGE_MAX_MODIFIER
    high = defender_score / SPY_RANGE_MIN_MODIFIER
    return low * (1 - RANGE_PADDING), high * (1 + RANGE_PADDING)


def is_in_spy_range(attacker_score: float, defender_score: float) -> bool:
    return (
        attacker_score * SPY_RANGE_MIN_MODIFIER
        <= defender_score
        <= attacker_score * SPY_RANGE_MAX_MODIFIER
    )


# ---------------------------------------------------------------------------
# Spy kill maths (ported from Locutus SpyCount.java)
# ---------------------------------------------------------------------------

def _round_half_up(value: float) -> int:
    """Java's Math.round for positive numbers."""
    return int(math.floor(value + 0.5))


def spy_kill_cap(defender_spies: int, spy_sat: bool = False) -> int:
    """Most spies ONE successful spy-kill op can kill (Locutus getSpyKillCap)."""
    factor = SPY_SAT_FACTOR if spy_sat else 1.0
    return _round_half_up((defender_spies * KILL_CAP_FRACTION + KILL_CAP_BASE) * factor)


def min_attacker_spies(killed: int, defender_spies: int, spy_sat: bool = True) -> float:
    """Fewest spies an attacker needs to kill `killed` of a defender's `defender_spies`
    in one op (best-case roll). Locutus getSpiesUsedRange, lower end."""
    factor = SPY_SAT_FACTOR if spy_sat else 1.0
    return killed / (KILL_RATE_BEST * KILL_RATE * factor) + defender_spies * DEFENDER_SPY_WEIGHT


def ops_needed(spies_before: int, loss: int, spy_sat: bool, max_ops: int = 6):
    """Fewest ops (each at its maximum kill) that can remove `loss` of `spies_before`
    spies. None if even `max_ops` ops are not enough."""
    remaining = int(spies_before)
    total = 0
    for ops in range(1, max_ops + 1):
        kill = min(spy_kill_cap(remaining, spy_sat), remaining)
        if kill <= 0:
            return None
        total += kill
        remaining -= kill
        if total >= loss:
            return ops
    return None


def _flag(value):
    """True / False for a real boolean, None when the API did not say."""
    if isinstance(value, bool):
        return value
    return None


def _to_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass
class LossAnalysis:
    """What the size of one member's spy loss says about the attacker."""
    before: int
    after: int
    loss: int
    ops_sat: int | None        # fewest ops if the attacker has Spy Satellite
    ops_nosat: int | None      # fewest ops without it (lenient: assumes a few extra spies)
    multi_op: bool             # more than one op was needed even with Spy Satellite
    hard_filters: bool         # exclusions are allowed (loss fits in MAX_ASSUMED_OPS ops)
    needs_sat: bool            # without Spy Satellite it would take more than MAX_ASSUMED_OPS ops
    largest_op: int            # lower bound for the biggest single op

    def ops_for(self, spy_sat: bool):
        return self.ops_sat if spy_sat else self.ops_nosat

    def min_spies(self, spy_sat: bool = True) -> float:
        """Lenient minimum spy count for whoever did the biggest op."""
        # Smallest possible defender spy count at the time of that op.
        defender = max(0, self.after + self.largest_op)
        return min_attacker_spies(self.largest_op, defender, spy_sat)


def analyze_loss(spies_before: int, spies_after: int) -> LossAnalysis | None:
    """Work out what a spy loss says about the attacker. None if nothing was lost."""
    before = _to_int(spies_before)
    after = _to_int(spies_after)
    if before is None or after is None or before <= after or before <= 0:
        return None

    loss = before - after
    ops_sat = ops_needed(before, loss, True)
    ops_nosat = ops_needed(before + DEFENDER_SPIES_TOLERANCE, loss, False)
    multi_op = ops_sat is None or ops_sat > 1
    hard = ops_sat is not None and ops_sat <= MAX_ASSUMED_OPS
    needs_sat = hard and (ops_nosat is None or ops_nosat > MAX_ASSUMED_OPS)
    if multi_op:
        largest = int(math.ceil(loss / MAX_ASSUMED_OPS))
    else:
        largest = loss
    return LossAnalysis(
        before=before, after=after, loss=loss,
        ops_sat=ops_sat, ops_nosat=ops_nosat,
        multi_op=multi_op, hard_filters=hard, needs_sat=needs_sat,
        largest_op=largest,
    )


def assess_candidate(analysis: LossAnalysis, nation: dict) -> str:
    """Verdict for one nation:

    "no_sat"      excluded: the loss needs Spy Satellite and the nation has none
    "few_spies"   excluded: clearly too few spies to kill that many
    "fit"         could have done the whole loss on its own
    "partial"     could have done part of it (one of several attackers)
    "unverified"  the API did not give enough to check it
    """
    sat = _flag(nation.get("spy_satellite"))
    cia = _flag(nation.get("central_intelligence_agency"))
    spies = _to_int(nation.get("spies"))

    if analysis.hard_filters:
        if analysis.needs_sat and sat is False:
            return "no_sat"
        # Unknown Spy Satellite is treated as "has it": the most lenient reading.
        need = analysis.min_spies(sat is not False)
        if spies is not None and spies < int(need * SPIES_SLACK):
            return "few_spies"

    if sat is None or spies is None or cia is None:
        return "unverified"

    ops = analysis.ops_for(bool(sat))
    allowed = OPS_PER_DAY_WITH_CIA if cia else OPS_PER_DAY
    if ops is not None and ops <= allowed:
        return "fit"
    return "partial"


@dataclass
class SuspectReport:
    detected_at: datetime
    victim_id: int
    victim_score: float
    min_score: float
    max_score: float
    recent: list = field(default_factory=list)
    earlier: list = field(default_factory=list)
    older_count: int = 0
    in_range_total: int = 0
    excluded_same_alliance: int = 0
    excluded_treaty: int = 0
    no_activity_data: int = 0
    unreadable: int = 0
    treaty_alliance_ids: set = field(default_factory=set)
    treaty_alliances: dict = field(default_factory=dict)  # alliance id -> name
    treaty_lookup_failed: bool = False
    # --- evidence filter (empty / None when the caller gave no spy counts) ---
    analysis: LossAnalysis | None = None
    evidence_available: bool = False   # spy / project fields could be read for outside nations
    window_count: int = 0              # nations active inside OP_WINDOW_SECONDS
    excluded_no_sat: int = 0
    excluded_few_spies: int = 0
    unverified_count: int = 0
    finalists_total: int = 0           # nations that passed every check
    finalists: list = field(default_factory=list)  # best MAX_FINALISTS of them, best fit first
    known_on_list: int = 0             # finalists Locutus has named in earlier incidents


# One page of 500 nations. Same query shape as PWApiClient.get_nations_in_score_range,
# plus the three evidence fields.
_EVIDENCE_QUERY = """
query($min: Float, $max: Float, $page: Int) {
  nations(min_score: $min, max_score: $max, first: 500, page: $page, vmode: false) {
    data {
      id
      nation_name
      alliance_id
      alliance { name }
      last_active
      score
      spies
      spy_satellite
      central_intelligence_agency
    }
    paginatorInfo { currentPage lastPage hasMorePages total }
  }
}
"""


async def _query_with_retry(query, variables):
    """One page of the evidence query. A rate-limit answer is retried after a short wait."""
    attempt = 0
    while True:
        try:
            return await query(_EVIDENCE_QUERY, variables)
        except Exception as exc:
            if "rate limit" not in str(exc).lower() or attempt >= len(RATE_LIMIT_WAITS):
                raise
            wait = RATE_LIMIT_WAITS[attempt]
            attempt += 1
            log.warning("P&W rate limit on the evidence query; retry %d in %ss", attempt, wait)
            await asyncio.sleep(wait)


async def _fetch_evidence_nations(pw_client, min_score, max_score) -> list:
    """Every nation in range WITH spies / Spy Satellite / CIA. Raises if anything fails."""
    query = getattr(pw_client, "_query", None)
    if query is None:
        raise RuntimeError("client has no raw query method")

    all_nations = []
    page = 1
    seen_pages = set()
    while True:
        if page in seen_pages:
            raise RuntimeError(f"Nation pagination repeated page {page}.")
        seen_pages.add(page)

        data = await _query_with_retry(query, {"min": min_score, "max": max_score, "page": page})
        result = data.get("nations") or {}
        all_nations.extend(result.get("data") or [])
        pagination = result.get("paginatorInfo")
        if pagination is None:
            raise RuntimeError("API did not return paginatorInfo; search would be incomplete.")
        if not pagination.get("hasMorePages"):
            break
        next_page = pagination.get("currentPage", page) + 1
        if next_page <= page:
            raise RuntimeError("API returned invalid pagination information.")
        page = next_page
    return all_nations


async def find_spy_suspect_report(
    pw_client,
    victim,
    detected_at=None,
    extra_excluded=None,
    spies_before=None,
    spies_after=None,
    known_attackers=None,
):
    """
    Build a full, ranked report of nations that could have spied on `victim`.

    Rules:
    1. Search every non-vacation nation in the real spy range (0.4x-2.5x).
    2. Exclude the victim's own alliance and active treaty partners (the game
       blocks ops between them, so they cannot be the attacker).
    3. Rank by how recently each nation was active. Activity is a ranking signal,
       never an exclusion: nations are split into "recent" (15 min), "earlier"
       (15-60 min) and "older" (counted, not listed).
    4. Count every nation left out so nothing disappears silently.
    5. If `spies_before` and `spies_after` are given, also build `report.finalists`
       from the evidence (see module docstring). `known_attackers` (see lookup_known) puts
       nations that Locutus named in earlier incidents first.
    """
    detected_at = detected_at or datetime.now(timezone.utc)

    victim_id = victim.get("id")
    try:
        victim_score = float(victim.get("score") or 0)
        victim_alliance_id = int(victim.get("alliance_id"))
    except (TypeError, ValueError):
        raise ValueError("Victim score or alliance ID is invalid.")

    if victim_score <= 0:
        raise ValueError("Victim score is missing or invalid.")

    if not victim_id:
        raise ValueError("Victim nation ID is missing.")

    min_score, max_score = attacker_score_bounds(victim_score)

    report = SuspectReport(
        detected_at=detected_at,
        victim_id=int(victim_id),
        victim_score=victim_score,
        min_score=min_score,
        max_score=max_score,
    )

    # Victim's own alliance plus active treaty partners.
    excluded_alliances = {victim_alliance_id}

    try:
        treaties = await pw_client.get_alliance_treaties(victim_alliance_id)
    except Exception:
        # Be inclusive if the treaty lookup fails: more candidates, flagged in the report.
        treaties = []
        report.treaty_lookup_failed = True

    for treaty in treaties:
        turns_left = treaty.get("turns_left")

        try:
            active = (
                turns_left is not None
                and int(turns_left) > 0
            )
        except (TypeError, ValueError):
            active = False

        other_id = treaty.get("other_alliance_id")

        if active and other_id:
            excluded_alliances.add(int(other_id))
            report.treaty_alliance_ids.add(int(other_id))
            report.treaty_alliances[int(other_id)] = treaty.get("other_alliance_name")

    # Friendly alliances from the server's own ALLIES / EXTENSION coalitions
    # (alliance id -> name). The in-game treaty lookup can miss these.
    for friend_id, friend_name in (extra_excluded or {}).items():
        try:
            friend_id = int(friend_id)
        except (TypeError, ValueError):
            continue
        if friend_id == victim_alliance_id:
            continue
        excluded_alliances.add(friend_id)
        report.treaty_alliance_ids.add(friend_id)
        report.treaty_alliances.setdefault(friend_id, friend_name)

    analysis = analyze_loss(spies_before, spies_after) if (
        spies_before is not None and spies_after is not None
    ) else None

    # Must retrieve every pagination page.
    candidates = None
    if analysis is not None:
        try:
            candidates = await _fetch_evidence_nations(pw_client, min_score, max_score)
            report.evidence_available = True
        except Exception as exc:
            # Never lose the alert because the richer query failed: fall back to the
            # plain search. Nations then have no evidence and show as "unverified".
            log.warning("Evidence fields could not be read (%s); using the plain search", exc)
            candidates = None
    if candidates is None:
        candidates = await pw_client.get_nations_in_score_range(
            min_score,
            max_score
        )

    for candidate in candidates:
        try:
            candidate_id = candidate.get("id")

            if str(candidate_id) == str(victim_id):
                continue

            report.in_range_total += 1

            alliance_id = candidate.get("alliance_id")

            if alliance_id not in (None, ""):
                alliance_int = int(alliance_id)

                if alliance_int in excluded_alliances:
                    if alliance_int == victim_alliance_id:
                        report.excluded_same_alliance += 1
                    else:
                        report.excluded_treaty += 1
                    continue

            last_active = parse_last_active(candidate.get("last_active"))

            if not last_active:
                report.no_activity_data += 1
                continue

            # A negative age only means the game clock is slightly ahead of ours.
            age_seconds = max(
                0.0,
                (detected_at - last_active).total_seconds()
            )

            candidate["_last_active_dt"] = last_active
            candidate["_age_seconds"] = age_seconds

            if age_seconds <= RECENT_WINDOW_SECONDS:
                candidate["_tier"] = "recent"
                report.recent.append(candidate)
            elif age_seconds <= EARLIER_WINDOW_SECONDS:
                candidate["_tier"] = "earlier"
                report.earlier.append(candidate)
            else:
                report.older_count += 1

        except (TypeError, ValueError):
            report.unreadable += 1
            continue

    report.recent.sort(key=lambda n: n["_last_active_dt"], reverse=True)
    report.earlier.sort(key=lambda n: n["_last_active_dt"], reverse=True)

    if analysis is not None:
        _build_finalists(report, analysis, known_attackers)

    return report


def _build_finalists(report: SuspectReport, analysis: LossAnalysis, known_attackers=None) -> None:
    """Fill report.finalists: nations active right before the loss that pass the checks."""
    report.analysis = analysis

    kept = []
    for nation in report.recent + report.earlier:
        if nation.get("_age_seconds", 1e12) > OP_WINDOW_SECONDS:
            nation["_verdict"] = "stale"   # active too long ago to have done it
            continue
        report.window_count += 1
        verdict = assess_candidate(analysis, nation)
        nation["_verdict"] = verdict
        if verdict == "no_sat":
            report.excluded_no_sat += 1
        elif verdict == "few_spies":
            report.excluded_few_spies += 1
        else:
            if verdict == "unverified":
                report.unverified_count += 1
            nation["_known"] = lookup_known(known_attackers, nation)
            kept.append(nation)

    # Nations Locutus named before come first, then best fit, then most recently active.
    kept.sort(key=lambda n: (-n["_known"], VERDICT_ORDER[n["_verdict"]], n["_age_seconds"]))
    report.finalists_total = len(kept)
    report.finalists = kept[:MAX_FINALISTS]
    report.known_on_list = sum(1 for n in report.finalists if n["_known"])


async def find_possible_spy_suspects(pw_client, victim):
    """
    Backwards-compatible entry point (used by the Federal Sphere cog).

    Returns the "recent" tier: nations in the real spy range that were active within
    15 minutes of the alert, most recently active first.
    """
    report = await find_spy_suspect_report(pw_client, victim)
    return report.recent


def format_suspect_line(nation) -> str:
    name = str(nation.get("nation_name") or "Unknown")
    name = name.replace("[", "(").replace("]", ")")
    alliance = (nation.get("alliance") or {}).get("name") or "None"

    try:
        score = f"{float(nation.get('score') or 0):,.0f}"
    except (TypeError, ValueError):
        score = "?"

    return (
        f"[{name}](https://politicsandwar.com/nation/id={nation.get('id')}) "
        f"— *{alliance}* — {score} — {format_activity_age(nation.get('last_active'))}"
    )


_VERDICT_MARK = {"fit": "🔴", "partial": "🟠", "unverified": "⚪"}


def evidence_tags(nation) -> str:
    """Short evidence summary for one nation, e.g. 'SAT ✓ · CIA ✓ · 60 spies'."""
    def mark(value):
        flag = _flag(value)
        return "?" if flag is None else ("✓" if flag else "✗")

    spies = _to_int(nation.get("spies"))
    spies_text = f"{spies} spies" if spies is not None else "spies ?"
    return (
        f"SAT {mark(nation.get('spy_satellite'))} · "
        f"CIA {mark(nation.get('central_intelligence_agency'))} · {spies_text}"
    )


def format_finalist_line(nation) -> str:
    """A suspect line plus the evidence that put the nation on the shortlist."""
    known = int(nation.get("_known") or 0)
    mark = "🎯" if known else _VERDICT_MARK.get(nation.get("_verdict"), "⚪")
    tags = evidence_tags(nation)
    if known:
        tags += f" · named by Locutus in {known} earlier incident{'s' if known != 1 else ''}"
    return f"{mark} {format_suspect_line(nation)}\n    ↳ {tags}"


def chunk_lines(lines, max_chars: int = 3800):
    """Group lines into text blocks that each fit inside one embed description."""
    block = []
    size = 0

    for line in lines:
        line = line[:600]
        extra = len(line) + 1

        if block and size + extra > max_chars:
            yield "\n".join(block)
            block = []
            size = 0

        block.append(line)
        size += extra

    if block:
        yield "\n".join(block)
