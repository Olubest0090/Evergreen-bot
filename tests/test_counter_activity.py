"""Run from the repo root AFTER applying the patch:  python tests/test_counter_activity.py

Members idle for 72 hours or more must never be listed or DMed as a counter (used by
both /counter nation and the automatic DMs). Uses stubs: no Discord or network needed.
"""
import os
import sys
import types
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class _Any:
    def __getattr__(self, name):
        return _Any()

    def __call__(self, *a, **k):
        return _Any()

    def __getitem__(self, k):
        return _Any()


class _Group:
    def __init__(self, **kw):
        pass

    def command(self, **kw):
        return lambda f: f


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


_commands = _mod("discord.ext.commands", Cog=type("Cog", (), {}), Bot=_Any())
_ext = _mod("discord.ext", commands=_commands)
_d = _mod("discord", app_commands=types.SimpleNamespace(Group=_Group, describe=lambda **k: (lambda f: f)),
          ext=_ext)
_d.__getattr__ = lambda name: _Any()
_mod("utils.database")
_mod("utils.embeds")
_mod("utils.formatting", nation_block=lambda *a: "")
_mod("cogs.link", resolve_nation=None)

from cogs import counter  # noqa: E402

ENEMY = {"id": 900, "score": 1000, "soldiers": 1000, "tanks": 100, "aircraft": 50, "ships": 10}


def ago(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


def member(i, last_active, soldiers=50000):
    return {"id": i, "nation_name": f"M{i}", "score": 800, "soldiers": soldiers, "tanks": 0,
            "aircraft": 0, "ships": 0, "last_active": last_active, "offensive_wars": [],
            "alliance_position": "MEMBER"}


def test_limit_is_72_hours():
    assert counter.COUNTER_MAX_INACTIVE_HOURS == 72


def test_active_within_72_hours_can_counter():
    for hours in (0, 1, 24, 47, 49, 71):      # 49h used to be excluded under the 48-hour rule
        assert counter.list_candidates(member(1, ago(hours=hours)), ENEMY), hours


def test_idle_72_hours_or_more_cannot_counter():
    for hours in (73, 96, 24 * 5, 24 * 6):    # 4-6 days: out (the old 7-day rule let 4-6 days through)
        assert not counter.list_candidates(member(1, ago(hours=hours)), ENEMY), hours


def test_unknown_activity_is_not_hidden():
    assert counter.list_candidates(member(1, None), ENEMY)
    assert counter.list_candidates(member(1, "not a date"), ENEMY)


def test_z_suffix_and_naive_timestamps_are_read():
    z = (datetime.now(timezone.utc) - timedelta(hours=100)).strftime("%Y-%m-%dT%H:%M:%SZ")
    naive = (datetime.now(timezone.utc) - timedelta(hours=100)).replace(tzinfo=None).isoformat()
    assert not counter.list_candidates(member(1, z), ENEMY)
    assert not counter.list_candidates(member(1, naive), ENEMY)


def test_auto_dm_ranking_skips_idle_members_and_keeps_order():
    members = [member(10, ago(days=4), soldiers=999999),   # strongest, but idle 4 days
               member(11, ago(hours=2), soldiers=90000),
               member(12, ago(hours=60), soldiers=80000),
               member(13, ago(hours=80), soldiers=70000)]
    ranked = counter.rank_counter_candidates(members, ENEMY)
    assert [m["id"] for m in ranked] == [11, 12]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
