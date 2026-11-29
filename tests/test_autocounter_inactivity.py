"""Run from the repo root AFTER applying the patch:  python tests/test_autocounter_inactivity.py

/alerts autocounter enabled:True inactivity:<hours>
Fakes only: no Discord, network or database needed.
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


# ---------------------------------------------------------------- the /alerts commands

class Response:
    def __init__(self):
        self.sent = []

    async def send_message(self, embed=None, ephemeral=False, **kw):
        self.sent.append((embed, ephemeral))


class FakeInteraction:
    guild_id = 1

    def __init__(self):
        self.response = Response()


def run_command(stored, fn_name="autocounter", **kwargs):
    """stored: the alerts_config row the fake database holds (mutated by upserts)."""
    upserts = []

    async def upsert(guild_id, **fields):
        upserts.append(fields)
        stored.update(fields)

    async def get_alerts_config(guild_id):
        return dict(stored)

    database._upsert_alerts_config = upsert
    database.get_alerts_config = get_alerts_config
    cog = alerts_mod.Alerts.__new__(alerts_mod.Alerts)
    interaction = FakeInteraction()
    asyncio.run(getattr(cog, fn_name)(interaction, **kwargs))
    return upserts, interaction.response.sent


def test_inactivity_option_is_saved_and_confirmed():
    stored = {"auto_counter_enabled": True, "auto_counter_inactive_hours": 48}
    upserts, sent = run_command(stored, enabled=True, inactivity=72)
    assert upserts == [{"auto_counter_enabled": True, "auto_counter_inactive_hours": 72}]
    embed, _ = sent[0]
    assert embed.kind == "success" and "72 hours" in embed.description and "enabled" in embed.description


def test_any_whole_number_of_hours_works():
    for hours in (1, 6, 24, 36, 100, 720):
        stored = {}
        upserts, _ = run_command(stored, enabled=True, inactivity=hours)
        assert upserts[0]["auto_counter_inactive_hours"] == hours


def test_omitting_inactivity_leaves_the_saved_hours_alone():
    stored = {"auto_counter_enabled": True, "auto_counter_inactive_hours": 72}
    upserts, sent = run_command(stored, enabled=True)
    assert upserts == [{"auto_counter_enabled": True}]          # hours not overwritten
    assert "72 hours" in sent[0][0].description


def test_unset_hours_show_the_48_default():
    upserts, sent = run_command({"auto_counter_enabled": True}, enabled=True)
    assert "48 hours" in sent[0][0].description


def test_zero_means_never_skip():
    stored = {}
    upserts, sent = run_command(stored, enabled=True, inactivity=0)
    assert upserts[0]["auto_counter_inactive_hours"] == 0
    assert "not** skipped" in sent[0][0].description


def test_disabling_still_works_and_mentions_no_hours():
    upserts, sent = run_command({"auto_counter_inactive_hours": 48}, enabled=False)
    assert upserts == [{"auto_counter_enabled": False}]
    assert "disabled" in sent[0][0].description and "hours" not in sent[0][0].description


def test_invalid_hours_are_rejected_without_saving():
    for bad in (-1, 721, 100000):
        stored = {}
        upserts, sent = run_command(stored, enabled=True, inactivity=bad)
        assert upserts == [] and stored == {}
        embed, ephemeral = sent[0]
        assert embed.kind == "error" and ephemeral


def test_list_shows_the_setting():
    _, sent = run_command({"alliance_id": 1, "auto_counter_enabled": True,
                           "auto_counter_inactive_hours": 36}, fn_name="list_config")
    assert "36h+" in sent[0][0].description
    _, sent = run_command({"alliance_id": 1, "auto_counter_enabled": True,
                           "auto_counter_inactive_hours": 0}, fn_name="list_config")
    assert "never" in sent[0][0].description
    _, sent = run_command({"alliance_id": 1}, fn_name="list_config")
    assert "48h+" in sent[0][0].description                      # unset -> default


# ---------------------------------------------------------------- the war gate

ENEMY = {"id": 900, "nation_name": "Infernum", "soldiers": 1000, "tanks": 100, "aircraft": 50,
         "ships": 10, "alliance": {"name": "Citadel"}}


def member(i, soldiers=50000):
    return {"id": i, "nation_name": f"M{i}", "score": 800, "soldiers": soldiers, "tanks": 0,
            "aircraft": 0, "ships": 0, "last_active": ago(minutes=5), "offensive_wars": []}


class FakeResp:
    status = 201

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def text(self):
        return ""


class FakeSession:
    def post(self, url, json=None, headers=None):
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


def run_war(config_hours, defender_idle_hours):
    """config_hours: value of auto_counter_inactive_hours (None = unset in the row)."""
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
    config = {"defense_channel_id": 5, "ma_notify_channel_id": 5, "auto_counter_enabled": True,
              "auto_counter_inactive_hours": config_hours}
    war = {"id": 2749999, "_side": "defense", "_our_position": "MEMBER",
           "attacker": dict(ENEMY),
           "defender": {"id": 6, "nation_name": "Defender", "soldiers": 1,
                        "last_active": ago(hours=defender_idle_hours)}}
    asyncio.run(cog._handle_war(1, config, war, is_counter=False))
    return cog, users


def test_gate_uses_the_hours_set_for_the_server():
    cog, users = run_war(72, 60)       # idle 60h, limit 72h -> still counts as active -> DMs
    assert users[5010].sent and users[5011].sent
    cog, users = run_war(72, 80)       # idle 80h, limit 72h -> skipped
    assert not users[5010].sent and not users[5011].sent
    assert cog._alerts_sent == [2749999] and cog.bot.channel.posts == []   # channel alert unaffected
    cog, users = run_war(24, 30)       # a stricter 24h limit
    assert not users[5010].sent


def test_zero_never_skips():
    cog, users = run_war(0, 24 * 30)
    assert users[5010].sent and users[5011].sent


def test_unset_falls_back_to_48():
    cog, users = run_war(None, 47)
    assert users[5010].sent
    cog, users = run_war(None, 49)
    assert not users[5010].sent


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
