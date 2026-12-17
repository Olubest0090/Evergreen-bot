"""Counter list: only members active within the last 48 hours.

A member idle for 48 hours or more is never listed or DMed as a counter (before:
7 days). list_candidates() in cogs/counter.py feeds both the automatic counter DMs
and /counter nation, so both follow the new rule. To change the limit later, edit
COUNTER_MAX_INACTIVE_HOURS in cogs/counter.py.

Also updates the wording that said "7 days" (the module note in counter.py and the
MA "No Qualifying Counters" notice in cogs/alerts.py).

Run from the repo root:   python apply_counter_48h.py
Checks every required anchor in both files first and changes nothing if one is
missing; restores both files if the result does not compile.
"""
import py_compile
import sys

COUNTER = "cogs/counter.py"
ALERTS = "cogs/alerts.py"

HELPER_ANCHOR = "def military_total(nation: dict) -> float:\n"
HELPER_NEW = '''COUNTER_MAX_INACTIVE_HOURS = 48  # members idle this long or more are never asked to counter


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

DOC_OLD = "and active within 7 days. Shown for"
DOC_NEW = "and active within 48 hours. Shown for"

NOTICE_OLD = '                "7 days. MA needs to find a counter manually.",\n'
NOTICE_NEW = '                "48 hours. MA needs to find a counter manually.",\n'

COUNTER_EDITS = [(HELPER_ANCHOR, HELPER_NEW + HELPER_ANCHOR), (CHECK_OLD, CHECK_NEW), (DOC_OLD, DOC_NEW)]


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def main():
    c_text, a_text = read(COUNTER), read(ALERTS)
    if "COUNTER_MAX_INACTIVE_HOURS" in c_text:
        print("counter.py: already patched, skipping")
        return
    problems = [
        f"cogs/counter.py: expected exactly one of (found {c_text.count(old)}):\n{old}"
        for old, _ in COUNTER_EDITS if c_text.count(old) != 1
    ]
    if problems:
        print("STOP, nothing was changed:")
        print("\n".join(problems))
        sys.exit(1)

    new_c = c_text
    for old, new in COUNTER_EDITS:
        new_c = new_c.replace(old, new, 1)
    new_a = a_text
    notice_updated = a_text.count(NOTICE_OLD) == 1
    if notice_updated:
        new_a = a_text.replace(NOTICE_OLD, NOTICE_NEW, 1)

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

    print("counter.py: counters must now be active within the last 48 hours")
    if not notice_updated:
        print("NOTE: the '7 days' wording in the MA notice (cogs/alerts.py) was not found, so it was left as is.")
    print("Done. Review with: git diff --stat")


if __name__ == "__main__":
    main()
