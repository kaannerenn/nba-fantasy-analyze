"""Claude'un (MCP üzerinden) yorumlayacağı analiz paketleri.

Her fonksiyon JSON'a çevrilebilir bir sözlük döndürür. Paketler ham tablo değil:
bir soruyu yanıtlamak için gereken bağlamı (kategori profili, form, dakika,
sakatlık, takvim, öneri gerekçeleri, uyarılar) bir arada verir.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import date, timedelta

from . import adddrop, health, injuries, matchup, season_totals, snapshots
from .config import CATEGORIES, League, Settings
from .matching import PlayerMatcher, normalize_name
from .projections import PlayerProjection, build_context, build_projections
from .schedule import has_schedule, us_today, week_bounds

ZCOLS = {"PTS": "z_pts", "REB": "z_reb", "AST": "z_ast", "STL": "z_stl", "BLK": "z_blk",
         "3PM": "z_3pm", "FG%": "z_fg", "FT%": "z_ft", "TO": "z_to"}
HORIZONS = {"week_rem": "bu haftanın kalanı", "next_week": "gelecek hafta",
            "ros": "sezonun kalanı (ortalama hafta)"}


class AnalysisError(ValueError):
    """Kullanıcıya/Claude'a gösterilecek anlaşılır hata."""


def _r(v, n=2):
    return None if v is None else round(float(v), n)


def _league(settings: Settings, name: str) -> League:
    key = normalize_name(name)
    for lg in settings.leagues:
        if key in (normalize_name(lg.slug), normalize_name(lg.name)):
            return lg
    raise AnalysisError(f"Bilinmeyen lig: {name}. Ligler: {', '.join(l.name for l in settings.leagues)}")


def _my_team(lg: League, team: str | None) -> str:
    t = team or lg.my_team
    if not t:
        raise AnalysisError(f"{lg.name} için kendi takımın tanımlı değil: config.toml'da my_team ekle "
                            "ya da takım adını parametre olarak ver.")
    return t


def _check_horizon(h: str) -> str:
    if h not in HORIZONS:
        raise AnalysisError(f"ufuk şunlardan biri olmalı: {', '.join(HORIZONS)}")
    return h


def _zrows(conn: sqlite3.Connection, ids) -> dict[int, sqlite3.Row]:
    ids = [i for i in ids if i is not None]
    if not ids:
        return {}
    d = conn.execute("SELECT MAX(snapshot_date) FROM player_zscores").fetchone()[0]
    marks = ",".join("?" * len(ids))
    return {r["nba_id"]: r for r in conn.execute(
        f"SELECT * FROM player_zscores WHERE snapshot_date = ? AND nba_id IN ({marks})", [d, *ids])}


def _per_game(rates: dict[str, float] | None) -> dict | None:
    if not rates:
        return None
    fg = rates["fgm"] / rates["fga"] if rates.get("fga") else None
    ft = rates["ftm"] / rates["fta"] if rates.get("fta") else None
    return {"MIN": _r(rates.get("min"), 1), "PTS": _r(rates["pts"], 1), "REB": _r(rates["reb"], 1),
            "AST": _r(rates["ast"], 1), "STL": _r(rates["stl"], 1), "BLK": _r(rates["blk"], 1),
            "3PM": _r(rates["fg3m"], 1), "TO": _r(rates["tov"], 1), "FG%": _r(fg, 3),
            "FGA": _r(rates["fga"], 1), "FT%": _r(ft, 3), "FTA": _r(rates["fta"], 1)}


