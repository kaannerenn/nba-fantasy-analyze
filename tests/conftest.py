"""Ortak test yardımcıları. Hiçbir test stats.nba.com'a gerçek istek atmaz."""

from __future__ import annotations

from pathlib import Path

import pytest

from nbafa import db
from nbafa.config import League, Settings

STAT_HEADERS = ["PLAYER_ID", "PLAYER_NAME", "TEAM_ABBREVIATION", "GP", "MIN", "FGM", "FGA",
                "FG3M", "FTM", "FTA", "REB", "AST", "TOV", "STL", "BLK", "PTS"]
PLAYER_HEADERS = ["PERSON_ID", "DISPLAY_LAST_COMMA_FIRST", "DISPLAY_FIRST_LAST", "ROSTERSTATUS",
                  "TEAM_ID", "TEAM_ABBREVIATION"]

# (id, ad, takım, GP, MIN, FGM, FGA, 3PM, FTM, FTA, REB, AST, TOV, STL, BLK, PTS)  -- sezon toplamı
FAKE_STATS = [
    (201939, "Stephen Curry", "GSW", 20, 640, 180, 380, 90, 100, 110, 90, 120, 60, 25, 8, 550),
    (1629029, "Luka Dončić", "DAL", 20, 700, 210, 440, 70, 150, 200, 180, 170, 80, 30, 10, 640),
    (1628991, "Jaren Jackson Jr.", "MEM", 18, 540, 120, 250, 30, 80, 100, 110, 30, 35, 20, 30, 350),
    (203999, "Nikola Jokić", "DEN", 20, 720, 220, 380, 20, 100, 125, 250, 200, 70, 30, 15, 560),
    (1630162, "Anthony Edwards", "MIN", 19, 680, 190, 420, 70, 90, 110, 100, 80, 50, 25, 12, 540),
    (1628386, "Jarrett Allen", "CLE", 20, 600, 120, 190, 0, 50, 90, 200, 40, 25, 15, 25, 290),
    (1641705, "Victor Wembanyama", "SAS", 19, 590, 160, 330, 50, 70, 85, 210, 70, 60, 22, 70, 440),
    (1627832, "Fred VanVleet", "HOU", 20, 650, 100, 260, 60, 40, 45, 70, 120, 30, 30, 10, 300),
    (1631094, "Paolo Banchero", "ORL", 4, 130, 30, 70, 5, 20, 30, 30, 15, 10, 3, 2, 85),
    (1626164, "Devin Booker", "PHX", 20, 700, 190, 400, 50, 120, 135, 80, 130, 55, 20, 5, 550),
    (1628973, "Jalen Brunson", "NYK", 20, 690, 200, 410, 50, 110, 130, 70, 150, 50, 18, 4, 560),
    (1641706, "Brandon Miller", "CHA", 20, 650, 140, 320, 60, 50, 60, 90, 50, 30, 20, 12, 390),
]


def stats_payload(rows=FAKE_STATS) -> dict:
    return {"resultSets": [{"name": "LeagueDashPlayerStats", "headers": STAT_HEADERS,
                            "rowSet": [list(r) for r in rows]}]}


def players_payload(rows=FAKE_STATS, extra=()) -> dict:
    data = [[r[0], "", r[1], 1, 0, r[2]] for r in rows]
    data += [list(e) for e in extra]
    return {"resultSets": [{"name": "CommonAllPlayers", "headers": PLAYER_HEADERS, "rowSet": data}]}


class FakeFetcher:
    def __init__(self, fail_times: int = 0, extra_players=()):
        self.calls: list[tuple[str, dict]] = []
        self.fail_times = fail_times
        self.extra_players = extra_players

    def __call__(self, endpoint, params, timeout):
        self.calls.append((endpoint, params))
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ConnectionError("simüle zaman aşımı")
        if endpoint == "commonallplayers":
            return players_payload(extra=self.extra_players)
        if endpoint == "leaguedashplayerstats":
            return stats_payload()
        raise KeyError(endpoint)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        root=tmp_path,
        db_path=tmp_path / "data" / "test.sqlite3",
        imports_dir=tmp_path / "imports",
        reports_dir=tmp_path / "reports",
        leagues=[League("sertfantazi", "sertfantazi"), League("not-chaos", "Not Chaos")],
        nba_request_delay=0,
    )


@pytest.fixture
def conn(settings):
    c = db.connect(settings.db_path)
    db.sync_leagues(c, settings.leagues)
    yield c
    c.close()


@pytest.fixture
def seeded(conn):
    """Oyuncu havuzu ve istatistikleri yüklenmiş veritabanı."""
    from datetime import date

    from nbafa import snapshots
    from nbafa.sources import NbaStatsSource

    src = NbaStatsSource(fetcher=FakeFetcher(), delay=0, sleep=lambda s: None)
    snapshots.store_players(conn, src.fetch_players(), "2026-12-10T09:15:00+03:00")
    snapshots.store_stats(conn, src.fetch_season_stats("2026-27"), date(2026, 12, 10), "2026-27",
                          "2026-12-10T09:15:00+03:00")
    return conn
