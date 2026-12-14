"""Tek SQLite dosyası ve şema.

Tarihli kayıt ilkesi: anlık görüntü tabloları (roster_snapshots,
player_stats_snapshots, player_zscores) gün bazında tutulur ve eski günler
silinmez. Aynı gün yeniden içe aktarılırsa yalnızca o günün kaydı yenilenir.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .config import League

SCHEMA_VERSION = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS leagues (
    slug              TEXT PRIMARY KEY,
    name              TEXT NOT NULL,
    yahoo_league_key  TEXT
);

CREATE TABLE IF NOT EXISTS teams (
    league_slug  TEXT NOT NULL REFERENCES leagues(slug),
    team_key     TEXT NOT NULL,
    team_name    TEXT NOT NULL,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    PRIMARY KEY (league_slug, team_key)
);

-- NBA oyuncu havuzu (nba_api). Güncel bilgi; tarihçe stat anlık görüntülerinde.
CREATE TABLE IF NOT EXISTS nba_players (
    nba_id      INTEGER PRIMARY KEY,
    full_name   TEXT NOT NULL,
    norm_name   TEXT NOT NULL,
    team_abbr   TEXT,
    is_active   INTEGER NOT NULL DEFAULT 1,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_nba_players_norm ON nba_players(norm_name);

-- Günlük sezon toplamları anlık görüntüsü.
CREATE TABLE IF NOT EXISTS player_stats_snapshots (
    snapshot_date  TEXT NOT NULL,
    season         TEXT NOT NULL,
    nba_id         INTEGER NOT NULL,
    team_abbr      TEXT,
    gp   INTEGER NOT NULL,
    min  REAL NOT NULL DEFAULT 0,
    fgm  REAL NOT NULL, fga REAL NOT NULL,
    ftm  REAL NOT NULL, fta REAL NOT NULL,
    fg3m REAL NOT NULL,
    pts  REAL NOT NULL, reb REAL NOT NULL, ast REAL NOT NULL,
    stl  REAL NOT NULL, blk REAL NOT NULL, tov REAL NOT NULL,
    PRIMARY KEY (snapshot_date, nba_id)
);

-- Günlük kadro anlık görüntüsü (lig x takım x oyuncu).
CREATE TABLE IF NOT EXISTS roster_snapshots (
    snapshot_date  TEXT NOT NULL,
    league_slug    TEXT NOT NULL REFERENCES leagues(slug),
    team_key       TEXT NOT NULL,
    player_name    TEXT NOT NULL,     -- Yahoo'daki ad, olduğu gibi
    norm_name      TEXT NOT NULL,
    nba_team       TEXT,              -- NBA kısaltmasına çevrilmiş takım
    positions      TEXT,              -- "PG,SG" (yalnızca kadro kısıtı)
    slot           TEXT,              -- PG / BN / IL ...
    status         TEXT,              -- INJ, O, GTD ...
    nba_id         INTEGER,           -- NULL = eşleşmedi
    match_method   TEXT,              -- override / exact / exact+team / fuzzy / NULL
    source         TEXT NOT NULL,
    imported_at    TEXT NOT NULL,
    PRIMARY KEY (snapshot_date, league_slug, team_key, norm_name)
);
CREATE INDEX IF NOT EXISTS ix_roster_league_date ON roster_snapshots(league_slug, snapshot_date);

-- Elle düzeltme tablosu: Yahoo adı (+ isteğe bağlı takım) -> NBA kimliği.
CREATE TABLE IF NOT EXISTS player_map_overrides (
    norm_name   TEXT NOT NULL,
    nba_team    TEXT NOT NULL DEFAULT '',   -- '' = takımdan bağımsız
    nba_id      INTEGER NOT NULL,
    note        TEXT,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (norm_name, nba_team)
);

-- İki kadro anlık görüntüsünden çıkarılan hareketler (silinmez).
CREATE TABLE IF NOT EXISTS roster_moves (
    league_slug  TEXT NOT NULL,
    from_date    TEXT NOT NULL,
    to_date      TEXT NOT NULL,
    team_key     TEXT NOT NULL,
    move         TEXT NOT NULL CHECK (move IN ('add', 'drop')),
    player_key   TEXT NOT NULL,       -- 'nba:<id>' ya da 'name:<norm>'
    player_name  TEXT NOT NULL,
    nba_id       INTEGER,
    other_team   TEXT,                -- oyuncu başka takımdan geldiyse/gittiyse
    PRIMARY KEY (league_slug, from_date, to_date, team_key, move, player_key)
);

-- Günlük 9-Cat z-score'ları (aynı havuz, tüm araçlar için).
CREATE TABLE IF NOT EXISTS player_zscores (
    snapshot_date  TEXT NOT NULL,
    nba_id         INTEGER NOT NULL,
    gp     INTEGER NOT NULL,
    z_pts  REAL NOT NULL, z_reb REAL NOT NULL, z_ast REAL NOT NULL,
    z_stl  REAL NOT NULL, z_blk REAL NOT NULL, z_3pm REAL NOT NULL,
    z_fg   REAL NOT NULL, z_ft  REAL NOT NULL, z_to  REAL NOT NULL,
    z_total REAL NOT NULL,
    PRIMARY KEY (snapshot_date, nba_id)
);

-- Maç kütüğü (değişmeyen olgular; her maç bir kez).
CREATE TABLE IF NOT EXISTS player_game_logs (
    game_id    TEXT NOT NULL,
    nba_id     INTEGER NOT NULL,
    game_date  TEXT NOT NULL,
    team_abbr  TEXT,
    min  REAL NOT NULL,
    fgm  REAL NOT NULL, fga REAL NOT NULL,
    ftm  REAL NOT NULL, fta REAL NOT NULL,
    fg3m REAL NOT NULL,
    pts  REAL NOT NULL, reb REAL NOT NULL, ast REAL NOT NULL,
    stl  REAL NOT NULL, blk REAL NOT NULL, tov REAL NOT NULL,
    PRIMARY KEY (game_id, nba_id)
);
CREATE INDEX IF NOT EXISTS ix_logs_player_date ON player_game_logs(nba_id, game_date);

-- Normal sezon takvimi.
CREATE TABLE IF NOT EXISTS schedule_games (
    game_id    TEXT PRIMARY KEY,
    game_date  TEXT NOT NULL,
    home       TEXT NOT NULL,
    away       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_schedule_date ON schedule_games(game_date);

-- Günlük sakatlık raporları (ESPN vb.); eski günler silinmez.
CREATE TABLE IF NOT EXISTS injury_reports (
    report_date  TEXT NOT NULL,
    source       TEXT NOT NULL,
    norm_name    TEXT NOT NULL,
    player_name  TEXT NOT NULL,
    nba_id       INTEGER,
    team_abbr    TEXT,
    status       TEXT NOT NULL,
    return_date  TEXT,
    detail       TEXT,
    PRIMARY KEY (report_date, source, norm_name)
);

-- Elle sakatlık notları (ESPN'den önceliklidir).
CREATE TABLE IF NOT EXISTS injury_notes (
    nba_id      INTEGER PRIMARY KEY,
    status      TEXT NOT NULL CHECK (status IN ('out', 'season', 'available')),
    out_until   TEXT,              -- bu tarihten itibaren oynar (YYYY-MM-DD)
    note        TEXT,
    created_at  TEXT NOT NULL
);

-- Haftalık eşleşmeler (week_start = haftanın pazartesisi).
CREATE TABLE IF NOT EXISTS matchups (
    league_slug   TEXT NOT NULL,
    week_start    TEXT NOT NULL,
    team_key      TEXT NOT NULL,
    opponent_key  TEXT NOT NULL,
    source        TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    PRIMARY KEY (league_slug, week_start, team_key)
);

-- Yahoo sezon kategori toplamları ve puan durumu (geçmiş; günlük, silinmez).
CREATE TABLE IF NOT EXISTS season_category_totals (
    snapshot_date  TEXT NOT NULL,
    league_slug    TEXT NOT NULL,
    team_key       TEXT NOT NULL,
    team_name      TEXT NOT NULL,
    pts REAL, reb REAL, ast REAL, stl REAL, blk REAL, fg3m REAL,
    fg_pct REAL, ft_pct REAL, tov REAL,
    fgm REAL, fga REAL, ftm REAL, fta REAL,
    wins INTEGER, losses INTEGER, ties INTEGER,
    source       TEXT NOT NULL,
    imported_at  TEXT NOT NULL,
    PRIMARY KEY (snapshot_date, league_slug, team_key)
);

-- Kaynak güncelleme kayıtları (sağlık kontrolü için).
CREATE TABLE IF NOT EXISTS source_updates (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    scope        TEXT NOT NULL,       -- 'nba' ya da lig slug'ı
    source       TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    data_date    TEXT,
    rows         INTEGER NOT NULL DEFAULT 0,
    ok           INTEGER NOT NULL DEFAULT 1,
    message      TEXT
);

-- İçe aktarılmış dosyalar (aynı dosya iki kez işlenmesin).
CREATE TABLE IF NOT EXISTS import_files (
    sha256       TEXT PRIMARY KEY,
    path         TEXT NOT NULL,
    league_slug  TEXT NOT NULL,
    snapshot_date TEXT NOT NULL,
    imported_at  TEXT NOT NULL
);
"""


def connect(db_path: Path | str) -> sqlite3.Connection:
    if str(db_path) != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL" if str(db_path) != ":memory:" else "PRAGMA journal_mode = MEMORY")
    init_schema(conn)
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def sync_leagues(conn: sqlite3.Connection, leagues: list[League]) -> None:
    for lg in leagues:
        conn.execute(
            """INSERT INTO leagues(slug, name, yahoo_league_key) VALUES (?, ?, ?)
               ON CONFLICT(slug) DO UPDATE SET name=excluded.name,
                   yahoo_league_key=COALESCE(excluded.yahoo_league_key, leagues.yahoo_league_key)""",
            (lg.slug, lg.name, lg.yahoo_league_key),
        )
    conn.commit()


def record_update(
    conn: sqlite3.Connection,
    scope: str,
    source: str,
    updated_at: str,
    *,
    data_date: str | None = None,
    rows: int = 0,
    ok: bool = True,
    message: str | None = None,
) -> None:
    conn.execute(
        """INSERT INTO source_updates(scope, source, updated_at, data_date, rows, ok, message)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (scope, source, updated_at, data_date, rows, int(ok), message),
    )
    conn.commit()
