"""/alerts autocounter now has an `inactivity` option (hours).

    /alerts autocounter enabled:True inactivity:48

If a war is declared on one of our members who has been idle for that many hours
or more, the channel alert still posts but NO counter DMs go out. Any whole number
of hours works; 0 means never skip. Not set = 48 (the default). The value is saved
per server (column alerts_config.auto_counter_inactive_hours) and shown in
/alerts list. Replaces the fixed 48 hours from the earlier defender-idle patch.

Works whether or not that earlier patch was applied.
Edits cogs/alerts.py only. Run from the repo root:   python apply_autocounter_inactivity.py
Checks every anchor first and changes nothing if one is missing; restores the file
if the result does not compile.
"""
import py_compile
import sys

ALERTS = "cogs/alerts.py"

CLASS_ANCHOR = "class Alerts(commands.Cog):\n"

HELPERS_FULL = '''COUNTER_SKIP_DEFENDER_INACTIVE_HOURS = 48  # default; /alerts autocounter inactivity changes it per server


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
HELPER_COUNTER_IDLE = '''def counter_idle_hours(config: dict) -> int:
    """Hours of idleness after which an attacked member gets no counter DMs
    (0 = never skip). Falls back to the default when the server has not set one."""
    hours = config.get("auto_counter_inactive_hours")
    return COUNTER_SKIP_DEFENDER_INACTIVE_HOURS if hours is None else int(hours)


'''

OLD_CONST_LINE = "COUNTER_SKIP_DEFENDER_INACTIVE_HOURS = 48  # no counter DMs if the defender has been idle this long\n"
NEW_CONST_LINE = "COUNTER_SKIP_DEFENDER_INACTIVE_HOURS = 48  # default; /alerts autocounter inactivity changes it per server\n"

GATE_V6 = (
    '            if config.get("auto_counter_enabled", True) and not is_counter:\n'
    "                await self._dispatch_counter_requests(guild_id, config, war)\n"
)
GATE_V10 = '''            if config.get("auto_counter_enabled", True) and not is_counter:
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
GATE_NEW = '''            if config.get("auto_counter_enabled", True) and not is_counter:
                limit_hours = counter_idle_hours(config)
                defender_last_active = (war.get("defender") or {}).get("last_active")
                if limit_hours and is_inactive_hours(defender_last_active, limit_hours):
                    # Nobody is around to defend: asking members to counter is pointless.
                    print(
                        f"[alerts] war {war_id}: defender idle "
                        f"{limit_hours}h+, counter DMs skipped"
                    )
                else:
                    await self._dispatch_counter_requests(guild_id, config, war)
'''

CMD_OLD = '''    @alerts_group.command(name="autocounter", description="Toggle automatic counter-request DMs on defensive wars")
    @app_commands.describe(enabled="True = send counter DMs, False = disable them")
    async def autocounter(self, interaction: discord.Interaction, enabled: bool):
        await database._upsert_alerts_config(interaction.guild_id, auto_counter_enabled=enabled)
        status = "enabled" if enabled else "disabled"
        await interaction.response.send_message(
            embed=embeds.success(
                "Auto-Counter Updated",
                f"Automatic counter-request DMs are now **{status}**.",
            )
        )
'''
CMD_NEW = '''    @alerts_group.command(name="autocounter", description="Counter-request DMs on defensive wars: on/off and idle limit")
    @app_commands.describe(
        enabled="True = send counter DMs, False = disable them",
        inactivity="Hours: no counter DMs if the attacked member has been idle this long (0 = never skip)",
    )
    async def autocounter(self, interaction: discord.Interaction, enabled: bool, inactivity: int | None = None):
        if inactivity is not None and not 0 <= inactivity <= 720:
            await interaction.response.send_message(
                embed=embeds.error("Invalid Inactivity", "Use a whole number of hours from 0 to 720 (0 = never skip)."),
                ephemeral=True,
            )
            return
        fields = {"auto_counter_enabled": enabled}
        if inactivity is not None:
            fields["auto_counter_inactive_hours"] = inactivity
        await database._upsert_alerts_config(interaction.guild_id, **fields)
        config = await database.get_alerts_config(interaction.guild_id) or {}
        hours = counter_idle_hours(config)
        status = "enabled" if enabled else "disabled"
        text = f"Automatic counter-request DMs are now **{status}**."
        if enabled:
            if hours:
                text += f"\\nNo DMs when the attacked member has been idle **{hours} hours** or more."
            else:
                text += "\\nIdle members are **not** skipped (limit off)."
        await interaction.response.send_message(embed=embeds.success("Auto-Counter Updated", text))
'''

LIST_OLD = "            f\"**Auto-Counter DMs:** {'ON' if config.get('auto_counter_enabled', True) else 'OFF'}\",\n"
LIST_NEW = '''            f"**Auto-Counter DMs:** {'ON' if config.get('auto_counter_enabled', True) else 'OFF'}"
            f" · skip attacked members idle: "
            f"{str(counter_idle_hours(config)) + 'h+' if counter_idle_hours(config) else 'never'}",
'''


def read():
    with open(ALERTS, encoding="utf-8") as f:
        return f.read()


def build_edits(text):
    """Return (edits, problems). Handles both the plain and the defender-idle-patched file."""
    edits, problems = [], []
    has_v10 = "COUNTER_SKIP_DEFENDER_INACTIVE_HOURS" in text
    if has_v10:
        edits.append((OLD_CONST_LINE, NEW_CONST_LINE))
        edits.append((CLASS_ANCHOR, HELPER_COUNTER_IDLE + CLASS_ANCHOR))
        edits.append((GATE_V10, GATE_NEW))
    else:
        edits.append((CLASS_ANCHOR, HELPERS_FULL + HELPER_COUNTER_IDLE + CLASS_ANCHOR))
        edits.append((GATE_V6, GATE_NEW))
    edits += [(CMD_OLD, CMD_NEW), (LIST_OLD, LIST_NEW)]
    for old, _ in edits:
        if text.count(old) != 1:
            problems.append(f"expected exactly one of (found {text.count(old)}):\n{old}")
    return edits, problems


def main():
    text = read()
    if "counter_idle_hours" in text:
        print("alerts.py: already patched, skipping")
        return
    edits, problems = build_edits(text)
    if problems:
        print("STOP, nothing was changed. In cogs/alerts.py:")
        print("\n".join(problems))
        sys.exit(1)
    new_text = text
    for old, new in edits:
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
    print("alerts.py: /alerts autocounter now takes an `inactivity` option (hours)")
    print("Done. Review with: git diff --stat")


if __name__ == "__main__":
    main()
