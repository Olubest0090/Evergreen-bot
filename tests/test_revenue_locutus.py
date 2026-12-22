"""Run from the repo root AFTER applying the patch:  python tests/test_revenue_locutus.py

Tests utils/revenue_locutus.py (the /whois revenue service) and the fallback in
utils/revenue.py with a fake Politics & War API: no network or Discord needed.
"""
import asyncio
import math
import os
import sys

os.environ.setdefault("PNW_API_KEY", "test-key")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from utils import revenue_locutus as rl  # noqa: E402


def approx(a, b, tol=1e-6):
    return abs(a - b) <= tol * max(1.0, abs(b))


def raw_city(**kw):
    base = {"id": 1, "date": "2024-01-01 00:00:00", "infrastructure": 2000, "land": 2000, "powered": True,
            "nuke_date": None, "coalpower": 4, "farm": 5, "steelmill": 2, "coalmine": 4, "ironmine": 4,
            "supermarket": 4, "bank": 3, "hospital": 2, "policestation": 2}
    base.update(kw)
    return base


def raw_nation(**kw):
    base = {"id": 22, "nation_name": "NigeriaA", "color": "lime", "continent": "eu", "alliance_id": 7,
            "alliance_position": "MEMBER", "domestic_policy": "OPEN_MARKETS", "vacation_mode_turns": 0,
            "soldiers": 100_000, "tanks": 2000, "aircraft": 300, "ships": 20, "missiles": 2, "nukes": 1, "spies": 30,
            "cities": [raw_city(), raw_city(id=2)], "offensive_wars": [], "defensive_wars": []}
    base.update(kw)
    return base


class Resp:
    def __init__(self, payload):
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self._payload


class FakeSession:
    """Answers each kind of query; `fail` is a set of kinds that return a GraphQL error."""

    def __init__(self, nation=None, fail=(), treasures=None, colors=None, graphql_error=False):
        self.nation = raw_nation() if nation is None else nation
        self.fail, self.calls = set(fail), []
        self.treasures = treasures if treasures is not None else []
        self.colors = colors if colors is not None else [{"color": "lime", "turn_bonus": 9000}, {"color": "blue", "turn_bonus": 8000}]
        self.graphql_error = graphql_error

    def post(self, url, json=None):
        q = json["query"]
        kind = ("nation" if "nations(" in q else "radiation" if "radiation" in q else "colors" if "colors" in q
                else "treasures" if "treasures" in q else "prices" if "tradeprices" in q else "other")
        self.calls.append(kind)
        if kind in self.fail or (self.graphql_error and kind == "nation"):
            return Resp({"errors": [{"message": f"Cannot query field on {kind}"}]})
        if kind == "nation":
            rows = [self.nation] if self.nation else []
            return Resp({"data": {"nations": {"data": rows}}})
        if kind == "radiation":
            return Resp({"data": {"game_info": {"radiation": {"north_america": 0, "south_america": 0, "europe": 0,
                                                              "africa": 0, "asia": 0, "australia": 0, "antarctica": 0}}}})
        if kind == "colors":
            return Resp({"data": {"colors": self.colors}})
        if kind == "treasures":
            return Resp({"data": {"treasures": self.treasures}})
        return Resp({"data": {"tradeprices": {"data": [{"food": 100, "coal": 3000, "oil": 3500, "uranium": 25000,
                                                        "iron": 3000, "bauxite": 3200, "lead": 3100, "gasoline": 4000,
                                                        "munitions": 3300, "steel": 4700, "aluminum": 3400}]}}})


def run(session, nation=None):
    return asyncio.run(rl.compute_revenue_locutus(nation or {"id": 22}, session))


def test_result_has_the_shape_the_whois_button_reads():
    r = run(FakeSession())
    for key in ("production", "consumption", "net", "gross_money", "military_money", "trade_bonus",
                "net_money", "converted_total", "at_war"):
        assert key in r, key
    for group in ("production", "consumption", "net"):
        assert set(r[group]) == set(rl.DISPLAY_KEYS)
    assert r["engine"] == "locutus" and r["at_war"] is False


def test_money_lines_add_up_to_net_money():
    r = run(FakeSession())
    assert approx(r["net_money"], r["gross_money"] + r["building_upkeep"] + r["military_money"] + r["trade_bonus"])
    assert r["gross_money"] > 0 and r["building_upkeep"] < 0 and r["military_money"] < 0 and r["trade_bonus"] > 0


def test_net_resources_equal_production_minus_consumption():
    r = run(FakeSession())
    for k in rl.DISPLAY_KEYS:
        assert approx(r["net"][k], r["production"][k] - r["consumption"][k]), k
    assert r["production"]["steel"] > 0 and r["consumption"]["coal"] > 0       # steel mills burn coal and iron
    assert r["net"]["food"] < 0                                                 # 5 farms cannot feed 2 big cities


def test_trade_bonus_follows_the_nations_color():
    lime = run(FakeSession())
    assert approx(lime["trade_bonus"], 9000 * 12 * lime["gross_modifier"])
    gray = FakeSession(raw_nation(color="gray"))
    assert run(gray)["trade_bonus"] == 0 and "colors" not in gray.calls
    beige = run(FakeSession(raw_nation(color="beige")))
    assert approx(beige["trade_bonus"], 85_000 * 12 * beige["gross_modifier"])


