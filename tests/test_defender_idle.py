"""Run from the repo root AFTER applying the patch:  python tests/test_defender_idle.py

If a war is declared on a member idle for 48+ hours, the channel alert still goes out
but NO counter DMs and no "Counter DMs Sent" notice. Fakes only: no Discord, network
or database needed.
"""
import asyncio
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


class Forbidden(HTTPException):
    pass


_commands = _mod("discord.ext.commands", Cog=type("Cog", (), {}), Bot=_Any())
_tasks = _mod("discord.ext.tasks", loop=lambda *a, **k: (lambda f: _Any()))
_ext = _mod("discord.ext", commands=_commands, tasks=_tasks)
_d = _mod("discord", HTTPException=HTTPException, Forbidden=Forbidden, ext=_ext,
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


def ago(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


ENEMY = {"id": 900, "nation_name": "Infernum", "soldiers": 1000, "tanks": 100, "aircraft": 50,
         "ships": 10, "alliance": {"name": "Citadel"}}
CONFIG = {"defense_channel_id": 5, "ma_notify_channel_id": 5, "auto_counter_enabled": True}


def member(i, soldiers=50000, last_active=None):
    return {"id": i, "nation_name": f"M{i}", "score": 800, "soldiers": soldiers, "tanks": 0,
            "aircraft": 0, "ships": 0, "last_active": last_active or ago(minutes=5),
            "offensive_wars": []}


class FakeResp:
    status = 201

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def text(self):
        return ""


class FakeSession:
    def __init__(self):
        self.posts = []

    def post(self, url, json=None, headers=None):
        self.posts.append(json)
        return FakeResp()


class FakeUser:
    def __init__(self):
        self.sent = []

    async def send(self, embed=None):
        self.sent.append(embed)


class FakeChannel:
    def __init__(self):
        self.posts = []

    async def send(self, content=None, embed=None):
        self.posts.append((content, embed))


class FakePW:
    async def _query(self, query, variables=None):
        return {"nations": {"data": [{"id": variables["id"][0], "score": 1000}]}}


class FakeBot:
    def __init__(self, users):
        self.users, self.channel, self.pw_client = users, FakeChannel(), FakePW()

    def get_user(self, uid):
        return self.users.get(uid)

    async def fetch_user(self, uid):
        return self.users.get(uid)

    def get_channel(self, cid):
        return self.channel


def run_war(defender_last_active, is_counter=False, has_last_active_key=True):
    users = {5010: FakeUser(), 5011: FakeUser()}
    links = {10: 5010, 11: 5011}

    async def get_discord_id_for_nation(nid):
        return links.get(nid)

    async def get_guild_role(gid, role):
        return 999

    async def is_war_alerted(*a):
        return False

    async def mark_war_alerted(*a):
        return None

    database.get_discord_id_for_nation = get_discord_id_for_nation
    database.get_guild_role = get_guild_role
    database.is_war_alerted = is_war_alerted
    database.mark_war_alerted = mark_war_alerted
    database._session = FakeSession()

    cog = alerts_mod.Alerts.__new__(alerts_mod.Alerts)
    cog.bot = FakeBot(users)
    cog._members_by_guild = {1: [member(10, 90000), member(11, 80000)]}
    cog._alerts_sent = []

    async def fake_send_war_alert(guild_id, channel_id, war, side, is_counter=False, is_dnr_violation=False):
        cog._alerts_sent.append(war["id"])
        return True

    cog._send_war_alert = fake_send_war_alert

    defender = {"id": 6, "nation_name": "Defender", "soldiers": 1}
    if has_last_active_key:
        defender["last_active"] = defender_last_active
    war = {"id": 2749999, "_side": "defense", "_our_position": "MEMBER",
           "attacker": dict(ENEMY), "defender": defender}
    asyncio.run(cog._handle_war(1, dict(CONFIG), war, is_counter=is_counter))
    return cog, users


def test_idle_defender_gets_the_alert_but_no_counter_dms():
    cog, users = run_war(ago(days=3))
    assert cog._alerts_sent == [2749999]                     # channel alert still goes out
    assert not users[5010].sent and not users[5011].sent     # no counter DMs
    assert cog.bot.channel.posts == []                       # no "Counter DMs Sent" notice
    assert database._session.posts == []                     # and nothing logged


def test_boundary_48_hours():
    cog, users = run_war(ago(hours=49))
    assert not users[5010].sent
    cog, users = run_war(ago(hours=47))
    assert users[5010].sent and users[5011].sent             # active within 48h: DMs go out


def test_recently_active_defender_still_gets_counter_dms():
    cog, users = run_war(ago(minutes=30))
    assert users[5010].sent and users[5011].sent
    assert cog.bot.channel.posts and cog.bot.channel.posts[0][1].kind == "success"


def test_unknown_activity_never_blocks_counter_dms():
    cog, users = run_war(None)
    assert users[5010].sent
    cog, users = run_war(None, has_last_active_key=False)
    assert users[5010].sent
    cog, users = run_war("not a date")
    assert users[5010].sent


def test_z_suffix_timestamp_is_read():
    z = (datetime.now(timezone.utc) - timedelta(hours=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cog, users = run_war(z)
    assert not users[5010].sent


def test_counter_attack_war_still_sends_no_dms_either_way():
    cog, users = run_war(ago(minutes=30), is_counter=True)
    assert not users[5010].sent


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
