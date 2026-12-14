from datetime import date

import pytest

from nbafa import adddrop, zscores
from nbafa.models import RosterBatch, RosterEntry
from nbafa.snapshots import store_roster_batch

# Kaan: guard ağırlıklı (REB/BLK zayıf), Booker IL'de.
ROSTERS = {
    "Kaan": [("Stephen Curry", "GSW", "PG,SG", "PG"), ("Fred VanVleet", "HOU", "PG", "SG"),
             ("Jalen Brunson", "NYK", "PG", "G"), ("Jarrett Allen", "CLE", "C", "C"),
             ("Devin Booker", "PHX", "PG,SG", "IL")],
    "Rakip Bir": [("Nikola Jokic", "DEN", "C", "C"), ("Anthony Edwards", "MIN", "SG,SF", "SF"),
                  ("Paolo Banchero", "ORL", "PF", "PF")],
    "Rakip Iki": [("Luka Doncic", "DAL", "PG,SG", "PG"), ("Jaren Jackson Jr.", "MEM", "PF,C", "C")],
}
TODAY = date(2026, 12, 14)
# Serbest: Wembanyama (19 maç), Brandon Miller (20 maç). Banchero kadrolu.


@pytest.fixture
def league(seeded):
    entries = tuple(
        RosterEntry(team, name, nba, pos, slot)
        for team, players in ROSTERS.items() for name, nba, pos, slot in players
    )
    store_roster_batch(seeded, RosterBatch("sertfantazi", date(2026, 12, 10), entries, "t"),
                       source="t", imported_at="x")
    zscores.compute_and_store(seeded, "2026-12-10")
    return seeded


def test_free_agents_use_z_pool_and_exclude_rostered(league):
    state = adddrop.load_league(league, "sertfantazi", today=TODAY)
    assert {p.name for p in state.free_agents} == {"Victor Wembanyama", "Brandon Miller"}
    assert all(p.z_total is not None for p in state.free_agents)


def test_team_totals_use_availability_and_volume_for_pct(league):
    from nbafa import injuries

    state = adddrop.load_league(league, "sertfantazi", today=TODAY)
    kaan = state.teams["kaan"]
    booker = next(p for p in kaan if p.name == "Devin Booker")
    # IL'de ama sakatlık bilgisi yok -> katkı verir (otomatik dışlanmaz)
    assert booker.on_il and booker.contribution("ros")["pts"] > 0
    tot = adddrop.team_totals(kaan, "ros")
    contribs = [p.contribution("ros") for p in kaan]
    assert tot["FG%"] == pytest.approx(sum(c["fgm"] for c in contribs) / sum(c["fga"] for c in contribs))

    # uzun süreli sakat (elle not) -> ufuk içinde dönüşe kadar katkı yok
    injuries.set_note(league, 1626164, "season", note="sezonu kapattı", created_at="x")
    state2 = adddrop.load_league(league, "sertfantazi", today=TODAY)
    booker2 = next(p for p in state2.teams["kaan"] if p.name == "Devin Booker")
    assert booker2.contribution("ros")["pts"] == 0
    assert booker2.proj.injury.long_term


def test_win_prob():
    assert adddrop.win_prob(10, 10, 2, "PTS") == pytest.approx(0.5)
    assert adddrop.win_prob(12, 10, 2, "PTS") > 0.8
    assert adddrop.win_prob(12, 10, 2, "TO") < 0.2          # TO'da az olan kazanır
    assert adddrop.win_prob(12, 10, 0, "PTS") == 1.0


def test_recommend_prefers_big_for_guard_team(league):
    state = adddrop.load_league(league, "sertfantazi", today=TODAY)
    rec = adddrop.recommend(state, "Kaan", per_add=3)
    assert rec.swaps, "en az bir öneri beklenir"
    best = rec.swaps[0]
    assert best.add.name == "Victor Wembanyama"
    assert best.delta > 0 and best.cat_delta["BLK"] > 0
    assert 0 <= rec.baseline <= 9
    assert len(rec.profile) == 9 and rec.n_opponents == 2


def test_punt_removes_categories(league):
    state = adddrop.load_league(league, "sertfantazi", today=TODAY)
    rec = adddrop.recommend(state, "kaan", punt=("FT%", "TO"))
    assert rec.cats == ("PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%")
    assert rec.baseline <= 7
    assert all("FT%" not in s.cat_delta for s in rec.swaps)
    assert [p.cat for p in rec.profile if p.punted] == ["FT%", "TO"]


def test_position_warning_when_last_center_leaves(league):
    state = adddrop.load_league(league, "sertfantazi", today=TODAY)
    roster = state.teams["kaan"]
    allen = next(p for p in roster if p.name == "Jarrett Allen")
    miller = next(p for p in state.free_agents if p.name == "Brandon Miller")
    curry = next(p for p in roster if p.name == "Stephen Curry")
    assert "C" in adddrop._position_warnings(roster, allen, miller)[0]
    assert adddrop._position_warnings(roster, curry, miller) == []   # başka guard'lar var


def test_unknown_team_lists_names(league):
    state = adddrop.load_league(league, "sertfantazi", today=TODAY)
    with pytest.raises(LookupError, match="Rakip Bir"):
        adddrop.find_team(state, "Olmayan Takım")
    assert adddrop.find_team(state, "rakip iki") == "rakip-iki"


def test_format_contains_swaps(league):
    state = adddrop.load_league(league, "sertfantazi", today=TODAY)
    text = adddrop.format_recommendation(adddrop.recommend(state, "Kaan"), "sertfantazi")
    assert "+Victor Wembanyama" in text and "Profil" in text and "Δ" in text


def test_config_punt_parsing(tmp_path):
    from nbafa.config import load_settings, normalize_categories

    assert normalize_categories(["ft", "TOV", "3ptm"]) == ("FT%", "TO", "3PM")
    with pytest.raises(ValueError):
        normalize_categories(["XYZ"])
    (tmp_path / "config.toml").write_text(
        '[[leagues]]\nslug = "bum"\nname = "BUM"\nmy_team = "Kaan"\npunt = ["FT%"]\n', encoding="utf-8")
    lg = load_settings(tmp_path).leagues[0]
    assert (lg.my_team, lg.punt) == ("Kaan", ("FT%",))
