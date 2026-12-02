"""Run from the repo root:  python tests/test_pw_revenue.py

Checks the Locutus-derived revenue port (utils/pw_revenue) against numbers that can be
verified by hand from the game's rules and Locutus's formulas. No network needed.
"""
import math
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from utils.pw_revenue import buildings as B  # noqa: E402
from utils.pw_revenue import military, nation  # noqa: E402
from utils.pw_revenue import resources as R  # noqa: E402
from utils.pw_revenue.city import City, calc_metrics, java_round  # noqa: E402
from utils.pw_revenue.compute import compute_nation_revenue  # noqa: E402
from utils.pw_revenue.continent import Continent  # noqa: E402
from utils.pw_revenue.profit import city_profit, new_buffer, nuke_pollution  # noqa: E402

NONE = lambda p: False  # noqa: E731


def approx(a, b, tol=1e-6):
    return abs(a - b) <= tol * max(1.0, abs(b))


# ------------------------------------------------------------------ small formulas

def test_gross_modifier():
    assert nation.gross_modifier(False, False, True, True) == 1.0          # projects alone do nothing
    assert approx(nation.gross_modifier(False, True, False, False), 1.01)
    assert approx(nation.gross_modifier(False, True, True, False), 1.015)
    assert approx(nation.gross_modifier(False, True, True, True), 1.0175)
    assert approx(nation.gross_modifier(True, False, False, False), 0.67)


def test_military_upkeep_factor():
    assert nation.military_upkeep_factor("MANIFEST_DESTINY", True, True) == 1.0
    assert approx(nation.military_upkeep_factor("Imperialism", False, False), 0.95)
    assert approx(nation.military_upkeep_factor("IMPERIALISM", True, True), 1 - 0.05 - 0.025 - 0.0125)


def test_treasure_bonus():
    assert nation.treasure_bonus_pct(alliance_id=0, rank_id=2, vm_turns=0, alliance_treasures=4,
                                     nation_treasure_bonuses=[5]) == 0.0
    assert nation.treasure_bonus_pct(alliance_id=7, rank_id=0, vm_turns=0, alliance_treasures=4,
                                     nation_treasure_bonuses=[]) == 0.0
    assert nation.treasure_bonus_pct(alliance_id=7, rank_id=2, vm_turns=5, alliance_treasures=4,
                                     nation_treasure_bonuses=[]) == 0.0
    assert approx(nation.treasure_bonus_pct(alliance_id=7, rank_id=2, vm_turns=0, alliance_treasures=4,
                                            nation_treasure_bonuses=[]), math.sqrt(16) * 0.01)
    assert approx(nation.treasure_bonus_pct(alliance_id=7, rank_id=2, vm_turns=0, alliance_treasures=0,
                                            nation_treasure_bonuses=[5, 4]), 0.09)


def test_radiation_multiplier():
    assert nation.rads_multiplier(Continent.AFRICA, {}) == 1.0
    rads = {c: 0.0 for c in Continent}
    assert nation.rads_multiplier(Continent.AFRICA, rads) == 1.0
    rads[Continent.AFRICA] = 100.0           # index = 100 + 100/5 = 120
    assert approx(nation.rads_multiplier(Continent.AFRICA, rads), 1 - 0.12)
    assert approx(nation.rads_multiplier(Continent.EUROPE, rads), 1 - 0.02)   # only the global part: 100/5
    rads = {c: 900.0 for c in Continent}
    assert nation.rads_multiplier(Continent.ASIA, rads) == 0.0               # capped at 1000


def test_nuke_pollution_fades_over_132_turns():
    assert nuke_pollution(1000, 1000) == 400
    assert nuke_pollution(1066, 1000) == 200
    assert nuke_pollution(1132, 1000) == 0
    assert nuke_pollution(5000, 1000) == 0


def test_java_round_is_half_up():
    assert java_round(2.5) == 3 and java_round(3.5) == 4 and java_round(-2.5) == -2


# ------------------------------------------------------------------ resources and buildings

def test_farm_output_matches_the_wiki_formula():
    # 10 farms, 1000 land, northern continent in spring (season 1.0), no radiation, no project
    spec = R.SPECS[R.FOOD]
    base = (1000 / 500) * 12 * 1.0
    expected = 10 * (1 + 0.5 * 9 / 19) * base
    got = spec.production(Continent.EUROPE, 1.0, NONE, 1000, 10, int(datetime(2026, 4, 1, tzinfo=timezone.utc).timestamp() * 1000))
    assert approx(got, expected)
    assert spec.production(Continent.EUROPE, 1.0, lambda p: p == "MASS_IRRIGATION", 1000, 10,
                           int(datetime(2026, 4, 1, tzinfo=timezone.utc).timestamp() * 1000)) > got


