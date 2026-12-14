"""Ortak test yardımcıları. Hiçbir test stats.nba.com'a gerçek istek atmaz."""

from __future__ import annotations

from datetime import date, timedelta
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


LOG_HEADERS = ["SEASON_ID", "PLAYER_ID", "PLAYER_NAME", "TEAM_ABBREVIATION", "GAME_ID", "GAME_DATE",
               "MATCHUP", "MIN", "FGM", "FGA", "FG3M", "FTM", "FTA", "REB", "AST", "STL", "BLK", "TOV", "PTS"]
SCHED_HEADERS = ["gameId", "gameDateEst", "gameDate", "homeTeam_teamTricode", "awayTeam_teamTricode"]
SEASON_START = date(2026, 10, 21)
SEASON_END = date(2027, 4, 11)
TEAMS = sorted({r[2] for r in FAKE_STATS})


def fake_game_logs(rows=FAKE_STATS) -> list[list]:
    """Her oyuncu için gp maç, iki günde bir; değerler ortalama etrafında oynar."""
    out = []
    for r in rows:
        pid, name, team, gp, mins = r[0], r[1], r[2], r[3], r[4]
        tot = dict(zip(("FGM", "FGA", "FG3M", "FTM", "FTA", "REB", "AST", "TOV", "STL", "BLK", "PTS"),
                       (r[5], r[6], r[7], r[8], r[9], r[10], r[11], r[12], r[13], r[14], r[15])))
        for g in range(gp):
            day = SEASON_START + timedelta(days=2 * g)
            k = 1 + 0.2 * ((g % 3) - 1)
            vals = {c: round(v / gp * k, 1) for c, v in tot.items()}
            vals["FGM"] = min(vals["FGM"], vals["FGA"])
            vals["FTM"] = min(vals["FTM"], vals["FTA"])
            out.append(["22026", pid, name, team, f"0022600{pid % 1000:03d}{g:03d}", day.isoformat(),
                        f"{team} vs. XXX", round(mins / gp, 1), vals["FGM"], vals["FGA"], vals["FG3M"],
                        vals["FTM"], vals["FTA"], vals["REB"], vals["AST"], vals["STL"], vals["BLK"],
                        vals["TOV"], vals["PTS"]])
    return out


def fake_schedule() -> list[list]:
    """12 takım, iki günde bir maç günü; her takım bazı günleri atlar (maç sayısı farklı olsun)."""
    rows = [["0012600001", "2026-10-10T00:00:00Z", "10/10/2026 00:00:00", "GSW", "LAL"]]  # hazırlık maçı
    n = 0
    day = SEASON_START
    while day <= SEASON_END:
        k = (day - SEASON_START).days // 2
        playing = [t for i, t in enumerate(TEAMS) if (k + i) % 4 != 0]
        for a, b in zip(playing[0::2], playing[1::2]):
            n += 1
            rows.append([f"00226{n:05d}", f"{day.isoformat()}T00:00:00Z", "", a, b])
        day += timedelta(days=2)
    return rows


def espn_payload() -> dict:
    return {"injuries": [
        {"displayName": "Golden State Warriors", "injuries": [{
            "status": "Out", "shortComment": "Curry ayak bileği nedeniyle iki hafta yok.",
            "athlete": {"displayName": "Stephen Curry", "team": {"abbreviation": "GS"}},
            "details": {"type": "Ankle", "returnDate": "2026-12-28", "fantasyStatus": {"description": "OUT"}},
        }]},
        {"displayName": "Memphis Grizzlies", "injuries": [{
            "status": "Out", "athlete": {"displayName": "Jaren Jackson Jr.", "team": {"abbreviation": "MEM"}},
            "details": {"type": "Knee", "fantasyStatus": {"abbreviation": "OFS"}},
        }]},
        {"displayName": "New York Knicks", "injuries": [{
            "status": "Day-To-Day", "athlete": {"displayName": "Jalen Brunson", "team": {"abbreviation": "NY"}},
            "details": {"type": "Calf"},
        }, {"bozuk": "kayıt"}]},
    ]}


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
        if endpoint == "leaguegamelog":
            return {"resultSets": [{"name": "LeagueGameLog", "headers": LOG_HEADERS, "rowSet": fake_game_logs()}]}
        if endpoint == "scheduleleaguev2":
            return {"resultSets": [{"name": "SeasonGames", "headers": SCHED_HEADERS, "rowSet": fake_schedule()}]}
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
def full(seeded):
    """Havuz + istatistik + maç kütüğü + takvim yüklü veritabanı."""
    from nbafa import snapshots
    from nbafa.sources import NbaStatsSource

    src = NbaStatsSource(fetcher=FakeFetcher(), delay=0, sleep=lambda s: None)
    snapshots.store_game_logs(seeded, src.fetch_game_logs("2026-27"))
    snapshots.store_schedule(seeded, src.fetch_schedule("2026-27"))
    return seeded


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
