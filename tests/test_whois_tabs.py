"""Run from the repo root AFTER applying the patch:  python tests/test_whois_tabs.py

Fakes only (no Discord or network). Covers the Cities and Wars tabs of /whois: the table, paging,
the summary, the wars layout from the Politics & War bot screenshot, and field-drop retries.
"""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class FakeEmbed:
    def __init__(self, title=None, url=None, color=None, description=None):
        self.title, self.url, self.color, self.description = title, url, color, description
        self.fields, self.footer = [], None

    def add_field(self, name, value, inline=False):
        self.fields.append((name, value))

    def set_footer(self, text=None):
        self.footer = text


def _stub(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


_stub("discord", Embed=FakeEmbed)
_stub("utils.embeds", FOOTER_TEXT="Evergreen Tech")

from utils import whois_tabs as wt  # noqa: E402


def city(i, name, infra, land, powered=True, b=5, f=5, h=5, d=3, date=None):
    return {"id": str(i), "name": name, "date": date or f"2024-01-{i:02d}", "infrastructure": infra,
            "land": land, "powered": powered, "barracks": b, "factory": f, "hangar": h, "drydock": d}


SAMPLE = [city(1, "Abuja", 2844, 5000, b=0, f=2), city(2, "Imo state", 3000, 5000),
          city(3, "Lagos", 2375, 4000, powered=False, b=0, f=2)]


def many(n):
    return [city(i + 1, f"City {i + 1}", 3000, 4000) for i in range(n)]


# --- the Cities table ---------------------------------------------------------------------------
def test_table_matches_the_layout_of_the_screenshot():
    lines = wt.format_cities_table(SAMPLE).splitlines()
    assert lines[0].split() == ["#", "City", "Infra", "Land"] and lines[1] == "⚡ B/F/H/D"
    assert lines[2].split() == ["1", "Abuja", "2,844", "5,000"] and lines[3] == "✓ 0/2/5/3"
    assert lines[4].split()[:3] == ["2", "Imo", "state"] and lines[5] == "✓ 5/5/5/3"
    assert lines[7] == "✗ 0/2/5/3"                      # Lagos is unpowered
    assert len(lines) == 2 + 2 * len(SAMPLE)


def test_missing_data_shows_question_marks_not_a_crash():
    row = wt.format_cities_table([{"id": 1, "name": "X", "infrastructure": 1500}]).splitlines()
    assert row[2].split() == ["1", "X", "1,500", "0"] and row[3] == "? ?/?/?/?"


def test_summary_matches_the_screenshot_fields():
    s = wt.city_summary(SAMPLE)
    assert s["count"] == 3 and s["unpowered"] == 1 and s["max_infra"] == 3000
    assert round(s["avg_infra"]) == 2740
    assert wt.city_summary([]) == {"count": 0, "avg_infra": 0.0, "max_infra": 0.0, "unpowered": 0}


def test_paging_for_big_nations():
    cities = many(65)
    assert wt.page_count(cities) == 3 and wt.page_count([]) == 1 and wt.page_count(many(30)) == 1
    assert wt.page_count(many(31)) == 2
    third = wt.format_cities_table(cities, 2).splitlines()
    assert third[2].split()[0] == "61" and third[-2].split()[0] == "65"
    assert wt.format_cities_table(cities, 99) == wt.format_cities_table(cities, 2)    # clamped
    assert wt.format_cities_table(cities, -4) == wt.format_cities_table(cities, 0)


def test_cities_embed_has_table_summary_and_page_footer():
    e = wt.build_cities_embed({"id": 756196, "nation_name": "NigeriaA"}, many(65), 1)
    assert e.title == "NigeriaA · Cities" and e.url.endswith("id=756196")
    assert e.description.startswith("```\n") and e.description.endswith("\n```")
    assert [n for n, _ in e.fields] == ["Cities", "Avg. infra", "Unpowered"]
    assert dict(e.fields)["Cities"] == "65" and dict(e.fields)["Avg. infra"] == "3,000 (max 3,000)"
    assert "Page 2/3" in e.footer and "Nation ID 756196" in e.footer and "Evergreen Tech" in e.footer
    assert len(e.description) < 4000
    single = wt.build_cities_embed({"id": 1, "nation_name": "A"}, SAMPLE)
    assert "Page" not in single.footer
    assert wt.build_cities_embed({"id": 1}, []).description == "No cities found."


def test_city_names_cannot_break_the_code_block():
    t = wt.format_cities_table([city(1, "bad`name```here", 1000, 1000)])
    assert "`" not in t


# --- fetching ----------------------------------------------------------------------------------------
class FakeClient:
    def __init__(self, replies):
        self.replies, self.queries = list(replies), []

    async def _query(self, query, variables=None):
        self.queries.append(query)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _cities_reply(cities):
    return {"nations": {"data": [{"id": 1, "cities": cities}]}}


def test_cities_are_sorted_oldest_first():
    cities = [city(2, "Second", 1, 1, date="2024-02-01"), city(1, "First", 1, 1, date="2024-01-01")]
    got = asyncio.run(wt.fetch_cities(FakeClient([_cities_reply(cities)]), 756196))
    assert [c["name"] for c in got] == ["First", "Second"]


def test_rejected_optional_field_is_dropped_and_retried():
    err = RuntimeError('[{\'message\': \'Cannot query field "barracks" on type "City".\'}]')
    client = FakeClient([err, _cities_reply([{"id": 1, "name": "A", "infrastructure": 5}])])
    got = asyncio.run(wt.fetch_cities(client, 1))
    assert len(client.queries) == 2 and "barracks" in client.queries[0] and "barracks" not in client.queries[1]
    assert got[0]["name"] == "A"


def test_required_field_errors_and_other_errors_are_not_swallowed():
    for message in ('Cannot query field "infrastructure" on type "City"', "server exploded"):
        try:
            asyncio.run(wt.fetch_cities(FakeClient([RuntimeError(message)]), 1))
            raised = False
        except RuntimeError:
            raised = True
        assert raised, message


WAR = dict(att_id=900, def_id=756196, att_resistance=78, def_resistance=80, ground_control=None,
           air_superiority=None, naval_blockade=756196, war_type="ATTRITION", turns_left=56)


def _wars_reply(off, dfn):
    return {"nations": {"data": [{"id": 756196, "offensive_wars": off, "defensive_wars": dfn}]}}


def test_only_active_wars_come_back():
    dead = dict(WAR, id=1, turns_left=0)
    live = dict(WAR, id=2, attacker={"id": 5, "nation_name": "E", "alliance": None})
    got = asyncio.run(wt.fetch_wars(FakeClient([_wars_reply([dead], [dead, live])]), 756196))
    assert got["offensive"] == [] and [w["id"] for w in got["defensive"]] == [2]


def test_alliance_acronym_is_dropped_if_the_api_rejects_it():
    err = RuntimeError('Cannot query field "acronym" on type "Alliance".')
    client = FakeClient([err, _wars_reply([], [])])
    asyncio.run(wt.fetch_wars(client, 756196))
    assert "acronym" in client.queries[0] and "acronym" not in client.queries[1]


# --- the Wars tab, rebuilt from the screenshot --------------------------------------------------------------
def _enemy(i, name, acronym):
    return {"id": i, "nation_name": name, "alliance": {"name": f"{name} Alliance", "acronym": acronym}}


def _screenshot_wars():
    return {"offensive": [], "defensive": [
        dict(WAR, id=2760966, attacker=_enemy(11, "Danger Zone", "SWMG"), att_resistance=78, def_resistance=80),
        dict(WAR, id=2760967, attacker=_enemy(12, "Ravenwatch PMC", "ICS"), war_type="RAID",
             att_resistance=72, def_resistance=70, ground_control=12),
        dict(WAR, id=2760980, attacker=_enemy(13, "Elgatocato", "ICS"), att_resistance=72, def_resistance=70,
             ground_control=13)]}


def test_wars_embed_matches_the_screenshot():
    nation = {"id": 756196, "nation_name": "NigeriaA", "pirate_economy": True}
    e = wt.build_wars_embed(nation, _screenshot_wars())
    text = e.description
    assert e.title == "NigeriaA · Wars"
    assert "⚔️ **Offensive (0/6)**\n*None*" in text and "🛡️ **Defensive (3/3)**" in text
    assert "[#2760966](https://politicsandwar.com/nation/war/timeline/war=2760966) vs [Danger Zone]" in text
    assert "(SWMG)" in text and "(ICS)" in text
    assert "└ Attrition · 56 turns left · resistance 80 vs 78 · NB✅" in text
    assert "└ Raid · 56 turns left · resistance 70 vs 72 · GC❌ NB✅" in text
    assert "└ Attrition · 56 turns left · resistance 70 vs 72 · GC❌ NB✅" in text
    legend = dict(e.fields)["Legend"]
    assert "GC ground control" in legend and "✅ held by this nation" in legend


def test_offensive_wars_use_our_resistance_first():
    nation = {"id": 756196, "nation_name": "NigeriaA"}
    war = dict(WAR, id=5, att_resistance=90, def_resistance=33, ground_control=756196, naval_blockade=0,
               defender=_enemy(20, "Target", "TGT"))
    e = wt.build_wars_embed(nation, {"offensive": [war], "defensive": []})
    assert "Offensive (1/5)" in e.description and "Defensive (0/3)" in e.description
    assert "resistance 90 vs 33 · GC✅" in e.description and "NB" not in e.description.split("Defensive")[0]


def test_missing_alliance_and_fields_do_not_crash():
    war = {"id": 7, "turns_left": 3, "att_id": 1, "def_id": 2, "attacker": {"id": 9, "nation_name": "Lone"}}
    e = wt.build_wars_embed({"id": 2, "nation_name": "N"}, {"offensive": [], "defensive": [war]})
    assert "└ War · 3 turns left" in e.description and "resistance" not in e.description
    assert "[Lone](https://politicsandwar.com/nation/id=9)" in e.description and "(None)" not in e.description


def test_slots_and_button_count():
    assert wt.war_slots({}) == (5, 3)
    assert wt.war_slots({"pirate_economy": True}) == (6, 3)
    assert wt.war_slots({"pirate_economy": True, "advanced_pirate_economy": True}) == (7, 3)
    nation = {"offensive_wars": [{"turns_left": 0}, {"turns_left": 4}], "defensive_wars": [{"turns_left": 9}]}
    assert wt.count_active_wars(nation) == 2 and wt.count_active_wars({}) == 0


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
