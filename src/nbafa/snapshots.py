"""Tarihli kayıt: kadro ve istatistik anlık görüntüleri, kadro farkları.

Eski günler asla silinmez. Aynı lig için aynı gün tekrar içe aktarılırsa
yalnızca o günün o lige ait anlık görüntüsü yenilenir (gün içi düzeltme).
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date

from .matching import PlayerMatcher, normalize_name
from .models import GameLog, NbaPlayer, RosterBatch, ScheduledGame, StatLine
from .schedule import week_bounds


def team_key(team_name: str) -> str:
    key = normalize_name(team_name)
    return re.sub(r"\s+", "-", key) or "takim"


# --- NBA havuzu / istatistik ------------------------------------------------
def store_players(conn: sqlite3.Connection, players: list[NbaPlayer], updated_at: str) -> int:
    for p in players:
        conn.execute(
            """INSERT INTO nba_players(nba_id, full_name, norm_name, team_abbr, is_active, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(nba_id) DO UPDATE SET full_name=excluded.full_name,
                   norm_name=excluded.norm_name, team_abbr=excluded.team_abbr,
                   is_active=excluded.is_active, updated_at=excluded.updated_at""",
            (p.nba_id, p.full_name, normalize_name(p.full_name), p.team_abbr, int(p.is_active), updated_at),
        )
    conn.commit()
    return len(players)


def store_stats(
    conn: sqlite3.Connection, lines: list[StatLine], snapshot_date: date, season: str, updated_at: str
) -> int:
    d = snapshot_date.isoformat()
    conn.execute("DELETE FROM player_stats_snapshots WHERE snapshot_date = ?", (d,))
    for s in lines:
        # İstatistikte olup havuzda olmayan oyuncu (ör. sezon içinde serbest kalan)
        conn.execute(
            """INSERT INTO nba_players(nba_id, full_name, norm_name, team_abbr, is_active, updated_at)
               VALUES (?, ?, ?, ?, 1, ?) ON CONFLICT(nba_id) DO NOTHING""",
            (s.nba_id, s.name, normalize_name(s.name), s.team_abbr, updated_at),
        )
        conn.execute(
            """INSERT INTO player_stats_snapshots(snapshot_date, season, nba_id, team_abbr, gp, min,
                   fgm, fga, ftm, fta, fg3m, pts, reb, ast, stl, blk, tov)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (d, season, s.nba_id, s.team_abbr, s.gp, s.min, s.fgm, s.fga, s.ftm, s.fta,
             s.fg3m, s.pts, s.reb, s.ast, s.stl, s.blk, s.tov),
        )
    conn.commit()
    return len(lines)


