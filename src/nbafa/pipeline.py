"""Günlük çalıştırma akışı (`nbafa daily`).

Adımlar birbirinden bağımsızdır: biri hata verirse kaydedilir ve diğerleri
çalışmaya devam eder (ör. stats.nba.com yanıt vermese de kadrolar içe aktarılır).
"""

from __future__ import annotations

import sqlite3
import traceback
from dataclasses import dataclass, field
from datetime import date

from . import adddrop, db, health, injuries, matchup, snapshots, zscores
from .config import Settings, season_for
from .matching import PlayerMatcher, rematch_rosters
from .sources.base import GAMELOGS, INJURIES, PLAYERS, ROSTERS, SCHEDULE, STATS, DataSource


@dataclass
class DailyResult:
    lines: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    health: health.HealthReport | None = None

    def log(self, msg: str) -> None:
        self.lines.append(msg)

    def fail(self, msg: str) -> None:
        self.errors.append(msg)
        self.lines.append(f"HATA: {msg}")

    @property
    def ok(self) -> bool:
        return not self.errors

    def text(self) -> str:
        parts = list(self.lines)
        if self.health:
            parts += ["", health.format_report(self.health)]
        return "\n".join(parts)


def update_nba(conn: sqlite3.Connection, settings: Settings, source: DataSource, today: date,
               result: DailyResult) -> None:
    now = settings.now_iso()
    season = season_for(today)
    n = 0
    try:
        if source.supports(PLAYERS):
            n = snapshots.store_players(conn, source.fetch_players(), now)
            result.log(f"NBA oyuncu havuzu: {n} oyuncu")
        if source.supports(STATS):
            n = snapshots.store_stats(conn, source.fetch_season_stats(season), today, season, now)
            result.log(f"NBA {season} sezon istatistikleri: {n} oyuncu ({today.isoformat()} anlık görüntüsü)")
        db.record_update(conn, "nba", source.name, now, data_date=today.isoformat(), rows=n)
    except Exception as exc:
        db.record_update(conn, "nba", source.name, now, ok=False, message=str(exc)[:500])
        result.fail(f"NBA verisi alınamadı ({source.name}): {exc}")

    # Maç kütüğü ve takvim ayrı adımlar: biri başarısız olsa diğerleri sürer.
    if source.supports(GAMELOGS):
        try:
            n = snapshots.store_game_logs(conn, source.fetch_game_logs(season))
            db.record_update(conn, "gamelogs", source.name, now, data_date=today.isoformat(), rows=n)
            result.log(f"Maç kütüğü: {n} oyuncu-maç kaydı")
        except Exception as exc:
            db.record_update(conn, "gamelogs", source.name, now, ok=False, message=str(exc)[:500])
            result.fail(f"maç kütüğü alınamadı: {exc}")
    if source.supports(SCHEDULE):
        try:
            n = snapshots.store_schedule(conn, source.fetch_schedule(season))
            db.record_update(conn, "schedule", source.name, now, data_date=today.isoformat(), rows=n)
            result.log(f"Takvim: {n} normal sezon maçı")
        except Exception as exc:
            db.record_update(conn, "schedule", source.name, now, ok=False, message=str(exc)[:500])
            result.fail(f"takvim alınamadı: {exc}")


def update_injuries(conn: sqlite3.Connection, settings: Settings, source: DataSource, today: date,
                    result: DailyResult) -> None:
    now = settings.now_iso()
    try:
        reports = source.fetch_injuries()
        n, unmatched = injuries.store_reports(conn, reports, today)
        db.record_update(conn, "injuries", source.name, now, data_date=today.isoformat(), rows=n)
        msg = f"Sakatlık raporu ({source.name}): {n} oyuncu"
        if unmatched:
            msg += f", {unmatched} NBA havuzuyla eşleşmedi"
        if getattr(source, "skipped", 0):
            msg += f", {source.skipped} kayıt okunamadı"
        result.log(msg)
    except Exception as exc:
        db.record_update(conn, "injuries", source.name, now, ok=False, message=str(exc)[:500])
        result.fail(f"sakatlık raporu alınamadı ({source.name}): {exc}")


def import_rosters(conn: sqlite3.Connection, settings: Settings, source: DataSource,
                   result: DailyResult, *, force: bool = False) -> int:
    now = settings.now_iso()
    try:
        batches = source.fetch_rosters(settings.leagues)
    except Exception as exc:
        result.fail(f"kadrolar okunamadı ({source.name}): {exc}")
        return 0
    for err in getattr(source, "errors", []):
        result.fail(f"içe aktarma: {err}")
    matcher = PlayerMatcher(conn)
    imported = 0
    for batch in batches:
        try:
            res = snapshots.store_roster_batch(conn, batch, source=source.name, imported_at=now,
                                               matcher=matcher, force=force)
        except Exception as exc:
            result.fail(f"{batch.origin}: {exc}")
            continue
        if res.skipped:
            continue
        imported += 1
        db.record_update(conn, batch.league_slug, source.name, now, data_date=res.snapshot_date,
                         rows=res.rows, message=batch.origin)
        msg = f"Kadro içe aktarıldı: {batch.league_slug} {res.snapshot_date} — {res.rows} oyuncu"
        if res.unmatched:
            msg += f", {len(res.unmatched)} eşleşmedi"
        result.log(msg)
    if not imported:
        result.log("Yeni kadro dosyası yok.")
    return imported


