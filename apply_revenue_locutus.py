"""Use the Locutus-derived revenue engine for /whois's Revenue button.

Edits three files (and needs the new files from the ZIP copied in first):
  utils/revenue.py   the old compute_revenue becomes _legacy_compute_revenue and stays as a
                     visible fallback; a new compute_revenue uses the new engine
  cogs/link.py       the Revenue button also shows Building Upkeep and any notes
  bot.py             loads cogs.source (the /source command)

Run from the repo root:   python apply_revenue_locutus.py
Checks every anchor in all three files first and changes nothing if one is missing;
restores everything if a result does not compile.
"""
import os
import py_compile
import sys

REVENUE, LINK, BOT = "utils/revenue.py", "cogs/link.py", "bot.py"
NEEDED = ("utils/revenue_locutus.py", "utils/pw_revenue/__init__.py", "utils/pw_revenue/compute.py", "cogs/source.py", "NOTICE")

REV_OLD = "async def compute_revenue(nation: dict, session) -> dict:\n"
REV_NEW = "async def _legacy_compute_revenue(nation: dict, session) -> dict:\n"
REV_APPEND = '''

async def compute_revenue(nation: dict, session) -> dict:
    """Revenue for /whois. Uses the Locutus-derived engine (utils/revenue_locutus.py); if its
    data fetch fails, falls back to the older estimate and says so in result["notes"]."""
    try:
        from utils.revenue_locutus import compute_revenue_locutus
        return await compute_revenue_locutus(nation, session)
    except Exception as e:
        print(f"[revenue] Locutus engine failed, using the legacy estimate: {e}")
        result = await _legacy_compute_revenue(nation, session)
        result["engine"] = "legacy"
        result["notes"] = [f"approximate fallback estimate, the full calculation failed: {str(e)[:80]}"]
        return result
'''

LINK_OLD = '''            text = (
                f"**Production:**\\n```\\n{fmt(result['production'])}\\n```\\n"
                f"**Consumption:**\\n```\\n{fmt({k: -v for k, v in result['consumption'].items()})}\\n```\\n"
                f"**Net Resources:**\\n```\\n{fmt(result['net'])}\\n```\\n"
                f"**Gross City Income:** ${result['gross_money']:,.2f}\\n"
                f"**Military Upkeep:** ${result['military_money']:,.2f}\\n"
                f"**Trade Bonus:** ${result['trade_bonus']:,.2f}\\n"
                f"**Net Money:** ${result['net_money']:,.2f}\\n\\n"
                f"**Converted Total:** ${result['converted_total']:,.2f}\\n"
                f"*({'at war' if result['at_war'] else 'peacetime'} soldier food rate applied)*"
            )
'''
LINK_NEW = '''            parts = [
                f"**Production:**\\n```\\n{fmt(result['production'])}\\n```\\n",
                f"**Consumption:**\\n```\\n{fmt({k: -v for k, v in result['consumption'].items()})}\\n```\\n",
                f"**Net Resources:**\\n```\\n{fmt(result['net'])}\\n```\\n",
                f"**Gross City Income:** ${result['gross_money']:,.2f}\\n",
            ]
            if "building_upkeep" in result:
                parts.append(f"**Building Upkeep:** ${result['building_upkeep']:,.2f}\\n")
            parts += [
                f"**Military Upkeep:** ${result['military_money']:,.2f}\\n",
                f"**Trade Bonus:** ${result['trade_bonus']:,.2f}\\n",
                f"**Net Money:** ${result['net_money']:,.2f}\\n\\n",
                f"**Converted Total:** ${result['converted_total']:,.2f}\\n",
                f"*({'at war' if result['at_war'] else 'peacetime'} soldier food rate applied)*",
            ]
            if result.get("notes"):
                parts.append("\\n*" + "; ".join(result["notes"]) + "*")
            text = "".join(parts)
'''

BOT_OLD = '    "cogs.audit",\n'
BOT_NEW = '    "cogs.audit",\n    "cogs.source",\n'


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def main():
    missing = [p for p in NEEDED if not os.path.exists(p)]
    if missing:
        print("STOP: copy these from the ZIP first:")
        print("\n".join(" - " + p for p in missing))
        sys.exit(1)
    texts = {REVENUE: read(REVENUE), LINK: read(LINK), BOT: read(BOT)}
    if "_legacy_compute_revenue" in texts[REVENUE] and "building_upkeep" in texts[LINK]:
        print("already patched, skipping")
        return
    edits = {
        REVENUE: [(REV_OLD, REV_NEW)],
        LINK: [(LINK_OLD, LINK_NEW)],
        BOT: [(BOT_OLD, BOT_NEW)] if '"cogs.source"' not in texts[BOT] else [],
    }
    problems = []
    for path, pairs in edits.items():
        if path == REVENUE and "_legacy_compute_revenue" in texts[path]:
            edits[path] = []
            continue
        if path == LINK and "building_upkeep" in texts[path]:
            edits[path] = []
            continue
        for old, _ in pairs:
            if texts[path].count(old) != 1:
                problems.append(f"{path}: expected exactly one of (found {texts[path].count(old)}):\n{old}")
    if problems:
        print("STOP, nothing was changed:")
        print("\n".join(problems))
        sys.exit(1)

    new = {}
    for path, text in texts.items():
        for old, repl in edits[path]:
            text = text.replace(old, repl, 1)
        new[path] = text
    if "_legacy_compute_revenue" not in texts[REVENUE]:
        new[REVENUE] = new[REVENUE].rstrip("\n") + "\n" + REV_APPEND

    for path, text in new.items():
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    try:
        for path in new:
            py_compile.compile(path, doraise=True)
    except py_compile.PyCompileError as e:
        for path, text in texts.items():
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        print(f"FAILED: result did not compile, all files restored.\n{e}")
        sys.exit(1)

    print("revenue.py: new Locutus-based compute_revenue (old one kept as a labelled fallback)")
    print("link.py: Revenue button shows Building Upkeep and notes")
    print("bot.py: loads cogs.source (/source)")
    print("Done. Review with: git diff --stat")


if __name__ == "__main__":
    main()
