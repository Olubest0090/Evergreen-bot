"""Add /simulate full: ground + air + naval odds in one report, with swap-sides buttons.

    /simulate full attacker:<nation> defender:<nation>
        [air_superiority: Nobody | Attacker | Defender] [attacker_munitions] [defender_munitions]

The existing /simulate air, ground and naval commands are not touched. Odds only for
now: casualty estimates are left out until the game's casualty rules are verified.

Edits cogs/simulate.py only (needs utils/battle_report.py and utils/battle_ui.py from
the ZIP in utils/). Run from the repo root:   python apply_simulate_full.py
Checks every anchor first and changes nothing if one is missing; restores the file
if the result does not compile.
"""
import os
import py_compile
import sys

SIM = "cogs/simulate.py"
NEEDED = ("utils/battle_report.py", "utils/battle_ui.py", "utils/battle_sim.py")

IMPORT_OLD = "from cogs.link import resolve_nation\n"
IMPORT_NEW = (
    IMPORT_OLD
    + "from typing import Optional\n"
    + "from utils.battle_report import Matchup\n"
    + "from utils.battle_ui import send_full_report\n"
)

CMD_ANCHOR = '    @sim.command(name="air", description="Simulate airstrike / dogfight odds")\n'
CMD_NEW = '''    @sim.command(name="full", description="Ground, air and naval odds in one report, with a swap-sides button")
    @app_commands.describe(
        attacker="Attacking nation: ID, URL or exact name",
        defender="Defending nation: ID, URL or exact name",
        air_superiority="Who already holds air superiority (halves the other side's tanks)",
        attacker_munitions="Attacker soldiers armed with munitions (default yes)",
        defender_munitions="Defender soldiers armed with munitions (default yes)",
    )
    @app_commands.choices(air_superiority=[
        app_commands.Choice(name="Nobody", value="none"),
        app_commands.Choice(name="Attacker", value="attacker"),
        app_commands.Choice(name="Defender", value="defender"),
    ])
    async def full(
        self,
        interaction: discord.Interaction,
        attacker: str,
        defender: str,
        air_superiority: Optional[app_commands.Choice[str]] = None,
        attacker_munitions: bool = True,
        defender_munitions: bool = True,
    ):
        await interaction.response.defer()
        try:
            att_n, def_n = await self._two_nations(interaction, attacker, defender)
        except Exception as e:
            return await interaction.followup.send(embed=embeds.error("Lookup Failed", f"P&W API error: `{e}`"))
        if not att_n or not def_n:
            return await interaction.followup.send(embed=embeds.error("Nation not found"))
        sup = air_superiority.value if air_superiority else "none"
        matchup = Matchup(
            att_n, def_n,
            att_munitions=attacker_munitions,
            def_munitions=defender_munitions,
            att_air_sup=(sup == "attacker"),
            def_air_sup=(sup == "defender"),
        )
        await send_full_report(interaction, matchup)

'''
EDITS = [(IMPORT_OLD, IMPORT_NEW), (CMD_ANCHOR, CMD_NEW + CMD_ANCHOR)]


def main():
    missing = [p for p in NEEDED if not os.path.exists(p)]
    if missing:
        print("STOP: missing files (copy utils/ from the ZIP first, and make sure the repo is complete):")
        print("\n".join(" - " + p for p in missing))
        sys.exit(1)
    with open(SIM, encoding="utf-8") as f:
        text = f.read()
    if '"full"' in text and "send_full_report" in text:
        print("simulate.py: already patched, skipping")
        return
    problems = [
        f"expected exactly one of (found {text.count(old)}):\n{old}"
        for old, _ in EDITS if text.count(old) != 1
    ]
    if problems:
        print("STOP, nothing was changed. In cogs/simulate.py:")
        print("\n".join(problems))
        sys.exit(1)
    new_text = text
    for old, new in EDITS:
        new_text = new_text.replace(old, new, 1)
    with open(SIM, "w", encoding="utf-8") as f:
        f.write(new_text)
    try:
        py_compile.compile(SIM, doraise=True)
        py_compile.compile("utils/battle_report.py", doraise=True)
        py_compile.compile("utils/battle_ui.py", doraise=True)
    except py_compile.PyCompileError as e:
        with open(SIM, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"FAILED: result did not compile, original restored.\n{e}")
        sys.exit(1)
    print("simulate.py: /simulate full added (air, ground and naval commands untouched)")
    print("Done. Review with: git diff --stat")


if __name__ == "__main__":
    main()
