"""Run with:  python tests/test_war_math.py   (or pytest)"""
import os
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from utils import war_math as w  # noqa: E402

US, ENEMY, ALLY, OTHER = 100, 200, 300, 400


def atk(i, actor, target, **kw):
    base = {"id": i, "date": "2026-12-05T10:00:00+00:00", "type": "GROUND", "att_id": actor, "def_id": target,
            "infra_destroyed_value": 0, "moneystolen": 0, "attcas1": 0, "attcas2": 0, "defcas1": 0, "defcas2": 0}
    base.update(kw)
    return base


def war(wid=1, att_n=1, def_n=2, att_a=US, def_a=ENEMY, **kw):
    base = {"war_id": wid, "att_nation_id": att_n, "att_nation_name": f"N{att_n}", "att_alliance_id": att_a,
            "def_nation_id": def_n, "def_nation_name": f"N{def_n}", "def_alliance_id": def_a,
            "status": "ended", "result": "attacker_win", "data_quality": "api",
            "att_damage_dealt": 0, "def_damage_dealt": 0, "att_money_looted": 0, "def_money_looted": 0,
            "att_units_destroyed": 0, "def_units_destroyed": 0}
    base.update(kw)
    return base


# ---- dates -----------------------------------------------------------------
def test_date_parsing_is_day_first():
    assert w.parse_conflict_date("03/12/2026") == date(2026, 12, 3)
    assert w.parse_conflict_date("3.12.2026") == date(2026, 12, 3)
    assert w.parse_conflict_date("2026-12-03") == date(2026, 12, 3)


def test_bad_dates_rejected():
    for bad in ("", "tomorrow", "31/02/2026", "12/2026"):
        try:
            w.parse_conflict_date(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad!r}")


# ---- attack log ------------------------------------------------------------
def test_damage_loot_and_units_attributed_to_the_acting_nation():
    attacks = [
        atk(1, 1, 2, infra_destroyed_value=1000, moneystolen=50, attcas1=10, defcas1=30, defcas2=5),
        atk(2, 2, 1, infra_destroyed_value=400, moneystolen=20, attcas1=3, defcas1=8),
    ]
    s = w.summarise_attacks(attacks, 1, 2)
    assert s["att_damage_dealt"] == 1000 and s["def_damage_dealt"] == 400
    assert s["att_money_looted"] == 50 and s["def_money_looted"] == 20
    # attacker destroyed: defcas of its own attack (35) + attcas of the defender's attack (3)
    assert s["att_units_destroyed"] == 38
    # defender destroyed: attcas of the attacker's attack (10) + defcas of its own attack (8)
    assert s["def_units_destroyed"] == 18


def test_duplicate_attack_ids_are_counted_once():
    a = atk(1, 1, 2, infra_destroyed_value=500)
    s = w.summarise_attacks([a, dict(a)], 1, 2)
    assert s["att_damage_dealt"] == 500 and s["attack_count"] == 1


def test_attacks_by_unrelated_nations_are_ignored():
    s = w.summarise_attacks([atk(1, 9, 2, infra_destroyed_value=999)], 1, 2)
    assert s["att_damage_dealt"] == 0 and s["def_damage_dealt"] == 0 and s["ignored_attacks"] == 1


def test_missing_and_junk_values_do_not_crash():
    s = w.summarise_attacks([atk(1, 1, 2, infra_destroyed_value=None, moneystolen="x")], 1, 2)
    assert s["att_damage_dealt"] == 0 and s["att_money_looted"] == 0
    assert w.summarise_attacks(None, 1, 2)["attack_count"] == 0