def player_card(p: adddrop.Player | None, proj: PlayerProjection | None, z: sqlite3.Row | None,
                *, compact: bool = False, name: str | None = None) -> dict:
    card: dict = {"name": (p.name if p else None) or (proj.name if proj else name)}
    if p is not None:
        card.update({"positions": p.positions, "slot": p.slot, "yahoo_status": p.status})
    if proj is None:
        card["note"] = "istatistik yok (eşleşmemiş ya da bu sezon oynamamış)"
        return card
    card.update({
        "nba_id": proj.nba_id, "nba_team": proj.team,
        "z_total": _r(z["z_total"]) if z else None,
        "games": {"played": proj.gp, "team_played": proj.team_gp, "missed": proj.missed},
        "minutes": {"season": _r(proj.mpg, 1), "last5": _r(proj.mpg_last5, 1)},
        "schedule": {"this_week_left": proj.games["week_rem"], "this_week_total": proj.games["week_full"],
                     "next_week": proj.games["next_week"],
                     "expected_this_week": _r(proj.expected["week_rem"], 1),
                     "expected_next_week": _r(proj.expected["next_week"], 1)},
        "injury": None if not proj.injury else {
            "status": proj.injury.status, "kind": proj.injury.kind, "source": proj.injury.source,
            "return_date": proj.injury.return_date.isoformat() if proj.injury.return_date else None,
            "long_term": proj.injury.long_term, "detail": proj.injury.detail},
        "flags": proj.flags,
    })
    if not compact:
        card["z"] = {c: _r(z[col]) for c, col in ZCOLS.items()} if z else None
        card["season_per_game"] = _per_game(proj.season)
        card["last10_per_game"] = _per_game(proj.recent) if proj.recent else None
        card["last_game"] = proj.last_game
    return card


# --- Genel durum ----------------------------------------------------------------
def overview(conn: sqlite3.Connection, settings: Settings) -> dict:
    rep = health.check(conn, settings)
    today = us_today()
    ws, we = week_bounds(today)
    inj_date = conn.execute("SELECT MAX(report_date) FROM injury_reports").fetchone()[0]
    leagues = []
    for h in rep.leagues:
        lg = next((l for l in settings.leagues if l.slug == h.slug), None)
        opp = snapshots.get_opponent(conn, h.slug, today, lg.my_team) if lg and lg.my_team else None
        leagues.append({
            "league": h.name, "slug": h.slug, "my_team": lg.my_team if lg else None,
            "punt": list(lg.punt) if lg else [], "last_roster": h.last_snapshot, "teams": h.teams,
            "players": h.players, "unmatched": h.unmatched, "this_week_opponent": opp,
            "season_totals_as_of": season_totals.latest(conn, h.slug)[0],
            "warnings": h.warnings,
        })
    return {
        "today_us": today.isoformat(), "fantasy_week": [ws.isoformat(), we.isoformat()],
        "stats_date": rep.stats_date, "nba_last_update": rep.nba_last_update, "nba_ok": rep.nba_last_ok,
        "z_pool_size": rep.pool_size, "schedule_loaded": has_schedule(conn),
        "game_log_last_date": conn.execute("SELECT MAX(game_date) FROM player_game_logs").fetchone()[0],
        "injury_report_date": inj_date, "leagues": leagues, "warnings": rep.warnings,
    }


# --- Takım analizi -------------------------------------------------------------
def _state(conn, settings, lg, today=None):
    try:
        return adddrop.load_league(conn, lg.slug, min_games=settings.min_games, today=today)
    except LookupError as exc:
        raise AnalysisError(str(exc)) from exc


def _find_team(state, name):
    try:
        return adddrop.find_team(state, name)
    except LookupError as exc:
        raise AnalysisError(str(exc)) from exc


