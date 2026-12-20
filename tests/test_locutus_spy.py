"""Run from the repo root AFTER applying the patch:  python tests/test_locutus_spy.py

Fakes only (no Discord, network or database). Covers: reading Locutus' spy-kill alerts, matching
them to our incidents, the Locutus-confirmed ranking, the rate-limit retry, and the cog end to end.
"""
import asyncio
import os
import sys
import types
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


class FakeEmbed:
    def __init__(self, kind, title, description=None):
        self.kind, self.title, self.description, self.fields = kind, title, description, []

    def add_field(self, name, value, inline=False):
        self.fields.append((name, value))


def _stub(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


class HTTPException(Exception):
    pass


class _Cog:
    @staticmethod
    def listener(*a, **k):
        return lambda fn: fn


_discord = _stub("discord", HTTPException=HTTPException, Message=object)
_ext = _stub("discord.ext")
_commands = _stub("discord.ext.commands", Cog=_Cog, Bot=object)
_discord.ext, _ext.commands = _ext, _commands

database = _stub("utils.database", _session=None, _base_url="https://x.example")
_stub("utils.embeds",
      warning=lambda t, d=None: FakeEmbed("warning", t, d),
      info=lambda t, d=None: FakeEmbed("info", t, d))

DB = {"saved": [], "alert_msg": [], "confirmed": [], "incidents": [], "known": {}}


async def _save(*a, **k):
    DB["saved"].append(1)
    return 77


async def _set_alert_message(incident_id, channel_id, message_id):
    DB["alert_msg"].append((incident_id, channel_id, message_id))


async def _set_confirmed(incident_id, attackers):
    DB["confirmed"].append((incident_id, attackers))
    for row in DB["incidents"]:                     # keep it, like the real table does
        if row["id"] == incident_id:
            row["confirmed_attackers"] = attackers


async def _fetch_incidents(name, since):
    return [dict(r) for r in DB["incidents"]]


async def _fetch_known(days=14):
    return DB["known"]


_stub("utils.spy_incidents_db",
      save_spy_incident=_save, set_alert_message=_set_alert_message,
      set_confirmed_attackers=_set_confirmed, fetch_incidents_for_victim=_fetch_incidents,
      fetch_known_attackers=_fetch_known)

from utils import locutus_spy as L  # noqa: E402
from utils import spy_alerts, spy_suspects as ss  # noqa: E402
from cogs import locutus_watch  # noqa: E402

NOW = datetime.now(timezone.utc)

DALIEB = """**18 x SPIES killed**
**Defender:** [Communism Republic of Dalieb](https://politicsandwar.com/nation/id=111) | [Evergreen](https://politicsandwar.com/alliance/id=15590)
**Time:** Friday, December 18, 2026 5:15 AM
**Possible attackers:**
• [Ravenwatch PMC](https://politicsandwar.com/nation/id=566643) | [Immaterium](https://politicsandwar.com/alliance/id=1) | SAT
**21 x SPIES killed**
**Defender:** [Communism Republic of Dalieb](https://politicsandwar.com/nation/id=111) | [Evergreen](https://politicsandwar.com/alliance/id=15590)
**Possible attackers:**
• [Ravenwatch PMC](https://politicsandwar.com/nation/id=566643) | [Immaterium](https://politicsandwar.com/alliance/id=1) | SAT"""
ARKENFALL = """12 x SPIES killed
Defender: Republic of Arkenfall | Evergreen
Time: Saturday, December 19, 2026 4:51 AM
Possible attackers:
• The Kingdom of Nordpreussen | The Immortals
9 x SPIES killed
Defender: Republic of Arkenfall | Evergreen
Possible attackers:
• The Kingdom of Nordpreussen | The Immortals"""
UNKNOWN = "11 x SPIES killed\nDefender: technocity | Evergreen\nTime: Friday, December 18, 2026 10:51 PM\nAttacker: Unknown"


# --- reading Locutus' alerts ---------------------------------------------------------------
def test_parse_markdown_alert_with_two_ops():
    alerts = L.parse_locutus_text(DALIEB)
    assert [a.killed for a in alerts] == [18, 21]
    a = alerts[0]
    assert a.defender == "Communism Republic of Dalieb" and a.defender_alliance == "Evergreen"
    assert a.attackers == [{"id": 566643, "name": "Ravenwatch PMC", "alliance": "Immaterium", "sat": True}]


def test_parse_plain_text_alert_without_links():
    alerts = L.parse_locutus_text(ARKENFALL)
    assert len(alerts) == 2 and alerts[0].defender == "Republic of Arkenfall"
    n = alerts[0].attackers[0]
    assert n["name"] == "The Kingdom of Nordpreussen" and n["alliance"] == "The Immortals"
    assert n["id"] is None and n["sat"] is False


def test_parse_unknown_attacker_and_unrelated_text():
    a = L.parse_locutus_text(UNKNOWN)[0]
    assert a.unknown and a.attackers == [] and a.killed == 11
    assert L.parse_locutus_text("hello there") == [] and L.parse_locutus_text("") == []


def test_message_text_joins_content_and_embeds():
    embed = types.SimpleNamespace(title="18 x SPIES killed", description="Defender: A | B",
                                  fields=[types.SimpleNamespace(name="Possible attackers:", value="• X | Y")])
    msg = types.SimpleNamespace(content="", embeds=[embed])
    alerts = L.parse_locutus_text(L.message_text(msg))
    assert alerts and alerts[0].defender == "A" and alerts[0].attackers[0]["name"] == "X"


# --- matching, merging, ranking helpers -----------------------------------------------------
def _incident(i, victim, minutes_ago, **extra):
    return dict({"id": i, "victim_name": victim,
                 "detected_at": (NOW - timedelta(minutes=minutes_ago)).isoformat()}, **extra)


def test_pick_incident_same_victim_closest_in_time():
    rows = [_incident(1, "Republic of Arkenfall", 200), _incident(2, "Republic of Arkenfall", 5),
            _incident(3, "Someone Else", 4)]
    assert L.pick_incident(rows, "republic of arkenfall", NOW)["id"] == 2
    assert L.pick_incident(rows, "Nobody", NOW) is None
    assert L.pick_incident([_incident(1, "Republic of Arkenfall", 200)], "Republic of Arkenfall", NOW) is None


def test_merge_counts_ops_and_reports_only_new_attackers():
    a = L.parse_locutus_text(DALIEB)
    first = L.merge_attackers([], a[0].attackers)
    second = L.merge_attackers(first, a[1].attackers)
    assert len(second) == 1 and second[0]["ops"] == 2
    assert len(L.new_attackers([], first)) == 1 and L.new_attackers(first, second) == []


def test_known_counts_incidents_not_ops():
    rows = [{"confirmed_attackers": [{"id": 566643, "name": "Ravenwatch PMC", "ops": 2}]},
            {"confirmed_attackers": [{"id": 566643, "name": "Ravenwatch PMC", "ops": 1},
                                     {"id": None, "name": "Nordpreussen", "ops": 1}]}, {}]
    known = L.known_from_rows(rows)
    assert known[ss.known_key_id(566643)]["count"] == 2
    assert known[ss.known_key_name("nordpreussen")]["count"] == 1
    assert ss.lookup_known(known, {"id": 566643, "nation_name": "renamed"}) == 2
    assert ss.lookup_known(known, {"id": 5, "nation_name": "NORDPREUSSEN"}) == 1
    assert ss.lookup_known(known, {"id": 5, "nation_name": "nobody"}) == 0 and ss.lookup_known({}, {"id": 1}) == 0


def test_standing_and_wording():
    rows = [{"id": 1, "name": "A", "rank": 3, "verdict": "fit"},
            {"id": 2, "name": "B", "rank": None, "verdict": "no_sat"},
            {"id": 3, "name": "C", "rank": None, "verdict": "stale"}]
    a = lambda i, n: {"id": i, "name": n, "alliance": "X"}  # noqa: E731
    assert "#3 of 7" in L.describe_standing(a(1, "A"), L.standing_of(a(1, "A"), rows), 7)
    assert "Spy Satellite" in L.describe_standing(a(2, "B"), L.standing_of(a(2, "B"), rows), 7)
    assert "active in the minutes" in L.describe_standing(a(3, "C"), L.standing_of(a(3, "C"), rows), 7)
    assert "not in our candidate list" in L.describe_standing(a(9, "Z"), L.standing_of(a(9, "Z"), rows), 7)


# --- fakes for the report tests ------------------------------------------------------------
def ago(seconds):
    return (NOW - timedelta(seconds=seconds)).isoformat()


VICTIM = {"id": 1, "nation_name": "NigeriaA", "score": 4000, "alliance_id": 15590, "spies": 13}


def nation(i, name, last_s, spies=60, sat=True, cia=True):
    return {"id": i, "nation_name": name, "score": 5000, "last_active": ago(last_s), "alliance_id": 7000 + i,
            "alliance": {"name": f"A{i}"}, "spies": spies, "spy_satellite": sat, "central_intelligence_agency": cia}


NATIONS = [nation(100, "Fast One", 5), nation(101, "Ravenwatch PMC", 80), nation(102, "Third", 20)]


class FakePW:
    def __init__(self, failures=None):
        self.failures, self.calls = list(failures or []), 0

    async def get_alliance_treaties(self, alliance_id):
        return []

    async def get_nations_in_score_range(self, lo, hi):
        return [{k: v for k, v in n.items() if k not in ("spies", "spy_satellite", "central_intelligence_agency")}
                for n in NATIONS]

    async def _query(self, query, variables=None):
        self.calls += 1
        if self.failures:
            raise RuntimeError(self.failures.pop(0))
        return {"nations": {"data": [dict(n) for n in NATIONS],
                            "paginatorInfo": {"currentPage": 1, "lastPage": 1, "hasMorePages": False}}}


def _report(pw=None, known=None):
    return asyncio.run(ss.find_spy_suspect_report(
        pw or FakePW(), dict(VICTIM), NOW, spies_before=48, spies_after=13, known_attackers=known))


def test_nation_locutus_named_before_goes_first():
    known = {ss.known_key_id(101): {"count": 2, "name": "Ravenwatch PMC"}}
    r = _report(known=known)
    assert [n["nation_name"] for n in r.finalists][0] == "Ravenwatch PMC"
    assert r.known_on_list == 1
    text = ss.format_finalist_line(r.finalists[0])
    assert text.startswith("🎯") and "named by Locutus in 2 earlier incidents" in text
    assert [n["nation_name"] for n in _report().finalists] == ["Fast One", "Third", "Ravenwatch PMC"]


# --- rate limit retry --------------------------------------------------------------------------
def test_rate_limit_is_retried_with_waits_then_succeeds():
    waits = []

    async def fake_sleep(s):
        waits.append(s)

    real = ss.asyncio.sleep
    ss.asyncio.sleep = fake_sleep
    try:
        pw = FakePW(failures=["[{'message': 'You are being rate limited.'}]"] * 2)
        r = _report(pw)
    finally:
        ss.asyncio.sleep = real
    assert r.evidence_available and waits == [3, 8] and pw.calls == 3


def test_rate_limit_that_never_clears_falls_back_and_other_errors_do_not_wait():
    waits = []

    async def fake_sleep(s):
        waits.append(s)

    real = ss.asyncio.sleep
    ss.asyncio.sleep = fake_sleep
    try:
        r = _report(FakePW(failures=["You are being rate limited."] * 5))
        assert not r.evidence_available and waits == [3, 8]
        waits.clear()
        r2 = _report(FakePW(failures=["server exploded"]))
        assert not r2.evidence_available and waits == []
    finally:
        ss.asyncio.sleep = real


# --- the alert remembers its message ----------------------------------------------------------
class FakeSent:
    id = 555


class FakeChannel:
    id = 999

    def __init__(self):
        self.sent = []

    async def send(self, content=None, embeds=None, embed=None):
        self.sent.append({"embeds": embeds, "embed": embed})
        return FakeSent()


class _EmptyResp:
    status = 200

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return []


class EmptySession:
    def get(self, url, params=None):
        return _EmptyResp()


def _run_alert(known=None):
    DB.update(saved=[], alert_msg=[], known=known or {})
    database._session = EmptySession()

    async def get_last_spies(g, n):
        return 48

    async def set_last_spies(g, n, v):
        return None

    async def get_discord_id_for_nation(n):
        return None

    database.get_last_spies, database.set_last_spies = get_last_spies, set_last_spies
    database.get_discord_id_for_nation = get_discord_id_for_nation
    channel = FakeChannel()

    class Cog:
        bot = types.SimpleNamespace(pw_client=FakePW())

        async def _get_channel(self, cid):
            return channel

    from utils import spy_friends

    async def no_friends(g):
        return {}

    spy_friends.fetch_friendly_alliances = no_friends
    spy_alerts.fetch_friendly_alliances = no_friends
    asyncio.run(spy_alerts.handle_espionage_check(
        Cog(), 1, {"espionage_channel_id": 9}, dict(VICTIM, spies=13), 15590))
    return channel


def test_alert_saves_its_message_id_on_the_incident():
    channel = _run_alert()
    assert DB["alert_msg"] == [(77, 999, 555)]
    assert channel.sent[0]["embeds"]


def test_alert_ranks_known_attackers_first_and_explains_the_marker():
    channel = _run_alert(known={ss.known_key_id(101): {"count": 3, "name": "Ravenwatch PMC"}})
    listing = channel.sent[0]["embeds"][1].description
    assert listing.index("Ravenwatch PMC") < listing.index("Fast One")
    assert "🎯 named by Locutus in earlier incidents" in listing


# --- the cog, end to end ---------------------------------------------------------------------------
class Replies:
    def __init__(self):
        self.sent = []


class FakePartial:
    def __init__(self, store):
        self.store = store

    async def reply(self, embed=None, mention_author=None):
        self.store.sent.append(embed)


class FakeBot:
    def __init__(self, store):
        self.store = store

    def get_channel(self, cid):
        return types.SimpleNamespace(get_partial_message=lambda mid: FakePartial(self.store))


def _locutus_message(text, name="Locutus", bot=True, when=None):
    return types.SimpleNamespace(
        author=types.SimpleNamespace(bot=bot, name=name, display_name=name, id=42),
        guild=object(), content=text, embeds=[], created_at=when or NOW,
        channel=types.SimpleNamespace(id=1, __str__=lambda s: "porsperzach"))


def _our_incident():
    return {"id": 10, "victim_name": "Republic of Arkenfall",
            "detected_at": (NOW - timedelta(minutes=3)).isoformat(),
            "alert_channel_id": 999, "alert_message_id": 555, "confirmed_attackers": None,
            "candidates": [{"id": 5, "name": "The Kingdom of Nordpreussen", "rank": 3, "verdict": "fit"}] +
                          [{"id": 6 + i, "name": f"N{i}", "rank": 4 + i, "verdict": "fit"} for i in range(4)]}


def _run_cog(msg):
    DB.update(confirmed=[], incidents=[_our_incident()])
    store = Replies()
    cog = locutus_watch.LocutusWatch(FakeBot(store))
    asyncio.run(cog.on_message(msg))
    return store


def test_cog_records_the_answer_and_replies_under_our_alert():
    store = _run_cog(_locutus_message(ARKENFALL))
    assert len(DB["confirmed"]) == 2                       # one per Locutus alert (12 x and 9 x)
    final = DB["confirmed"][-1][1]
    assert final[0]["name"] == "The Kingdom of Nordpreussen" and final[0]["ops"] >= 1
    assert len(store.sent) == 1                            # told us once, not once per op
    assert "#3 of 5" in store.sent[0].description


def test_cog_ignores_other_bots_humans_and_unknown_answers():
    assert _run_cog(_locutus_message(ARKENFALL, name="SomeOtherBot")).sent == []
    assert _run_cog(_locutus_message(ARKENFALL, bot=False)).sent == []
    assert DB["confirmed"] == []
    assert _run_cog(_locutus_message(UNKNOWN)).sent == [] and DB["confirmed"] == []


def test_cog_does_nothing_when_no_incident_matches():
    store = _run_cog(_locutus_message(ARKENFALL.replace("Republic of Arkenfall", "Nobody Here")))
    assert store.sent == [] and DB["confirmed"] == []



# --- the real database helper, against a fake HTTP session -------------------------------------
import importlib.util  # noqa: E402


def _real_incidents_db():
    path = os.path.join(os.path.dirname(__file__), "..", "utils", "spy_incidents_db.py")
    spec = importlib.util.spec_from_file_location("real_spy_incidents_db", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Resp:
    def __init__(self, status, body):
        self.status, self._body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self._body

    async def text(self):
        return str(self._body)


class _Http:
    def __init__(self, status=200, body=None):
        self.status, self.body, self.calls = status, body, []

    def _answer(self, verb, url, kw):
        self.calls.append((verb, url, kw))
        return _Resp(self.status, self.body)

    def post(self, url, **kw):
        return self._answer("POST", url, kw)

    def get(self, url, **kw):
        return self._answer("GET", url, kw)

    def patch(self, url, **kw):
        return self._answer("PATCH", url, kw)


def test_real_db_helper_returns_the_id_and_saves_rank():
    db = _real_incidents_db()
    http = _Http(201, [{"id": 321}])
    database._session = http
    report = _report()
    incident_id = asyncio.run(db.save_spy_incident(1, dict(VICTIM), report, 48, 13))
    assert incident_id == 321
    verb, url, kw = http.calls[0]
    assert verb == "POST" and kw["params"] == {"select": "id"}
    assert kw["headers"]["Prefer"] == "return=representation"
    ranks = {c["name"]: c["rank"] for c in kw["json"]["candidates"]}
    assert ranks == {"Fast One": 1, "Third": 2, "Ravenwatch PMC": 3}


def test_real_db_helper_patches_and_fails_quietly_without_the_new_columns():
    db = _real_incidents_db()
    database._session = _Http(204, None)
    asyncio.run(db.set_alert_message(7, 999, 555))
    verb, url, kw = database._session.calls[0]
    assert verb == "PATCH" and kw["params"] == {"id": "eq.7"}
    assert kw["json"] == {"alert_channel_id": 999, "alert_message_id": 555}
    # columns missing (PostgREST answers 400): patches raise, but known attackers just come back empty
    database._session = _Http(400, {"message": "column does not exist"})
    try:
        asyncio.run(db.set_alert_message(7, 999, 555))
        raised = False
    except RuntimeError:
        raised = True
    assert raised and asyncio.run(db.fetch_known_attackers()) == {}


def test_real_db_helper_builds_known_attackers_from_rows():
    db = _real_incidents_db()
    database._session = _Http(200, [{"confirmed_attackers": [{"id": 566643, "name": "Ravenwatch PMC", "ops": 2}]},
                                    {"confirmed_attackers": [{"id": 566643, "name": "Ravenwatch PMC", "ops": 1}]}])
    known = asyncio.run(db.fetch_known_attackers())
    assert known[ss.known_key_id(566643)]["count"] == 2
    assert database._session.calls[0][2]["params"]["confirmed_attackers"] == "not.is.null"

if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
