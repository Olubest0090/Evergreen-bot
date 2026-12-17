"""Fix: the spy-loss suspect list still showed allies.

Spy reports only excluded in-game treaties that are active right now. This makes
them also skip every alliance in the server's ALLIES and EXTENSION coalitions, and
names them all in the alert's summary.

Run from the repo root:   python apply_spy_allies_fix.py
Needs utils/spy_friends.py (in the same ZIP) copied into utils/ first.
Edits utils/spy_suspects.py and utils/spy_alerts.py. Checks every anchor in both
files first and changes nothing if one is missing; restores both if the result
does not compile.
"""
import os
import py_compile
import sys

SUSPECTS = "utils/spy_suspects.py"
ALERTS = "utils/spy_alerts.py"
FRIENDS = "utils/spy_friends.py"

SUSPECTS_EDITS = [
    (
        "async def find_spy_suspect_report(pw_client, victim, detected_at=None):\n",
        "async def find_spy_suspect_report(pw_client, victim, detected_at=None, extra_excluded=None):\n",
    ),
    (
        "    # Must retrieve every pagination page.\n",
        '''    # Friendly alliances from the server's own ALLIES / EXTENSION coalitions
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

    # Must retrieve every pagination page.
''',
    ),
]

ALERTS_EDITS = [
    (
        "from utils.spy_incidents_db import save_spy_incident\n",
        "from utils.spy_incidents_db import save_spy_incident\nfrom utils.spy_friends import fetch_friendly_alliances\n",
    ),
    (
        '''    try:
        report = await find_spy_suspect_report(
            cog.bot.pw_client,
            member,
            detected_at,
        )
''',
        '''    try:
        # The server's own ALLIES / EXTENSION lists can name friendly alliances
        # that the in-game treaty lookup does not return.
        try:
            friends = await fetch_friendly_alliances(guild_id)
        except Exception as exc:
            friends = {}
            log.warning("Could not load allies coalition for spy report: %s", exc)
        report = await find_spy_suspect_report(
            cog.bot.pw_client,
            member,
            detected_at,
            extra_excluded=friends,
        )
''',
    ),
    (
        '        excluded.append(f"{report.excluded_treaty} treaty partners")\n',
        '        excluded.append(f"{report.excluded_treaty} treaty partners & allies")\n',
    ),
    (
        '        lines.append(f"**Treaty partners excluded:** {shown}")\n',
        '        lines.append(f"**Treaty partners & allies excluded:** {shown}")\n',
    ),
]


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def main():
    if not os.path.exists(FRIENDS):
        print(f"STOP: {FRIENDS} is missing. Copy it from the ZIP first.")
        sys.exit(1)
    s_text, a_text = read(SUSPECTS), read(ALERTS)
    if "extra_excluded" in s_text and "fetch_friendly_alliances" in a_text:
        print("spy files: fix already applied, skipping")
        return
    problems = []
    for text, edits, path in ((s_text, SUSPECTS_EDITS, SUSPECTS), (a_text, ALERTS_EDITS, ALERTS)):
        for old, _ in edits:
            if text.count(old) != 1:
                problems.append(f"{path}: expected exactly one of (found {text.count(old)}):\n{old}")
    if problems:
        print("STOP, nothing was changed:")
        print("\n".join(problems))
        sys.exit(1)

    new_s, new_a = s_text, a_text
    for old, new in SUSPECTS_EDITS:
        new_s = new_s.replace(old, new, 1)
    for old, new in ALERTS_EDITS:
        new_a = new_a.replace(old, new, 1)
    for path, text in ((SUSPECTS, new_s), (ALERTS, new_a)):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    try:
        py_compile.compile(SUSPECTS, doraise=True)
        py_compile.compile(ALERTS, doraise=True)
        py_compile.compile(FRIENDS, doraise=True)
    except py_compile.PyCompileError as e:
        for path, text in ((SUSPECTS, s_text), (ALERTS, a_text)):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        print(f"FAILED: result did not compile, both files restored.\n{e}")
        sys.exit(1)
    print("spy_suspects.py + spy_alerts.py: allies and extension alliances are now excluded and named")
    print("Done. Review with: git diff --stat")


if __name__ == "__main__":
    main()
