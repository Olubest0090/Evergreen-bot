"""Fix: the war alert's attacker data has no nation score, so every member was
treated as 'out of range' and the counter DMs never went out.

Run from the repo root (after apply_counter_pick.py):  python apply_counter_score_fix.py
Edits cogs/alerts.py only. Checks all anchors first; changes nothing if any is
missing, and restores the file if the result does not compile.
"""
import py_compile
import sys

ALERTS = "cogs/alerts.py"

RANK_OLD = '        ranked = rank_counter_candidates(members, attacker, exclude_id=defender.get("id"))\n'
RANK_NEW = '''        # War alert data carries no nation score, which the range check needs.
        enemy = await self._attacker_with_score(attacker)
        ranked = (
            rank_counter_candidates(members, enemy, exclude_id=defender.get("id"))
            if enemy else None
        )
'''

LOOP_OLD = "        for m in ranked:\n            if len(reached) >= MAX_COUNTER_DMS:\n"
LOOP_NEW = "        for m in (ranked or []):\n            if len(reached) >= MAX_COUNTER_DMS:\n"

DEF_OLD = "    async def _post_counter_notice(self, guild_id, config, war, ranked, reached, unreached):\n"
DEF_NEW = '''    async def _attacker_with_score(self, attacker):
        """Return the attacker dict with a 'score', looked up if missing (one
        tiny API call). None if the score can't be read."""
        if attacker.get("score"):
            return attacker
        try:
            data = await self.bot.pw_client._query(
                "query($id: [Int]) { nations(id: $id, first: 1) { data { id score } } }",
                {"id": [int(attacker["id"])]},
            )
            rows = data["nations"]["data"]
        except Exception as e:
            print(f"[alerts] could not read enemy score for counter check: {e}")
            return None
        if not rows or not rows[0].get("score"):
            return None
        return {**attacker, "score": rows[0]["score"]}

''' + DEF_OLD

NOTICE_OLD = '''        if not ranked:
            embed = embeds.warning(
                "No Qualifying Counters",
'''
NOTICE_NEW = '''        if ranked is None:
            embed = embeds.warning(
                "Counter Check Failed",
                header + "Could not read the enemy's score, so counters could not be checked. "
                "MA needs to find a counter manually.",
            )
            content = ping
        elif not ranked:
            embed = embeds.warning(
                "No Qualifying Counters",
'''

EDITS = [(RANK_OLD, RANK_NEW), (LOOP_OLD, LOOP_NEW), (DEF_OLD, DEF_NEW), (NOTICE_OLD, NOTICE_NEW)]


def main():
    with open(ALERTS, encoding="utf-8") as f:
        text = f.read()
    if "_attacker_with_score" in text:
        print("alerts.py: fix already applied, skipping")
        return
    for old, _ in EDITS:
        if text.count(old) != 1:
            print("STOP, nothing was changed. Expected exactly one of these in cogs/alerts.py "
                  f"(found {text.count(old)}):\n{old}")
            print("Did you run apply_counter_pick.py first?")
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
    print("alerts.py: enemy score is now looked up; failures get their own MA notice")
    print("Done. Review with: git diff cogs/alerts.py")


if __name__ == "__main__":
    main()
