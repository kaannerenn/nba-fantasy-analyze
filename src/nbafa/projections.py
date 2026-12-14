"""Oyuncu projeksiyonu: form + uygunluk + takvim.

Her oyuncu için:
  * Oran (maç başı): sezon ortalaması ile son 10 maç harmanı
        oran = (1 - α) * sezon + α * son10      (α = 0.3, son 10'da en az 5 maç varsa)
  * Beklenen maç: takımın ilgili aralıktaki maç günleri x o gün oynama olasılığı
    (sakatlık bilgisinden, bkz. injuries.py)
  * Ufuklar:
        week_rem  : bu fantasy haftasının kalanı (bugün dahil, ABD tarihi)
        next_week : gelecek hafta
        ros       : sezonun geri kalanı, "ortalama bir hafta"ya bölünmüş
  * Varyans: maç kütüğünden maç başı varyans (eşleşme olasılıkları için)
  * Bayraklar: az veri, dakika eğilimi, oynamadığı maçlar, sakatlık — Claude'un
    yorumlaması için düz metin.
Takvim ya da maç kütüğü yoksa makul varsayılanlara düşer (haftada 3.5 maç,
yalnızca sezon ortalaması).
"""

from __future__ import annotations

import sqlite3
import statistics
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import injuries as inj
from .schedule import has_schedule, season_end, team_game_dates, us_today, week_bounds

RAW = ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fgm", "fga", "ftm", "fta")
COUNTING = ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov")
RECENT_GAMES = 10
RECENT_MIN_GAMES = 5
RECENT_WEIGHT = 0.3
TREND_GAMES = 5
GAMES_PER_WEEK = 3.5
HORIZONS = ("week_rem", "next_week", "ros")


