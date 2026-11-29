"""Run from the repo root AFTER applying the patch:  python tests/test_watch_alliances.py

/alerts addalliance, /alerts removealliance and the polling of watched alliances.
Fakes only: no Discord, network or database needed.
"""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class _Any:
    def __getattr__(self, name):
        return _Any()

    def __call__(self, *a, **k):
        return _Any()

    def __getitem__(self, k):
        return _Any()


class FakeEmbed:
    def __init__(self, kind, title, description=None):
        self.kind, self.title, self.description = kind, title, description


class FakeChoice:
    def __init__(self, **kw):
        pass

    def __class_getitem__(cls, item):
        return cls


class FakeGroup:
    def __init__(self, **kw):
        pass

    def command(self, **kw):
        return lambda f: f


def _identity(*a, **k):
    return lambda f: f


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


class HTTPException(Exception):
    pass


_commands = _mod("discord.ext.commands", Cog=type("Cog", (), {}), Bot=_Any())
_tasks = _mod("discord.ext.tasks", loop=lambda *a, **k: (lambda f: _Any()))
_ext = _mod("discord.ext", commands=_commands, tasks=_tasks)
_d = _mod("discord", HTTPException=HTTPException, Forbidden=HTTPException, ext=_ext,
          app_commands=types.SimpleNamespace(Group=FakeGroup, Choice=FakeChoice,
                                             describe=_identity, choices=_identity))
_d.__getattr__ = lambda name: _Any()
database = _mod("utils.database", _session=None, _base_url="https://x.supabase.co")
_mod("utils.embeds",
     warning=lambda t, d=None: FakeEmbed("warning", t, d),
     success=lambda t, d=None: FakeEmbed("success", t, d),
     error=lambda t, d=None: FakeEmbed("error", t, d),
     info=lambda t, d=None: FakeEmbed("info", t, d))
_mod("utils.formatting", nation_block=lambda *a: "", format_duration=lambda *a: "",
     military_line=lambda *a: "")
_mod("utils.spy_suspects", find_possible_spy_suspects=None)
_mod("utils.spy_alerts", handle_espionage_check=None)
_mod("utils.pw_spy", probe_spy_counters=None, describe_spy_probe=None)
_mod("cogs.link", resolve_nation=None)
_mod("cogs.coalitions", is_dnr_protected=None)

from cogs import alerts as alerts_mod  # noqa: E402
from utils import watched_db  # noqa: E402


# ------------------------------------------------------------- a tiny in-memory watched_alliances table

class FakeResp:
    def __init__(self, status=200, rows=None):
        self.status, self._rows = status, rows if rows is not None else []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self._rows

    async def text(self):
        return "boom"


class FakeTable:
    def __init__(self, rows=None, fail=False):
        self.rows, self.fail, self.calls = list(rows or []), fail, []

    def _guild(self, params):
        return int(params["guild_id"].split(".", 1)[1])

    def get(self, url, params=None):
        self.calls.append(("GET", params))
        if self.fail:
            return FakeResp(500)
        g = self._guild(params)
        return FakeResp(200, [r for r in self.rows if r["guild_id"] == g])

    def post(self, url, json=None, headers=None):
        self.calls.append(("POST", json))
        if self.fail:
            return FakeResp(500)
        self.rows = [r for r in self.rows if not (
            r["guild_id"] == json["guild_id"] and r["alliance_id"] == json["alliance_id"])]
        self.rows.append(dict(json))
        return FakeResp(201)

    def delete(self, url, params=None, headers=None):
        self.calls.append(("DELETE", params))
        if self.fail:
            return FakeResp(500)
        g, a = self._guild(params), int(params["alliance_id"].split(".", 1)[1])
        gone = [r for r in self.rows if r["guild_id"] == g and r["alliance_id"] == a]
        self.rows = [r for r in self.rows if r not in gone]
        return FakeResp(200, gone)


def row(guild, aid, name):
    return {"guild_id": guild, "alliance_id": aid, "alliance_name": name}


# ------------------------------------------------------------- command harness

class Followup:
    def __init__(self):
        self.sent = []

    async def send(self, embed=None, **kw):
        self.sent.append(embed)


class Response:
    def __init__(self):
        self.sent = []

    async def defer(self, **kw):
        return None

    async def send_message(self, embed=None, **kw):
        self.sent.append(embed)