def store_game_logs(conn: sqlite3.Connection, logs: list[GameLog]) -> int:
    conn.executemany(
        """INSERT OR REPLACE INTO player_game_logs(game_id, nba_id, game_date, team_abbr, min, fgm, fga,
               ftm, fta, fg3m, pts, reb, ast, stl, blk, tov) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        [(g.game_id, g.nba_id, g.game_date, g.team_abbr, g.min, g.fgm, g.fga, g.ftm, g.fta, g.fg3m,
          g.pts, g.reb, g.ast, g.stl, g.blk, g.tov) for g in logs],
    )
    conn.commit()
    return len(logs)


def store_schedule(conn: sqlite3.Connection, games: list[ScheduledGame]) -> int:
    if not games:
        return 0
    # Ertelenen maçların tarihi değişebilir: bu sezonun takvimini tümüyle yenile.
    conn.execute("DELETE FROM schedule_games")
    conn.executemany("INSERT OR REPLACE INTO schedule_games(game_id, game_date, home, away) VALUES (?,?,?,?)",
                     [(g.game_id, g.game_date, g.home, g.away) for g in games])
    conn.commit()
    return len(games)


def set_matchup(conn: sqlite3.Connection, league_slug: str, week_day: date, team_name: str,
                opponent_name: str, *, source: str, updated_at: str) -> tuple[str, str]:
    """Bir haftanın eşleşmesini iki yönlü kaydeder. week_day haftanın herhangi bir günü."""
    start = week_bounds(week_day)[0].isoformat()
    a, b = team_key(team_name), team_key(opponent_name)
    for t, o in ((a, b), (b, a)):
        conn.execute(
            """INSERT INTO matchups(league_slug, week_start, team_key, opponent_key, source, updated_at)
               VALUES (?,?,?,?,?,?) ON CONFLICT(league_slug, week_start, team_key)
               DO UPDATE SET opponent_key=excluded.opponent_key, source=excluded.source,
                   updated_at=excluded.updated_at""",
            (league_slug, start, t, o, source, updated_at),
        )
    conn.commit()
    return a, b


def get_opponent(conn: sqlite3.Connection, league_slug: str, week_day: date, team: str) -> str | None:
    start = week_bounds(week_day)[0].isoformat()
    r = conn.execute(
        "SELECT opponent_key FROM matchups WHERE league_slug = ? AND week_start = ? AND team_key = ?",
        (league_slug, start, team_key(team)),
    ).fetchone()
    return r[0] if r else None


def latest_stats_date(conn: sqlite3.Connection) -> str | None:
    return conn.execute("SELECT MAX(snapshot_date) FROM player_stats_snapshots").fetchone()[0]


# --- Kadrolar ---------------------------------------------------------------
@dataclass
class ImportResult:
    league_slug: str
    snapshot_date: str
    rows: int
    unmatched: list[str] = field(default_factory=list)
    skipped: bool = False


def already_imported(conn: sqlite3.Connection, fingerprint: str | None) -> bool:
    if not fingerprint:
        return False
    return conn.execute("SELECT 1 FROM import_files WHERE sha256 = ?", (fingerprint,)).fetchone() is not None


def store_roster_batch(
    conn: sqlite3.Connection,
    batch: RosterBatch,
    *,
    source: str,
    imported_at: str,
    matcher: PlayerMatcher | None = None,
    force: bool = False,
) -> ImportResult:
    d = batch.snapshot_date.isoformat()
    if not force and already_imported(conn, batch.fingerprint):
        return ImportResult(batch.league_slug, d, 0, skipped=True)
    matcher = matcher or PlayerMatcher(conn)

    conn.execute("DELETE FROM roster_snapshots WHERE league_slug = ? AND snapshot_date = ?",
                 (batch.league_slug, d))
    unmatched = []
    seen: set[tuple[str, str]] = set()
    for e in batch.entries:
        tk = team_key(e.team_name)
        norm = normalize_name(e.player_name)
        if (tk, norm) in seen:
            continue
        seen.add((tk, norm))
        conn.execute(
            """INSERT INTO teams(league_slug, team_key, team_name, first_seen, last_seen)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(league_slug, team_key) DO UPDATE SET team_name=excluded.team_name,
                   first_seen=MIN(teams.first_seen, excluded.first_seen),
                   last_seen=MAX(teams.last_seen, excluded.last_seen)""",
            (batch.league_slug, tk, e.team_name, d, d),
        )
        res = matcher.match(e.player_name, e.nba_team)
        if res.nba_id is None:
            unmatched.append(e.player_name)
        conn.execute(
            """INSERT INTO roster_snapshots(snapshot_date, league_slug, team_key, player_name, norm_name,
                   nba_team, positions, slot, status, nba_id, match_method, source, imported_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (d, batch.league_slug, tk, e.player_name, norm, e.nba_team, e.positions, e.slot,
             e.status, res.nba_id, res.method, source, imported_at),
        )
    for e in batch.entries:
        if e.opponent:
            set_matchup(conn, batch.league_slug, batch.snapshot_date, e.team_name, e.opponent,
                        source="import", updated_at=imported_at)
    if batch.fingerprint:
        conn.execute(
            """INSERT OR REPLACE INTO import_files(sha256, path, league_slug, snapshot_date, imported_at)
               VALUES (?, ?, ?, ?, ?)""",
            (batch.fingerprint, batch.origin, batch.league_slug, d, imported_at),
        )
    conn.commit()
    return ImportResult(batch.league_slug, d, len(seen), unmatched)


def snapshot_dates(conn: sqlite3.Connection, league_slug: str) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT snapshot_date FROM roster_snapshots WHERE league_slug = ? ORDER BY snapshot_date",
        (league_slug,),
    )
    return [r[0] for r in rows]