def team_analysis(conn: sqlite3.Connection, settings: Settings, league: str, team: str | None = None,
                  horizon: str = "ros", *, today: date | None = None) -> dict:
    lg = _league(settings, league)
    horizon = _check_horizon(horizon)
    wanted = _my_team(lg, team)
    state = _state(conn, settings, lg, today)
    key = _find_team(state, wanted)
    punt = lg.punt if (team is None or adddrop.team_key(team) == adddrop.team_key(lg.my_team or "")) else ()
    my_tot, opp_tots, scales, profile = adddrop.team_profile(state, key, horizon, punt)
    cats = tuple(c for c in CATEGORIES if c not in punt)
    base, _ = adddrop.expected_wins(my_tot, opp_tots, scales, cats)
    roster = state.teams[key]
    zr = _zrows(conn, [p.nba_id for p in roster])

    scenarios = []
    for p in roster:
        if p.proj and p.proj.injury and p.proj.injury.long_term:
            healthy = replace(p.proj, expected=dict(p.proj.games), injury=None)
            alt = [replace(q, proj=healthy) if q is p else q for q in roster]
            val, _ = adddrop.expected_wins(adddrop.team_totals(alt, horizon), opp_tots, scales, cats)
            scenarios.append({"player": p.name, "injury": p.proj.injury.summary(),
                              "expected_cat_wins_if_healthy": _r(val), "difference": _r(val - base)})

    ordered = sorted(profile, key=lambda c: c.win_prob)
    opp = snapshots.get_opponent(conn, lg.slug, state.ctx.today, state.team_names.get(key, key))
    return {
        "league": lg.name, "team": state.team_names.get(key, key), "horizon": HORIZONS[horizon],
        "ranking_basis": "PROJEKSİYON: bugünkü kadronun bu ufukta beklenen haftalık değerleri ve "
                         "ligdeki diğer takımların bugünkü kadrolarına göre sırası. Yahoo'daki sezon "
                         "toplamı (geçmiş) değildir; onun için yahoo_season_to_date'e bak.",
        "yahoo_season_to_date": _season_vs_projection(conn, lg.slug, key, profile),
        "roster_date": state.roster_date, "stats_date": state.stats_date,
        "n_teams": len(state.teams), "punt": list(punt),
        "expected_weekly_category_wins_vs_league": _r(base),
        "categories": [{"cat": c.cat, "team_value": _r(c.value, 3 if c.cat in ("FG%", "FT%") else 1),
                        "rank": c.rank, "of": len(state.teams), "win_prob_vs_league": _r(c.win_prob),
                        "punted": c.punted} for c in profile],
        "weakest": [c.cat for c in ordered if not c.punted][:3],
        "strongest": [c.cat for c in reversed(ordered) if not c.punted][:3],
        "players": [player_card(p, p.proj, zr.get(p.nba_id)) for p in roster],
        "long_term_injury_scenarios": scenarios,
        "this_week_opponent": state.team_names.get(opp, opp) if opp else None,
        "notes": ["takvim yok: haftada 3.5 maç varsayıldı"] if not state.ctx.scheduled else [],
    }


def _season_vs_projection(conn, league_slug: str, key: str, profile) -> dict:
    d, rows = season_totals.latest(conn, league_slug)
    if not d or key not in rows:
        return {"available": False,
                "how_to": f"imports/{league_slug}/sezon/<tarih>.csv ile Yahoo sezon toplamlarını ekle"}
    rk = season_totals.ranks(rows)[key]
    r = rows[key]
    proj = {c.cat: c.rank for c in profile}
    cats = []
    for c, col in season_totals.COLS.items():
        if r[col] is None:
            continue
        cats.append({"cat": c, "season_value": _r(r[col], 3 if c in ("FG%", "FT%") else 1),
                     "season_rank": rk.get(c), "projected_rank": proj.get(c),
                     "trend": None if rk.get(c) is None else
                     ("iyileşiyor" if proj[c] < rk[c] - 1 else "kötüleşiyor" if proj[c] > rk[c] + 1
                      else "benzer")})
    rec = f"{r['wins']}-{r['losses'] or 0}-{r['ties'] or 0}" if r["wins"] is not None else None
    return {"available": True, "as_of": d, "record": rec, "n_teams": len(rows), "categories": cats,
            "meaning": "season_rank = sezon başından bugüne gerçekleşen (o tarihlerdeki kadrolarla); "
                       "projected_rank = bugünkü kadronun bundan sonrası. Fark kadro değişikliği, "
                       "sakatlık ya da form değişiminden gelir."}


