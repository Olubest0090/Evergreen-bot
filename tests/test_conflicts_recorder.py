"""Recorder state machine: dedupe, restart recovery, end detection, backoff.

Uses an in-memory fake database and a fake Politics & War client. Discord (and the
bot's own database/embeds modules) are stubbed only if they cannot be imported, so
this runs with or without discord.py installed. It does NOT talk to Discord or Supabase.

Run with:  python tests/test_conflicts_recorder.py   (or pytest)
"""
import asyncio
import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


def _stub_missing():
    try:
        import discord  # noqa: F401
    except ImportError:
        class _Loop:
            def __init__(self, fn): self.fn = fn
            def start(self, *a, **k): pass
            def cancel(self): pass
            def before_loop(self, f): return f

        def passthrough(*a, **k):
            return lambda f: f

        class Group:
            def __init__(self, *a, **k): pass
            def command(self, *a, **k): return lambda f: f

        class Choice:
            def __init__(self, name=None, value=None): self.name, self.value = name, value
            def __class_getitem__(cls, item): return cls

        class Range:
            def __class_getitem__(cls, item): return int

        d = types.ModuleType("discord")
        for n in ("Interaction", "Member", "Embed", "SelectOption"):
            setattr(d, n, type(n, (), {"__init__": lambda self, *a, **k: None}))
        d.ui = types.SimpleNamespace(
            View=type("View", (), {"__init__": lambda self, *a, **k: None}),
            Select=type("Select", (), {"__init__": lambda self, *a, **k: None}),
        )
        d.app_commands = types.SimpleNamespace(Group=Group, Choice=Choice, Range=Range, describe=passthrough,
                                               choices=passthrough, autocomplete=passthrough)
        ext = types.ModuleType("discord.ext")
        cmds = types.ModuleType("discord.ext.commands")
        cmds.Cog, cmds.Bot = type("Cog", (), {}), type("Bot", (), {})
        tsk = types.ModuleType("discord.ext.tasks")
        tsk.loop = lambda **k: (lambda fn: _Loop(fn))
        ext.commands, ext.tasks = cmds, tsk
        sys.modules.update({"discord": d, "discord.ext": ext, "discord.ext.commands": cmds,
                            "discord.ext.tasks": tsk})
        d.ext = ext
        sys.modules["discord.app_commands"] = d.app_commands
    for name in ("utils.database", "utils.watched_db", "utils.embeds"):
        try:
            __import__(name)
        except Exception:
            mod = types.ModuleType(name)
            mod._session, mod._base_url = None, ""
            sys.modules[name] = mod
            setattr(sys.modules["utils"], name.split(".")[1], mod)


import utils  # noqa: E402,F401
_stub_missing()
from utils import conflict_db, database, watched_db  # noqa: E402
from cogs import conflicts as cg  # noqa: E402

GUILD = 1


class FakeDb:
    def __init__(self):
        self.wars, self.conflicts, self.alliances = {}, [], {}
        self.insert_calls = 0

    async def list_active_wars(self, guild_id):
        return [dict(r) for (g, _), r in self.wars.items() if g == guild_id and r["status"] == "active"]

    async def insert_war_if_new(self, row):
        self.insert_calls += 1
        self.wars.setdefault((row["guild_id"], row["war_id"]), dict(row))

    async def finalize_war(self, guild_id, war_id, fields):
        r = self.wars.get((guild_id, war_id))
        if not r or r["status"] != "active":
            return False
        r.update(fields)
        return True

    async def list_conflicts(self, guild_id, statuses=None):
        return [c for c in self.conflicts if not statuses or c["status"] in statuses]

    async def list_conflict_alliances(self, cid):
        return [{"alliance_id": a, "role": role} for a, role in self.alliances.get(cid, {}).items()]

    async def list_unassigned_wars(self, guild_id):
        return [dict(r) for r in self.wars.values() if r.get("conflict_id") is None]

    async def set_war_conflict(self, guild_id, war_id, cid):
        r = self.wars[(guild_id, war_id)]
        if r.get("conflict_id") is None:
            r["conflict_id"] = cid


class FakePw:
    def __init__(self):
        self.active, self.war_data, self.nation_data, self.queries = {}, {}, {}, []

    async def get_active_wars(self, aid):
        v = self.active.get(aid, [])
        if isinstance(v, Exception):
            raise v
        return list(v)

    async def _query(self, query, variables):
        self.queries.append(query)
        key = variables["id"][0]
        if "nations(" in query:
            n = self.nation_data.get(key)
            return {"nations": {"data": [n] if n else []}}
        w = self.war_data.get(key)
        return {"wars": {"data": [w] if w else []}}


