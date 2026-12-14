"""Takvim yardımcıları: fantasy haftası ve takım maç sayıları.

Yahoo NBA fantasy haftaları pazartesi-pazar, ABD doğu saatine göredir.
Türkiye'de sabah 09:15 = ABD doğu 01:15 (aynı gün), yani "bugün" o gece
oynanacak maçları kapsar.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

US_EASTERN = ZoneInfo("America/New_York")


def us_today(now: datetime | None = None) -> date:
    return (now or datetime.now(US_EASTERN)).astimezone(US_EASTERN).date()


def week_bounds(day: date) -> tuple[date, date]:
    start = day - timedelta(days=day.weekday())
    return start, start + timedelta(days=6)


def team_game_dates(conn: sqlite3.Connection, start: date, end: date) -> dict[str, list[str]]:
    """[start, end] aralığında her takımın maç günleri."""
    out: dict[str, list[str]] = {}
    for r in conn.execute(
        "SELECT game_date, home, away FROM schedule_games WHERE game_date BETWEEN ? AND ? ORDER BY game_date",
        (start.isoformat(), end.isoformat()),
    ):
        out.setdefault(r["home"], []).append(r["game_date"])
        out.setdefault(r["away"], []).append(r["game_date"])
    return out


def has_schedule(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM schedule_games LIMIT 1").fetchone() is not None


def season_end(conn: sqlite3.Connection) -> date | None:
    d = conn.execute("SELECT MAX(game_date) FROM schedule_games").fetchone()[0]
    return date.fromisoformat(d) if d else None


def team_games_played(conn: sqlite3.Connection, until: date | None = None) -> Counter:
    """Maç kütüğünden her takımın şimdiye kadar oynadığı maç sayısı."""
    q = "SELECT team_abbr, COUNT(DISTINCT game_id) FROM player_game_logs"
    args: tuple = ()
    if until:
        q += " WHERE game_date <= ?"
        args = (until.isoformat(),)
    q += " GROUP BY team_abbr"
    return Counter({r[0]: r[1] for r in conn.execute(q, args) if r[0]})
