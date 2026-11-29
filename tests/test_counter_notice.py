"""Run from the repo root AFTER applying the patch:  python tests/test_counter_notice.py

The MA "No Qualifying Counters" message must state the SAME hours as the counter rule
(read from cogs/counter.py), so the number in the message can never go stale.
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
from cogs import counter as counter_mod  # noqa: E402


class FakeChannel:
    def __init__(self):
        self.posts = []

    async def send(self, content=None, embed=None):
        self.posts.append((content, embed))


def test_notice_states_the_counter_rule_hours():
    async def get_guild_role(gid, role):
        return 999

    database.get_guild_role = get_guild_role
    channel = FakeChannel()
    cog = alerts_mod.Alerts.__new__(alerts_mod.Alerts)
    cog.bot = types.SimpleNamespace(get_channel=lambda cid: channel)
    war = {"id": 77, "attacker": {"id": 900, "nation_name": "Infernum"},
           "defender": {"id": 6, "nation_name": "Defender"}}
    asyncio.run(cog._post_counter_notice(1, {"ma_notify_channel_id": 5}, war, [], [], []))
    embed = channel.posts[0][1]
    assert embed.title == "No Qualifying Counters"
    assert f"{counter_mod.COUNTER_MAX_INACTIVE_HOURS} hours" in embed.description
    assert "72 hours" in embed.description


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