def standings(conn: sqlite3.Connection, settings: Settings, league: str) -> dict:
    lg = _league(settings, league)
    out = season_totals.standings(conn, lg.slug)
    out["league"] = lg.name
    if not out["available"]:
        out["how_to"] = f"imports/{lg.slug}/sezon/<tarih>.csv ile Yahoo sezon toplamlarını ekle"
    else:
        mine = adddrop.team_key(lg.my_team) if lg.my_team else None
        for t in out["teams"]:
            t["is_my_team"] = mine is not None and adddrop.team_key(t["team"]) == mine
        out["meaning"] = "Yahoo'daki gerçekleşen sezon toplamları (geçmiş) ve bunlara göre sıralar"
    return out


# --- Eşleşme -------------------------------------------------------------------
def matchup_analysis(conn: sqlite3.Connection, settings: Settings, league: str, opponent: str | None = None,
                     team: str | None = None, *, today: date | None = None) -> dict:
    lg = _league(settings, league)
    mine = _my_team(lg, team)
    state = _state(conn, settings, lg, today)
    if opponent is None:
        opponent = snapshots.get_opponent(conn, lg.slug, state.ctx.today, mine)
        if opponent is None:
            return {"opponent_known": False, "league": lg.name,
                    "how_to": "Bu haftanın rakibi kayıtlı değil. set_opponent aracıyla kaydedebilir ya da "
                              "kadro CSV'sine 'opponent' sütunu ekleyebilirsin."}
    m = matchup.project(state, mine, opponent, horizon="week_rem", punt=lg.punt)
    mk, ok = m.my_key, m.opp_key
    zr = _zrows(conn, [p.nba_id for p in state.teams[mk] + state.teams[ok]])
    return {
        "opponent_known": True, "league": lg.name, "week": [m.week_start, m.week_end],
        "scope": "haftanın kalan maçları (oynanmış kısmın skoru bilinmiyor)",
        "my_team": m.my_name, "opponent": m.opp_name,
        "expected_games": {"mine": _r(m.my_games, 1), "opponent": _r(m.opp_games, 1)},
        "expected_categories_won": _r(m.expected_cats, 1),
        "matchup_win_prob": _r(m.win_prob_matchup),
        "categories": [{"cat": c.cat, "mine": _r(c.mine, 3 if c.cat in ("FG%", "FT%") else 1),
                        "opponent": _r(c.theirs, 3 if c.cat in ("FG%", "FT%") else 1),
                        "win_prob": _r(c.win_prob), "outlook": c.label} for c in m.categories],
        "my_players": [player_card(p, p.proj, zr.get(p.nba_id), compact=True) for p in state.teams[mk]],
        "opponent_players": [player_card(p, p.proj, zr.get(p.nba_id), compact=True) for p in state.teams[ok]],
    }


# --- Add-drop / serbest oyuncular ---------------------------------------------
def add_drop(conn: sqlite3.Connection, settings: Settings, league: str, horizon: str = "ros",
             team: str | None = None, punt: list[str] | None = None, top: int = 8,
             *, today: date | None = None) -> dict:
    from .config import normalize_categories

    lg = _league(settings, league)
    horizon = _check_horizon(horizon)
    mine = _my_team(lg, team)
    state = _state(conn, settings, lg, today)
    try:
        p = normalize_categories(punt) if punt is not None else lg.punt
    except ValueError as exc:
        raise AnalysisError(str(exc)) from exc
    rec = adddrop.recommend(state, mine, punt=p, top=top, per_add=2, horizon=horizon)
    zr = _zrows(conn, [s.add.nba_id for s in rec.swaps] + [s.drop.nba_id for s in rec.swaps])
    return {
        "league": lg.name, "team": rec.team_name, "horizon": HORIZONS[horizon], "punt": list(p),
        "method": "Δ = takımın ligdeki rakiplere karşı haftalık beklenen kategori galibiyetindeki değişim "
                  "(form harmanı, sakatlık ve takvim dahil)",
        "expected_weekly_category_wins_now": _r(rec.baseline),
        "suggestions": [{
            "add": player_card(s.add, s.add.proj, zr.get(s.add.nba_id), compact=True),
            "drop": player_card(s.drop, s.drop.proj, zr.get(s.drop.nba_id), compact=True),
            "delta": _r(s.delta),
            "category_changes": {c: _r(d) for c, d in sorted(s.cat_delta.items(), key=lambda kv: -abs(kv[1]))
                                 if abs(d) >= 0.01},
            "warnings": s.warnings,
        } for s in rec.swaps],
        "notes": rec.notes,
    }