def test_result_from_victory_peace_or_expiry_only():
    victory = w.summarise_attacks([atk(1, 1, 2), atk(2, 1, 2, type="VICTORY", victor=1)], 1, 2)
    assert w.derive_result(1, 2, victory, 0) == ("attacker_win", "victory_attack")
    lost = w.summarise_attacks([atk(2, 2, 1, type="VICTORY", victor=2)], 1, 2)
    assert w.derive_result(1, 2, lost, 12) == ("defender_win", "victory_attack")
    peace = w.summarise_attacks([atk(3, 1, 2, type="PEACE")], 1, 2)
    assert w.derive_result(1, 2, peace, 30) == ("peace", "peace_attack")
    plain = w.summarise_attacks([atk(4, 1, 2)], 1, 2)
    assert w.derive_result(1, 2, plain, 0) == ("expired", "turns_left")
    # still running and no evidence of an end: never guess
    assert w.derive_result(1, 2, plain, 20) == (None, None)
    assert w.derive_result(1, 2, plain, None) == (None, None)


def test_unreadable_victor_is_unknown_not_a_guess():
    s = w.summarise_attacks([atk(1, 1, 2, type="VICTORY", victor=None)], 1, 2)
    assert w.derive_result(1, 2, s, 0)[0] == "unknown"


# ---- perspectives ----------------------------------------------------------
ROLES = {US: "friendly", ALLY: "allied", ENEMY: "enemy", OTHER: "neutral"}


def test_conflict_side_requires_coalition_versus_enemy():
    side = w.conflict_side_fn(ROLES)
    assert side(war(att_a=US, def_a=ENEMY)) == "att"
    assert side(war(att_a=ENEMY, def_a=ALLY)) == "def"
    assert side(war(att_a=US, def_a=ALLY)) is None       # coalition vs coalition
    assert side(war(att_a=US, def_a=OTHER)) is None      # neutral
    assert side(war(att_a=ENEMY, def_a=ENEMY)) is None
    assert side(war(att_a=US, def_a=999)) is None        # unlisted alliance
    assert side(war(att_a=US, def_a=None)) is None


def test_alliance_side_excludes_internal_wars():
    side = w.alliances_side_fn([US])
    assert side(war(att_a=US, def_a=ENEMY)) == "att"
    assert side(war(att_a=ENEMY, def_a=US)) == "def"
    assert side(war(att_a=US, def_a=US)) is None


def test_war_matches_conflict_uses_dates():
    seen = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
    wr = war(att_a=US, def_a=ENEMY)
    assert w.war_matches_conflict(wr, ROLES, seen, date(2026, 12, 3), None)
    assert not w.war_matches_conflict(wr, ROLES, seen, date(2026, 12, 6), None)
    assert not w.war_matches_conflict(wr, ROLES, seen, date(2026, 12, 1), date(2026, 12, 4))
    assert not w.war_matches_conflict(war(att_a=US, def_a=OTHER), ROLES, seen, None, None)


# ---- aggregation -----------------------------------------------------------
def test_net_damage_is_dealt_minus_received_from_our_side():
    wars = [
        # we attack and win: we dealt 1000, took 300
        war(1, att_a=US, def_a=ENEMY, att_damage_dealt=1000, def_damage_dealt=300),
        # we defend and lose: attacker (enemy) dealt 500, we dealt 200
        war(2, att_a=ENEMY, def_a=US, result="attacker_win", att_damage_dealt=500, def_damage_dealt=200),
    ]
    s = w.aggregate(wars, w.conflict_side_fn(ROLES))
    assert (s["offensive"], s["defensive"], s["total"]) == (1, 1, 2)
    assert (s["victories"], s["defeats"]) == (1, 1)
    assert s["damage_dealt"] == 1200 and s["damage_received"] == 800
    assert s["net_damage"] == 400


def test_net_money_is_partial_and_uses_looted_stolen_and_infra_value():
    wars = [war(1, att_a=US, def_a=ENEMY, att_money_looted=900, def_money_looted=100,
                att_damage_dealt=0, def_damage_dealt=250)]
    s = w.aggregate(wars, w.conflict_side_fn(ROLES))
    assert s["net_money_partial"] == 900 - 100 - 250


