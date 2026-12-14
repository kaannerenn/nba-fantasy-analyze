from datetime import date

import pytest

from nbafa import injuries, snapshots
from nbafa.schedule import team_game_dates, team_games_played, us_today, week_bounds
from nbafa.sources import EspnInjurySource, NbaStatsSource, SourceError

from .conftest import FakeFetcher, espn_payload


def test_game_logs_and_schedule_parse(full):
    n_logs = full.execute("SELECT COUNT(*) FROM player_game_logs").fetchone()[0]
    assert n_logs == sum(r for (r,) in full.execute("SELECT gp FROM player_stats_snapshots"))
    # hazırlık maçı (001...) takvime girmez
    assert full.execute("SELECT COUNT(*) FROM schedule_games WHERE game_id LIKE '001%'").fetchone()[0] == 0
    first = full.execute("SELECT MIN(game_date) FROM schedule_games").fetchone()[0]
    assert first == "2026-10-21"
    week = team_game_dates(full, date(2026, 12, 14), date(2026, 12, 20))
    counts = {t: len(d) for t, d in week.items()}
    assert set(counts.values()) <= {2, 3, 4} and len(set(counts.values())) > 1
    assert team_games_played(full)["GSW"] == 20


def test_schedule_date_fallback_format():
    from nbafa.sources.nba_stats import _iso_day

    assert _iso_day("2026-12-14T00:00:00Z") == "2026-12-14"
    assert _iso_day("12/4/2026 00:00:00") == "2026-12-04"
    assert _iso_day(None) == ""


def test_store_schedule_refreshes():
    from nbafa import db
    from nbafa.models import ScheduledGame

    c = db.connect(":memory:")
    snapshots.store_schedule(c, [ScheduledGame("0022600001", "2026-12-14", "GSW", "LAL")])
    snapshots.store_schedule(c, [ScheduledGame("0022600001", "2026-12-16", "GSW", "LAL")])  # ertelendi
    assert c.execute("SELECT game_date FROM schedule_games").fetchall()[0][0] == "2026-12-16"


def test_week_and_us_date():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    assert week_bounds(date(2026, 12, 17)) == (date(2026, 12, 14), date(2026, 12, 20))
    tr_morning = datetime(2026, 12, 15, 9, 15, tzinfo=ZoneInfo("Europe/Istanbul"))
    assert us_today(tr_morning) == date(2026, 12, 15)
    tr_late = datetime(2026, 12, 15, 2, 0, tzinfo=ZoneInfo("Europe/Istanbul"))
    assert us_today(tr_late) == date(2026, 12, 14)


def test_espn_parsing():
    src = EspnInjurySource(fetcher=lambda url, t: espn_payload())
    reps = {r.player_name: r for r in src.fetch_injuries()}
    assert src.skipped == 1
    assert reps["Stephen Curry"].return_date == "2026-12-28"
    assert reps["Stephen Curry"].team_abbr == "GSW"
    assert "Ankle" in reps["Stephen Curry"].detail
    assert reps["Jaren Jackson Jr."].status == "Out For Season"
    assert reps["Jalen Brunson"].status == "Day-To-Day"


def test_espn_bad_payload_and_retry():
    calls = []

    def flaky(url, t):
        calls.append(url)
        if len(calls) < 2:
            raise ConnectionError("x")
        return {"beklenmedik": 1}

    with pytest.raises(SourceError, match="biçim"):
        EspnInjurySource(fetcher=flaky, sleep=lambda s: None).fetch_injuries()
    assert len(calls) == 2


def test_injury_resolution_priority(seeded):
    today = date(2026, 12, 14)
    reps = EspnInjurySource(fetcher=lambda u, t: espn_payload()).fetch_injuries()
    assert injuries.store_reports(seeded, reps, today) == (3, 0)
    ids = [201939, 1628991, 1628973, 203999, 1630162]
    info = injuries.resolve(seeded, ids, today, yahoo_status={1630162: "Q", 203999: None})
    curry, jjj, brunson = info[201939], info[1628991], info[1628973]
    assert curry.kind == "out" and curry.return_date == date(2026, 12, 28)
    assert curry.availability(date(2026, 12, 20)) == 0 and curry.availability(date(2026, 12, 28)) == 1
    assert not curry.long_term
    assert jjj.kind == "season" and jjj.long_term
    assert brunson.kind == "dtd" and brunson.availability(date(2026, 12, 15)) == 0.6
    assert brunson.availability(date(2026, 12, 20)) == 1
    assert info[1630162].source == "yahoo"
    assert 203999 not in info

    # elle not ESPN'in önüne geçer
    injuries.set_note(seeded, 201939, "out", out_until=date(2027, 2, 1), note="ameliyat", created_at="x")
    curry2 = injuries.resolve(seeded, [201939], today)[201939]
    assert curry2.source == "manual" and curry2.long_term
    injuries.set_note(seeded, 201939, "available", created_at="x")
    assert injuries.resolve(seeded, [201939], today)[201939].availability(today) == 1
    assert injuries.clear_note(seeded, 201939)

    # rapor çok eskiyse kullanılmaz
    assert 201939 not in injuries.resolve(seeded, [201939], date(2026, 12, 30))


def test_classify():
    assert injuries.classify("Out For Season") == "season"
    assert injuries.classify("O") == "out"
    assert injuries.classify("GTD") == "dtd"
    assert injuries.classify("P") == "probable"
    assert injuries.classify(None) is None


def test_opponent_column_creates_matchups(seeded, tmp_path):
    from nbafa.config import League
    from nbafa.sources import ManualImportSource

    folder = tmp_path / "bum"
    folder.mkdir()
    (folder / "15-12-2026.csv").write_text(
        "team,player,opponent\nKaan,Stephen Curry,Rakip FC\nKaan,Luka Doncic,Rakip FC\n"
        "Rakip FC,Jalen Brunson,Kaan\nÜçüncü,Nikola Jokic,Dördüncü\n", encoding="utf-8")
    seeded.execute("INSERT INTO leagues(slug, name) VALUES ('bum', 'BUM')")
    batch = ManualImportSource(tmp_path).fetch_rosters([League("bum", "BUM")])[0]
    snapshots.store_roster_batch(seeded, batch, source="t", imported_at="x")
    assert snapshots.get_opponent(seeded, "bum", date(2026, 12, 19), "Kaan") == "rakip-fc"
    assert snapshots.get_opponent(seeded, "bum", date(2026, 12, 14), "Rakip FC") == "kaan"
    assert snapshots.get_opponent(seeded, "bum", date(2026, 12, 14), "Dördüncü") == "ucuncu"
    assert snapshots.get_opponent(seeded, "bum", date(2026, 12, 21), "Kaan") is None   # sonraki hafta


def test_nba_source_new_endpoints_use_throttle():
    f = FakeFetcher()
    src = NbaStatsSource(fetcher=f, delay=0, sleep=lambda s: None)
    src.fetch_game_logs("2026-27")
    src.fetch_schedule("2026-27")
    assert [c[0] for c in f.calls] == ["leaguegamelog", "scheduleleaguev2"]
    assert f.calls[0][1]["player_or_team_abbreviation"] == "P"
