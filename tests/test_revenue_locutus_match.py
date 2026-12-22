"""Run from the repo root AFTER applying the patch:  python tests/test_revenue_locutus_match.py

Checks the /whois Revenue engine against what Locutus' /nation revenue showed for NigeriaA on
2026-12-21 (32 cities, at war, lime). Everything runs on fakes with a fixed clock, so it gives the
same answer on any day. Covers: the nuke-date fix, Locutus' research upkeep, and the full path
utils.revenue_locutus.compute_revenue_locutus.
"""
import asyncio
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("PNW_API_KEY", "test-key")

from utils import revenue_locutus as rl  # noqa: E402
from utils.pw_revenue import compute as C, military  # noqa: E402
from utils.pw_revenue import resources as R  # noqa: E402
from utils.pw_revenue.continent import Continent  # noqa: E402

NOW = datetime(2026, 12, 21, 7, 50, tzinfo=timezone.utc).timestamp() * 1000
COMMON = dict(coalpower=0, oilpower=0, nuclearpower=2, windpower=0, coalmine=0, oilwell=10, ironmine=0,
              leadmine=0, uramine=0, farm=0, gasrefinery=0, aluminumrefinery=0, munitionsfactory=0,
              subway=1, mall=4, stadium=3, policestation=1, hospital=3, hangar=5, drydock=3, powered=True)
# id, date, infra, land, nuke_date, bauxitemine, steelmill, bank, supermarket, recyclingcenter, barracks, factory
ROWS = [
 (1538181,"2026-11-19",2375,4000,"2130-06-25",10,5,6,1,4,0,2),
 (1533968,"2026-11-07",3000,4000,"-0001-11-30",5,5,4,0,4,5,5),
 (1530213,"2026-10-28",3000,4000,"2129-08-26",5,5,4,0,4,5,5),
 (1524225,"2026-10-12",2751.18,4000,"2129-04-25",5,5,4,0,4,5,5),
 (1505386,"2026-08-26",3000,4000,"-0001-11-30",5,5,4,0,4,5,5),
 (1493174,"2026-08-02",3000,4000,"2126-09-20",5,5,4,0,4,5,5),
 (1481018,"2026-07-02",2375,4000,"2126-02-11",10,5,6,1,3,0,2),
 (1478050,"2026-06-22",3000,4500,"-0001-11-30",5,5,4,0,4,5,5),
 (1473605,"2026-06-07",3000,4000,"2129-01-26",5,5,4,0,4,5,5),
 (1469928,"2026-05-27",3000,4000,"-0001-11-30",5,5,4,0,4,5,5),
 (1465783,"2026-05-15",3000,4000,"2124-04-04",5,5,4,0,4,5,5),
 (1462180,"2026-05-05",3000,4000,"2130-10-18",5,5,4,0,4,5,5),
 (1456422,"2026-04-19",3000,4000,"-0001-11-30",5,5,4,0,4,5,5),
 (1455895,"2026-04-17",2835.25,4000,"-0001-11-30",5,5,4,0,4,5,5),
 (1455881,"2026-04-17",3000,4000,"2130-11-02",5,5,4,0,4,5,5),
 (1454571,"2026-04-14",3000,4000,"2123-09-25",5,5,4,0,4,5,5),
 (1453661,"2026-04-12",2757.81,4000,"2130-07-22",5,4,4,0,4,5,5),
 (1448448,"2026-03-30",2375,4000,"2129-05-07",5,5,4,0,4,5,5),
 (1448444,"2026-03-30",3000,4000,"-0001-11-30",5,5,4,0,4,5,5),
 (1447711,"2026-03-28",2709.32,4000,"2130-03-09",5,5,4,0,4,5,5),
 (1447144,"2026-03-26",2734.03,4000,"2130-02-16",5,5,4,0,4,5,5),
 (1447143,"2026-03-26",2375,4000,"-0001-11-30",10,5,6,1,4,0,2),
 (1446994,"2026-03-26",2987.26,4000,"-0001-11-30",5,5,4,0,4,5,5),
 (1446789,"2026-03-25",2843.75,4000,"2122-11-22",5,5,4,0,4,5,5),
 (1446406,"2026-03-24",2831.82,4000,"-0001-11-30",5,5,4,0,4,5,5),
 (1446288,"2026-03-24",2375,4000,"-0001-11-30",10,5,6,1,4,0,2),
 (1446287,"2026-03-24",2843.75,4000,"2128-09-20",10,5,6,1,4,0,2),
 (1441892,"2026-03-14",2932.38,4000,"2129-12-27",5,5,4,0,4,5,5),
 (1441891,"2026-03-14",2904.3,4000,"2124-11-02",5,5,4,0,4,5,5),
 (1441890,"2026-03-14",2519.63,4500,"-0001-11-30",5,5,4,0,4,4,5),
 (1441889,"2026-03-14",2681.13,5000,"2129-12-10",5,5,4,0,4,5,5),
 (1441881,"2026-03-14",2843.75,5000,"2128-04-05",10,5,6,1,4,0,2),
]




