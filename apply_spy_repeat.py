"""Spy alerts: add a "Repeat suspects" message.

After each spy alert, a second message lists nations that were active before the
alert AND also appeared in that same member's earlier spy reports (up to the last
2). Sent as a separate message so it can never break the alert itself.

Edits utils/spy_alerts.py only (needs utils/spy_history.py from the ZIP in utils/).
Run from the repo root:   python apply_spy_repeat.py
Checks every anchor first and changes nothing if one is missing; restores the file
if the result does not compile.
"""
import os
import py_compile
import sys

ALERTS = "utils/spy_alerts.py"
HISTORY = "utils/spy_history.py"

IMPORT_OLD = "from utils.spy_incidents_db import save_spy_incident\n"
IMPORT_NEW = (
    "from utils.spy_incidents_db import save_spy_incident\n"
    "from utils.spy_history import (\n"
    "    MAX_LINES,\n"
    "    fetch_previous_incidents,\n"
    "    find_repeat_suspects,\n"
    ")\n"
)

FUNC_ANCHOR = "async def handle_espionage_check(cog, guild_id, config, member, our_alliance_id):\n"
FUNC_NEW = '''def _repeat_lines(items) -> str:
    lines = [format_suspect_line(n) for n in items[:MAX_LINES]]
    if len(items) > MAX_LINES:
        lines.append(f"… and {len(items) - MAX_LINES} more")
    return "\\n".join(lines)


def _repeat_embed(victim_name: str, repeat: dict):
    """Nations from this alert that also appeared in the member's earlier reports."""
    n = repeat["compared"]
    if n == 0:
        return embeds.info(
            "🔁 Repeat suspects",
            f"No earlier spy reports for **{victim_name}** to compare with yet.",
        )
    scope = "last report" if n == 1 else f"last {n} reports"
    both = "the earlier report" if n == 1 else "both earlier reports"
    parts = []
    if repeat["all"]:
        parts.append(
            f"**In this alert and {both}** ({len(repeat['all'])}):\\n"
            + _repeat_lines(repeat["all"])
        )
    if repeat["some"]:
        some = [nation for nation, _ in repeat["some"]]
        parts.append(
            f"**In this alert and one earlier report** ({len(some)}):\\n" + _repeat_lines(some)
        )
    if not parts:
        return embeds.info(
            "🔁 Repeat suspects",
            f"No nation active before this alert also appeared in **{victim_name}**'s {scope}.",
        )
    intro = (
        f"Nations active within 15 min before this alert that also appeared in "
        f"**{victim_name}**'s {scope}. A repeat is a lead, not proof."
    )
    return embeds.info("🔁 Repeat suspects", (intro + "\\n\\n" + "\\n\\n".join(parts))[:4000])


'''

HOOK_ANCHOR = "    # Incident snapshot: best effort, never blocks the alert.\n"
HOOK_NEW = '''    # Repeat suspects: separate message, best effort, never blocks the alert.
    # Runs before the snapshot below, so "earlier reports" never include this one.
    try:
        previous = await fetch_previous_incidents(guild_id, nation_id)
        await channel.send(embed=_repeat_embed(name, find_repeat_suspects(report, previous)))
    except Exception as exc:
        log.warning("Repeat-suspect message failed for nation %s: %s", nation_id, exc)

'''

EDITS = [
    (IMPORT_OLD, IMPORT_NEW),
    (FUNC_ANCHOR, FUNC_NEW + FUNC_ANCHOR),
    (HOOK_ANCHOR, HOOK_NEW + HOOK_ANCHOR),
]


def main():
    if not os.path.exists(HISTORY):
        print(f"STOP: {HISTORY} is missing. Copy it from the ZIP first.")
        sys.exit(1)
    with open(ALERTS, encoding="utf-8") as f:
        text = f.read()
    if "_repeat_embed" in text:
        print("spy_alerts.py: already patched, skipping")
        return
    problems = [
        f"expected exactly one of (found {text.count(old)}):\n{old}"
        for old, _ in EDITS if text.count(old) != 1
    ]
    if problems:
        print("STOP, nothing was changed. In utils/spy_alerts.py:")
        print("\n".join(problems))
        sys.exit(1)
    new_text = text
    for old, new in EDITS:
        new_text = new_text.replace(old, new, 1)
    with open(ALERTS, "w", encoding="utf-8") as f:
        f.write(new_text)
    try:
        py_compile.compile(ALERTS, doraise=True)
        py_compile.compile(HISTORY, doraise=True)
    except py_compile.PyCompileError as e:
        with open(ALERTS, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"FAILED: result did not compile, original restored.\n{e}")
        sys.exit(1)
    print("spy_alerts.py: 'Repeat suspects' message added after each spy alert")
    print("Done. Review with: git diff --stat")


if __name__ == "__main__":
    main()
