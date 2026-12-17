"""No counter DMs when the member being attacked has been idle 48+ hours.

If a war is declared on one of our members who has not been active for 48 hours,
the channel alert still posts as usual, but the bot does NOT send counter-request
DMs (and posts no "Counter DMs Sent" notice) for that war. To change the limit
later, edit COUNTER_SKIP_DEFENDER_INACTIVE_HOURS in cogs/alerts.py.

Edits cogs/alerts.py only. Independent of the other counter patches.
Run from the repo root:   python apply_defender_idle.py
Checks every anchor first and changes nothing if one is missing; restores the
file if the result does not compile.
"""
import py_compile
import sys

ALERTS = "cogs/alerts.py"

HELPER_ANCHOR = "class Alerts(commands.Cog):\n"
HELPER_NEW = '''COUNTER_SKIP_DEFENDER_INACTIVE_HOURS = 48  # no counter DMs if the defender has been idle this long


def is_inactive_hours(last_active_iso: str | None, hours: float) -> bool:
    """True if the nation has been idle for `hours` or more. Missing or unreadable
    data counts as active, so a counter request is never skipped by mistake."""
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

GATE_OLD = (
    '            if config.get("auto_counter_enabled", True) and not is_counter:\n'
    "                await self._dispatch_counter_requests(guild_id, config, war)\n"
)
GATE_NEW = '''            if config.get("auto_counter_enabled", True) and not is_counter:
                defender_last_active = (war.get("defender") or {}).get("last_active")
                if is_inactive_hours(defender_last_active, COUNTER_SKIP_DEFENDER_INACTIVE_HOURS):
                    # Nobody is around to defend: asking members to counter is pointless.
                    print(
                        f"[alerts] war {war_id}: defender idle "
                        f"{COUNTER_SKIP_DEFENDER_INACTIVE_HOURS}h+, counter DMs skipped"
                    )
                else:
                    await self._dispatch_counter_requests(guild_id, config, war)
'''

EDITS = [(HELPER_ANCHOR, HELPER_NEW + HELPER_ANCHOR), (GATE_OLD, GATE_NEW)]


def main():
    with open(ALERTS, encoding="utf-8") as f:
        text = f.read()
    if "COUNTER_SKIP_DEFENDER_INACTIVE_HOURS" in text:
        print("alerts.py: already patched, skipping")
        return
    problems = [
        f"expected exactly one of (found {text.count(old)}):\n{old}"
        for old, _ in EDITS if text.count(old) != 1
    ]
    if problems:
        print("STOP, nothing was changed. In cogs/alerts.py:")
        print("\n".join(problems))
        print("Is the earlier counter patch (counter-attack / retractcounter) applied?")
        sys.exit(1)
    new_text = text
    for old, new in EDITS:
        new_text = new_text.replace(old, new, 1)
    with open(ALERTS, "w", encoding="utf-8") as f:
        f.write(new_text)
    try:
        py_compile.compile(ALERTS, doraise=True)
    except py_compile.PyCompileError as e:
        with open(ALERTS, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"FAILED: result did not compile, original restored.\n{e}")
        sys.exit(1)
    print("alerts.py: no counter DMs when the attacked member has been idle 48+ hours")
    print("Done. Review with: git diff --stat")


if __name__ == "__main__":
    main()
