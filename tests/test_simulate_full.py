"""Run from the repo root AFTER applying the patch:  python tests/test_simulate_full.py

/simulate full: combined ground + air + naval odds with swap-sides buttons.
Fakes only: no Discord, network or database needed.
"""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class FakeEmbed:
    def __init__(self, kind, title, description=None):
        self.kind, self.title, self.description, self.fields = kind, title, description, []

    def add_field(self, name, value, inline=False):
        self.fields.append((name, value))


class FakeChoice:
    def __init__(self, name=None, value=None):
        self.name, self.value = name, value

    def __class_getitem__(cls, item):
        return cls


class FakeGroup:
    def __init__(self, **kw):
        pass

    def command(self, **kw):
        return lambda f: f


def _identity(*a, **k):
    return lambda f: f


class FakeView:
    def __init__(self, timeout=None):
        self.timeout, self.children = timeout, []

    def add_item(self, item):
        self.children.append(item)


class FakeButton:
    def __init__(self, label=None, style=None, disabled=False):
        self.label, self.style, self.disabled, self.callback = label, style, disabled, None


class HTTPException(Exception):
    pass


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


_commands = _mod("discord.ext.commands", Cog=type("Cog", (), {}), Bot=object)
_ext = _mod("discord.ext", commands=_commands)
_mod("discord", HTTPException=HTTPException, ext=_ext, Interaction=object, Embed=FakeEmbed,
     ButtonStyle=types.SimpleNamespace(primary="primary"),
     ui=types.SimpleNamespace(View=FakeView, Button=FakeButton),
     app_commands=types.SimpleNamespace(Group=FakeGroup, Choice=FakeChoice,
                                        describe=_identity, choices=_identity))
_mod("utils.embeds",
     info=lambda t, d=None: FakeEmbed("info", t, d),
     error=lambda t, d=None: FakeEmbed("error", t, d),
     success=lambda t, d=None: FakeEmbed("success", t, d))
NATIONS = {}


async def _resolve(client, text):
    if text == "boom":
        raise RuntimeError("api down")
    return NATIONS.get(text)


_mod("cogs.link", resolve_nation=_resolve)

from cogs import simulate as sim_mod  # noqa: E402
from utils import battle_report as br  # noqa: E402
from utils import battle_sim  # noqa: E402
from utils import battle_ui  # noqa: E402

YEMA = {"id": 11, "nation_name": "Yema", "soldiers": 500000, "tanks": 20000, "aircraft": 1500, "ships": 400}
NIGERIAA = {"id": 22, "nation_name": "NigeriaA", "soldiers": 480000, "tanks": 21000, "aircraft": 1450, "ships": 380}
NATIONS.update({"NigeriaA": NIGERIAA, "Yema": YEMA})


def sections(report):
    return dict(report["sections"])


def pcts(text):
    return [int(line.split(":")[1].strip().rstrip("%")) for line in text.splitlines()]


# ---------------------------------------------------------------- the numbers

def test_percentages_always_add_up_to_exactly_100():
    for att_soldiers in (1, 777, 12345, 100000, 480000):
        m = br.Matchup({**NIGERIAA, "soldiers": att_soldiers}, YEMA)
        for title, text in br.build_report(m)["sections"]:
            if "cannot attack" not in text:
                assert sum(pcts(text)) == 100, (att_soldiers, title)


def test_round_to_100_helper():
    assert sum(br._round_to_100([33.3, 33.3, 33.4, 0.0])) == 100
    assert br._round_to_100([100.0, 0.0, 0.0, 0.0]) == [100, 0, 0, 0]
    assert br._round_to_100([25.0, 25.0, 25.0, 25.0]) == [25, 25, 25, 25]


def test_report_matches_the_exact_odds_from_the_simulator():
    m = br.Matchup(NIGERIAA, YEMA)
    rep = sections(br.build_report(m))
    ground = battle_sim.simulate_ground(br.force_from_nation(NIGERIAA), br.force_from_nation(YEMA))
    air = battle_sim.simulate_air(br.force_from_nation(NIGERIAA), br.force_from_nation(YEMA))
    naval = battle_sim.simulate_naval(br.force_from_nation(NIGERIAA), br.force_from_nation(YEMA))
    assert rep["Ground Attack"] == br.odds_text(ground)
    assert rep["Airstrike"] == br.odds_text(air)
    assert rep["Naval Battle"] == br.odds_text(naval)
    for text, exact in ((rep["Ground Attack"], ground), (rep["Airstrike"], air), (rep["Naval Battle"], naval)):
        shown = pcts(text)
        wanted = [exact["immense_pct"], exact["mod_pct"], exact["pyr_pct"], exact["fail_pct"]]
        assert all(abs(a - b) < 1.0 for a, b in zip(shown, wanted)), (shown, wanted)   # whole-number rounding only