def api_war(wid=9001, att=1, dfn=2, att_a=100, def_a=200):
    return {"id": str(wid), "war_type": "ORDINARY", "att_id": str(att), "def_id": str(dfn),
            "attacker": {"id": str(att), "nation_name": "Alpha", "alliance_id": str(att_a), "alliance": {"name": "Evergreen"}},
            "defender": {"id": str(dfn), "nation_name": "Beta", "alliance_id": str(def_a), "alliance": {"name": "Enemy"}}}


def attacks_won():
    return [
        {"id": 1, "date": "2026-12-05T10:00:00+00:00", "type": "GROUND", "att_id": 1, "def_id": 2,
         "infra_destroyed_value": 1500, "moneystolen": 200, "attcas1": 4, "attcas2": 0, "defcas1": 30, "defcas2": 0},
        {"id": 2, "date": "2026-12-05T11:00:00+00:00", "type": "AIRVINFRA", "att_id": 2, "def_id": 1,
         "infra_destroyed_value": 400, "moneystolen": 0, "attcas1": 2, "attcas2": 0, "defcas1": 1, "defcas2": 0},
        {"id": 3, "date": "2026-12-05T12:00:00+00:00", "type": "VICTORY", "att_id": 1, "def_id": 2, "victor": 1,
         "infra_destroyed_value": 0, "moneystolen": 0},
    ]


def make(fake=None, pw=None):
    fake, pw = fake or FakeDb(), pw or FakePw()
    for name in ("list_active_wars", "insert_war_if_new", "finalize_war", "list_conflicts",
                 "list_conflict_alliances", "list_unassigned_wars", "set_war_conflict"):
        setattr(conflict_db, name, getattr(fake, name))

    async def none(*a, **k):
        return []
    watched_db.list_watched = none
    database.list_coalitions = none
    cog = cg.Conflicts.__new__(cg.Conflicts)
    cog.bot = types.SimpleNamespace(pw_client=pw)
    cog._init_state()
    return cog, fake, pw


CONFIG = {"guild_id": GUILD, "alliance_id": 100}


def run(coro):
    return asyncio.run(coro)


def test_war_recorded_once_across_cycles_and_restart():
    async def go():
        cog, fake, pw = make()
        pw.active[100] = [api_war()]
        for _ in range(3):
            await cog._record_guild(GUILD, CONFIG)
        assert len(fake.wars) == 1 and fake.insert_calls == 1
        # restart: fresh cog, same database
        cog2, _, _ = make(fake, pw)
        await cog2._record_guild(GUILD, CONFIG)
        assert len(fake.wars) == 1 and fake.insert_calls == 1
    run(go())


def test_new_war_is_attached_to_matching_active_conflict():
    async def go():
        fake = FakeDb()
        fake.conflicts = [{"id": 5, "status": "active", "start_date": "2026-12-01", "end_date": None, "name": "Shadowfall"}]
        fake.alliances = {5: {100: "friendly", 200: "enemy"}}
        cog, fake, pw = make(fake)
        pw.active[100] = [api_war()]
        await cog._record_guild(GUILD, CONFIG)
        assert fake.wars[(GUILD, 9001)]["conflict_id"] == 5
    run(go())


def test_unassigned_war_is_attached_later_by_backfill():
    async def go():
        cog, fake, pw = make()
        pw.active[100] = [api_war()]
        await cog._record_guild(GUILD, CONFIG)
        assert fake.wars[(GUILD, 9001)].get("conflict_id") is None
        fake.conflicts = [{"id": 6, "status": "active", "start_date": "2026-01-01", "end_date": None, "name": "X"}]
        fake.alliances = {6: {100: "friendly", 200: "enemy"}}
        cog._invalidate(GUILD)
        assert await cog.assign_unassigned(GUILD) == 1
        assert fake.wars[(GUILD, 9001)]["conflict_id"] == 6
    run(go())


def test_end_detected_after_two_absent_cycles_and_finalised_from_attack_log():
    async def go():
        cog, fake, pw = make()
        pw.active[100] = [api_war()]
        await cog._record_guild(GUILD, CONFIG)
        pw.active[100] = []
        pw.war_data[9001] = {"id": 9001, "turns_left": 40, "att_id": 1, "def_id": 2, "attacks": attacks_won()}
        await cog._record_guild(GUILD, CONFIG)
        assert (GUILD, 9001) not in cog._pending                 # one absent cycle is not enough
        await cog._record_guild(GUILD, CONFIG)
        assert (GUILD, 9001) in cog._pending
        await cog._process_pending()
        row = fake.wars[(GUILD, 9001)]
        assert row["status"] == "ended" and row["result"] == "attacker_win" and row["data_quality"] == "api"
        assert row["att_damage_dealt"] == 1500 and row["def_damage_dealt"] == 400
        assert row["att_money_looted"] == 200
        assert row["att_units_destroyed"] == 30 + 2 and row["def_units_destroyed"] == 4 + 1
        # processing again changes nothing and makes no further API calls
        calls = len(pw.queries)
        await cog._process_pending()
        assert len(pw.queries) == calls and (GUILD, 9001) not in cog._active[GUILD]
    run(go())