def test_manufacturing_uses_inputs():
    steel = R.SPECS[R.STEEL]
    assert approx(steel.production(Continent.EUROPE, 1.0, NONE, 0, 5, -1), 5 * (1 + 0.5 * 4 / 4) * 9)   # 67.5
    assert approx(steel.input_amount(Continent.EUROPE, 1.0, NONE, 0, 5), 5 * (1 + 0.5) * 3)             # 22.5 each
    assert steel.inputs == (R.IRON, R.COAL)


def test_resource_building_profit_adds_output_and_pays_upkeep_and_inputs():
    buf = B.STEEL_MILL.profit(Continent.EUROPE, 1.0, -1, NONE, 0, new_buffer(), 12, 5)
    assert approx(buf[R.STEEL], 67.5)
    assert approx(buf[R.IRON], -22.5) and approx(buf[R.COAL], -22.5)
    assert approx(buf[R.MONEY], -4000 * 5)
    gt = B.STEEL_MILL.profit(Continent.EUROPE, 1.0, -1, lambda p: p == "GREEN_TECHNOLOGIES", 0, new_buffer(), 12, 5)
    assert approx(gt[R.MONEY], -4000 * 5 * 0.9)        # green technologies: 10% cheaper upkeep


def test_project_dependent_pollution_uses_java_integer_division():
    gt = lambda p: p == "GREEN_TECHNOLOGIES"  # noqa: E731
    assert B.STEEL_MILL.pollution(gt) == 30 and B.STEEL_MILL.pollution(NONE) == 40
    assert B.FARM.pollution(gt) == 1 and B.SUBWAY.pollution(gt) == -70
    assert B.RECYCLING_CENTER.pollution(lambda p: p == "RECYCLING_INITIATIVE") == -75


def test_building_table_is_complete():
    assert len(B.BUILDINGS) == 27 and len(B.BY_API_FIELD) == 27
    assert B.BARRACKS.money_upkeep == 0 and B.HANGAR.cap(NONE) == 5 and B.DRYDOCK.cap(NONE) == 3
    assert B.BANK.cap(lambda p: p == "INTERNATIONAL_TRADE_CENTER") == 6


# ------------------------------------------------------------------ city metrics and profit

def test_commerce_is_capped_at_100_without_projects_and_115_125_with():
    city = City(buildings={"supermarket": 4, "bank": 5, "mall": 4, "stadium": 3, "subway": 1},
                infra=2000, land=2000, age_days=100)      # raw commerce 16+30+32+30+8 = 116
    assert calc_metrics(city, NONE).commerce == 100
    itc = lambda p: p == "INTERNATIONAL_TRADE_CENTER"  # noqa: E731
    assert calc_metrics(city, itc).commerce == 115
    both = lambda p: p in ("INTERNATIONAL_TRADE_CENTER", "TELECOMMUNICATIONS_SATELLITE")  # noqa: E731
    assert calc_metrics(city, both).commerce == 119        # 116 + 1 + 2, under the 125 cap


def test_food_consumption_matches_the_formula():
    # infra 1000 -> base pop 100000; no buildings so only food use and tax income
    city = City(infra=1000, land=1000, age_days=100)
    buf = city_profit(Continent.EUROPE, 1.0, -1, NONE, None, 30, 1.0, True, 12, city)
    base_pop = 100_000
    expected = base_pop ** 2 / 125_000_000 + (base_pop * (1 + math.log(100) / 15.0) - base_pop) / 850
    assert approx(-buf[R.FOOD], expected)


def test_power_plants_burn_fuel_per_100_infra():
    city = City(buildings={"coalpower": 5}, infra=2500, land=2500, age_days=100)
    buf = city_profit(Continent.EUROPE, 1.0, -1, NONE, None, 30, 1.0, False, 12, city, powered=True)
    assert approx(-buf[R.COAL], 25 * 1.2)                  # 2500 infra / 100 = 25 units x 1.2 coal