class FakeInteraction:
    guild_id = 1

    def __init__(self):
        self.followup, self.response = Followup(), Response()


class FakePWAlliance:
    def __init__(self, known=None):
        self.known = known if known is not None else {200: "Evergreen Offshore", 300: "Evergreen Extension"}

    async def get_alliance_by_id_or_name(self, key):
        if key == "boom":
            raise RuntimeError("api down")
        name = self.known.get(int(key))
        return {"id": int(key), "name": name} if name else None


def make_cog(config=None, table=None, known=None):
    database._session = table if table is not None else FakeTable()

    async def get_alerts_config(guild_id):
        return config

    database.get_alerts_config = get_alerts_config
    cog = alerts_mod.Alerts.__new__(alerts_mod.Alerts)
    cog.bot = types.SimpleNamespace(pw_client=FakePWAlliance(known))
    return cog


def run(cog, fn, **kw):
    interaction = FakeInteraction()
    asyncio.run(getattr(cog, fn)(interaction, **kw))
    return interaction


MAIN = {"alliance_id": 100}


def test_add_saves_the_alliance_with_its_name():
    table = FakeTable()
    cog = make_cog(MAIN, table)
    i = run(cog, "add_alliance", alliance_id=200)
    assert table.rows == [row(1, 200, "Evergreen Offshore")]
    e = i.followup.sent[0]
    assert e.kind == "success" and "Evergreen Offshore" in e.description
    assert "/alerts removealliance alliance_id:200" in e.description


def test_add_rejects_bad_requests_without_saving():
    table = FakeTable()
    cases = [
        (None, 200, "No Alliance Set"),                       # no main alliance configured
        (MAIN, 100, "Already Watched"),                       # the main alliance itself
        (MAIN, 999, "Alliance Not Found"),                    # unknown id
    ]
    for config, aid, title in cases:
        cog = make_cog(config, table)
        e = run(cog, "add_alliance", alliance_id=aid).followup.sent[0]
        assert e.kind == "error" and e.title == title, (aid, e.title)
    assert table.rows == []


def test_add_rejects_a_duplicate_and_a_full_list():
    table = FakeTable([row(1, 200, "Evergreen Offshore")])
    e = run(make_cog(MAIN, table), "add_alliance", alliance_id=200).followup.sent[0]
    assert e.title == "Already Watched" and len(table.rows) == 1
    full = FakeTable([row(1, 1000 + n, f"A{n}") for n in range(watched_db.MAX_WATCHED)])
    e = run(make_cog(MAIN, full), "add_alliance", alliance_id=200).followup.sent[0]
    assert e.title == "Watch List Full" and len(full.rows) == watched_db.MAX_WATCHED


def test_other_servers_lists_are_separate():
    table = FakeTable([row(2, 200, "Evergreen Offshore")])           # watched in a DIFFERENT server
    run(make_cog(MAIN, table), "add_alliance", alliance_id=200)
    assert sorted((r["guild_id"], r["alliance_id"]) for r in table.rows) == [(1, 200), (2, 200)]


def test_remove_stops_watching_only_that_alliance():
    table = FakeTable([row(1, 200, "Evergreen Offshore"), row(1, 300, "Evergreen Extension")])
    e = run(make_cog(MAIN, table), "remove_alliance", alliance_id=200).followup.sent[0]
    assert e.kind == "success" and "200" in e.description
    assert [r["alliance_id"] for r in table.rows] == [300]


def test_remove_something_not_watched_lists_what_is():
    table = FakeTable([row(1, 300, "Evergreen Extension")])
    e = run(make_cog(MAIN, table), "remove_alliance", alliance_id=999).followup.sent[0]
    assert e.kind == "error" and e.title == "Not Watched"
    assert "Evergreen Extension" in e.description and len(table.rows) == 1


def test_database_failures_are_reported_not_raised():
    e = run(make_cog(MAIN, FakeTable(fail=True)), "add_alliance", alliance_id=200).followup.sent[0]
    assert e.kind == "error"
    e = run(make_cog(MAIN, FakeTable(fail=True)), "remove_alliance", alliance_id=200).followup.sent[0]
    assert e.kind == "error"


