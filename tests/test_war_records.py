"""Run with:  python tests/test_war_records.py   (or pytest)"""
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from utils import war_math as wm  # noqa: E402
from utils import war_records as r  # noqa: E402

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def api_war(**kw):
    base = {
        "id": "9001", "war_type": "ORDINARY", "att_id": "1", "def_id": "2",
        "attacker": {"id": "1", "nation_name": "Alpha [X]", "alliance_id": "100", "alliance": {"name": "Evergreen"}},
        "defender": {"id": "2", "nation_name": "Beta", "alliance_id": "200", "alliance": {"name": "Enemy"}},
    }
    base.update(kw)
    return base


def test_row_from_api_war():
    row = r.war_row_from_api(7, api_war(), NOW)
    assert row["guild_id"] == 7 and row["war_id"] == 9001
    assert (row["att_nation_id"], row["att_alliance_id"], row["att_alliance_name"]) == (1, 100, "Evergreen")
    assert (row["def_nation_id"], row["def_alliance_id"]) == (2, 200)
    assert row["status"] == "active" and row["data_quality"] == "pending"
    assert "att_damage_dealt" not in row          # unknown stays absent (NULL), never 0


def test_row_without_ids_is_skipped():
    assert r.war_row_from_api(7, api_war(id=None)) is None
    assert r.war_row_from_api(7, api_war(att_id=None, attacker={})) is None


def test_row_for_nation_without_alliance_has_null_alliance():
    war = api_war(attacker={"id": "1", "nation_name": "Solo", "alliance_id": "0", "alliance": None})
    assert r.war_row_from_api(7, war, NOW)["att_alliance_id"] is None


ROSTER = [
    ({"id": 2, "start_date": "2026-12-05", "end_date": None}, {100: "friendly", 200: "enemy"}),
    ({"id": 1, "start_date": "2026-01-01", "end_date": "2026-02-01"}, {100: "friendly", 200: "enemy"}),
]


def test_pick_conflict_matches_roles_and_dates():
    row = r.war_row_from_api(7, api_war(), NOW)
    assert r.pick_conflict(row, ROSTER, NOW) == 2                      # old conflict's dates do not fit
    before = datetime(2026, 12, 4, tzinfo=timezone.utc)
    assert r.pick_conflict(row, ROSTER, before) is None                # seen before the start date
    other = r.war_row_from_api(7, api_war(defender={"id": "2", "alliance_id": "999"}), NOW)
    assert r.pick_conflict(other, ROSTER, NOW) is None                 # unlisted alliance


def test_pick_conflict_ignores_broken_conflict_rows():
    assert r.pick_conflict(r.war_row_from_api(7, api_war(), NOW), [({"id": 5}, {100: "friendly", 200: "enemy"})], NOW) is None


def test_finalize_fields_with_and_without_attack_log():
    attacks = [{"id": 1, "date": "2026-12-05T10:00:00+00:00", "type": "GROUND", "att_id": 1, "def_id": 2,
                "infra_destroyed_value": 1200, "moneystolen": 300, "attcas1": 5, "defcas1": 20},
               {"id": 2, "date": "2026-12-05T11:00:00+00:00", "type": "VICTORY", "att_id": 1, "def_id": 2, "victor": 1}]
    s = wm.summarise_attacks(attacks, 1, 2)
    result, source = wm.derive_result(1, 2, s, 0)
    f = r.finalize_fields(s, result, source, True, NOW)
    assert f["status"] == "ended" and f["result"] == "attacker_win" and f["data_quality"] == "api"
    assert f["att_damage_dealt"] == 1200 and f["att_units_destroyed"] == 20 and f["def_units_destroyed"] == 5
    assert f["ended_at"].startswith("2026-12-05T11:00")

    missing = r.finalize_fields(wm.summarise_attacks(None, 1, 2), "expired", "turns_left", False, NOW)
    assert missing["data_quality"] == "unavailable"
    assert "att_damage_dealt" not in missing and "ended_at" not in missing


def test_history_line_states():
    base = {"war_id": 5, "att_nation_name": "A[1]", "att_alliance_name": "X", "def_nation_name": "B",
            "def_alliance_name": "Y", "status": "active"}
    assert r.history_line(base).endswith("ongoing")
    assert "[" not in r.history_line(base).split("](")[0].split("[War")[0]
    ended = dict(base, status="ended", result="defender_win", ended_at="2026-12-06T01:00:00+00:00")
    assert "defender won · 06 Dec 2026" in r.history_line(ended)
    observed = dict(base, status="ended", result="expired", ended_observed_at="2026-12-07T01:00:00+00:00")
    assert "07 Dec 2026 (observed)" in r.history_line(observed)


def test_fmt_date():
    assert r.fmt_date("2026-12-03") == "03 Dec 2026"
    assert r.fmt_date(None) == "—"
    assert r.fmt_date("garbage") == "garbage"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