def free_agents(conn: sqlite3.Connection, settings: Settings, league: str, sort_by: str = "z_total",
                horizon: str = "week_rem", top: int = 15, *, today: date | None = None) -> dict:
    lg = _league(settings, league)
    horizon = _check_horizon(horizon)
    state = _state(conn, settings, lg, today)
    zr = _zrows(conn, [p.nba_id for p in state.free_agents])
    key = sort_by.upper() if sort_by.upper() in ZCOLS else "z_total"

    def score(p):
        z = zr.get(p.nba_id)
        if z is None:
            return -99
        return z[ZCOLS[key]] if key in ZCOLS else z["z_total"]

    fas = sorted(state.free_agents, key=score, reverse=True)[:top]
    return {"league": lg.name, "sorted_by": key, "horizon": HORIZONS[horizon],
            "note": "serbest = z havuzunda (en az 5 maç) olup bu ligde hiçbir kadroda olmayan oyuncu; "
                    "waiver durumu bilinmiyor",
            "players": [player_card(p, p.proj, zr.get(p.nba_id), compact=True) for p in fas]}


# --- Oyuncu --------------------------------------------------------------------
def find_player(conn: sqlite3.Connection, name: str) -> int:
    res = PlayerMatcher(conn).match(name)
    if res.nba_id is not None:
        return res.nba_id
    norm = normalize_name(name)
    rows = conn.execute("SELECT nba_id, full_name, team_abbr FROM nba_players WHERE norm_name LIKE ?",
                        (f"%{norm}%",)).fetchall()
    if len(rows) == 1:
        return rows[0]["nba_id"]
    if rows:
        opts = ", ".join(f"{r['full_name']} ({r['team_abbr'] or '-'})" for r in rows[:10])
        raise AnalysisError(f"'{name}' birden çok oyuncuya uyuyor: {opts}")
    raise AnalysisError(f"'{name}' bulunamadı")


def player_report(conn: sqlite3.Connection, settings: Settings, name: str, *, today: date | None = None) -> dict:
    pid = find_player(conn, name)
    ctx = build_context(conn, today)
    owners, yahoo_status = [], {}
    for lg in settings.leagues:
        last = conn.execute("SELECT MAX(snapshot_date) FROM roster_snapshots WHERE league_slug = ?",
                            (lg.slug,)).fetchone()[0]
        row = conn.execute(
            """SELECT r.slot, r.status, t.team_name FROM roster_snapshots r
               JOIN teams t ON t.league_slug = r.league_slug AND t.team_key = r.team_key
               WHERE r.league_slug = ? AND r.snapshot_date = ? AND r.nba_id = ?""",
            (lg.slug, last, pid)).fetchone() if last else None
        if row and row["status"]:
            yahoo_status[pid] = row["status"]
        mine = bool(row and lg.my_team and adddrop.team_key(lg.my_team) == adddrop.team_key(row["team_name"]))
        owners.append({"league": lg.name, "owner": row["team_name"] if row else "serbest (kadrosuz)",
                       "slot": row["slot"] if row else None, "is_my_team": mine})
    proj = build_projections(conn, [pid], ctx, yahoo_status).get(pid)
    z = _zrows(conn, [pid]).get(pid)
    log = [dict(r) for r in conn.execute(
        """SELECT game_date, min, pts, reb, ast, stl, blk, fg3m, tov, fgm, fga, ftm, fta
           FROM player_game_logs WHERE nba_id = ? ORDER BY game_date DESC LIMIT 10""", (pid,))]
    full = conn.execute("SELECT full_name FROM nba_players WHERE nba_id = ?", (pid,)).fetchone()
    card = player_card(None, proj, z, name=full["full_name"] if full else name)
    card["ownership"] = owners
    card["last_games"] = log
    return card


