"""Run from the repo root AFTER applying the patch:  python tests/test_whois_persistent.py

Fakes only (no Discord, network or database). Covers the permanent /whois buttons: the button ids,
the layout, clicks on a button rebuilt from nothing but its id (what happens after a restart),
fresh data on every click, errors, and that Revenue / Timers / Projects still use the old handlers.
"""
import asyncio
import logging
import os
import re
import sys
import types

logging.getLogger("evergreen.whois").setLevel(logging.CRITICAL)   # the failure tests log on purpose

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ---- a small stand-in for discord.py 2.4 -------------------------------------------------------------
class FakeEmbed:
    def __init__(self, title=None, url=None, color=None, description=None):
        self.title, self.url, self.description, self.fields, self.footer = title, url, description, [], None

    def add_field(self, name, value, inline=False):
        self.fields.append((name, value))

    def set_footer(self, text=None):
        self.footer = text


class ButtonStyle:
    primary, secondary = "primary", "secondary"


class Button:
    def __init__(self, *, label=None, style="secondary", emoji=None, custom_id=None, row=None, disabled=False):
        self.label, self.style, self.emoji, self.custom_id, self.row, self.disabled = (
            label, style, emoji, custom_id, row, disabled)


class DynamicItem:
    def __class_getitem__(cls, _):
        return cls

    def __init_subclass__(cls, *, template=None, **kw):
        cls.__template__ = re.compile(template) if template else None

    def __init__(self, item):
        self.item = item
        self.row = None          # like discord.py: the outer item's row is what the layout uses

    custom_id = property(lambda s: s.item.custom_id)
    label = property(lambda s: s.item.label)
    style = property(lambda s: s.item.style)
    emoji = property(lambda s: s.item.emoji)
    disabled = property(lambda s: s.item.disabled)


class View:
    def __init__(self, *, timeout=180):
        self.timeout, self.children = timeout, []

    def add_item(self, item):
        self.children.append(item)


