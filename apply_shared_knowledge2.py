p = "cogs/ai.py"
s = open(p, encoding="utf-8").read()

if "KNOWLEDGE_SHARE_GUILDS" in s:
    raise SystemExit("Already patched. Nothing changed.")

old_const = 'KNOWLEDGE_CHANNEL_ID = int(os.environ.get("AI_KNOWLEDGE_CHANNEL_ID", "0") or 0)\n'
new_const = old_const + '''# Servers allowed to read the guides stored in the knowledge channel's server.
# Default is the Evergreen main server. Override with AI_KNOWLEDGE_SHARE_GUILDS="id1,id2".
KNOWLEDGE_SHARE_GUILDS = {
    int(x) for x in re.findall(r"\\d+", os.environ.get("AI_KNOWLEDGE_SHARE_GUILDS", "1465001021767155984"))
}
'''

start = s.find("    async def _knowledge_guild_ids")
end = s.find("    async def _knowledge_context")
if s.count(old_const) != 1 or start == -1 or end == -1 or end < start:
    raise SystemExit("Expected text not found. Nothing changed.")

new_method = '''    async def _knowledge_guild_ids(self, guild_id: int) -> list[int]:
        """Servers whose guides this server may use.

        Guides posted in the knowledge channel are stored under that channel's
        server. Servers listed in KNOWLEDGE_SHARE_GUILDS (the main server) also
        read them; every other server only sees its own.
        """
        ids = [int(guild_id)]
        if int(guild_id) not in KNOWLEDGE_SHARE_GUILDS:
            return ids
        channel = self.bot.get_channel(KNOWLEDGE_CHANNEL_ID) if KNOWLEDGE_CHANNEL_ID else None
        source = getattr(getattr(channel, "guild", None), "id", None)
        if not source:
            log.warning("[ai] shared knowledge: knowledge channel not found, using this server's guides only")
        elif int(source) not in ids:
            ids.append(int(source))
        return ids

'''
s = s[:start] + new_method + s[end:]
s = s.replace(old_const, new_const)
open(p, "w", encoding="utf-8").write(s)
print("Patched cogs/ai.py")