def api_cities():
    out = []
    for (cid, date, infra, land, nuke, baux, steel, bank, sup, rec, barr, fac) in ROWS:
        out.append(dict(COMMON, id=str(cid), date=date, infrastructure=infra, land=land, nuke_date=nuke,
                        bauxitemine=baux, steelmill=steel, bank=bank, supermarket=sup, recyclingcenter=rec,
                        barracks=barr, factory=fac))
    return out


PROJECT_FLAGS = {"iron_works": True, "international_trade_center": True, "clinical_research_center": True,
                 "specialized_police_training_program": True, "recycling_initiative": True,
                 "government_support_agency": True, "bureau_of_domestic_affairs": True}
RESEARCH = {"ground_capacity": 0, "ground_cost": 0, "air_capacity": 10, "air_cost": 0,
            "naval_capacity": 1, "naval_cost": 1}
RADIATION = {"north_america": 91.52, "south_america": 86.71, "europe": 84.3, "africa": 163.84,
             "asia": 116.72, "australia": 75.45, "antarctica": 20.5}
UNITS = {"soldiers": 78272, "tanks": 4186, "aircraft": 2459, "ships": 466, "missiles": 21, "nukes": 4, "spies": 28}


class FakeResp:
    def __init__(self, payload):
        self.payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self.payload


class FakeSession:
    """Answers each query the way the live API did; `lime` is the color bonus per turn."""
    def __init__(self, lime=179150, research=RESEARCH, fail_research=False):
        self.lime, self.research, self.fail_research = lime, research, fail_research

    def post(self, url, json=None):
        q = json["query"]
        if "military_research" in q:
            if self.fail_research:
                return FakeResp({"errors": [{"message": "boom"}]})
            data = {"nations": {"data": [{"military_research": self.research}]}}
        elif "game_info" in q:
            data = {"game_info": {"radiation": RADIATION}}
        elif "colors" in q:
            data = {"colors": [{"color": "lime", "turn_bonus": self.lime}]}
        elif "treasures" in q:
            data = {"treasures": []}
        elif "tradeprices" in q:
            data = {"tradeprices": {"data": [{"food": 79, "coal": 3655, "oil": 3731, "uranium": 4313, "iron": 4678,
                                              "bauxite": 4543, "lead": 4635, "gasoline": 3437,
                                              "munitions": 2122, "steel": 4756, "aluminum": 3885}]}}
        else:
            nation = dict(id="756196", nation_name="NigeriaA", color="lime", continent="af",
                          alliance_id="15590", alliance_position="LEADER", domestic_policy="MANIFEST_DESTINY",
                          vacation_mode_turns=0, cities=api_cities(),
                          offensive_wars=[], defensive_wars=[{"turns_left": 45}] * 3, **UNITS)
            nation.update(PROJECT_FLAGS)
            data = {"nations": {"data": [nation]}}
        return FakeResp({"data": data})


# the production code reads the real clock; pin it so the test is stable
_real = rl.compute_nation_revenue
rl.compute_nation_revenue = lambda data, **kw: _real(data, now_ms=NOW, **kw)


def run(session=None):
    return asyncio.run(rl.compute_revenue_locutus({"id": 756196}, session or FakeSession()))


def close(a, b, tol=0.005):
    return abs(a - b) <= tol