@dataclass
class ProjectionContext:
    today: date
    week_start: date
    week_end: date
    next_start: date
    next_end: date
    season_end: date
    scheduled: bool
    days_week_rem: dict[str, list[str]]
    days_week_full: dict[str, list[str]]
    days_next: dict[str, list[str]]
    days_ros: dict[str, list[str]]
    team_log_dates: dict[str, list[str]]
    days_past: dict[str, list[str]]          # takvimde bugünden önceki maç günleri
    league_fg: float
    league_ft: float

    @property
    def weeks_left(self) -> float:
        return max(1.0, ((self.season_end - self.today).days + 1) / 7)

    def team_days(self, team: str | None, horizon: str) -> list[str]:
        table = {"week_rem": self.days_week_rem, "week_full": self.days_week_full,
                 "next_week": self.days_next, "ros": self.days_ros}[horizon]
        if self.scheduled and team:
            return table.get(team, [])
        return self._synthetic(horizon)

    def _synthetic(self, horizon: str) -> list[str]:
        """Takvim yoksa: iki günde bir maç varsayımı."""
        start, end = {
            "week_rem": (self.today, self.week_end),
            "week_full": (self.week_start, self.week_end),
            "next_week": (self.next_start, self.next_end),
            "ros": (self.today, self.season_end),
        }[horizon]
        n = round(((end - start).days + 1) / 7 * GAMES_PER_WEEK)
        step = max(1, ((end - start).days + 1) // max(1, n)) if n else 1
        return [(start + timedelta(days=i * step)).isoformat() for i in range(n)]


def build_context(conn: sqlite3.Connection, today: date | None = None) -> ProjectionContext:
    today = today or us_today()
    ws, we = week_bounds(today)
    ns, ne = we + timedelta(days=1), we + timedelta(days=7)
    end = season_end(conn) or date(today.year + (1 if today.month >= 7 else 0), 4, 12)
    scheduled = has_schedule(conn)
    team_logs: dict[str, list[str]] = {}
    for r in conn.execute("SELECT DISTINCT team_abbr, game_date FROM player_game_logs ORDER BY game_date"):
        if r[0]:
            team_logs.setdefault(r[0], []).append(r[1])
    agg = conn.execute(
        """SELECT SUM(fgm), SUM(fga), SUM(ftm), SUM(fta) FROM player_stats_snapshots
           WHERE snapshot_date = (SELECT MAX(snapshot_date) FROM player_stats_snapshots)""").fetchone()
    lfg = agg[0] / agg[1] if agg and agg[1] else 0.47
    lft = agg[2] / agg[3] if agg and agg[3] else 0.78
    return ProjectionContext(
        today=today, week_start=ws, week_end=we, next_start=ns, next_end=ne, season_end=end,
        scheduled=scheduled,
        days_week_rem=team_game_dates(conn, today, we),
        days_week_full=team_game_dates(conn, ws, we),
        days_next=team_game_dates(conn, ns, ne),
        days_ros=team_game_dates(conn, today, end),
        team_log_dates=team_logs,
        days_past=team_game_dates(conn, date(today.year - 1, 7, 1), today - timedelta(days=1)),
        league_fg=lfg, league_ft=lft,
    )


@dataclass
class PlayerProjection:
    nba_id: int
    name: str
    team: str | None
    gp: int
    team_gp: int
    season: dict[str, float]                 # maç başı (min dahil)
    recent: dict[str, float] | None          # son 10 maç ortalaması (min dahil)
    n_recent: int
    rate: dict[str, float]                   # harmanlanmış maç başı
    mpg_last5: float | None
    last_game: str | None
    missed_since_last: int                   # son maçından beri takımının oynadığı maç
    injury: inj.InjuryInfo | None
    games: dict[str, int]                    # takvimdeki maç sayıları
    expected: dict[str, float]               # sakatlık ayarlı beklenen maç
    var: dict[str, float]                    # maç başı varyans
    weeks_left: float
    flags: list[str] = field(default_factory=list)

    @property
    def missed(self) -> int:
        return max(0, self.team_gp - self.gp)

    @property
    def mpg(self) -> float:
        return self.season.get("min", 0.0)

    def contribution(self, horizon: str = "ros") -> dict[str, float]:
        """Ufuk için 'bir haftalık' beklenen toplamlar (ham sütunlar)."""
        g = self.expected[horizon]
        if horizon == "ros":
            g = g / self.weeks_left
        return {c: self.rate.get(c, 0.0) * g for c in RAW}

    def games_for(self, horizon: str) -> float:
        g = self.expected[horizon]
        return g / self.weeks_left if horizon == "ros" else g


def _avg(rows: list[sqlite3.Row], cols) -> dict[str, float]:
    n = len(rows)
    return {c: sum(r[c] for r in rows) / n for c in cols} if n else {}


def build_projections(conn: sqlite3.Connection, nba_ids, ctx: ProjectionContext,
                      yahoo_status: dict[int, str] | None = None) -> dict[int, PlayerProjection]:
    ids = sorted({i for i in nba_ids if i is not None})
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    stats_date = conn.execute("SELECT MAX(snapshot_date) FROM player_stats_snapshots").fetchone()[0]
    snap = {r["nba_id"]: r for r in conn.execute(
        f"SELECT * FROM player_stats_snapshots WHERE snapshot_date = ? AND nba_id IN ({marks})",
        [stats_date, *ids])} if stats_date else {}
    people = {r["nba_id"]: r for r in conn.execute(
        f"SELECT nba_id, full_name, team_abbr FROM nba_players WHERE nba_id IN ({marks})", ids)}
    logs: dict[int, list[sqlite3.Row]] = {}
    for r in conn.execute(
        f"SELECT * FROM player_game_logs WHERE nba_id IN ({marks}) ORDER BY game_date", ids):
        logs.setdefault(r["nba_id"], []).append(r)
    injuries = inj.resolve(conn, ids, ctx.today, yahoo_status)
    past = ctx.days_past if ctx.scheduled else ctx.team_log_dates
    team_played = Counter({t: len(d) for t, d in past.items()})

    out: dict[int, PlayerProjection] = {}
    for pid in ids:
        s, plog = snap.get(pid), logs.get(pid, [])
        person = people.get(pid)
        if s is not None and s["gp"] > 0:
            gp = s["gp"]
            season = {c: s[c] / gp for c in (*RAW, "min")}
        elif plog:
            gp = len(plog)
            season = _avg(plog, (*RAW, "min"))
        else:
            continue   # hiç istatistiği yok
        team = (person["team_abbr"] if person else None) or (s["team_abbr"] if s else None) \
            or (plog[-1]["team_abbr"] if plog else None)
        recent_rows = plog[-RECENT_GAMES:]
        recent = _avg(recent_rows, (*RAW, "min")) if recent_rows else None
        alpha = RECENT_WEIGHT if len(recent_rows) >= RECENT_MIN_GAMES else 0.0
        rate = {c: (1 - alpha) * season[c] + alpha * (recent or season)[c] for c in RAW}
        last5 = plog[-TREND_GAMES:]
        mpg5 = sum(r["min"] for r in last5) / len(last5) if len(last5) >= 3 else None
        last_game = plog[-1]["game_date"] if plog else None
        tdates = past.get(team or "", [])
        missed_since = sum(1 for d in tdates if last_game and d > last_game) if plog else 0

        info = injuries.get(pid)
        games, expected = {}, {}
        for h in (*HORIZONS, "week_full"):
            days = ctx.team_days(team, h)
            games[h] = len(days)
            if h in HORIZONS:
                expected[h] = inj.expected_games(info, days)

        var = _variance(plog, season, ctx)
        proj = PlayerProjection(
            nba_id=pid, name=person["full_name"] if person else str(pid), team=team, gp=gp,
            team_gp=team_played.get(team, gp) if team else gp, season=season, recent=recent,
            n_recent=len(recent_rows), rate=rate, mpg_last5=mpg5, last_game=last_game,
            missed_since_last=missed_since, injury=info, games=games, expected=expected,
            var=var, weeks_left=ctx.weeks_left,
        )
        proj.flags = _flags(proj, ctx)
        out[pid] = proj
    return out


def _variance(plog: list[sqlite3.Row], season: dict[str, float], ctx: ProjectionContext) -> dict[str, float]:
    var: dict[str, float] = {}
    if len(plog) >= 5:
        for c in COUNTING:
            var[c] = statistics.pvariance([r[c] for r in plog])
        var["fg_res"] = statistics.pvariance([r["fgm"] - ctx.league_fg * r["fga"] for r in plog])
        var["ft_res"] = statistics.pvariance([r["ftm"] - ctx.league_ft * r["fta"] for r in plog])
    else:   # Poisson benzeri varsayılan
        for c in COUNTING:
            var[c] = max(season.get(c, 0.0), 0.25)
        var["fg_res"] = season.get("fga", 0) * ctx.league_fg * (1 - ctx.league_fg)
        var["ft_res"] = season.get("fta", 0) * ctx.league_ft * (1 - ctx.league_ft)
    return var


def _flags(p: PlayerProjection, ctx: ProjectionContext) -> list[str]:
    f = []
    if p.injury:
        f.append("sakatlık: " + p.injury.summary())
        note = inj.return_note(p.injury, ctx.team_days(p.team, "ros"))
        if note and p.injury.long_term:
            f.append(f"uzun süreli sakat; dönüşte: {note}")
    elif p.missed_since_last >= 2:
        f.append(f"son {p.missed_since_last} takım maçında oynamadı (son maçı {p.last_game}); "
                 "sakatlık raporunda yok")
    if p.gp < 10:
        f.append(f"az veri: {p.gp} maç")
    if p.mpg_last5 is not None and abs(p.mpg_last5 - p.mpg) >= 4:
        word = "artıyor" if p.mpg_last5 > p.mpg else "düşüyor"
        f.append(f"dakika {word}: son {TREND_GAMES} maç {p.mpg_last5:.1f} dk, sezon {p.mpg:.1f} dk")
    if p.missed >= 5 and not p.injury:
        f.append(f"sezonda {p.missed} maç kaçırdı ({p.gp}/{p.team_gp})")
    return f