def test_ongoing_wars_count_but_add_no_damage():
    wars = [war(1, status="active", result=None, data_quality="pending", att_damage_dealt=None)]
    s = w.aggregate(wars, w.conflict_side_fn(ROLES))
    assert s["total"] == 1 and s["ongoing"] == 1 and s["completed"] == 0
    assert s["damage_dealt"] == 0 and s["data_wars"] == 0


def test_unavailable_data_counts_the_war_but_not_the_numbers():
    wars = [war(1, data_quality="unavailable", result="unknown", att_damage_dealt=777)]
    s = w.aggregate(wars, w.conflict_side_fn(ROLES))
    assert s["completed"] == 1 and s["result_unknown"] == 1
    assert s["no_data_wars"] == 1 and s["damage_dealt"] == 0


def test_peace_and_expiry_are_not_wins_or_losses():
    wars = [war(1, result="peace"), war(2, result="expired")]
    s = w.aggregate(wars, w.conflict_side_fn(ROLES))
    assert (s["victories"], s["defeats"], s["draws"]) == (0, 0, 2)
    assert s["win_rate"] == 0.0


def test_unattributable_wars_are_excluded_not_miscounted():
    wars = [war(1, att_a=US, def_a=OTHER), war(2, att_a=US, def_a=ENEMY)]
    s = w.aggregate(wars, w.conflict_side_fn(ROLES))
    assert s["total"] == 1 and s["excluded"] == 1


def test_empty_input():
    s = w.aggregate([], w.conflict_side_fn(ROLES))
    assert s["total"] == 0 and s["win_rate"] is None and s["net_damage"] == 0


def test_same_war_listed_twice_is_a_data_error_not_our_job_but_ids_are_unique_keys():
    # war_id is the primary key in the database; aggregation trusts that
    wars = [war(1), war(2)]
    assert w.aggregate(wars, w.conflict_side_fn(ROLES))["total"] == 2


# ---- leaderboards ----------------------------------------------------------
def board_wars():
    out = []
    # nation 1: 5 wars, 4 wins
    for i in range(4):
        out.append(war(10 + i, att_n=1, def_n=50 + i, att_damage_dealt=1000, def_damage_dealt=100))
    out.append(war(14, att_n=1, def_n=55, result="defender_win", att_damage_dealt=0, def_damage_dealt=900))
    # nation 3: 1 win only (below threshold)
    out.append(war(20, att_n=3, def_n=60, att_damage_dealt=9000, def_damage_dealt=0))
    # nation 5: ongoing only (no data)
    out.append(war(30, att_n=5, def_n=61, status="active", result=None, data_quality="pending"))
    return out


def test_leaderboards_respect_threshold_and_data():
    per = w.nation_stats(board_wars(), w.alliances_side_fn([US]))
    win_rate = w.leaderboard(per, "win_rate", min_wars=5)
    assert [r[0] for r in win_rate] == [1]          # nation 3 has too few completed wars
    assert abs(win_rate[0][2] - 0.8) < 1e-9
    dealt = w.leaderboard(per, "damage_dealt")
    assert [r[0] for r in dealt] == [3, 1]           # nation 5 has no data and is left out
    net = w.leaderboard(per, "net_damage")
    assert net[0][0] == 3 and net[0][2] == 9000
    assert w.leaderboard(per, "victories")[0][0] == 1


def test_unknown_category_rejected():
    try:
        w.leaderboard({}, "nonsense")
    except ValueError:
        return
    raise AssertionError("accepted unknown category")


# ---- formatting ------------------------------------------------------------
def test_formatting_and_provenance_text():
    assert w.fmt_money(1234567) == "$1,234,567"
    assert w.fmt_money(-5) == "-$5"
    assert w.fmt_signed_money(10) == "+$10"
    assert w.fmt_pct(None) == "n/a" and w.fmt_pct(0.5) == "50.0%"
    s = w.aggregate([war(1, att_damage_dealt=100)], w.conflict_side_fn(ROLES))
    text = " ".join(v for _, v in w.stats_fields(s))
    assert "partial" in text.lower() and "nothing here is estimated" in text
    assert "`API`" in text


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