def test_matches_locutus_money_to_the_cent():
    out = run()
    assert close(out["gross_money"] + out["building_upkeep"], 22148023.96)          # Daily city revenue
    assert close(out["gross_money"], 26606723.96) and close(out["building_upkeep"], -4458700.0)
    assert close(out["military_money"], -6216370.0)                                  # Military upkeep
    assert close(out["trade_bonus"], 2149800.0)                                      # Trade bonus
    assert close(out["net_money"], 18081453.96)                                      # Combined Total MONEY


def test_matches_locutus_resources_to_the_cent():
    net = run()["net"]
    want = {"food": -24282.16, "coal": -971.04, "oil": 1440.0, "uranium": -300.0, "iron": -971.04,
            "bauxite": 746.67, "steel": 2913.12, "lead": 0.0, "gasoline": 0.0, "munitions": 0.0, "aluminum": 0.0}
    for key, value in want.items():
        assert close(net[key], value), (key, net[key], value)


def test_city_stats_are_sane_now():
    stats = run()["stats"]
    assert stats["population"] == 12164135 and stats["avg_pollution"] < 100 and stats["avg_disease"] < 1
    assert stats["powered"] == 32 and not any("research upkeep not included" in n for n in run()["notes"])


def test_trade_bonus_follows_the_live_color_value():
    out = run(FakeSession(lime=182919))
    assert close(out["trade_bonus"], 182919 * 12) and close(out["net_money"], 18081453.96 + (182919 - 179150) * 12)


# --- nuke dates -------------------------------------------------------------------------------------
def _city(nuke):
    return C.city_from_api(dict(COMMON, id="1", date="2026-01-01", infrastructure=2000, land=3000, nuke_date=nuke), NOW)[0]


def test_junk_nuke_dates_mean_never_nuked():
    for junk in ("2130-06-25", "2122-11-22", "-0001-11-30", "0000-00-00 00:00:00", "", None):
        assert _city(junk).nuke_pollution == 0, junk


def test_a_real_recent_nuke_still_counts_and_an_old_one_does_not():
    assert _city("2026-12-21 05:50:00").nuke_pollution > 300        # 1 turn ago
    assert 150 < _city("2026-12-15 07:50:00").nuke_pollution < 250  # 6 days ago, about half worn off
    assert 0 < _city("2026-12-11 07:50:00").nuke_pollution < 100    # 10 days ago, nearly gone
    assert _city("2026-10-01 00:00:00").nuke_pollution == 0         # long ago


# --- research upkeep ---------------------------------------------------------------------------------
def test_research_upkeep_numbers():
    buf = [0.0] * R.NUM_RESOURCES
    military.add_research_upkeep(buf, UNITS, True, {"naval_cost": 1})
    assert buf[R.MONEY] == -27960.0                                  # 466 ships x 60 x level 1
    buf = [0.0] * R.NUM_RESOURCES
    military.add_research_upkeep(buf, UNITS, True, {"ground_cost": 2})
    assert close(buf[R.MONEY], -(78272 * 0.04 * 2 + 4186 * 2.0 * 2))  # soldiers + tanks
    buf = [0.0] * R.NUM_RESOURCES
    military.add_research_upkeep(buf, UNITS, False, {"naval_cost": 1, "air_cost": 1})
    assert close(buf[R.MONEY], -(466 * 100.0 + 2459 * 20.0))         # peace column
    buf = [0.0] * R.NUM_RESOURCES
    military.add_research_upkeep(buf, UNITS, True, {})               # no research, no change
    assert buf[R.MONEY] == 0


def test_capacity_levels_alone_change_nothing():
    buf = [0.0] * R.NUM_RESOURCES
    military.add_research_upkeep(buf, UNITS, True, {"air_capacity": 10, "naval_capacity": 1, "ground_capacity": 5})
    assert buf[R.MONEY] == 0


def test_the_switch_turns_research_upkeep_off():
    military.RESEARCH_UPKEEP = False
    try:
        assert close(run()["military_money"], -6188410.0)
    finally:
        military.RESEARCH_UPKEEP = True


def test_research_data_missing_is_stated_not_hidden():
    out = run(FakeSession(fail_research=True))
    assert close(out["military_money"], -6188410.0)
    assert any("military research unavailable" in n for n in out["notes"])


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
