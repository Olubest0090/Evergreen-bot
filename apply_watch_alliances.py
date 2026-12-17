"""Watch extra alliances (offshore, extension, training) for war + espionage alerts.

    /alerts addalliance alliance_id:<id>      start watching it
    /alerts removealliance alliance_id:<id>   stop watching it
    /alerts list                              shows the watched alliances

Their members' wars and spy losses then alert in the same channels as the main
alliance, and their members count as part of "our" members (counter requests, the
member list). These are not allies, so they have their own list, separate from the
ALLIES coalition. Up to 10 per server.

Edits cogs/alerts.py only (needs utils/watched_db.py from the ZIP in utils/).
Run from the repo root:   python apply_watch_alliances.py
Checks every anchor first and changes nothing if one is missing; restores the file
if the result does not compile.
"""
import os
import py_compile
import sys

ALERTS = "cogs/alerts.py"
DB = "utils/watched_db.py"

IMPORT_OLD = "from utils import counter_dm_db, database, embeds\n"
IMPORT_NEW = "from utils import counter_dm_db, database, embeds, watched_db\n"

POLL_ANCHOR = "        members = []\n        wars_by_id: dict[int, dict] = {}\n"
POLL_NEW = '''        # Extra alliances this server watches (offshore, extension, training...),
        # added with /alerts addalliance. They are not allies, so they have their own list.
        try:
            for row in await watched_db.list_watched(guild_id):
                if row["alliance_id"] not in alliance_ids:
                    alliance_ids.append(row["alliance_id"])
        except Exception as e:
            print(f"[alerts] could not load watched alliances for guild {guild_id}: {e}")

'''

LIST_OLD = '''        ]
        await interaction.response.send_message(
            embed=embeds.info("Alert Configuration", "\\n".join(lines))
        )
'''
LIST_NEW = '''        ]
        try:
            watched = await watched_db.list_watched(interaction.guild_id)
        except Exception:
            watched = []
        if watched:
            names = ", ".join(f"{w.get('alliance_name') or 'Unknown'} (`{w['alliance_id']}`)" for w in watched)
            lines.append(f"**Also watching:** {names}")
        await interaction.response.send_message(
            embed=embeds.info("Alert Configuration", "\\n".join(lines))
        )
'''

CMD_ANCHOR = '    @alerts_group.command(name="list", description="Show current alert configuration")\n'
CMD_NEW = '''    @alerts_group.command(
        name="addalliance",
        description="Also watch another alliance (offshore, extension, training) for war and spy alerts",
    )
    @app_commands.describe(alliance_id="Politics & War alliance ID to add to this server's alerts")
    async def add_alliance(self, interaction: discord.Interaction, alliance_id: int):
        await interaction.response.defer()
        guild_id = interaction.guild_id
        config = await database.get_alerts_config(guild_id) or {}
        primary_id = config.get("alliance_id")
        if not primary_id:
            await interaction.followup.send(
                embed=embeds.error("No Alliance Set", "Set the main alliance first with /alerts alliance.")
            )
            return
        if int(alliance_id) == int(primary_id):
            await interaction.followup.send(
                embed=embeds.error("Already Watched", "That is this server's main alliance.")
            )
            return
        try:
            watched = await watched_db.list_watched(guild_id)
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Could Not Read List", str(e)[:400]))
            return
        if any(w["alliance_id"] == int(alliance_id) for w in watched):
            await interaction.followup.send(
                embed=embeds.error("Already Watched", f"Alliance `{alliance_id}` is already on the watch list.")
            )
            return
        if len(watched) >= watched_db.MAX_WATCHED:
            await interaction.followup.send(
                embed=embeds.error(
                    "Watch List Full",
                    f"You can watch up to {watched_db.MAX_WATCHED} extra alliances. "
                    "Remove one first with /alerts removealliance.",
                )
            )
            return
        try:
            alliance = await self.bot.pw_client.get_alliance_by_id_or_name(str(alliance_id))
        except Exception:
            alliance = None
        if not alliance:
            await interaction.followup.send(
                embed=embeds.error("Alliance Not Found", f"No alliance with ID `{alliance_id}`.")
            )
            return
        name = alliance.get("name")
        try:
            await watched_db.add_watched(guild_id, int(alliance_id), name)
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Could Not Save", str(e)[:400]))
            return
        await interaction.followup.send(
            embed=embeds.success(
                "Alliance Added",
                f"Now also watching **{name}** (`{alliance_id}`). Its members' wars and spy losses will "
                f"alert in the same channels. Takes effect on the next check (within about 90 seconds).\\n"
                f"Stop with `/alerts removealliance alliance_id:{alliance_id}`.",
            )
        )

    @alerts_group.command(
        name="removealliance",
        description="Stop watching an alliance added with /alerts addalliance",
    )
    @app_commands.describe(alliance_id="Politics & War alliance ID to stop watching")
    async def remove_alliance(self, interaction: discord.Interaction, alliance_id: int):
        await interaction.response.defer()
        try:
            removed = await watched_db.remove_watched(interaction.guild_id, int(alliance_id))
            remaining = await watched_db.list_watched(interaction.guild_id)
        except Exception as e:
            await interaction.followup.send(embed=embeds.error("Could Not Update", str(e)[:400]))
            return
        if not removed:
            text = f"Alliance `{alliance_id}` is not on the watch list."
            if remaining:
                text += "\\n\\n**Currently watching:**\\n" + "\\n".join(
                    f"- {w.get('alliance_name') or 'Unknown'} (`{w['alliance_id']}`)" for w in remaining
                )
            await interaction.followup.send(embed=embeds.error("Not Watched", text))
            return
        await interaction.followup.send(
            embed=embeds.success(
                "Alliance Removed",
                f"No longer watching alliance `{alliance_id}`. Wars already alerted stay posted; "
                "no new alerts will come from it.",
            )
        )

'''

EDITS = [
    (IMPORT_OLD, IMPORT_NEW),
    (POLL_ANCHOR, POLL_NEW + POLL_ANCHOR),
    (LIST_OLD, LIST_NEW),
    (CMD_ANCHOR, CMD_NEW + CMD_ANCHOR),
]


def main():
    if not os.path.exists(DB):
        print(f"STOP: {DB} is missing. Copy it from the ZIP first.")
        sys.exit(1)
    with open(ALERTS, encoding="utf-8") as f:
        text = f.read()
    if "watched_db" in text:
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
    print("alerts.py: /alerts addalliance and /alerts removealliance added; watched alliances are polled")
    print("Done. Review with: git diff --stat")


if __name__ == "__main__":
    main()
