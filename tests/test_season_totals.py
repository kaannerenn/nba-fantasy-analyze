from dataclasses import replace
from datetime import date

import pytest

from nbafa import analysis, season_totals, zscores
from nbafa.models import RosterBatch, RosterEntry
from nbafa.snapshots import store_roster_batch

YAHOO = """team,W-L-T,FGM/FGA,FG%,FTM/FTA,FT%,3PTM,PTS,REB,AST,ST,BLK,TO
Kaan,7-2-0,"1,450/3,000",.483,600/780,.769,320,"3,900","1,700",900,260,170,480
Rakip,5-4-0,"1,500/3,200",.469,"700/850",.824,350,"4,100","1,600","1,000",240,140,520
Ucuncu,3-6-0,"1,300/2,800",.464,500/690,.725,280,"3,500","1,900",850,230,210,430
"""


def test_parse_yahoo_style_csv():
    rows = {r.team_name: r for r in season_totals.parse_csv(YAHOO)}
    k = rows["Kaan"]
    assert k.values["PTS"] == 3900 and k.values["STL"] == 260
    assert k.values["FG%"] == pytest.approx(0.483) and (k.fgm, k.fga) == (1450, 3000)
    assert (k.wins, k.losses, k.ties) == (7, 2, 0)


def test_parse_variants_and_errors():
    rows = season_totals.parse_csv("takim;PTS;FG%;FTM/FTA;W;L\nA;100;47,5%;80/100;3;1\n")
    a = rows[0]
    assert a.values["FG%"] == pytest.approx(0.475)
    assert a.values["FT%"] == pytest.approx(0.8)        # FTM/FTA'dan hesaplandı
    assert (a.wins, a.losses, a.ties) == (3, 1, None)
    with pytest.raises(season_totals.SeasonTotalsError):
        season_totals.parse_csv("foo,bar\n1,2\n")
    with pytest.raises(season_totals.SeasonTotalsError):
        season_totals.parse_csv("team,PTS\nA,abc\n")


def test_store_ranks_and_standings(conn):
    unknown = season_totals.store(conn, "sertfantazi", "2026-12-15", season_totals.parse_csv(YAHOO),
                                  source="t", imported_at="x")
    assert unknown == []          # teams tablosu boşken uyarı yok
    d, rows = season_totals.latest(conn, "sertfantazi")
    rk = season_totals.ranks(rows)
    assert rk["rakip"]["PTS"] == 1 and rk["ucuncu"]["REB"] == 1
    assert rk["ucuncu"]["TO"] == 1 and rk["rakip"]["TO"] == 3      # TO'da az olan iyi
    st = season_totals.standings(conn, "sertfantazi")
    assert [t["team"] for t in st["teams"]] == ["Kaan", "Rakip", "Ucuncu"]   # kayda göre
    assert st["teams"][0]["record"] == "7-2-0"


def test_team_analysis_compares_season_and_projection(seeded, settings):
    settings.leagues = [replace(settings.leagues[0], my_team="Kaan"), settings.leagues[1]]
    ros = {"Kaan": ["Stephen Curry", "Fred VanVleet", "Jarrett Allen"],
           "Rakip": ["Nikola Jokic", "Jalen Brunson"], "Ucuncu": ["Luka Doncic", "Victor Wembanyama"]}
    entries = tuple(RosterEntry(t, n) for t, ps in ros.items() for n in ps)
    store_roster_batch(seeded, RosterBatch("sertfantazi", date(2026, 12, 15), entries, "t"),
                       source="t", imported_at="x")
    zscores.compute_and_store(seeded, "2026-12-10")
    assert season_totals.store(seeded, "sertfantazi", "2026-12-15",
                               season_totals.parse_csv(YAHOO + "Hayalet,0-0-0,,,,,1,1,1,1,1,1,1\n"),
                               source="t", imported_at="x") == ["Hayalet"]
    out = analysis.team_analysis(seeded, settings, "sertfantazi", today=date(2026, 12, 15))
    assert "PROJEKSİYON" in out["ranking_basis"]
    ys = out["yahoo_season_to_date"]
    assert ys["available"] and ys["record"] == "7-2-0"
    pts = next(c for c in ys["categories"] if c["cat"] == "PTS")
    assert {"season_rank", "projected_rank", "trend"} <= set(pts)
    assert pts["trend"] in {"iyileşiyor", "kötüleşiyor", "benzer"}
    st = analysis.standings(seeded, settings, "sertfantazi")
    assert next(t for t in st["teams"] if t["team"] == "Kaan")["is_my_team"]
    assert not analysis.standings(seeded, settings, "not-chaos")["available"]


def test_season_folder_imported_not_as_roster(conn, settings, capsys):
    from nbafa.pipeline import DailyResult, import_rosters, import_season_totals
    from nbafa.sources import ManualImportSource

    folder = settings.imports_dir / "sertfantazi"
    (folder / "sezon").mkdir(parents=True)
    (folder / "14-12-2026.csv").write_text("team,player\nKaan,Stephen Curry\n", encoding="utf-8")
    (folder / "sezon" / "15-12-2026.csv").write_text(YAHOO, encoding="utf-8")
    src = ManualImportSource(settings.imports_dir, today=lambda: date(2026, 12, 15))
    res = DailyResult()
    assert import_rosters(conn, settings, src, res) == 1
    assert import_season_totals(conn, settings, src, res) == 1
    assert import_season_totals(conn, settings, src, res) == 0      # aynı dosya tekrar işlenmez
    assert res.ok, res.errors
    assert season_totals.latest(conn, "sertfantazi")[0] == "2026-12-15"
    assert any("Rakip, Ucuncu" in line for line in res.lines)       # kadrolarda olmayan takımlar uyarısı