def compare_players(conn: sqlite3.Connection, settings: Settings, names: list[str],
                    *, today: date | None = None) -> dict:
    if len(names) < 2:
        raise AnalysisError("karşılaştırma için en az iki oyuncu gerekli")
    return {"players": [player_report(conn, settings, n, today=today) for n in names]}


def roster_moves(conn: sqlite3.Connection, settings: Settings, league: str, days: int = 7) -> dict:
    lg = _league(settings, league)
    since = (us_today() - timedelta(days=days)).isoformat()
    names = {r["team_key"]: r["team_name"] for r in conn.execute(
        "SELECT team_key, team_name FROM teams WHERE league_slug = ?", (lg.slug,))}
    moves = [{"date": r["to_date"], "team": names.get(r["team_key"], r["team_key"]), "move": r["move"],
              "player": r["player_name"],
              "other_team": names.get(r["other_team"], r["other_team"]) if r["other_team"] else None}
             for r in conn.execute(
                 """SELECT * FROM roster_moves WHERE league_slug = ? AND to_date >= ?
                    ORDER BY to_date DESC, team_key, move""", (lg.slug, since))]
    return {"league": lg.name, "since": since, "moves": moves,
            "note": "hareketler, içe aktarılan iki kadro günü karşılaştırılarak bulunur"}


def rankings(conn: sqlite3.Connection, category: str | None = None, top: int = 25) -> dict:
    cat = (category or "").upper()
    col = ZCOLS.get(cat, "z_total")
    d = conn.execute("SELECT MAX(snapshot_date) FROM player_zscores").fetchone()[0]
    rows = conn.execute(
        f"""SELECT p.full_name, p.team_abbr, z.gp, z.{col} AS v, z.z_total FROM player_zscores z
            JOIN nba_players p USING (nba_id) WHERE z.snapshot_date = ? ORDER BY z.{col} DESC LIMIT ?""",
        (d, top)).fetchall()
    return {"date": d, "category": cat if cat in ZCOLS else "TOPLAM",
            "pool": "en az 5 maç oynamış tüm oyuncular",
            "players": [{"name": r["full_name"], "team": r["team_abbr"], "gp": r["gp"],
                         "z": _r(r["v"]), "z_total": _r(r["z_total"])} for r in rows]}


# --- Yazma araçları ------------------------------------------------------------
def set_injury_note(conn: sqlite3.Connection, settings: Settings, name: str, status: str,
                    out_until: str | None = None, note: str | None = None) -> dict:
    pid = find_player(conn, name)
    status = status.strip().lower()
    if status == "clear":
        return {"player": name, "cleared": injuries.clear_note(conn, pid)}
    until = None
    if out_until:
        try:
            until = date.fromisoformat(out_until)
        except ValueError as exc:
            raise AnalysisError("out_until YYYY-MM-DD biçiminde olmalı") from exc
    try:
        injuries.set_note(conn, pid, status, out_until=until, note=note, created_at=settings.now_iso())
    except ValueError as exc:
        raise AnalysisError(str(exc)) from exc
    return {"player": name, "nba_id": pid, "status": status, "out_until": out_until, "note": note,
            "saved": True}


def set_opponent(conn: sqlite3.Connection, settings: Settings, league: str, opponent: str,
                 team: str | None = None) -> dict:
    lg = _league(settings, league)
    state = _state(conn, settings, lg)
    mine = state.team_names[_find_team(state, _my_team(lg, team))]
    opp = state.team_names[_find_team(state, opponent)]
    snapshots.set_matchup(conn, lg.slug, state.ctx.today, mine, opp, source="manual",
                          updated_at=settings.now_iso())
    ws, we = week_bounds(state.ctx.today)
    return {"league": lg.name, "week": [ws.isoformat(), we.isoformat()], "team": mine, "opponent": opp,
            "saved": True}