def test_failed_alliance_fetch_never_looks_like_a_war_ending():
    async def go():
        cog, fake, pw = make()
        pw.active[100] = [api_war()]
        await cog._record_guild(GUILD, CONFIG)
        pw.active[100] = RuntimeError("API down")
        for _ in range(5):
            await cog._record_guild(GUILD, CONFIG)
        assert not cog._pending and fake.wars[(GUILD, 9001)]["status"] == "active"
    run(go())


def test_war_not_over_stays_active_and_is_rechecked_later():
    async def go():
        cog, fake, pw = make()
        pw.active[100] = [api_war()]
        await cog._record_guild(GUILD, CONFIG)
        pw.active[100] = []                       # e.g. the nation left the alliance
        pw.war_data[9001] = {"id": 9001, "turns_left": 33, "att_id": 1, "def_id": 2, "attacks": [attacks_won()[0]]}
        await cog._record_guild(GUILD, CONFIG)
        await cog._record_guild(GUILD, CONFIG)
        await cog._process_pending()
        assert fake.wars[(GUILD, 9001)]["status"] == "active"
        assert cog._pending[(GUILD, 9001)]["next"] > 0
    run(go())


def test_missing_war_data_backs_off_then_gives_up_as_unavailable():
    async def go():
        cog, fake, pw = make()
        pw.active[100] = [api_war()]
        await cog._record_guild(GUILD, CONFIG)
        pw.active[100] = []
        await cog._record_guild(GUILD, CONFIG)
        await cog._record_guild(GUILD, CONFIG)    # nothing available from the API at all
        await cog._process_pending()
        assert fake.wars[(GUILD, 9001)]["status"] == "active"
        for _ in range(len(cg.FINALIZE_BACKOFF) + 1):
            if (GUILD, 9001) in cog._pending:
                cog._pending[(GUILD, 9001)]["next"] = 0.0
                await cog._process_pending()
        row = fake.wars[(GUILD, 9001)]
        assert row["status"] == "ended" and row["data_quality"] == "unavailable" and row["result"] == "unknown"
        assert "att_damage_dealt" not in row       # never filled with invented zeros
    run(go())


def test_nation_fallback_finds_ended_war():
    async def go():
        cog, fake, pw = make()
        pw.active[100] = [api_war()]
        await cog._record_guild(GUILD, CONFIG)
        pw.active[100] = []
        pw.nation_data[1] = {"id": 1, "offensive_wars": [
            {"id": "9001", "turns_left": 0, "att_id": 1, "def_id": 2, "attacks": attacks_won()}]}
        await cog._record_guild(GUILD, CONFIG)
        await cog._record_guild(GUILD, CONFIG)
        await cog._process_pending()
        assert fake.wars[(GUILD, 9001)]["result"] == "attacker_win"
    run(go())


def test_wars_ended_while_offline_are_finalised_after_restart_without_duplicates():
    async def go():
        cog, fake, pw = make()
        pw.active[100] = [api_war()]
        await cog._record_guild(GUILD, CONFIG)
        cog2, _, _ = make(fake, pw)               # bot restarted
        pw.active[100] = []
        pw.war_data[9001] = {"id": 9001, "turns_left": 0, "att_id": 1, "def_id": 2, "attacks": attacks_won()}
        await cog2._record_guild(GUILD, CONFIG)
        await cog2._record_guild(GUILD, CONFIG)
        await cog2._process_pending()
        assert len(fake.wars) == 1 and fake.wars[(GUILD, 9001)]["status"] == "ended"
    run(go())


def test_finalise_batch_is_bounded():
    async def go():
        cog, fake, pw = make()
        pw.active[100] = [api_war(wid=9000 + i, att=10 + i, dfn=50 + i) for i in range(10)]
        await cog._record_guild(GUILD, CONFIG)
        pw.active[100] = []
        await cog._record_guild(GUILD, CONFIG)
        await cog._record_guild(GUILD, CONFIG)
        before = len(pw.queries)
        await cog._process_pending()
        assert 0 < len(pw.queries) - before <= cg.MAX_FINALIZE_PER_CYCLE * 2
    run(go())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
