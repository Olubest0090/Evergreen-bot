"""Fix: /simulate full (and /simulate air|ground|naval, /counter nation) showed 0 units
when the nation was typed by NAME.

Cause: utils/pw_api.py get_nation_by_name() only asked the P&W API for id, name, leader,
score and alliance, so name lookups came back with no military data. By ID/URL the full
query is used, which is why a linked nation looked fine.

Fixes:
  1. utils/pw_api.py: get_nation_by_name() now also asks for soldiers, tanks, aircraft,
     ships, missiles, nukes and spies (adds fields only, nothing else changes).
  2. cogs/simulate.py: /simulate full re-fetches a nation by ID if it still arrives
     without unit data, so it can never silently show zeros.

Run from the repo root:   python apply_simulate_units_fix.py
Checks every anchor in both files first and changes nothing if one is missing;
restores both files if the result does not compile.
"""
import py_compile
import sys

API = "utils/pw_api.py"
SIM = "cogs/simulate.py"

API_OLD = '''          nations(nation_name: $name, first: 1) {
            data {
              id
              nation_name
              leader_name
              score
              alliance_id
              alliance { name }
            }
'''
API_NEW = '''          nations(nation_name: $name, first: 1) {
            data {
              id
              nation_name
              leader_name
              score
              alliance_id
              alliance { name }
              soldiers
              tanks
              aircraft
              ships
              missiles
              nukes
              spies
            }
'''

HELPER_ANCHOR = '    @sim.command(name="full", description="Ground, air and naval odds in one report, with a swap-sides button")\n'
HELPER_NEW = '''    async def _with_units(self, nation: dict) -> dict:
        """A nation looked up without military data is fetched again by ID, so the
        odds are never silently calculated from zero units."""
        if all(key in nation for key in ("soldiers", "tanks", "aircraft", "ships")):
            return nation
        full = await self.bot.pw_client.get_nation(int(nation["id"]))
        return full or nation

'''

USE_ANCHOR = '        sup = air_superiority.value if air_superiority else "none"\n'
USE_NEW = '''        try:
            att_n = await self._with_units(att_n)
            def_n = await self._with_units(def_n)
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("Lookup Failed", f"P&W API error: `{e}`"))
'''


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def main():
    api_text, sim_text = read(API), read(SIM)
    api_done = "missiles\n              nukes\n              spies\n            }\n" in api_text and "nation_name: $name" in api_text
    sim_done = "_with_units" in sim_text
    if api_done and sim_done:
        print("both files already patched, skipping")
        return

    problems = []
    api_edits, sim_edits = [], []
    if not api_done:
        api_edits.append((API_OLD, API_NEW))
    if not sim_done:
        sim_edits += [(HELPER_ANCHOR, HELPER_NEW + HELPER_ANCHOR), (USE_ANCHOR, USE_NEW + USE_ANCHOR)]
    for text, edits, path in ((api_text, api_edits, API), (sim_text, sim_edits, SIM)):
        for old, _ in edits:
            if text.count(old) != 1:
                problems.append(f"{path}: expected exactly one of (found {text.count(old)}):\n{old}")
    if problems:
        print("STOP, nothing was changed:")
        print("\n".join(problems))
        sys.exit(1)

    new_api, new_sim = api_text, sim_text
    for old, new in api_edits:
        new_api = new_api.replace(old, new, 1)
    for old, new in sim_edits:
        new_sim = new_sim.replace(old, new, 1)
    for path, text in ((API, new_api), (SIM, new_sim)):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    try:
        py_compile.compile(API, doraise=True)
        py_compile.compile(SIM, doraise=True)
    except py_compile.PyCompileError as e:
        for path, text in ((API, api_text), (SIM, sim_text)):
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        print(f"FAILED: result did not compile, both files restored.\n{e}")
        sys.exit(1)

    print("pw_api.py: name lookups now include soldiers, tanks, aircraft, ships, missiles, nukes, spies")
    print("simulate.py: /simulate full re-fetches a nation by ID if unit data is missing")
    print("Done. Review with: git diff --stat")


if __name__ == "__main__":
    main()
