"""Sağlık kontrolü: lig başına son güncelleme ve eşleşmeyen oyuncu sayısı."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date

from .config import Settings


@dataclass
class LeagueHealth:
    slug: str
    name: str
    last_snapshot: str | None
    last_import_at: str | None
    teams: int
    players: int
    unmatched: int
    fuzzy: int
    unmatched_names: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass
class HealthReport:
    today: str
    nba_last_update: str | None
    nba_last_ok: bool | None
    stats_date: str | None
    pool_size: int
    zscore_players: int
    leagues: list[LeagueHealth]
    warnings: list[str] = field(default_factory=list)
    extra_sources: dict[str, str] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.warnings and all(not lg.warnings for lg in self.leagues)


def _days_old(d: str | None, today: date) -> int | None:
    if not d:
        return None
    return (today - date.fromisoformat(d[:10])).days


def check(conn: sqlite3.Connection, settings: Settings, today: date | None = None) -> HealthReport:
    today = today or settings.today()
    stale = settings.stale_after_days
    warnings: list[str] = []

    nba = conn.execute(
        "SELECT updated_at, ok, message FROM source_updates WHERE scope = 'nba' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    stats_date = conn.execute("SELECT MAX(snapshot_date) FROM player_stats_snapshots").fetchone()[0]
    pool = conn.execute(
        "SELECT COUNT(*) FROM player_stats_snapshots WHERE snapshot_date = ? AND gp >= ?",
        (stats_date, settings.min_games),
    ).fetchone()[0]
    zcount = conn.execute(
        "SELECT COUNT(*) FROM player_zscores WHERE snapshot_date = ?", (stats_date,)
    ).fetchone()[0]

    if nba is None:
        warnings.append("NBA istatistikleri hiç çekilmemiş")
    elif not nba["ok"]:
        warnings.append(f"son NBA güncellemesi başarısız: {nba['message']}")
    age = _days_old(stats_date, today)
    if age is not None and age > stale:
        warnings.append(f"NBA istatistikleri {age} gündür güncellenmedi ({stats_date})")

    extra: dict[str, str] = {}
    labels = {"gamelogs": "maç kütüğü", "schedule": "takvim", "injuries": "sakatlık raporu"}
    for scope, label in labels.items():
        row = conn.execute(
            "SELECT updated_at, ok, message FROM source_updates WHERE scope = ? ORDER BY id DESC LIMIT 1",
            (scope,)).fetchone()
        if row is None:
            extra[label] = "hiç"
            continue
        extra[label] = f"{row['updated_at'][:16]} ({'başarılı' if row['ok'] else 'BAŞARISIZ'})"
        if not row["ok"]:
            warnings.append(f"son {label} güncellemesi başarısız: {(row['message'] or '')[:150]}")

    leagues: list[LeagueHealth] = []
    for lg in conn.execute("SELECT slug, name FROM leagues ORDER BY name COLLATE NOCASE"):
        slug = lg["slug"]
        last = conn.execute(
            "SELECT MAX(snapshot_date) FROM roster_snapshots WHERE league_slug = ?", (slug,)
        ).fetchone()[0]
        last_import = conn.execute(
            "SELECT MAX(updated_at) FROM source_updates WHERE scope = ? AND ok = 1", (slug,)
        ).fetchone()[0]
        h = LeagueHealth(slug, lg["name"], last, last_import, 0, 0, 0, 0)
        if last:
            row = conn.execute(
                """SELECT COUNT(DISTINCT team_key) AS teams, COUNT(*) AS players,
                          SUM(nba_id IS NULL) AS unmatched,
                          SUM(match_method LIKE 'fuzzy%') AS fuzzy
                   FROM roster_snapshots WHERE league_slug = ? AND snapshot_date = ?""",
                (slug, last),
            ).fetchone()
            h.teams, h.players = row["teams"], row["players"]
            h.unmatched, h.fuzzy = row["unmatched"] or 0, row["fuzzy"] or 0
            h.unmatched_names = [
                r[0] for r in conn.execute(
                    """SELECT player_name FROM roster_snapshots
                       WHERE league_slug = ? AND snapshot_date = ? AND nba_id IS NULL
                       ORDER BY player_name""",
                    (slug, last),
                )
            ]
        if last is None:
            h.warnings.append("hiç kadro içe aktarılmamış")
        else:
            age = _days_old(last, today)
            if age is not None and age > stale:
                h.warnings.append(f"kadro {age} gündür güncellenmedi")
        if h.unmatched:
            h.warnings.append(f"{h.unmatched} oyuncu eşleşmedi")
        leagues.append(h)

    return HealthReport(
        today=today.isoformat(),
        nba_last_update=nba["updated_at"] if nba else None,
        nba_last_ok=bool(nba["ok"]) if nba else None,
        stats_date=stats_date,
        pool_size=pool,
        zscore_players=zcount,
        leagues=leagues,
        warnings=warnings,
        extra_sources=extra,
    )


def format_report(rep: HealthReport) -> str:
    lines = [f"Sağlık kontrolü — {rep.today}"]
    nba_state = {None: "hiç", True: "başarılı", False: "BAŞARISIZ"}[rep.nba_last_ok]
    lines.append(
        f"  NBA verisi: son deneme {rep.nba_last_update or '-'} ({nba_state}), "
        f"istatistik günü {rep.stats_date or '-'}, z havuzu {rep.pool_size} oyuncu"
    )
    if rep.extra_sources:
        lines.append("  " + ", ".join(f"{k}: {v}" for k, v in rep.extra_sources.items()))
    lines.append(f"  {'Lig':<14} {'Son kadro':<11} {'Takım':>5} {'Oyuncu':>6} {'Eşleşmeyen':>10} {'Bulanık':>7}")
    for h in rep.leagues:
        lines.append(
            f"  {h.name:<14} {h.last_snapshot or '-':<11} {h.teams:>5} {h.players:>6} "
            f"{h.unmatched:>10} {h.fuzzy:>7}"
        )
    problems = [f"  ! {w}" for w in rep.warnings]
    for h in rep.leagues:
        problems += [f"  ! {h.name}: {w}" for w in h.warnings]
        if h.unmatched_names:
            problems.append(f"    eşleşmeyenler: {', '.join(h.unmatched_names[:15])}"
                            + (" ..." if len(h.unmatched_names) > 15 else ""))
    lines += problems or ["  Her şey yolunda."]
    return "\n".join(lines)