def test_unpowered_city_loses_commerce_and_manufacturing():
    city = City(buildings={"coalpower": 1, "steelmill": 5, "subway": 1, "barracks": 5, "coalmine": 5},
                infra=2500, land=2500, age_days=100)        # one plant powers only 500 of 2500 infra
    buf = city_profit(Continent.EUROPE, 1.0, -1, NONE, None, 30, 1.0, False, 12, city, powered=True)
    assert buf[R.STEEL] == 0                               # steel mill skipped: city is not fully powered
    mine = 5 * (1 + 0.5 * 4 / 9) * 3                       # coal mines still produce (raw resources need no power)
    burned = ((500 + 99) // 100) * 1.2                     # the one plant burns fuel for the 500 infra it can supply
    assert approx(buf[R.COAL], mine - burned)
    powered = City(buildings={"coalpower": 5, "steelmill": 5, "coalmine": 5}, infra=2500, land=2500, age_days=100)
    assert city_profit(Continent.EUROPE, 1.0, -1, NONE, None, 30, 1.0, False, 12, powered, powered=True)[R.STEEL] > 0


def test_new_nation_bonus_only_for_small_nations():
    city = City(infra=1000, land=1000, age_days=100)
    small = city_profit(Continent.EUROPE, 1.0, -1, NONE, None, 5, 1.0, True, 12, city)[R.MONEY]
    big = city_profit(Continent.EUROPE, 1.0, -1, NONE, None, 40, 1.0, True, 12, city)[R.MONEY]
    assert small > big and approx(small / big, 1 + max(1 - 4 * 0.05, 0))


# ------------------------------------------------------------------ military and nation

def test_military_upkeep_peace_and_war():
    units = {"soldiers": 480_000, "tanks": 39_500, "aircraft": 2_535, "ships": 480, "missiles": 21, "nukes": 3, "spies": 3}
    peace = military.add_all_upkeep(new_buffer(), units, False, -1.0)
    war = military.add_all_upkeep(new_buffer(), units, True, -1.0)
    assert approx(-peace[R.MONEY], 480000 * 1.25 + 39500 * 50 + 2535 * 750 + 480 * 3300 + 21 * 21000 + 3 * 35000 + 3 * 2400)
    assert approx(-peace[R.FOOD], 480000 / 750)
    assert approx(-war[R.MONEY], 480000 * 1.25 * 1.5 + 39500 * 75 + 2535 * 1000 + 480 * 5000 + 21 * 31500 + 3 * 52500 + 3 * 2400, 1e-9)


def api_city(**kw):
    base = {"date": "2024-01-01 00:00:00", "infrastructure": 2000, "land": 2000, "powered": True,
            "nuke_date": None}
    base.update(kw)
    return base


def test_whole_nation_revenue_is_consistent():
    data = {"continent": "eu", "domestic_policy": "OPEN_MARKETS", "color_turn_bonus": 10_000,
            "projects": {"GOVERNMENT_SUPPORT_AGENCY"}, "at_war": False, "alliance_id": 7, "rank_id": 2,
            "alliance_treasures": 0, "nation_treasure_bonuses": [], "vm_turns": 0, "radiation": {},
            "units": {"soldiers": 100_000, "tanks": 1000},
            "cities": [api_city(coalpower=4, supermarket=4, bank=3, farm=5, hospital=2, policestation=2)] * 3}
    now = datetime(2026, 4, 15, tzinfo=timezone.utc).timestamp() * 1000
    r = compute_nation_revenue(data, now_ms=now)
    assert approx(r.gross_modifier, 1.015) and r.num_cities == 3 and r.rads == 1.0
    assert approx(r.trade_bonus, 10_000 * 12 * 1.015)
    assert approx(r.military[R.MONEY], -(100_000 * 1.25 + 1000 * 50))
    assert approx(r.total[R.MONEY], r.cities[R.MONEY] + r.military[R.MONEY] + r.trade_bonus)
    assert r.cities[R.FOOD] != 0 and r.total[R.FOOD] == r.cities[R.FOOD] + r.military[R.FOOD]


def test_war_raises_military_upkeep_and_imperialism_lowers_it():
    base = {"continent": "eu", "domestic_policy": "MANIFEST_DESTINY", "color_turn_bonus": 0, "projects": set(),
            "units": {"soldiers": 100_000}, "cities": [api_city()], "radiation": {}}
    now = datetime(2026, 4, 15, tzinfo=timezone.utc).timestamp() * 1000
    peace = compute_nation_revenue({**base, "at_war": False}, now_ms=now).military[R.MONEY]
    war = compute_nation_revenue({**base, "at_war": True}, now_ms=now).military[R.MONEY]
    imp = compute_nation_revenue({**base, "at_war": False, "domestic_policy": "IMPERIALISM"}, now_ms=now).military[R.MONEY]
    assert war < peace < imp < 0 and approx(imp, peace * 0.95)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