def test_stronger_attacker_gets_better_odds_than_the_reverse():
    strong = {**NIGERIAA, "soldiers": 900000, "tanks": 40000}
    m = br.Matchup(strong, YEMA)
    up = pcts(sections(br.build_report(m))["Ground Attack"])
    down = pcts(sections(br.build_report(m.swapped()))["Ground Attack"])
    assert up[0] > down[0] and up[3] < down[3]        # more Immense Triumph, less Utter Failure


def test_air_superiority_and_munitions_change_the_ground_odds_and_are_listed():
    base = br.Matchup(NIGERIAA, YEMA)
    with_sup = br.Matchup(NIGERIAA, YEMA, att_air_sup=True)
    unarmed = br.Matchup(NIGERIAA, YEMA, att_munitions=False)
    g = lambda m: sections(br.build_report(m))["Ground Attack"]
    assert g(with_sup) != g(base) and g(unarmed) != g(base)
    assert any("air superiority" in n for n in br.build_report(with_sup)["notes"])
    assert any("unarmed" in n for n in br.build_report(unarmed)["notes"])
    assert br.build_report(base)["notes"] == []


def test_attacker_with_nothing_to_attack_with_says_so():
    navy_less = {**NIGERIAA, "ships": 0, "aircraft": 0, "soldiers": 0, "tanks": 0}
    rep = sections(br.build_report(br.Matchup(navy_less, YEMA)))
    assert rep["Naval Battle"] == "Attacker has no ships, so it cannot attack."
    assert rep["Airstrike"] == "Attacker has no aircraft, so it cannot attack."
    assert rep["Ground Attack"] == "Attacker has no soldiers or tanks, so it cannot attack."


def test_missing_or_bad_unit_data_counts_as_zero():
    odd = {"id": 5, "nation_name": "Odd [Land]", "soldiers": None, "tanks": "x", "aircraft": -5}
    rep = br.build_report(br.Matchup(odd, YEMA))
    assert rep["attacker_name"] == "Odd (Land)"            # brackets can't break the link
    assert all("cannot attack" in t for _, t in rep["sections"])


def test_swapped_reverses_roles_and_their_flags():
    m = br.Matchup(NIGERIAA, YEMA, att_munitions=True, def_munitions=False, att_air_sup=True, def_air_sup=False)
    s = m.swapped()
    assert (s.attacker, s.defender) == (YEMA, NIGERIAA)
    assert (s.att_munitions, s.def_munitions, s.att_air_sup, s.def_air_sup) == (False, True, False, True)
    assert s.swapped() == m


# ---------------------------------------------------------------- the embed and buttons

def test_embed_layout():
    e = battle_ui.build_embed(br.Matchup(NIGERIAA, YEMA))
    assert e.title == "Battle Odds"
    assert "when [NigeriaA]" in e.description and "attacks [Yema]" in e.description
    assert "casualty estimates are not included" in e.description
    names = [n for n, _ in e.fields]
    assert names == ["Ground Attack", "Airstrike", "Naval Battle", "Forces"]
    forces = dict(e.fields)["Forces"]
    assert "480,000" in forces and "500,000" in forces


def make_view(owner=1):
    return battle_ui.BattleView(br.Matchup(NIGERIAA, YEMA), owner_id=owner)


class Resp:
    def __init__(self):
        self.edits, self.messages = [], []

    async def edit_message(self, embed=None, view=None):
        self.edits.append((embed, view))

    async def send_message(self, content=None, ephemeral=False):
        self.messages.append((content, ephemeral))


class Click:
    def __init__(self, user_id):
        self.user, self.response = types.SimpleNamespace(id=user_id), Resp()


def test_buttons_flip_sides_and_grey_out_the_current_one():
    view = make_view()
    first, second = view.children
    assert first.label == "NigeriaA attacks" and second.label == "Yema attacks"
    assert first.disabled and not second.disabled              # NigeriaA is attacking now
    click = Click(1)
    asyncio.run(second.callback(click))
    embed, _ = click.response.edits[0]
    assert "when [Yema]" in embed.description and "attacks [NigeriaA]" in embed.description
    assert not first.disabled and second.disabled
    click = Click(1)
    asyncio.run(first.callback(click))
    assert "when [NigeriaA]" in click.response.edits[0][0].description
    assert first.disabled and not second.disabled


def test_only_the_person_who_ran_it_can_switch_sides():
    view = make_view(owner=1)
    allowed = asyncio.run(view.interaction_check(Click(1)))
    other = Click(2)
    blocked = asyncio.run(view.interaction_check(other))
    assert allowed is True and blocked is False
    assert other.response.messages and other.response.messages[0][1] is True    # ephemeral notice


def test_timeout_disables_the_buttons():
    view = make_view()

    class Msg:
        def __init__(self):
            self.edited = None

        async def edit(self, view=None):
            self.edited = view

    view.message = Msg()
    asyncio.run(view.on_timeout())
    assert all(b.disabled for b in view.children) and view.message.edited is view


