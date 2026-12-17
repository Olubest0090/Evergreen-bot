"""One-time patcher: auto-counter DMs use the /counter ranking, notify MA.

Run from the repo root:   python apply_counter_pick.py
Edits cogs/counter.py (adds rank_counter_candidates) and cogs/alerts.py
(replaces _dispatch_counter_requests). Checks its anchors first, compiles the
result, and restores the original file if anything is wrong.
"""
import py_compile
import sys

COUNTER = "cogs/counter.py"
ALERTS = "cogs/alerts.py"

RANK_FN = '''def rank_counter_candidates(members: list, enemy: dict, exclude_id=None) -> list:
    """Everyone the /counter nation command would list for this enemy, strongest
    first. Used by the automatic counter DMs so both always agree."""
    ranked = [
        m for m in members
        if m.get("id") != enemy.get("id")
        and m.get("id") != exclude_id
        and list_candidates(m, enemy)
    ]
    ranked.sort(key=military_total, reverse=True)
    return ranked


'''

NEW_METHODS = '''    async def _dispatch_counter_requests(self, guild_id, config, war):
        """DM the strongest eligible counters (same ranking as /counter nation)
        and tell MA who was reached. Keeps going down the ranked list until
        MAX_COUNTER_DMS members have actually received a DM."""
        attacker = war.get("attacker") or {}
        defender = war.get("defender") or {}
        members = self._members_by_guild.get(int(guild_id), [])

        ranked = rank_counter_candidates(members, attacker, exclude_id=defender.get("id"))

        war_link = f"https://politicsandwar.com/nation/war/timeline/war={war['id']}"
        att_name = attacker.get("nation_name", "Unknown")
        att_link = f"https://politicsandwar.com/nation/id={attacker.get('id')}"
        att_alliance = (attacker.get("alliance") or {}).get("name", "None")

        reached = []     # (member dict, discord id)
        unreached = []   # readable reasons, in ranking order
        for m in ranked:
            if len(reached) >= MAX_COUNTER_DMS:
                break
            name = m.get("nation_name", "Unknown")
            discord_id = await database.get_discord_id_for_nation(m["id"])
            if not discord_id:
                unreached.append(f"{name} (no linked Discord)")
                continue
            try:
                member_obj = self.bot.get_user(discord_id) or await self.bot.fetch_user(discord_id)
            except discord.HTTPException:
                member_obj = None
            if not member_obj:
                unreached.append(f"{name} (Discord user not found)")
                continue

            embed = embeds.warning("🎯 Counter Request")
            embed.description = (
                f"**{defender.get('nation_name', 'Unknown')}** is under attack by "
                f"[{att_name}]({att_link}) ({att_alliance}).\\n\\n"
                f"You're one of our strongest members in range of them with a free offensive slot.\\n\\n"
                f"**Enemy:**\\n"
                f"`{attacker.get('soldiers', 0):,} 💂 | {attacker.get('tanks', 0):,} ⚙️ | "
                f"{attacker.get('aircraft', 0):,} ✈️ | {attacker.get('ships', 0):,} 🚢`\\n\\n"
                f"**War reason:** Evergreen Counter\\n\\n"
                f"If you can declare on them, please do. If not, let MA know so someone else gets asked.\\n\\n"
                f"Enemy: [{att_name}]({att_link})\\n"
                f"War link: [Click here]({war_link})"
            )
            try:
                await member_obj.send(embed=embed)
            except (discord.Forbidden, discord.HTTPException):
                unreached.append(f"{name} (DMs closed)")
                continue
            reached.append((m, discord_id))

        await self._post_counter_notice(guild_id, config, war, ranked, reached, unreached)

    async def _post_counter_notice(self, guild_id, config, war, ranked, reached, unreached):
        """Tell MA what happened with the counter DMs for this war."""
        channel_id = config.get("ma_notify_channel_id") or config.get("defense_channel_id")
        channel = await self._get_channel(channel_id) if channel_id else None
        if not channel:
            return

        attacker = war.get("attacker") or {}
        defender = war.get("defender") or {}
        att_name = attacker.get("nation_name", "Unknown")
        att_link = f"https://politicsandwar.com/nation/id={attacker.get('id')}"
        war_link = f"https://politicsandwar.com/nation/war/timeline/war={war['id']}"
        ma_role_id = await database.get_guild_role(guild_id, "MA")
        ping = f"<@&{ma_role_id}>" if ma_role_id else None

        header = (
            f"**{defender.get('nation_name', 'Unknown')}** was attacked by "
            f"[{att_name}]({att_link}) — [war link]({war_link})\\n\\n"
        )

        def listed(items, limit=10):
            lines = [f"- {x}" for x in items[:limit]]
            if len(items) > limit:
                lines.append(f"- …and {len(items) - limit} more")
            return "\\n".join(lines)

        if not ranked:
            embed = embeds.warning(
                "No Qualifying Counters",
                header + "No member is in range with a free offensive slot and activity in the last "
                "7 days. MA needs to find a counter manually.",
            )
            content = ping
        elif not reached:
            embed = embeds.warning(
                "No Counters Reached",
                header + f"{len(ranked)} member(s) qualified but none could be DMed:\\n"
                + listed(unreached),
            )
            content = ping
        else:
            lines = []
            for m, discord_id in reached:
                url = f"https://politicsandwar.com/nation/id={m.get('id')}"
                lines.append(
                    f"✅ [{m.get('nation_name', 'Unknown')}]({url}) (<@{discord_id}>) — DM sent successfully"
                )
            body = header + f"**DM sent successfully to {len(reached)} counter(s):**\\n" + "\\n".join(lines)
            if len(reached) < MAX_COUNTER_DMS:
                body += f"\\n\\nOnly {len(reached)} of {MAX_COUNTER_DMS} could be reached."
            if unreached:
                body += "\\n\\n**Could not reach:**\\n" + listed(unreached)
                embed = embeds.warning("Counter DMs Sent (some not reached)", body)
                content = ping
            else:
                embed = embeds.success("Counter DMs Sent", body)
                content = None

        try:
            await channel.send(content=content, embed=embed)
        except discord.HTTPException as e:
            print(f"[alerts] could not post counter notice for guild {guild_id}: {e}")

'''


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def write_checked(path, new_text, original):
    with open(path, "w", encoding="utf-8") as f:
        f.write(new_text)
    try:
        py_compile.compile(path, doraise=True)
    except py_compile.PyCompileError as e:
        with open(path, "w", encoding="utf-8") as f:
            f.write(original)
        print(f"FAILED: {path} did not compile, original restored.\n{e}")
        sys.exit(1)


