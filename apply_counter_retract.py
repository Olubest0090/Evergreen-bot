"""Fix: no counter-request DMs for counter-attack wars + a correction command.

Edits cogs/alerts.py only (needs utils/counter_dm_db.py from the ZIP in utils/):
  1. Counter-attack defensive wars no longer trigger counter DMs.
  2. Every counter DM that is sent is logged (table counter_dm_log).
  3. New admin command /alerts retractcounter war_id [nations]: DMs the members
     who were asked, telling them not to declare and to request peace at once
     if they already did.

Run from the repo root:   python apply_counter_retract.py
Checks every anchor first and changes nothing if one is missing; restores the
file if the result does not compile.
"""
import os
import py_compile
import sys

ALERTS = "cogs/alerts.py"
DB = "utils/counter_dm_db.py"

IMPORT_OLD = "from utils import database, embeds\n"
IMPORT_NEW = "from utils import counter_dm_db, database, embeds\n"

GATE_OLD = (
    '            if config.get("auto_counter_enabled", True):\n'
    "                await self._dispatch_counter_requests(guild_id, config, war)\n"
)
GATE_NEW = (
    "            # A counter-attack is already being fought by one of our members, so\n"
    "            # asking more members to counter it would be an error: no DMs.\n"
    '            if config.get("auto_counter_enabled", True) and not is_counter:\n'
    "                await self._dispatch_counter_requests(guild_id, config, war)\n"
)

LOG_OLD = "            reached.append((m, discord_id))\n"
LOG_NEW = '''            reached.append((m, discord_id))
            try:
                await counter_dm_db.log_sent(guild_id, war["id"], m["id"], name, discord_id)
            except Exception as e:
                print(f"[alerts] could not log counter DM for war {war['id']}: {e}")
'''

CMD_ANCHOR = '    @alerts_group.command(name="list", description="Show current alert configuration")\n'
CMD_NEW = '''    @alerts_group.command(
        name="retractcounter",
        description="Counter request was an error: tell members not to declare, or make peace if they did",
    )
    @app_commands.describe(
        war_id="The war the counter request was for (the number after war= in the war link)",
        nations="Optional: nation names to notify, separated by commas (for DMs the bot did not log)",
    )
    async def retract_counter(
        self,
        interaction: discord.Interaction,
        war_id: int,
        nations: str | None = None,
    ):
        await interaction.response.defer()
        guild_id = interaction.guild_id
        recipients: dict = {}  # discord id -> (nation name, log row id or None)
        problems: list = []

        try:
            for row in await counter_dm_db.list_unretracted(guild_id, war_id):
                recipients[int(row["discord_id"])] = (
                    row.get("nation_name") or f"Nation {row.get('nation_id')}",
                    row.get("id"),
                )
        except Exception as e:
            problems.append(f"Could not read the DM log ({str(e)[:80]})")

        for raw in (nations or "").split(","):
            name = raw.strip()
            if not name:
                continue
            try:
                nation = await self.bot.pw_client.get_nation_by_name(name)
            except Exception:
                nation = None
            if not nation:
                problems.append(f"{name} (nation not found)")
                continue
            discord_id = await database.get_discord_id_for_nation(nation["id"])
            if not discord_id:
                problems.append(f"{nation.get('nation_name', name)} (no linked Discord)")
                continue
            recipients.setdefault(int(discord_id), (nation.get("nation_name", name), None))

        if not recipients:
            text = f"No counter DMs are logged for war `{war_id}`. Add names with the `nations` option."
            if problems:
                text += "\\n\\n**Problems:**\\n" + "\\n".join(f"- {p}" for p in problems)
            await interaction.followup.send(embed=embeds.error("Nobody To Notify", text))
            return

        war = None
        try:
            war = await self.bot.pw_client.get_war(war_id)
        except Exception:
            pass
        attacker = (war or {}).get("attacker") or {}
        defender = (war or {}).get("defender") or {}
        att_name = attacker.get("nation_name")
        war_link = f"https://politicsandwar.com/nation/war/timeline/war={war_id}"
        if att_name:
            att_link = f"https://politicsandwar.com/nation/id={attacker.get('id')}"
            about = (
                f"The counter request I sent you for **{defender.get('nation_name', 'a member')}** vs "
                f"[{att_name}]({att_link}) was **sent in error**. That war is a counter-attack and one "
                f"of our members is already fighting {att_name}."
            )
        else:
            about = (
                "The counter request I sent you was **sent in error**. That war is a counter-attack "
                "and one of our members is already fighting the attacker."
            )
        description = (
            f"{about}\\n\\n"
            "**Do not declare on them.**\\n"
            "**If you have already declared, request peace immediately.**\\n\\n"
            f"War link: [Click here]({war_link})"
        )

        sent, failed, done_rows = [], [], []
        for discord_id, (nation_name, row_id) in recipients.items():
            try:
                user = self.bot.get_user(discord_id) or await self.bot.fetch_user(discord_id)
                await user.send(embed=embeds.error("⛔ Counter Request Cancelled", description))
            except (discord.Forbidden, discord.HTTPException):
                failed.append(f"{nation_name} (<@{discord_id}>) — DMs closed or user not found")
                continue
            sent.append(f"✅ {nation_name} (<@{discord_id}>) — correction DM sent")
            if row_id:
                done_rows.append(row_id)

        if done_rows:
            try:
                await counter_dm_db.mark_retracted(done_rows)
            except Exception as e:
                print(f"[alerts] could not mark counter DMs retracted for war {war_id}: {e}")

        body = f"War `{war_id}`: **{len(sent)}** member(s) told to stand down.\\n\\n" + "\\n".join(sent)
        if failed:
            body += "\\n\\n**Could not reach:**\\n" + "\\n".join(f"- {f}" for f in failed)
        if problems:
            body += "\\n\\n**Problems:**\\n" + "\\n".join(f"- {p}" for p in problems)
        make = embeds.warning if (failed or problems) else embeds.success
        await interaction.followup.send(embed=make("Counter Request Cancelled", body))

'''

EDITS = [(IMPORT_OLD, IMPORT_NEW), (GATE_OLD, GATE_NEW), (LOG_OLD, LOG_NEW), (CMD_ANCHOR, CMD_NEW + CMD_ANCHOR)]


def main():
    if not os.path.exists(DB):
        print(f"STOP: {DB} is missing. Copy it from the ZIP first.")
        sys.exit(1)
    with open(ALERTS, encoding="utf-8") as f:
        text = f.read()
    if "retract_counter" in text:
        print("alerts.py: already patched, skipping")
        return
    problems = [
        f"expected exactly one of (found {text.count(old)}):\n{old}"
        for old, _ in EDITS if text.count(old) != 1
    ]
    if problems:
        print("STOP, nothing was changed. In cogs/alerts.py:")
        print("\n".join(problems))
        sys.exit(1)
    new_text = text
    for old, new in EDITS:
        new_text = new_text.replace(old, new, 1)
    with open(ALERTS, "w", encoding="utf-8") as f:
        f.write(new_text)
    try:
        py_compile.compile(ALERTS, doraise=True)
        py_compile.compile(DB, doraise=True)
    except py_compile.PyCompileError as e:
        with open(ALERTS, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"FAILED: result did not compile, original restored.\n{e}")
        sys.exit(1)
    print("alerts.py: counter-attacks skip DMs, DMs are logged, /alerts retractcounter added")
    print("Done. Review with: git diff --stat")


if __name__ == "__main__":
    main()
