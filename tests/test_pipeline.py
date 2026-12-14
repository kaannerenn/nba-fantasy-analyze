from datetime import date

from nbafa import health
from nbafa.cli import main
from nbafa.pipeline import run_daily
from nbafa.sources import ManualImportSource, NbaStatsSource

from .conftest import FakeFetcher

DAY1 = """## Kaan
PG Stephen Curry GS - PG,SG
C Nikola Jokic Den - C
BN Bilinmeyen Adam Bos - SF
## Rakip
PG Jalen Brunson NY - PG
"""
DAY2 = """## Kaan
PG Stephen Curry GS - PG,SG
C Nikola Jokic Den - C
F Victor Wembanyama SA - PF,C
## Rakip
PG Jalen Brunson NY - PG
BN Bilinmeyen Adam Bos - SF
"""


def _nba(fail=0):
    return NbaStatsSource(fetcher=FakeFetcher(fail_times=fail), delay=0, retries=1, sleep=lambda s: None)


def test_daily_end_to_end(conn, settings):
    folder = settings.imports_dir / "sertfantazi"
    folder.mkdir(parents=True)
    (folder / "2026-12-10.txt").write_text(DAY1, encoding="utf-8")
    manual = ManualImportSource(settings.imports_dir, today=lambda: date(2026, 12, 10))

    r1 = run_daily(conn, settings, nba_source=_nba(), roster_sources=[manual], today=date(2026, 12, 10))
    assert r1.ok, r1.errors
    assert conn.execute("SELECT COUNT(*) FROM player_zscores").fetchone()[0] == 11

    (folder / "2026-12-11.txt").write_text(DAY2, encoding="utf-8")
    r2 = run_daily(conn, settings, nba_source=_nba(), roster_sources=[manual], today=date(2026, 12, 11))
    assert r2.ok, r2.errors
    text = r2.text()
    assert "+ Victor Wembanyama" in text
    assert "- Bilinmeyen Adam (→ Rakip)" in text
    # iki günün istatistik ve kadro görüntüsü de duruyor
    assert conn.execute("SELECT COUNT(DISTINCT snapshot_date) FROM player_stats_snapshots").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(DISTINCT snapshot_date) FROM roster_snapshots").fetchone()[0] == 2

    rep = r2.health
    sert = next(h for h in rep.leagues if h.slug == "sertfantazi")
    assert (sert.last_snapshot, sert.teams, sert.players, sert.unmatched) == ("2026-12-11", 2, 5, 1)
    assert sert.unmatched_names == ["Bilinmeyen Adam"]
    chaos = next(h for h in rep.leagues if h.slug == "not-chaos")
    assert chaos.last_snapshot is None and "hiç kadro" in chaos.warnings[0]
    assert "Eşleşmeyen" in health.format_report(rep)


def test_daily_continues_when_nba_fails(conn, settings):
    folder = settings.imports_dir / "sertfantazi"
    folder.mkdir(parents=True)
    (folder / "2026-12-10.txt").write_text(DAY1, encoding="utf-8")
    manual = ManualImportSource(settings.imports_dir, today=lambda: date(2026, 12, 10))
    res = run_daily(conn, settings, nba_source=_nba(fail=5), roster_sources=[manual], today=date(2026, 12, 10))
    assert not res.ok
    assert conn.execute("SELECT COUNT(*) FROM roster_snapshots").fetchone()[0] == 4
    assert res.health.nba_last_ok is False
    assert any("BAŞARISIZ" in line for line in health.format_report(res.health).splitlines())


def test_health_marks_stale_rosters(conn, settings):
    from nbafa.models import RosterBatch, RosterEntry
    from nbafa.snapshots import store_roster_batch

    store_roster_batch(conn, RosterBatch("sertfantazi", date(2026, 12, 1),
                                         (RosterEntry("Kaan", "X Y"),), "t"), source="t", imported_at="x")
    rep = health.check(conn, settings, today=date(2026, 12, 11))
    sert = next(h for h in rep.leagues if h.slug == "sertfantazi")
    assert any("10 gündür" in w for w in sert.warnings)


def test_cli_skip_nba_and_map(tmp_path, monkeypatch, capsys):
    (tmp_path / "config.toml").write_text(
        '[[leagues]]\nslug = "bum"\nname = "BUM"\n', encoding="utf-8")
    monkeypatch.delenv("NBAFA_DB", raising=False)
    monkeypatch.delenv("NBAFA_IMPORTS", raising=False)
    monkeypatch.delenv("NBAFA_CONFIG", raising=False)
    assert main(["--root", str(tmp_path), "init"]) == 0
    assert (tmp_path / "imports" / "bum").is_dir()
    (tmp_path / "imports" / "bum" / "2026-12-11.csv").write_text(
        "team,player,nba_team\nKaan,Steph Curry,GS\n", encoding="utf-8")
    assert main(["--root", str(tmp_path), "daily", "--skip-nba", "--skip-injuries", "--date", "2026-12-11"]) == 0
    assert (tmp_path / "reports" / "daily-2026-12-11.txt").is_file()
    out = capsys.readouterr().out
    assert "BUM" in out and "1 eşleşmedi" in out

    # oyuncu havuzunu elle ekleyip eşleme tablosunu kullan
    import sqlite3

    c = sqlite3.connect(tmp_path / "data" / "nbafa.sqlite3")
    c.execute("INSERT INTO nba_players VALUES (201939,'Stephen Curry','stephen curry','GSW',1,'x')")
    c.commit()
    c.close()
    assert main(["--root", str(tmp_path), "map", "Steph Curry", "201939"]) == 0
    assert "1 kadro kaydı güncellendi" in capsys.readouterr().out
    assert main(["--root", str(tmp_path), "health"]) == 0
    capsys.readouterr()
    assert main(["--root", str(tmp_path), "unmatched"]) == 0
    assert "Eşleşmeyen oyuncu yok." in capsys.readouterr().out


def test_daily_includes_adddrop_for_my_team(conn, settings):
    from dataclasses import replace

    settings.leagues = [replace(settings.leagues[0], my_team="Kaan"), settings.leagues[1]]
    folder = settings.imports_dir / "sertfantazi"
    folder.mkdir(parents=True)
    (folder / "2026-12-10.txt").write_text(DAY1, encoding="utf-8")
    manual = ManualImportSource(settings.imports_dir, today=lambda: date(2026, 12, 10))
    res = run_daily(conn, settings, nba_source=_nba(), roster_sources=[manual], today=date(2026, 12, 10))
    assert res.ok, res.errors
    assert "sertfantazi — Kaan" in res.text()
    assert "Öneriler" in res.text()


def test_cli_adddrop_requires_team(tmp_path, capsys, monkeypatch):
    for k in ("NBAFA_DB", "NBAFA_IMPORTS", "NBAFA_CONFIG"):
        monkeypatch.delenv(k, raising=False)
    (tmp_path / "config.toml").write_text('[[leagues]]\nslug = "bum"\nname = "BUM"\n', encoding="utf-8")
    assert main(["--root", str(tmp_path), "add-drop", "bum"]) == 1
    assert "my_team" in capsys.readouterr().out
