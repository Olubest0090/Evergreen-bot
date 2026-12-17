p = "cogs/ai.py"
s = open(p, encoding="utf-8").read()

old1 = '''        try:
            rows = await database.list_ai_knowledge(guild_id, limit=KNOWLEDGE_FETCH_ROWS)
        except Exception:
            return None
        index = build_knowledge_index(rows or [])
'''
new1 = '''        try:
            rows = []
            for gid in await self._knowledge_guild_ids(guild_id):
                rows.extend(await database.list_ai_knowledge(gid, limit=KNOWLEDGE_FETCH_ROWS) or [])
        except Exception:
            return None
        if rows and all(r.get("created_at") for r in rows):
            rows.sort(key=lambda r: str(r["created_at"]), reverse=True)
        index = build_knowledge_index(rows)
'''

old2 = '''    async def _knowledge_context(self, guild_id: int, question: str = "", extra_queries=()) -> str:
'''
new2 = '''    async def _knowledge_guild_ids(self, guild_id: int) -> list[int]:
        """This server plus every other server configured for the same alliance.

        Guides posted in the knowledge channel are stored under that channel's
        server; this lets the alliance's other servers (e.g. the main server)
        use them too. Servers set to a different alliance never share.
        """
        ids = [int(guild_id)]
        try:
            configs = await database.get_all_alerts_configs()
        except Exception as e:
            log.warning("[ai] shared knowledge: could not read alerts configs: %s", e)
            return ids
        mine = None
        for c in configs or []:
            if int(c.get("guild_id") or 0) == int(guild_id):
                mine = c.get("alliance_id")
                break
        if not mine:
            return ids
        for c in configs or []:
            gid = int(c.get("guild_id") or 0)
            if gid and gid not in ids and str(c.get("alliance_id")) == str(mine):
                ids.append(gid)
        return ids

''' + old2

old3 = "                self._kb_cache.pop(message.guild.id, None)\n"
new3 = "                self._kb_cache.clear()\n"

for name, old in (("1", old1), ("2", old2), ("3", old3)):
    n = s.count(old)
    if n != 1:
        raise SystemExit(f"Patch {name}: expected 1 match, found {n}. Nothing changed.")

s = s.replace(old1, new1).replace(old2, new2).replace(old3, new3)
open(p, "w", encoding="utf-8").write(s)
print("Patched cogs/ai.py")
