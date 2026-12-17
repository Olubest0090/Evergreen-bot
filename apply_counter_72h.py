"""Counters must be active within the last 72 hours.

A member idle for 72 hours or more is never listed or DMed as a counter (originally
7 days; the earlier zip made it 48 hours). list_candidates() in cogs/counter.py feeds
both the automatic counter DMs and /counter nation. The limit lives in ONE place:
COUNTER_MAX_INACTIVE_HOURS in cogs/counter.py. The MA "No Qualifying Counters" notice
in cogs/alerts.py now reads that value, so the number in the message can't go stale.

Works whether or not the 48-hour zip (evergreen_counter_48h_v9) was applied first.
Run from the repo root:   python apply_counter_72h.py
Checks every required anchor first and changes nothing if one is missing; restores
both files if the result does not compile.
"""
import py_compile
import sys

COUNTER = "cogs/counter.py"
ALERTS = "cogs/alerts.py"
HOURS = 72

CONST_LINE_NEW = f"COUNTER_MAX_INACTIVE_HOURS = {HOURS}  # members idle this long or more are never asked to counter\n"
CONST_LINE_48 = "COUNTER_MAX_INACTIVE_HOURS = 48  # members idle this long or more are never asked to counter\n"

HELPER_ANCHOR = "def military_total(nation: dict) -> float:\n"
HELPER_NEW = CONST_LINE_NEW + '''

def is_inactive_hours(last_active_iso: str | None, hours: float) -> bool:
    """True if the nation has been idle for `hours` or more. Unknown activity = not inactive."""
    if not last_active_iso:
        return False
    try:
        last = datetime.fromisoformat(last_active_iso.replace("Z", "+00:00"))
        if last.tzinfo is None:
            last = last.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - last).total_seconds() >= hours * 3600
    except Exception:
        return False


'''
CHECK_OLD = '    if is_inactive(candidate.get("last_active")):\n        return False\n    return True\n'
CHECK_NEW = (
    '    if is_inactive_hours(candidate.get("last_active"), COUNTER_MAX_INACTIVE_HOURS):\n'
    "        return False\n"
    "    return True\n"
)
DOC_FROM = ("and active within 7 days. Shown for", "and active within 48 hours. Shown for")
DOC_TO = f"and active within {HOURS} hours. Shown for"

IMPORT_OLD = "from cogs.counter import qualifies, military_total, rank_counter_candidates\n"
IMPORT_NEW = "from cogs.counter import COUNTER_MAX_INACTIVE_HOURS, qualifies, military_total, rank_counter_candidates\n"
NOTICE_FROM = (
    '                "7 days. MA needs to find a counter manually.",\n',
    '                "48 hours. MA needs to find a counter manually.",\n',
)
NOTICE_TO = '                f"{COUNTER_MAX_INACTIVE_HOURS} hours. MA needs to find a counter manually.",\n'


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def one_of(text, options):
    """The single option present exactly once in text, else None."""
    hits = [o for o in options if text.count(o) == 1]
    return hits[0] if len(hits) == 1 else None


def main():
    c_text, a_text = read(COUNTER), read(ALERTS)
    if f"COUNTER_MAX_INACTIVE_HOURS = {HOURS} " in c_text:
        print(f"counter.py: already at {HOURS} hours, skipping")
        return

    problems, c_edits = [], []
    if "COUNTER_MAX_INACTIVE_HOURS" in c_text:                 # the 48-hour zip was applied
        c_edits.append((CONST_LINE_48, CONST_LINE_NEW))
    else:                                                       # plain file: add the whole rule
        c_edits += [(HELPER_ANCHOR, HELPER_NEW + HELPER_ANCHOR), (CHECK_OLD, CHECK_NEW)]
    doc_old = one_of(c_text, DOC_FROM)
    if doc_old is None:
        problems.append(f"cogs/counter.py: could not find the header line (expected one of {DOC_FROM})")
    else:
        c_edits.append((doc_old, DOC_TO))
    for old, _ in c_edits:
        if c_text.count(old) != 1:
            problems.append(f"cogs/counter.py: expected exactly one of (found {c_text.count(old)}):\n{old}")
    if problems:
        print("STOP, nothing was changed:")
        print("\n".join(problems))
        sys.exit(1)

    new_c = c_text
    for old, new in c_edits:
        new_c = new_c.replace(old, new, 1)

    new_a, notice_old = a_text, one_of(a_text, NOTICE_FROM)
    notice_ok = notice_old is not None and a_text.count(IMPORT_OLD) == 1
    if notice_ok:
        new_a = a_text.replace(IMPORT_OLD, IMPORT_NEW, 1).replace(notice_old, NOTICE_TO, 1)

    for path, text in ((COUNTER, new_c), (ALERTS, new_a)):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    try:
        py_compile.compile(COUNTER, doraise=True)
        py_compile.compile(ALERTS, doraise=True)
    except py_compile.PyCompileError as e:
        for path, text in ((COUNTER, c_text), (ALERTS, a_text)):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        print(f"FAILED: result did not compile, both files restored.\n{e}")
        sys.exit(1)

    print(f"counter.py: counters must now be active within the last {HOURS} hours")
    if not notice_ok:
        print("NOTE: the MA 'No Qualifying Counters' wording in cogs/alerts.py was not found, so it was left as is.")
    print("Done. Review with: git diff --stat")


if __name__ == "__main__":
    main()