def test_long_nation_names_fit_the_button_label_limit():
    long_name = "X" * 200
    view = battle_ui.BattleView(br.Matchup({**NIGERIAA, "nation_name": long_name}, YEMA), owner_id=1)
    assert len(view.children[0].label) <= 80


# ---------------------------------------------------------------- the command

class Followup:
    def __init__(self):
        self.sent = []

    async def send(self, embed=None, view=None, wait=False):
        self.sent.append({"embed": embed, "view": view, "wait": wait})
        return types.SimpleNamespace(edit=None)


class Interaction:
    def __init__(self):
        async def defer():
            return None
        self.user = types.SimpleNamespace(id=7)
        self.response = types.SimpleNamespace(defer=defer)
        self.followup = Followup()


class FakePW:
    """get_nation(id) returns the full record, like the real client."""

    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    async def get_nation(self, nation_id):
        self.calls.append(nation_id)
        if self.fail:
            raise RuntimeError("api down")
        return {11: YEMA, 22: NIGERIAA}.get(nation_id)


def run_full(attacker, defender, pw=None, **kw):
    cog = sim_mod.Simulate(types.SimpleNamespace(pw_client=pw or FakePW()))
    interaction = Interaction()
    asyncio.run(cog.full(interaction, attacker, defender, **kw))
    return interaction.followup.sent


def test_command_posts_the_report_with_buttons():
    sent = run_full("NigeriaA", "Yema")
    assert len(sent) == 1 and sent[0]["wait"] is True
    assert sent[0]["embed"].title == "Battle Odds"
    view = sent[0]["view"]
    assert view.owner_id == 7 and len(view.children) == 2


def test_command_passes_the_options_through():
    view = run_full("NigeriaA", "Yema", air_superiority=FakeChoice("Attacker", "attacker"),
                    attacker_munitions=False, defender_munitions=True)[0]["view"]
    m = view.base
    assert (m.att_air_sup, m.def_air_sup, m.att_munitions, m.def_munitions) == (True, False, False, True)
    view = run_full("NigeriaA", "Yema", air_superiority=FakeChoice("Defender", "defender"))[0]["view"]
    assert (view.base.att_air_sup, view.base.def_air_sup) == (False, True)
    view = run_full("NigeriaA", "Yema")[0]["view"]
    assert (view.base.att_air_sup, view.base.def_air_sup) == (False, False)


def test_unknown_nation_and_api_errors_are_reported():
    sent = run_full("NigeriaA", "No Such Nation")
    assert sent[0]["embed"].kind == "error" and sent[0]["embed"].title == "Nation not found"
    sent = run_full("boom", "Yema")
    assert sent[0]["embed"].kind == "error" and sent[0]["embed"].title == "Lookup Failed"
    assert sent[0]["view"] is None


LIGHT = {"NigeriaA": {"id": 22, "nation_name": "NigeriaA", "leader_name": "P", "score": 7221.27},
         "Yema": {"id": 11, "nation_name": "Yema", "leader_name": "Y", "score": 6000.0}}


def test_name_lookup_without_unit_data_is_refetched_by_id():
    """The real bug: get_nation_by_name returned no military fields, so every unit showed as 0."""
    NATIONS.update(LIGHT)
    try:
        pw = FakePW()
        sent = run_full("NigeriaA", "Yema", pw=pw)
        assert sorted(pw.calls) == [11, 22]                                # both refetched by id
        forces = dict(sent[0]["embed"].fields)["Forces"]
        assert "480,000" in forces and "500,000" in forces                 # real units, not zeros
        assert all("cannot attack" not in t for n, t in sent[0]["embed"].fields if n != "Forces")
    finally:
        NATIONS.update({"NigeriaA": NIGERIAA, "Yema": YEMA})


def test_nations_that_already_have_units_are_not_refetched():
    pw = FakePW()
    run_full("NigeriaA", "Yema", pw=pw)
    assert pw.calls == []


def test_a_failed_refetch_is_an_error_not_zeros():
    NATIONS.update(LIGHT)
    try:
        sent = run_full("NigeriaA", "Yema", pw=FakePW(fail=True))
        assert sent[0]["embed"].kind == "error" and sent[0]["embed"].title == "Lookup Failed"
        assert sent[0]["view"] is None
    finally:
        NATIONS.update({"NigeriaA": NIGERIAA, "Yema": YEMA})


def test_name_lookup_query_asks_for_the_military_fields():
    import re
    src = open(os.path.join(os.path.dirname(__file__), "..", "utils", "pw_api.py"), encoding="utf-8").read()
    body = src[src.index("async def get_nation_by_name"):]
    body = body[: body.index("async def ", 10)]
    for field in ("soldiers", "tanks", "aircraft", "ships", "missiles", "nukes", "spies"):
        assert re.search(rf"\b{field}\b", body), field


def test_the_existing_simulate_commands_are_still_there():
    for name in ("air",):
        assert hasattr(sim_mod.Simulate, name)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