def _stub(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


_ui = types.SimpleNamespace(DynamicItem=DynamicItem, Button=Button, View=View)
_stub("discord", Embed=FakeEmbed, ButtonStyle=ButtonStyle, ui=_ui, Interaction=object)
_stub("utils.database")
_stub("utils.embeds", FOOTER_TEXT="Evergreen Tech",
      error=lambda t, m: FakeEmbed(title=t, description=m))

# the permanent buttons import cogs.link late; give them a stand-in with the same shape
CALLS = []


class FakeWhoisView:
    REVENUE_FAILS = False

    def __init__(self, nation):
        self.nation = nation

    async def revenue_button(self, interaction, button):          # the real one defers, then replies
        await interaction.response.defer(ephemeral=True)
        CALLS.append(("revenue", self.nation["id"], interaction.client.http_session))
        if FakeWhoisView.REVENUE_FAILS:                            # ...and reports a failure as plain text
            await interaction.followup.send("Error calculating revenue: `boom`", ephemeral=True)
            return
        await interaction.followup.send(embed=FakeEmbed(title="Nation Revenue"), ephemeral=True)

    async def timers_button(self, interaction, button):           # the real ones reply directly
        CALLS.append(("timers", self.nation["id"], None))
        await interaction.response.send_message(embed=FakeEmbed(title="Nation Timers"), ephemeral=True)

    async def projects_button(self, interaction, button):
        CALLS.append(("projects", self.nation["id"], None))
        await interaction.response.send_message(embed=FakeEmbed(title="Projects"), ephemeral=True)


def _fake_build_nation_embed(nation, off, dfn, member):
    e = FakeEmbed(title=nation["nation_name"])
    e.description = f"overview off={off} def={dfn} member={getattr(member, 'name', None)}"
    return e


_cogs = _stub("cogs")
_link = _stub("cogs.link", WhoisView=FakeWhoisView, build_nation_embed=_fake_build_nation_embed)
_cogs.link = _link

from utils import whois_persistent as wp  # noqa: E402
from utils import whois_tabs as wt  # noqa: E402

TEMPLATE = wp.WhoisButton.__template__


# ---- fakes for a click ---------------------------------------------------------------------------------
def city(i, powered=True):
    return {"id": str(i), "name": f"C{i}", "date": f"2024-01-{i % 28 + 1:02d}", "infrastructure": 3000, "land": 4000,
            "powered": powered, "barracks": 5, "factory": 5, "hangar": 5, "drydock": 3}


class FakePW:
    def __init__(self, cities=12, fail=False, missing=False):
        self.n, self.fail, self.missing, self.get_nation_calls, self.queries = cities, fail, missing, 0, []
        self.nation = {"id": 756196, "nation_name": "NigeriaA", "pirate_economy": True,
                       "offensive_wars": [], "defensive_wars": [{"turns_left": 5}, {"turns_left": 0}]}

    async def get_nation(self, nation_id):
        self.get_nation_calls += 1
        if self.fail:
            raise RuntimeError("API down")
        return None if self.missing else dict(self.nation)

    async def _query(self, query, variables=None):
        self.queries.append(query)
        if self.fail:
            raise RuntimeError("API down")
        if "military_research" in query:
            return {"nations": {"data": [{"id": 1, "soldiers": 10, "tanks": 9, "aircraft": 8, "ships": 7, "missiles": 2,
                                          "nukes": 1, "spies": 5,
                                          "military_research": {"ground_capacity": 0, "air_capacity": 10,
                                                                "naval_capacity": 1},
                                          "cities": [city(i) for i in range(1, self.n + 1)]}]}}
        if "offensive_wars" in query:
            return {"nations": {"data": [{"id": 1, "offensive_wars": [], "defensive_wars": []}]}}
        return {"nations": {"data": [{"id": 1, "cities": [city(i) for i in range(1, self.n + 1)]}]}}


class FakeInteraction:
    def __init__(self, pw, guild_members=None):
        self.client = types.SimpleNamespace(pw_client=pw, http_session="session")
        self.guild = types.SimpleNamespace(get_member=lambda uid: (guild_members or {}).get(uid))
        self.deferred, self.edits, self.followups, self.sent = [], [], [], []
        self._done = False
        self.response = types.SimpleNamespace(defer=self._defer, send_message=self._send_message,
                                              is_done=lambda: self._done)
        self.followup = types.SimpleNamespace(send=self._followup)

    async def _defer(self, **kw):
        self._done = True
        self.deferred.append(kw)

    async def _send_message(self, *a, **kw):
        self._done = True
        self.sent.append(kw)

    async def _followup(self, *a, **kw):
        self.followups.append(kw)

    async def edit_original_response(self, **kw):
        self.edits.append(kw)


def click(custom_id, pw, **kw):
    """What Discord + discord.py do for a click: match the id, rebuild the button, run its callback."""
    match = TEMPLATE.fullmatch(custom_id)
    assert match, custom_id
    interaction = FakeInteraction(pw, **kw)
    button = asyncio.run(wp.WhoisButton.from_custom_id(interaction, None, match))
    asyncio.run(button.callback(interaction))
    return interaction


def ids(view):
    return [c.custom_id for c in view.children]


NATION = {"id": 756196, "offensive_wars": [], "defensive_wars": [{"turns_left": 3}, {"turns_left": 8}]}


# ---- ids and layout ---------------------------------------------------------------------------------------
def test_custom_ids_round_trip_and_stay_short():
    cid = wp.make_custom_id("military", 756196, 1234567890123456789, 3)
    assert cid == "whois:military:756196:1234567890123456789:3" and len(cid) < 100
    m = TEMPLATE.fullmatch(cid)
    assert (m["tab"], m["nation"], m["user"], m["page"]) == ("military", "756196", "1234567890123456789", "3")
    assert wp.make_custom_id("wars", 5) == "whois:wars:5:0:0"
    assert TEMPLATE.fullmatch("something:else") is None


def test_view_has_no_timeout_and_the_right_buttons():
    view = wp.build_view(NATION, "military", user_id=42)
    assert view.timeout is None
    assert [c.label for c in view.children] == [
        "Overview", "Military", "Cities", "Wars (2)", "Revenue", "Timers", "Projects"]
    assert [c.row for c in view.children] == [0, 0, 0, 0, 1, 1, 1]
    assert ids(view)[0] == "whois:overview:756196:42:0" and len(set(ids(view))) == 7
    assert [c.style for c in view.children] == ["secondary", "primary"] + ["secondary"] * 5


def test_every_tab_marks_itself_active():
    assert wp.TABS == ("overview", "military", "cities", "wars", "revenue", "timers", "projects")
    for index, tab in enumerate(wp.TABS):
        styles = [c.style for c in wp.build_view(NATION, tab).children[:7]]
        assert styles.count("primary") == 1 and styles[index] == "primary", tab


def test_revenue_has_the_same_colors_as_every_other_tab():
    for active in wp.TABS:
        children = {c.label.split(" ")[0]: c for c in wp.build_view(NATION, active).children}
        assert children["Revenue"].style == ("primary" if active == "revenue" else "secondary")


def test_page_buttons_only_for_a_long_cities_list():
    assert len(wp.build_view(NATION, "cities", pages=1).children) == 7
    assert len(wp.build_view(NATION, "wars", pages=3).children) == 7
    first = wp.build_view(NATION, "cities", user_id=7, page=0, pages=3).children
    prev, nxt = first[-2], first[-1]
    assert (prev.label, nxt.label) == ("◀", "▶") and prev.emoji is None and nxt.emoji is None
    assert prev.disabled and not nxt.disabled
    assert prev.custom_id == "whois:cities:756196:7:0" and nxt.custom_id == "whois:cities:756196:7:1"
    last = wp.build_view(NATION, "cities", page=2, pages=3).children
    assert not last[-2].disabled and last[-1].disabled and last[-2].custom_id.endswith(":1")


# ---- clicks ------------------------------------------------------------------------------------------------
def test_a_click_defers_fetches_fresh_data_and_edits_the_message():
    pw = FakePW()
    i = click(wp.make_custom_id("military", 756196, 0, 0), pw)
    assert i.deferred == [{}] and len(i.edits) == 1 and not i.followups
    assert i.edits[0]["embed"].title == "NigeriaA · Military"
    assert pw.get_nation_calls == 1 and any("military_research" in q for q in pw.queries)
    view = i.edits[0]["view"]
    assert view.timeout is None and view.children[1].style == "primary"


def test_every_click_fetches_again_nothing_is_cached_in_memory():
    pw = FakePW()
    for _ in range(3):
        click(wp.make_custom_id("wars", 756196), pw)
    assert pw.get_nation_calls == 3 and sum("offensive_wars" in q for q in pw.queries) == 3


def test_each_tab_shows_its_own_embed():
    pw = FakePW()
    titles = {}
    for tab in ("military", "cities", "wars"):
        titles[tab] = click(wp.make_custom_id(tab, 756196), pw).edits[0]["embed"].title
    assert titles == {"military": "NigeriaA · Military", "cities": "NigeriaA · Cities", "wars": "NigeriaA · Wars"}


def test_overview_shows_the_linked_member_and_live_war_counts():
    member = types.SimpleNamespace(name="Prosper")
    i = click(wp.make_custom_id("overview", 756196, 42, 0), FakePW(), guild_members={42: member})
    assert i.edits[0]["embed"].description == "overview off=0 def=1 member=Prosper"
    j = click(wp.make_custom_id("overview", 756196, 0, 0), FakePW())
    assert j.edits[0]["embed"].description.endswith("member=None")


def test_cities_pages_follow_the_page_in_the_button():
    pw = FakePW(cities=65)
    first = click(wp.make_custom_id("cities", 756196, 0, 0), pw).edits[0]
    assert "Page 1/3" in first["embed"].footer and first["view"].children[-2].disabled
    third = click(wp.make_custom_id("cities", 756196, 0, 2), pw).edits[0]
    assert "Page 3/3" in third["embed"].footer and third["view"].children[-1].disabled
    far = click(wp.make_custom_id("cities", 756196, 0, 99), pw).edits[0]            # stale id: clamped
    assert "Page 3/3" in far["embed"].footer
    small = click(wp.make_custom_id("cities", 756196, 0, 0), FakePW(cities=10)).edits[0]
    assert len(small["view"].children) == 7


def test_a_failed_lookup_is_reported_privately_and_the_message_is_left_alone():
    for pw in (FakePW(fail=True), FakePW(missing=True)):
        i = click(wp.make_custom_id("cities", 756196), pw)
        assert i.edits == [] and len(i.followups) == 1 and i.followups[0]["ephemeral"] is True
        assert i.followups[0]["embed"].title == "Could Not Load"


# ---- Revenue / Timers / Projects: the old handlers, shown in the message ------------------------------------
def test_revenue_timers_projects_are_tabs_that_edit_the_message():
    expected = {"revenue": "Nation Revenue", "timers": "Nation Timers", "projects": "Projects"}
    for tab, title in expected.items():
        CALLS.clear()
        i = click(wp.make_custom_id(tab, 756196, 7), FakePW())
        assert i.deferred == [{}], tab                               # one public defer, like every tab
        assert i.sent == [] and i.followups == [], tab              # nothing private is posted
        assert len(i.edits) == 1 and i.edits[0]["embed"].title == title
        view = i.edits[0]["view"]
        assert view.timeout is None and len(view.children) == 7
        assert [c.style for c in view.children].count("primary") == 1
        assert [c.label for c in view.children if c.style == "primary"] == [tab.title()]
        assert CALLS == [(tab, 756196, "session" if tab == "revenue" else None)]


def test_a_revenue_failure_is_reported_privately_and_the_message_is_left_alone():
    FakeWhoisView.REVENUE_FAILS = True
    try:
        i = click(wp.make_custom_id("revenue", 756196), FakePW())
    finally:
        FakeWhoisView.REVENUE_FAILS = False
    assert i.edits == [] and len(i.followups) == 1 and i.followups[0]["ephemeral"] is True
    assert i.followups[0]["embed"].title == "Could Not Load"
    assert "Error calculating revenue" in i.followups[0]["embed"].description


def test_a_failed_lookup_for_the_old_handlers_is_reported_privately():
    for tab in wp.OLD_HANDLER_TABS:
        i = click(wp.make_custom_id(tab, 756196), FakePW(fail=True))
        assert i.edits == [] and len(i.followups) == 1 and i.followups[0]["embed"].title == "Could Not Load"


def test_old_buttons_from_before_this_change_still_work_as_tabs():
    """Messages posted earlier have revenue/timers/projects buttons with the same ids."""
    i = click("whois:timers:756196:0:0", FakePW())
    assert i.edits[0]["embed"].title == "Nation Timers" and i.followups == []


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
