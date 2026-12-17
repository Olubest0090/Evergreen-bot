"""Run from the repo root AFTER applying the patch:  python tests/test_spy_filters.py

Fakes only (no Discord, network or database). Covers the evidence filter for spy-loss
alerts: kill maths ported from Locutus, the shortlist, the fallbacks, and that the
Federal Sphere entry point is unchanged.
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


class FakeResp:
    def __init__(self, status, rows):
        self.status, self._rows = status, rows

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def json(self):
        return self._rows

    async def text(self):
        return "error"


class FakeSession:
    def get(self, url, params=None):
        return FakeResp(200, [])


def _stub(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


class HTTPException(Exception):
    pass


database = _stub("utils.database", _session=None, _base_url="https://x.supabase.co")
_stub("utils.embeds",
      warning=lambda t, d=None: FakeEmbed("warning", t, d),
      info=lambda t, d=None: FakeEmbed("info", t, d))
_stub("discord", HTTPException=HTTPException)
SAVED = []


async def _save(*a, **k):
    SAVED.append((a, k))


_stub("utils.spy_incidents_db", save_spy_incident=_save)

from utils import spy_alerts, spy_suspects as ss  # noqa: E402

NOW = datetime.now(timezone.utc)


def ago(seconds):
    return (NOW - timedelta(seconds=seconds)).isoformat()


VICTIM = {"id": 1, "nation_name": "NigeriaA", "score": 4000, "alliance_id": 15590, "spies": 13}


def nation(i, name, alliance_id, last_active_s, spies=None, sat=None, cia=None):
    return {"id": i, "nation_name": name, "score": 5000, "last_active": ago(last_active_s),
            "alliance_id": alliance_id, "alliance": {"name": f"A{alliance_id}"},
            "spies": spies, "spy_satellite": sat, "central_intelligence_agency": cia}


# --- the real incident: 48 -> 13 (18 + 17) ----------------------------------------
NATIONS = [
    nation(100, "Ravenwatch PMC", 7001, 60, spies=60, sat=True, cia=True),   # the real one: fit
    nation(101, "SatNoCia", 7002, 20, spies=55, sat=True, cia=False),        # partial
    nation(102, "NoSat", 7003, 10, spies=60, sat=False, cia=True),           # excluded: no SAT
    nation(103, "FewSpies", 7004, 15, spies=8, sat=True, cia=True),          # excluded: too few spies
    nation(104, "Unknown", 7005, 25),                                        # unverified
    nation(105, "TooOld", 7006, 600, spies=60, sat=True, cia=True),          # active 10 min ago: stale
    nation(106, "Partner", 10659, 5, spies=60, sat=True, cia=True),          # treaty partner: excluded
]


class FakePW:
    """Has the raw _query the real client has, serving two nations per page."""

    def __init__(self, fail=False):
        self.fail, self.pages = fail, []

    async def get_alliance_treaties(self, alliance_id):
        return [{"turns_left": 30, "other_alliance_id": 10659, "other_alliance_name": "Panem"}]

    async def get_nations_in_score_range(self, lo, hi):
        return [{k: v for k, v in n.items() if k not in ("spies", "spy_satellite", "central_intelligence_agency")}
                for n in NATIONS]

    async def _query(self, query, variables=None):
        if self.fail:
            raise RuntimeError("API says no")
        page = variables["page"]
        self.pages.append(page)
        size = 2
        rows = NATIONS[(page - 1) * size: page * size]
        last = (len(NATIONS) + size - 1) // size
        return {"nations": {"data": [dict(r) for r in rows],
                            "paginatorInfo": {"currentPage": page, "lastPage": last,
                                              "hasMorePages": page < last, "total": len(NATIONS)}}}


def _report(pw=None, before=48, after=13, **kw):
    return asyncio.run(ss.find_spy_suspect_report(
        pw or FakePW(), dict(VICTIM), NOW, spies_before=before, spies_after=after, **kw))


# --- maths -------------------------------------------------------------------------
def test_kill_caps_match_locutus():
    assert ss.spy_kill_cap(48, False) == 16 and ss.spy_kill_cap(48, True) == 24
    assert ss.spy_kill_cap(30, False) == 12 and ss.spy_kill_cap(30, True) == 17


def test_the_real_loss_needs_two_ops_and_spy_satellite():
    a = ss.analyze_loss(48, 13)
    assert (a.loss, a.ops_sat, a.ops_nosat) == (35, 2, 3)
    assert a.multi_op and a.hard_filters and a.needs_sat
    assert a.largest_op == 18
    assert 45 <= a.min_spies(True) <= 48          # about 46.5


def test_small_loss_is_one_op_and_needs_nothing_special():
    a = ss.analyze_loss(48, 36)                    # lost 12, a normal op can do 16
    assert a.ops_sat == 1 and not a.multi_op and not a.needs_sat


def test_medium_loss_is_not_forced_to_spy_satellite():
    a = ss.analyze_loss(48, 28)                    # lost 20: one SAT op, or two normal ones
    assert a.ops_sat == 1 and not a.needs_sat


def test_no_loss_gives_no_analysis():
    assert ss.analyze_loss(10, 10) is None and ss.analyze_loss(10, 12) is None
    assert ss.analyze_loss(None, 3) is None and ss.analyze_loss(0, 0) is None


def test_huge_loss_switches_hard_exclusions_off():
    a = ss.analyze_loss(60, 0)                     # 60 lost: more than 2 ops of any kind
    assert not a.hard_filters and not a.needs_sat
    assert ss.assess_candidate(a, {"spy_satellite": False, "spies": 1,
                                   "central_intelligence_agency": False}) == "partial"


# --- verdicts ------------------------------------------------------------------------
def test_verdicts_for_the_real_incident():
    a = ss.analyze_loss(48, 13)
    v = lambda **n: ss.assess_candidate(a, n)  # noqa: E731
    assert v(spy_satellite=True, central_intelligence_agency=True, spies=60) == "fit"
    assert v(spy_satellite=True, central_intelligence_agency=False, spies=55) == "partial"
    assert v(spy_satellite=False, central_intelligence_agency=True, spies=60) == "no_sat"
    assert v(spy_satellite=True, central_intelligence_agency=True, spies=8) == "few_spies"
    assert v(spy_satellite=None, central_intelligence_agency=None, spies=None) == "unverified"
    assert v(spy_satellite=True, central_intelligence_agency=True, spies=None) == "unverified"


def test_unknown_spy_satellite_is_never_excluded():
    a = ss.analyze_loss(48, 13)
    assert ss.assess_candidate(a, {"spy_satellite": None, "spies": 60,
                                   "central_intelligence_agency": True}) == "unverified"


# --- the report ------------------------------------------------------------------------
def test_report_shortlist_for_the_real_incident():
    pw = FakePW()
    r = _report(pw)
    assert r.evidence_available and pw.pages == [1, 2, 3, 4]    # every page was read
    names = [n["nation_name"] for n in r.finalists]
    assert names == ["Ravenwatch PMC", "SatNoCia", "Unknown"]     # fit, partial, unverified
    assert r.window_count == 5                                     # TooOld and Partner are out
    assert r.excluded_no_sat == 1 and r.excluded_few_spies == 1
    assert r.unverified_count == 1 and r.finalists_total == 3
    assert r.excluded_treaty == 1
    assert {n["nation_name"]: n["_verdict"] for n in r.recent}["TooOld"] == "stale"


def test_the_old_lists_are_still_filled_for_snapshots_and_repeats():
    r = _report()
    assert len(r.recent) == 6                                      # everything in the 15 min tier
    assert all("_verdict" in n for n in r.recent)


def test_shortlist_is_capped():
    many = [nation(200 + i, f"S{i}", 8000 + i, 30 + i, spies=60, sat=True, cia=True) for i in range(20)]
    NATIONS[:] = many
    try:
        r = _report()
        assert len(r.finalists) == ss.MAX_FINALISTS and r.finalists_total == 20
    finally:
        NATIONS[:] = ORIGINAL


def test_fallback_when_the_evidence_query_fails():
    r = _report(FakePW(fail=True))
    assert not r.evidence_available
    assert r.finalists and all(n["_verdict"] == "unverified" for n in r.finalists)
    assert r.excluded_no_sat == 0 and r.excluded_few_spies == 0     # nobody dropped without data


def test_without_spy_counts_nothing_changes():
    """The Federal Sphere path: no analysis, no evidence query, same list as before."""
    class NoEvidencePW(FakePW):
        async def _query(self, *a, **k):
            raise AssertionError("evidence query must not run without spy counts")

    r = asyncio.run(ss.find_spy_suspect_report(NoEvidencePW(), dict(VICTIM), NOW))
    assert r.analysis is None and r.finalists == [] and not r.evidence_available
    recent = asyncio.run(ss.find_possible_spy_suspects(NoEvidencePW(), dict(VICTIM)))
    assert len(recent) == len(r.recent)


# --- the alert -----------------------------------------------------------------------------
class FakeChannel:
    def __init__(self):
        self.sent = []

    async def send(self, content=None, embeds=None, embed=None):
        self.sent.append({"content": content, "embeds": embeds, "embed": embed})


def _run_alert(pw, last=48, current=13):
    SAVED.clear()
    database._session = FakeSession()

    async def get_last_spies(g, n):
        return last

    async def set_last_spies(g, n, v):
        return None

    async def get_discord_id_for_nation(n):
        return None

    database.get_last_spies, database.set_last_spies = get_last_spies, set_last_spies
    database.get_discord_id_for_nation = get_discord_id_for_nation
    channel = FakeChannel()

    class Cog:
        bot = types.SimpleNamespace(pw_client=pw)

        async def _get_channel(self, cid):
            return channel

    member = dict(VICTIM, spies=current)
    asyncio.run(spy_alerts.handle_espionage_check(Cog(), 1, {"espionage_channel_id": 9}, member, 15590))
    return channel


def test_alert_shows_the_shortlist_not_the_whole_list():
    channel = _run_alert(FakePW())
    header, listing = channel.sent[0]["embeds"]
    assert "more than one operation can do" in header.description
    assert "35" in header.description
    assert "Most likely attackers" in listing.title and "top 3 of 3" in listing.title
    text = listing.description
    assert text.index("Ravenwatch PMC") < text.index("SatNoCia") < text.index("Unknown")
    assert "NoSat" not in text and "FewSpies" not in text and "TooOld" not in text
    assert "SAT ✓ · CIA ✓ · 60 spies" in text
    narrowed = dict(header.fields)["How the list was narrowed"]
    assert "no Spy Satellite: −1" in narrowed and "too few spies: −1" in narrowed
    assert "Assumes at most 2 operations" in narrowed
    assert dict(header.fields)["Search summary"]                    # old summary still there
    assert SAVED                                                    # snapshot still saved


def test_alert_when_nobody_fits_shows_weak_leads():
    NATIONS[:] = [nation(300, "OnlyNoSat", 9000, 30, spies=60, sat=False, cia=True)]
    try:
        channel = _run_alert(FakePW())
        listing = channel.sent[0]["embeds"][1]
        assert "No nation fits all the checks" in listing.title
        assert "OnlyNoSat" in listing.description and "weak leads" in listing.description
    finally:
        NATIONS[:] = ORIGINAL


def test_alert_still_posts_when_the_evidence_query_fails():
    channel = _run_alert(FakePW(fail=True))
    header, listing = channel.sent[0]["embeds"]
    assert "could not be read" in dict(header.fields)["How the list was narrowed"]
    assert "Most likely attackers" in listing.title


ORIGINAL = list(NATIONS)

if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