def test_list_shows_watched_alliances():
    table = FakeTable([row(1, 200, "Evergreen Offshore"), row(1, 300, "Evergreen Extension")])
    cfg = {"alliance_id": 100, "auto_counter_enabled": True}
    e = run(make_cog(cfg, table), "list_config").response.sent[0]
    assert "Also watching" in e.description
    assert "Evergreen Offshore (`200`)" in e.description and "Evergreen Extension (`300`)" in e.description
    e = run(make_cog(cfg, FakeTable()), "list_config").response.sent[0]
    assert "Also watching" not in e.description                  # nothing watched: no clutter
    e = run(make_cog(cfg, FakeTable(fail=True)), "list_config").response.sent[0]
    assert e.title == "Alert Configuration"                      # a database error never breaks /alerts list


# ------------------------------------------------------------- polling

class FakePW:
    def __init__(self, fail_ids=()):
        self.members_calls, self.war_calls, self.fail_ids = [], [], set(fail_ids)

    async def get_alliance_members(self, aid):
        self.members_calls.append(aid)
        if aid in self.fail_ids:
            raise RuntimeError("alliance api error")
        return [{"id": aid * 10, "nation_name": f"N{aid}"}]

    async def get_active_wars(self, aid, fresh=False):
        self.war_calls.append(aid)
        return [{"id": aid * 100, "_side": "defense", "def_id": aid * 10,
                 "attacker": {"alliance_id": 7}, "defender": {"alliance_id": aid}}]


def poll(config, table, ally_rows=(), fail_ids=()):
    database._session = table

    async def list_coalitions(guild_id, bloc):
        return list(ally_rows)

    database.list_coalitions = list_coalitions
    cog = alerts_mod.Alerts.__new__(alerts_mod.Alerts)
    cog.bot = types.SimpleNamespace(pw_client=FakePW(fail_ids))
    cog._members_by_guild = {}
    handled, spied = [], []

    async def handle_war(guild_id, cfg, war, is_counter=False):
        handled.append(war["id"])

    async def handle_spy(guild_id, cfg, member, our_alliance_id):
        spied.append((member["id"], our_alliance_id))

    cog._handle_war, cog._handle_espionage_check = handle_war, handle_spy
    asyncio.run(cog._poll_guild(1, dict(config)))
    return cog, handled, spied


def test_poll_covers_the_main_alliance_and_every_watched_one():
    table = FakeTable([row(1, 200, "Offshore"), row(1, 300, "Extension")])
    cog, handled, spied = poll({"alliance_id": 100}, table)
    assert cog.bot.pw_client.members_calls == [100, 200, 300]
    assert cog.bot.pw_client.war_calls == [100, 200, 300]
    assert sorted(handled) == [10000, 20000, 30000]              # wars from all three alliances alert
    assert sorted(m["id"] for m in cog._members_by_guild[1]) == [1000, 2000, 3000]
    assert sorted(s[0] for s in spied) == [1000, 2000, 3000]     # spy checks too
    assert {s[1] for s in spied} == {100}                        # still keyed to the main alliance


def test_poll_does_not_poll_an_alliance_twice():
    table = FakeTable([row(1, 100, "Main"), row(1, 400, "Ally and watched"), row(1, 500, "Extra")])
    cog, _, _ = poll({"alliance_id": 100, "include_allied_alliances": True}, table,
                     ally_rows=[{"alliance_id": 400}])
    assert cog.bot.pw_client.members_calls == [100, 400, 500]


def test_poll_without_a_watch_list_is_unchanged():
    cog, handled, _ = poll({"alliance_id": 100}, FakeTable())
    assert cog.bot.pw_client.members_calls == [100] and handled == [10000]


def test_other_servers_watch_lists_are_not_polled():
    cog, _, _ = poll({"alliance_id": 100}, FakeTable([row(2, 200, "Someone else's")]))
    assert cog.bot.pw_client.members_calls == [100]


def test_watch_list_failure_never_stops_the_main_alliance():
    cog, handled, _ = poll({"alliance_id": 100}, FakeTable(fail=True))
    assert cog.bot.pw_client.members_calls == [100] and handled == [10000]


def test_one_failing_watched_alliance_does_not_block_the_others():
    table = FakeTable([row(1, 200, "Offshore"), row(1, 300, "Extension")])
    cog, handled, _ = poll({"alliance_id": 100}, table, fail_ids=[200])
    assert sorted(handled) == [10000, 30000]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