def test_open_markets_changes_the_gross_modifier():
    assert approx(run(FakeSession())["gross_modifier"], 1.01)
    assert run(FakeSession(raw_nation(domestic_policy="MANIFEST_DESTINY")))["gross_modifier"] == 1.0
    gsa = run(FakeSession(raw_nation(government_support_agency=True)))
    assert approx(gsa["gross_modifier"], 1.015)


def test_projects_are_read_from_the_nations_flags():
    assert rl.projects_of({"green_tech": True, "iron_works": True, "mass_irrigation": False}) == {
        "GREEN_TECHNOLOGIES", "IRON_WORKS"}
    base = run(FakeSession())
    gt = run(FakeSession(raw_nation(green_tech=True)))
    assert gt["building_upkeep"] > base["building_upkeep"]       # green tech: 10% cheaper resource building upkeep


def test_war_raises_soldier_food_and_unit_upkeep():
    peace = run(FakeSession())
    war = run(FakeSession(raw_nation(offensive_wars=[{"turns_left": 5}])))
    assert war["at_war"] is True and war["military_money"] < peace["military_money"]
    assert war["net"]["food"] < peace["net"]["food"]
    over = run(FakeSession(raw_nation(offensive_wars=[{"turns_left": 0}])))
    assert over["at_war"] is False


def test_treasure_bonus_counts_the_alliance_treasures():
    treasures = [{"bonus": 5, "nation": {"id": 99, "alliance_id": 7}} for _ in range(4)]
    treasures.append({"bonus": 4, "nation": {"id": 22, "alliance_id": 7}})
    r = run(FakeSession(treasures=treasures))
    assert approx(r["treasure_bonus_pct"], (math.sqrt(5 * 4) + 4) * 0.01)
    assert run(FakeSession(raw_nation(alliance_id=0)))["treasure_bonus_pct"] == 0


def test_missing_optional_data_becomes_a_visible_note_not_a_failure():
    r = run(FakeSession(fail={"radiation", "colors", "treasures", "prices"}))
    joined = " ".join(r["notes"])
    for word in ("radiation", "color bonuses", "treasure", "prices"):
        assert word in joined, word
    assert r["rads"] == 1.0 and r["trade_bonus"] == 0 and r["net_money"] != 0


def test_unknown_color_is_reported():
    r = run(FakeSession(raw_nation(color="teal")))
    assert r["trade_bonus"] == 0 and any("teal" in n for n in r["notes"])


def test_vacation_mode_nation_gets_no_treasure_bonus():
    treasures = [{"bonus": 5, "nation": {"id": 99, "alliance_id": 7}}]
    assert run(FakeSession(raw_nation(vacation_mode_turns=10), treasures=treasures))["treasure_bonus_pct"] == 0


def test_failures_of_the_core_query_are_raised():
    for session in (FakeSession(graphql_error=True), FakeSession(nation=False)):
        try:
            run(session)
        except RuntimeError:
            continue
        raise AssertionError("expected RuntimeError")


def test_conversion_uses_live_prices_then_falls_back():
    live = run(FakeSession())
    manual = live["net_money"] + sum(live["net"][k] * p for k, p in {
        "food": 100, "coal": 3000, "oil": 3500, "uranium": 25000, "iron": 3000, "bauxite": 3200, "lead": 3100,
        "gasoline": 4000, "munitions": 3300, "steel": 4700, "aluminum": 3400}.items())
    assert approx(live["converted_total"], manual)
    fallback = run(FakeSession(fail={"prices"}))
    assert any("prices" in n for n in fallback["notes"]) and fallback["converted_total"] != live["converted_total"]


def test_new_compute_revenue_falls_back_to_the_old_estimate_with_a_note():
    from utils import revenue

    old_style_nation = {"id": 22, "color": "lime", "domestic_policy": "OPEN_MARKETS", "soldiers": 1000,
                        "cities": [{"infrastructure": 1500, "land": 1500, "farm": 5, "coalmine": 2, "date": "2024-01-01T00:00:00+00:00"}]}
    result = asyncio.run(revenue.compute_revenue(old_style_nation, FakeSession(graphql_error=True)))
    assert result["engine"] == "legacy" and "fallback" in result["notes"][0]
    assert "net_money" in result and "converted_total" in result                # same keys the button reads
    ok = asyncio.run(revenue.compute_revenue(old_style_nation, FakeSession()))
    assert ok["engine"] == "locutus"


def test_a_city_summary_line_is_shown_first():
    r = run(FakeSession())
    first = r["notes"][0]
    assert first.startswith("2 cities, population ") and "avg commerce" in first and "powered 2/2" in first
    assert "income modifier x1.0100" in first
    assert r["stats"]["population"] > 0 and r["stats"]["cities"] == 2
    assert "military research upkeep not included" not in r["notes"]   # research is now included


def test_the_button_text_patch_is_in_place():
    text = open(os.path.join(os.path.dirname(__file__), "..", "cogs", "link.py"), encoding="utf-8").read()
    assert "Building Upkeep" in text and "result.get(\"notes\")" in text


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