def patch_counter():
    text = read(COUNTER)
    if "def rank_counter_candidates" in text:
        print("counter.py: already patched, skipping")
        return
    anchor = "class Counter(commands.Cog):"
    if text.count(anchor) != 1:
        print("STOP: could not find 'class Counter(commands.Cog):' exactly once in cogs/counter.py")
        sys.exit(1)
    write_checked(COUNTER, text.replace(anchor, RANK_FN + anchor, 1), text)
    print("counter.py: added rank_counter_candidates")


def patch_alerts():
    text = read(ALERTS)
    if "_post_counter_notice" in text:
        print("alerts.py: already patched, skipping")
        return
    old_import = "from cogs.counter import qualifies, military_total"
    start_anchor = "    async def _dispatch_counter_requests(self, guild_id, config, war):"
    end_anchor = "    async def _handle_espionage_check(self, guild_id, config, member, our_alliance_id):"
    for a in (old_import, start_anchor, end_anchor):
        if text.count(a) != 1:
            print(f"STOP: expected exactly one of this line in cogs/alerts.py, found {text.count(a)}:\n{a}")
            sys.exit(1)
    s, e = text.index(start_anchor), text.index(end_anchor)
    if s > e:
        print("STOP: unexpected method order in cogs/alerts.py")
        sys.exit(1)
    new_text = text[:s] + NEW_METHODS + text[e:]
    new_text = new_text.replace(
        old_import, "from cogs.counter import qualifies, military_total, rank_counter_candidates", 1
    )
    write_checked(ALERTS, new_text, text)
    print("alerts.py: replaced _dispatch_counter_requests, added _post_counter_notice")


def precheck():
    """Verify every anchor in BOTH files before changing anything."""
    c, a = read(COUNTER), read(ALERTS)
    problems = []
    if "def rank_counter_candidates" not in c and c.count("class Counter(commands.Cog):") != 1:
        problems.append("cogs/counter.py: 'class Counter(commands.Cog):' not found exactly once")
    if "_post_counter_notice" not in a:
        for anchor in (
            "from cogs.counter import qualifies, military_total",
            "    async def _dispatch_counter_requests(self, guild_id, config, war):",
            "    async def _handle_espionage_check(self, guild_id, config, member, our_alliance_id):",
        ):
            if a.count(anchor) != 1:
                problems.append(f"cogs/alerts.py: expected exactly one of: {anchor.strip()}")
    if problems:
        print("STOP, nothing was changed:")
        for p in problems:
            print(" -", p)
        sys.exit(1)


if __name__ == "__main__":
    precheck()
    patch_counter()
    patch_alerts()
    print("Done. Review with: git diff --stat")