def import_season_totals(conn: sqlite3.Connection, settings: Settings, source: DataSource,
                         result: DailyResult, *, force: bool = False) -> int:
    """imports/<lig>/sezon/ altındaki Yahoo sezon toplamlarını içe aktarır."""
    from . import season_totals

    if not hasattr(source, "fetch_season_totals"):
        return 0
    now = settings.now_iso()
    before = len(getattr(source, "errors", []))
    batches = source.fetch_season_totals(settings.leagues)
    for err in getattr(source, "errors", [])[before:]:
        result.fail(f"sezon toplamları: {err}")
    n = 0
    for b in batches:
        if not force and snapshots.already_imported(conn, b.fingerprint):
            continue
        d = b.snapshot_date.isoformat()
        unknown = season_totals.store(conn, b.league_slug, d, list(b.rows), source=source.name, imported_at=now)
        conn.execute(
            """INSERT OR REPLACE INTO import_files(sha256, path, league_slug, snapshot_date, imported_at)
               VALUES (?, ?, ?, ?, ?)""", (b.fingerprint, b.origin, b.league_slug, d, now))
        conn.commit()
        n += 1
        msg = f"Sezon toplamları içe aktarıldı: {b.league_slug} {d} — {len(b.rows)} takım"
        if unknown:
            msg += f" (kadrolarda bulunmayan takım adı: {', '.join(unknown)})"
        result.log(msg)
    return n


def run_daily(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    nba_source: DataSource | None,
    roster_sources: list[DataSource],
    injury_source: DataSource | None = None,
    today: date | None = None,
) -> DailyResult:
    today = today or settings.today()
    result = DailyResult()
    result.log(f"nbafa günlük çalıştırma — {settings.now_iso()}")
    db.sync_leagues(conn, settings.leagues)

    if nba_source is not None:
        update_nba(conn, settings, nba_source, today, result)
        changed = rematch_rosters(conn, only_unmatched=True)
        if changed:
            result.log(f"Yeni havuzla {changed} oyuncu daha eşleşti")

    for src in roster_sources:
        if src.supports(ROSTERS):
            import_rosters(conn, settings, src, result)
            import_season_totals(conn, settings, src, result)

    if injury_source is not None and injury_source.supports(INJURIES):
        update_injuries(conn, settings, injury_source, today, result)

    try:
        stats_date = snapshots.latest_stats_date(conn)
        if stats_date:
            n = zscores.compute_and_store(conn, stats_date, settings.min_games)
            result.log(f"z-score: {n} oyuncu (havuz: en az {settings.min_games} maç, {stats_date})")
    except Exception as exc:
        result.fail(f"z-score hesaplanamadı: {exc}\n{traceback.format_exc(limit=3)}")

    for lg in settings.leagues:
        try:
            diff = snapshots.latest_diff(conn, lg.slug)
        except Exception as exc:
            result.fail(f"{lg.slug} kadro farkı: {exc}")
            continue
        if diff is None:
            continue
        snapshots.store_diff(conn, diff)
        result.log(format_diff(conn, diff, lg.name))

    for lg in settings.leagues:
        if not lg.my_team:
            continue
        try:
            state = adddrop.load_league(conn, lg.slug, min_games=settings.min_games, today=today)
            rec = adddrop.recommend(state, lg.my_team, punt=lg.punt, top=3)
        except LookupError as exc:
            result.log(f"{lg.name} add-drop: {exc}")
            continue
        except Exception as exc:
            result.fail(f"{lg.name} add-drop: {exc}")
            continue
        result.log(adddrop.format_recommendation(rec, lg.name, show_profile=False))
        opp = snapshots.get_opponent(conn, lg.slug, state.ctx.today, lg.my_team)
        if opp:
            try:
                result.log(matchup.format_matchup(matchup.project(state, lg.my_team, opp, punt=lg.punt)))
            except Exception as exc:
                result.fail(f"{lg.name} eşleşme: {exc}")

    result.health = health.check(conn, settings, today)
    return result


def format_diff(conn: sqlite3.Connection, diff: snapshots.RosterDiff, league_name: str) -> str:
    names = {r["team_key"]: r["team_name"] for r in conn.execute(
        "SELECT team_key, team_name FROM teams WHERE league_slug = ?", (diff.league_slug,))}
    head = f"{league_name}: {diff.from_date} → {diff.to_date}"
    if not diff.moves:
        return f"{head}: kadro hareketi yok"
    out = [head]
    for tk, mv in diff.by_team().items():
        out.append(f"  {names.get(tk, tk)}")
        for m in mv["add"]:
            src = f" (← {names.get(m.other_team, m.other_team)})" if m.other_team else ""
            out.append(f"    + {m.player_name}{src}")
        for m in mv["drop"]:
            dst = f" (→ {names.get(m.other_team, m.other_team)})" if m.other_team else ""
            out.append(f"    - {m.player_name}{dst}")
    return "\n".join(out)