# --- Kadro farkı ------------------------------------------------------------
@dataclass(frozen=True)
class Move:
    team_key: str
    move: str            # 'add' | 'drop'
    player_key: str
    player_name: str
    nba_id: int | None
    other_team: str | None = None   # takas/transfer: karşı takım


@dataclass
class RosterDiff:
    league_slug: str
    from_date: str
    to_date: str
    moves: list[Move]

    def by_team(self) -> dict[str, dict[str, list[Move]]]:
        out: dict[str, dict[str, list[Move]]] = {}
        for m in self.moves:
            out.setdefault(m.team_key, {"add": [], "drop": []})[m.move].append(m)
        return out


def _player_key(row: sqlite3.Row) -> str:
    return f"nba:{row['nba_id']}" if row["nba_id"] is not None else f"name:{row['norm_name']}"


def _roster(conn: sqlite3.Connection, league_slug: str, d: str) -> dict[str, dict[str, sqlite3.Row]]:
    teams: dict[str, dict[str, sqlite3.Row]] = {}
    for r in conn.execute(
        "SELECT * FROM roster_snapshots WHERE league_slug = ? AND snapshot_date = ?", (league_slug, d)
    ):
        teams.setdefault(r["team_key"], {})[_player_key(r)] = r
    return teams


def diff_rosters(conn: sqlite3.Connection, league_slug: str, from_date: str, to_date: str) -> RosterDiff:
    """İki günün kadrosunu karşılaştırır; her takımın aldığı/bıraktığı oyuncular."""
    old, new = _roster(conn, league_slug, from_date), _roster(conn, league_slug, to_date)
    old_owner = {pk: tk for tk, ps in old.items() for pk in ps}
    new_owner = {pk: tk for tk, ps in new.items() for pk in ps}
    moves: list[Move] = []
    for tk in sorted(set(old) | set(new)):
        before, after = old.get(tk, {}), new.get(tk, {})
        for pk in sorted(after.keys() - before.keys()):
            r = after[pk]
            moves.append(Move(tk, "add", pk, r["player_name"], r["nba_id"], old_owner.get(pk)))
        for pk in sorted(before.keys() - after.keys()):
            r = before[pk]
            moves.append(Move(tk, "drop", pk, r["player_name"], r["nba_id"], new_owner.get(pk)))
    return RosterDiff(league_slug, from_date, to_date, moves)


def latest_diff(conn: sqlite3.Connection, league_slug: str) -> RosterDiff | None:
    dates = snapshot_dates(conn, league_slug)
    if len(dates) < 2:
        return None
    return diff_rosters(conn, league_slug, dates[-2], dates[-1])


def store_diff(conn: sqlite3.Connection, diff: RosterDiff) -> int:
    conn.execute(
        "DELETE FROM roster_moves WHERE league_slug = ? AND from_date = ? AND to_date = ?",
        (diff.league_slug, diff.from_date, diff.to_date),
    )
    for m in diff.moves:
        conn.execute(
            """INSERT INTO roster_moves(league_slug, from_date, to_date, team_key, move, player_key,
                   player_name, nba_id, other_team) VALUES (?,?,?,?,?,?,?,?,?)""",
            (diff.league_slug, diff.from_date, diff.to_date, m.team_key, m.move, m.player_key,
             m.player_name, m.nba_id, m.other_team),
        )
    conn.commit()
    return len(diff.moves)
