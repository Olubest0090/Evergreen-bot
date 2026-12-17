"""Applicants are never asked to counter.

Edits cogs/counter.py only: list_candidates() (used by BOTH the automatic counter
DMs and /counter nation) now skips nations whose alliance position is APPLICANT.
Checks its anchor first and changes nothing if it is missing; restores the file
if the result does not compile.

Run from the repo root:   python apply_no_applicants.py
"""
import py_compile
import sys

COUNTER = "cogs/counter.py"

OLD = '''    are sorted by strength instead so the viewer judges for themself."""
    if not in_range(candidate, enemy):
'''
NEW = '''    are sorted by strength instead so the viewer judges for themself."""
    # Applicants are not full members yet: never list them or ask them to counter.
    if str(candidate.get("alliance_position") or "").upper() == "APPLICANT":
        return False
    if not in_range(candidate, enemy):
'''


def main():
    with open(COUNTER, encoding="utf-8") as f:
        text = f.read()
    if 'upper() == "APPLICANT"' in text:
        print("counter.py: already patched, skipping")
        return
    if text.count(OLD) != 1:
        print(f"STOP, nothing was changed. Expected exactly one match in {COUNTER} (found {text.count(OLD)}):\n{OLD}")
        sys.exit(1)
    with open(COUNTER, "w", encoding="utf-8") as f:
        f.write(text.replace(OLD, NEW, 1))
    try:
        py_compile.compile(COUNTER, doraise=True)
    except py_compile.PyCompileError as e:
        with open(COUNTER, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"FAILED: result did not compile, original restored.\n{e}")
        sys.exit(1)
    print("counter.py: applicants are now excluded from the counter list")
    print("Done. Review with: git diff cogs/counter.py")


if __name__ == "__main__":
    main()
