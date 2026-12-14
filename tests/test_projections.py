from datetime import date

import pytest

from nbafa import adddrop, injuries, matchup, projections, zscores
from nbafa.models import RosterBatch, RosterEntry
from nbafa.snapshots import set_matchup, store_roster_batch
from nbafa.sources import EspnInjurySource

from .conftest import espn_payload

TODAY = date(2026, 12, 15)   # salı
ROSTERS = {
    "Kaan": [("Stephen Curry", "GSW", "PG,SG", "IL"), ("Fred VanVleet", "HOU", "PG", "PG"),
             ("Jarrett Allen", "CLE", "C", "C"), ("Jaren Jackson Jr.", "MEM", "PF,C", "IL")],
    "Rakip": [("Nikola Jokic", "DEN", "C", "C"), ("Jalen Brunson", "NYK", "PG", "PG"),
              ("Anthony Edwards", "MIN", "SG,SF", "SF")],
    "Ucuncu": [("Luka Doncic", "DAL", "PG,SG", "PG"), ("Paolo Banchero", "ORL", "PF", "PF")],
}


@pytest.fixture
def league(full):
    entries = tuple(RosterEntry(t, n, nba, pos, slot)
                    for t, ps in ROSTERS.items() for n, nba, pos, slot in ps)
    store_roster_batch(full, RosterBatch("sertfantazi", TODAY, entries, "t"), source="t", imported_at="x")
    injuries.store_reports(full, EspnInjurySource(fetcher=lambda u, t: espn_payload()).fetch_injuries(), TODAY)
    zscores.compute_and_store(full, "2026-12-10")
    return full


def proj_for(conn, *ids):
    ctx = projections.build_context(conn, TODAY)
    return ctx, projections.build_projections(conn, ids, ctx)


def test_context_uses_schedule(league):
    ctx, p = proj_for(league, 1628386)
    assert ctx.scheduled and ctx.week_start == date(2026, 12, 14) and ctx.week_end == date(2026, 12, 20)
    allen = p[1628386]
    full_week = allen.games["week_full"]
    assert allen.games["week_rem"] <= full_week <= 4
    assert allen.expected["week_rem"] == allen.games["week_rem"]      # sağlıklı
    assert allen.games["ros"] > 40


def test_blend_uses_recent_form(league):
    _, p = proj_for(league, 1628386)
    a = p[1628386]
    assert a.n_recent == 10
    expected = 0.7 * a.season["reb"] + 0.3 * a.recent["reb"]
    assert a.rate["reb"] == pytest.approx(expected)


def test_injury_drives_expected_games(league):
    _, p = proj_for(league, 201939, 1628991, 1628973)
    curry, jjj, brunson = p[201939], p[1628991], p[1628973]
    assert curry.expected["week_rem"] == 0                  # 28 Aralık'a kadar yok
    assert 0 < curry.expected["ros"] < curry.games["ros"]   # döndükten sonra sayılır
    assert jjj.expected["ros"] == 0 and jjj.injury.long_term
    assert any("uzun süreli" in f for f in jjj.flags)
    assert brunson.injury.availability(TODAY) == 0.6               # day-to-day
    assert brunson.expected["week_rem"] <= brunson.games["week_rem"]


def test_flags_for_absence_and_small_sample(league):
    _, p = proj_for(league, 1631094)
    banchero = p[1631094]   # 4 maç, ekimden beri oynamıyor
    text = " | ".join(banchero.flags)
    assert "az veri: 4 maç" in text and "oynamadı" in text


def test_variance_from_logs(league):
    _, p = proj_for(league, 1628386)
    assert p[1628386].var["reb"] > 0 and p[1628386].var["fg_res"] >= 0


def test_ros_contribution_is_weekly(league):
    _, p = proj_for(league, 1628386)
    a = p[1628386]
    weekly = a.contribution("ros")["pts"]
    assert weekly == pytest.approx(a.rate["pts"] * a.expected["ros"] / a.weeks_left)
    assert 2 * a.rate["pts"] < weekly < 4.5 * a.rate["pts"]


def test_adddrop_week_horizon_and_injured_drop(league):
    state = adddrop.load_league(league, "sertfantazi", today=TODAY)
    rec = adddrop.recommend(state, "Kaan", horizon="ros", per_add=5, top=20)
    drops = {s.drop.name for s in rec.swaps}
    # sezonu kapatan JJJ'yi bırakmak öneriler arasında olmalı
    assert "Jaren Jackson Jr." in drops
    text = adddrop.format_recommendation(rec, "sertfantazi")
    assert "sezonun kalanı" in text
    week = adddrop.recommend(state, "Kaan", horizon="week_rem")
    assert week.horizon == "week_rem"


def test_matchup_projection(league):
    state = adddrop.load_league(league, "sertfantazi", today=TODAY)
    m = matchup.project(state, "Kaan", "Rakip")
    assert m.opp_name == "Rakip" and len(m.categories) == 9
    assert all(0 <= c.win_prob <= 1 for c in m.categories)
    assert 0 <= m.win_prob_matchup <= 1
    # Kaan'ın 2 oyuncusu bu hafta yok -> beklenen maç takvimdekinden az
    kaan = state.teams["kaan"]
    assert m.my_games < sum(p.proj.games["week_rem"] for p in kaan)
    assert "Eşleşmeyi kazanma" in matchup.format_matchup(m)
    punted = matchup.project(state, "Kaan", "Rakip", punt=("FT%",))
    assert [c.cat for c in punted.categories if c.punted] == ["FT%"]


def test_matchup_symmetry():
    m = matchup.MatchupProjection("x", "", "", "week_rem", "a", "A", "b", "B", 1, 1, [
        matchup.CategoryOutlook(c, 0, 0, 0.5, False) for c in "abcdefghi"])
    assert m.win_prob_matchup == pytest.approx(0.5)
    assert m.expected_cats == pytest.approx(4.5)


def test_set_matchup_manual(league):
    set_matchup(league, "sertfantazi", TODAY, "Kaan", "Ucuncu", source="manual", updated_at="x")
    from nbafa.snapshots import get_opponent

    assert get_opponent(league, "sertfantazi", TODAY, "kaan") == "ucuncu"
