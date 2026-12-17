"""Fix /whois (and /link) when a nation is given by NAME.

resolve_nation() used get_nation_by_name(), a light query with no cities, color,
last_active, position, projects or wars. Now it finds the id by name and then
loads the full nation with get_nation(id), same as when you give an ID.
Run from ~/evergreen-bot:  python apply_whois_name_fix.py
"""
import shutil
import sys

PATH = "cogs/link.py"
OLD = "    return await pw_client.get_nation_by_name(text)\n"
NEW = (
    "    light = await pw_client.get_nation_by_name(text)\n"
    "    if not light:\n"
    "        return None\n"
    "    try:\n"
    "        full = await pw_client.get_nation(int(light[\"id\"]))\n"
    "    except Exception:\n"
    "        full = None\n"
    "    return full or light\n"
)

src = open(PATH, encoding="utf-8").read()
if "full = await pw_client.get_nation(int(light" in src:
    print("Already patched. Nothing to do.")
    sys.exit(0)
if src.count(OLD) != 1:
    print(f"Could not find the expected line exactly once (found {src.count(OLD)}). No changes made.")
    sys.exit(1)
shutil.copy(PATH, PATH + ".bak_whoisname")
open(PATH, "w", encoding="utf-8").write(src.replace(OLD, NEW))
print("Patched cogs/link.py (backup: cogs/link.py.bak_whoisname)")
