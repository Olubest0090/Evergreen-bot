"""Combined battle-odds report for /simulate full (pure logic, no Discord).

Uses the exact odds from utils/battle_sim.py. Casualty estimates are NOT included:
the game's casualty rules still need to be verified before numbers go in front of MA.
"""
from __future__ import annotations

from dataclasses import dataclass

from utils.battle_sim import Force, simulate_air, simulate_ground, simulate_naval

# (key, section title, what the attacker needs to be able to attack)
SECTIONS = (
    ("ground", "Ground Attack", "soldiers or tanks"),
    ("air", "Airstrike", "aircraft"),
    ("naval", "Naval Battle", "ships"),
)


@dataclass(frozen=True)
class Matchup:
    attacker: dict
    defender: dict
    att_munitions: bool = True
    def_munitions: bool = True
    att_air_sup: bool = False   # attacker holds air superiority (defender's tanks count half)
    def_air_sup: bool = False   # defender holds air superiority (attacker's tanks count half)

    def swapped(self) -> "Matchup":
        """The same two nations with the roles reversed."""
        return Matchup(
            self.defender, self.attacker,
            self.def_munitions, self.att_munitions,
            self.def_air_sup, self.att_air_sup,
        )


def _int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def force_from_nation(nation: dict, munitions: bool = True) -> Force:
    return Force(
        soldiers=_int(nation.get("soldiers")),
        tanks=_int(nation.get("tanks")),
        aircraft=_int(nation.get("aircraft")),
        ships=_int(nation.get("ships")),
        munitions=munitions,
    )


def nation_name(nation: dict) -> str:
    name = str(nation.get("nation_name") or f"Nation {nation.get('id')}")
    return name.replace("[", "(").replace("]", ")")


def nation_url(nation: dict) -> str:
    return f"https://politicsandwar.com/nation/id={nation.get('id')}"


def units_line(nation: dict) -> str:
    return (
        f"`{_int(nation.get('soldiers')):,} 💂 | {_int(nation.get('tanks')):,} ⚙️ | "
        f"{_int(nation.get('aircraft')):,} ✈️ | {_int(nation.get('ships')):,} 🚢`"
    )


def _round_to_100(values: list[float]) -> list[int]:
    """Whole percentages that always add up to exactly 100 (largest remainder)."""
    floors = [int(v) for v in values]
    short = 100 - sum(floors)
    order = sorted(range(len(values)), key=lambda i: values[i] - floors[i], reverse=True)
    for i in order[: max(short, 0)]:
        floors[i] += 1
    return floors


def odds_text(result: dict) -> str:
    imm, mod, pyr, fail = _round_to_100(
        [result["immense_pct"], result["mod_pct"], result["pyr_pct"], result["fail_pct"]]
    )
    return (
        f"Immense Triumph: {imm}%\n"
        f"Moderate Success: {mod}%\n"
        f"Pyrrhic Victory: {pyr}%\n"
        f"Utter Failure: {fail}%"
    )


def compute(m: Matchup) -> dict:
    att = force_from_nation(m.attacker, m.att_munitions)
    deff = force_from_nation(m.defender, m.def_munitions)
    return {
        "ground": simulate_ground(att, deff, att_has_air_sup=m.att_air_sup, def_has_air_sup=m.def_air_sup),
        "air": simulate_air(att, deff),
        "naval": simulate_naval(att, deff),
    }


def build_report(m: Matchup) -> dict:
    results = compute(m)
    sections = []
    for key, title, needs in SECTIONS:
        r = results[key]
        if r["att_value"] <= 0:
            text = f"Attacker has no {needs}, so it cannot attack."
        else:
            text = odds_text(r)
        sections.append((title, text))

    notes = []
    if not m.att_munitions:
        notes.append("Attacker soldiers are unarmed (no munitions).")
    if not m.def_munitions:
        notes.append("Defender soldiers are unarmed (no munitions).")
    if m.att_air_sup:
        notes.append("Attacker holds air superiority: defender tanks count half.")
    if m.def_air_sup:
        notes.append("Defender holds air superiority: attacker tanks count half.")

    return {
        "attacker_name": nation_name(m.attacker),
        "defender_name": nation_name(m.defender),
        "attacker_url": nation_url(m.attacker),
        "defender_url": nation_url(m.defender),
        "sections": sections,
        "attacker_units": units_line(m.attacker),
        "defender_units": units_line(m.defender),
        "notes": notes,
    }
