"""Komut satırı: `uv run nbafa <komut>`.

Günlük zamanlanmış görev yalnızca `nbafa daily` çalıştırır.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from . import adddrop, db, health, snapshots, zscores
from .config import load_settings, normalize_categories
from .matching import add_override, normalize_name, rematch_rosters
from .pipeline import DailyResult, format_diff, import_rosters, import_season_totals, run_daily
from .sources import EspnInjurySource, ManualImportSource, NbaStatsSource


def _utf8_console() -> None:
    # Windows konsolu (cp857/cp1254) Türkçe karakter/oklarla patlamasın.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _nba_source(settings) -> NbaStatsSource:
    return NbaStatsSource(delay=settings.nba_request_delay, timeout=settings.nba_timeout,
                          retries=settings.nba_retries)


def cmd_init(settings, conn, args) -> int:
    db.sync_leagues(conn, settings.leagues)
    settings.imports_dir.mkdir(parents=True, exist_ok=True)
    for lg in settings.leagues:
        (settings.imports_dir / lg.slug).mkdir(exist_ok=True)
    print(f"Veritabanı: {settings.db_path}")
    print(f"İçe aktarma klasörleri: {settings.imports_dir}")
    for lg in settings.leagues:
        print(f"  - {lg.name}: {settings.imports_dir / lg.slug}")
    return 0


def cmd_daily(settings, conn, args) -> int:
    today = date.fromisoformat(args.date) if args.date else settings.today()
    result = run_daily(
        conn, settings,
        nba_source=None if args.skip_nba else _nba_source(settings),
        roster_sources=[ManualImportSource(settings.imports_dir, today=lambda: today)],
        injury_source=None if args.skip_injuries else EspnInjurySource(timeout=settings.nba_timeout),
        today=today,
    )
    text = result.text()
    print(text)
    if not args.no_report:
        settings.reports_dir.mkdir(parents=True, exist_ok=True)
        path = settings.reports_dir / f"daily-{today.isoformat()}.txt"
        path.write_text(text + "\n", encoding="utf-8")
    return 0 if result.ok else 1


def cmd_import(settings, conn, args) -> int:
    db.sync_leagues(conn, settings.leagues)
    result = DailyResult()
    today = settings.today()
    src = ManualImportSource(settings.imports_dir, today=lambda: today)
    import_rosters(conn, settings, src, result, force=args.force)
    import_season_totals(conn, settings, src, result, force=args.force)
    print("\n".join(result.lines))
    return 0 if result.ok else 1


def cmd_nba(settings, conn, args) -> int:
    from .pipeline import update_injuries, update_nba

    result = DailyResult()
    today = settings.today()
    update_nba(conn, settings, _nba_source(settings), today, result)
    if not args.skip_injuries:
        update_injuries(conn, settings, EspnInjurySource(timeout=settings.nba_timeout), today, result)
    rematch_rosters(conn, only_unmatched=True)
    stats_date = snapshots.latest_stats_date(conn)
    if stats_date:
        zscores.compute_and_store(conn, stats_date, settings.min_games)
    print("\n".join(result.lines))
    return 0 if result.ok else 1


def cmd_health(settings, conn, args) -> int:
    db.sync_leagues(conn, settings.leagues)
    rep = health.check(conn, settings)
    print(health.format_report(rep))
    return 0 if rep.ok or not args.strict else 2


def cmd_diff(settings, conn, args) -> int:
    lg = _league(settings, args.league)
    dates = snapshots.snapshot_dates(conn, lg.slug)
    if args.to_date and args.from_date:
        d_from, d_to = args.from_date, args.to_date
    elif len(dates) >= 2:
        d_to = args.to_date or dates[-1]
        earlier = [d for d in dates if d < d_to]
        if not earlier:
            print(f"{d_to} öncesinde anlık görüntü yok.")
            return 1
        d_from = args.from_date or earlier[-1]
    else:
        print(f"{lg.name}: karşılaştırmak için en az iki günlük kadro gerekli (mevcut: {dates}).")
        return 1
    print(format_diff(conn, snapshots.diff_rosters(conn, lg.slug, d_from, d_to), lg.name))
    return 0


def cmd_zscores(settings, conn, args) -> int:
    d = args.date or snapshots.latest_stats_date(conn)
    if not d:
        print("İstatistik yok; önce `nbafa daily` ya da `nbafa nba`.")
        return 1
    if args.recompute or not conn.execute(
        "SELECT 1 FROM player_zscores WHERE snapshot_date = ? LIMIT 1", (d,)
    ).fetchone():
        zscores.compute_and_store(conn, d, settings.min_games)
    rows = zscores.top_players(conn, d, args.top)
    labels = [zscores.CATEGORY_LABELS[c] for c in zscores.Z_COLUMNS]
    print(f"9-Cat z-score — {d} (havuz: en az {settings.min_games} maç)")
    print(f"{'#':>3} {'Oyuncu':<26}{'Tak':<5}{'GP':>3} " + " ".join(f"{l:>5}" for l in labels) + f" {'TOP':>6}")
    for i, r in enumerate(rows, 1):
        zs = " ".join(f"{r[c]:>5.2f}" for c in zscores.Z_COLUMNS)
        print(f"{i:>3} {r['full_name'][:25]:<26}{(r['team_abbr'] or '-'):<5}{r['gp']:>3} {zs} {r['z_total']:>6.2f}")
    return 0


def cmd_unmatched(settings, conn, args) -> int:
    rep = health.check(conn, settings)
    found = False
    for h in rep.leagues:
        if args.league and h.slug != args.league:
            continue
        for name in h.unmatched_names:
            found = True
            team = conn.execute(
                """SELECT nba_team FROM roster_snapshots WHERE league_slug=? AND snapshot_date=?
                   AND player_name=?""", (h.slug, h.last_snapshot, name)).fetchone()[0]
            print(f"{h.name}\t{name}\t{team or '-'}")
    if not found:
        print("Eşleşmeyen oyuncu yok.")
    return 0


def cmd_search(settings, conn, args) -> int:
    norm = normalize_name(args.name)
    rows = conn.execute(
        """SELECT nba_id, full_name, team_abbr FROM nba_players
           WHERE norm_name LIKE ? ORDER BY full_name LIMIT 20""",
        (f"%{norm}%",),
    ).fetchall()
    if not rows:
        import difflib
        names = {r["norm_name"]: r for r in conn.execute("SELECT * FROM nba_players")}
        rows = [names[n] for n in difflib.get_close_matches(norm, names, n=10, cutoff=0.6)]
    for r in rows:
        print(f"{r['nba_id']}\t{r['full_name']}\t{r['team_abbr'] or '-'}")
    if not rows:
        print("Bulunamadı.")
    return 0


def cmd_map(settings, conn, args) -> int:
    row = conn.execute("SELECT full_name FROM nba_players WHERE nba_id = ?", (args.nba_id,)).fetchone()
    if row is None and not args.allow_unknown:
        print(f"{args.nba_id} havuzda yok (önce `nbafa nba`; yine de eklemek için --allow-unknown).")
        return 1
    add_override(conn, args.yahoo_name, args.nba_id, team=args.team, note=args.note,
                 created_at=settings.now_iso())
    changed = rematch_rosters(conn)
    target = row["full_name"] if row else args.nba_id
    print(f"Eşleme eklendi: {args.yahoo_name!r} → {target}. {changed} kadro kaydı güncellendi.")
    return 0


def cmd_teams(settings, conn, args) -> int:
    lg = _league(settings, args.league)
    last = conn.execute("SELECT MAX(snapshot_date) FROM roster_snapshots WHERE league_slug = ?",
                        (lg.slug,)).fetchone()[0]
    if not last:
        print(f"{lg.name}: henüz kadro yok.")
        return 1
    print(f"{lg.name} — {last} kadrosu")
    for r in conn.execute(
        """SELECT t.team_name, COUNT(*) AS n FROM roster_snapshots r
           JOIN teams t ON t.league_slug = r.league_slug AND t.team_key = r.team_key
           WHERE r.league_slug = ? AND r.snapshot_date = ? GROUP BY r.team_key ORDER BY t.team_name""",
        (lg.slug, last),
    ):
        mark = "  <- my_team" if lg.my_team and snapshots.team_key(lg.my_team) == snapshots.team_key(r["team_name"]) else ""
        print(f"  {r['team_name']}  ({r['n']} oyuncu){mark}")
    return 0


def cmd_adddrop(settings, conn, args) -> int:
    lg = _league(settings, args.league)
    team = args.team or lg.my_team
    if not team:
        print(f"{lg.name}: kendi takımın belirtilmedi. config.toml'da bu lige my_team = \"...\" ekle "
              f"ya da --team kullan. Takım adları için: uv run nbafa teams {lg.slug}")
        return 1
    try:
        punt = normalize_categories(args.punt) if args.punt is not None else lg.punt
        stats_date = snapshots.latest_stats_date(conn)
        if stats_date and not conn.execute(
            "SELECT 1 FROM player_zscores WHERE snapshot_date = ? LIMIT 1", (stats_date,)).fetchone():
            zscores.compute_and_store(conn, stats_date, settings.min_games)
        state = adddrop.load_league(conn, lg.slug, min_games=settings.min_games)
        rec = adddrop.recommend(state, team, punt=punt, top=args.top, per_add=args.per_add,
                                horizon=args.horizon)
    except (LookupError, ValueError) as exc:
        print(f"HATA: {exc}")
        return 1
    print(adddrop.format_recommendation(rec, lg.name))
    return 0


def cmd_standings(settings, conn, args) -> int:
    from . import season_totals

    lg = _league(settings, args.league)
    st = season_totals.standings(conn, lg.slug)
    if not st["available"]:
        print(f"{lg.name}: sezon toplamı yok. imports/{lg.slug}/sezon/<tarih>.csv dosyası ekle.")
        return 1
    print(f"{lg.name} — Yahoo sezon toplamları ({st['as_of']}), sıralar parantez içinde")
    cats = list(season_totals.COLS)
    print(f"  {'Takım':<22}{'W-L-T':<9}" + "".join(f"{c:>12}" for c in cats) + f"{'ort.sıra':>9}")
    for t in st["teams"]:
        cells = []
        for c in cats:
            v = t["totals"].get(c)
            txt = "-" if v is None else (f"{v:.3f}" if c in ("FG%", "FT%") else f"{v:.0f}")
            cells.append(f"{txt}({t['ranks'].get(c, '-')})".rjust(12))
        print(f"  {t['team'][:21]:<22}{(t['record'] or '-'):<9}" + "".join(cells) + f"{t['avg_rank'] or '-':>9}")
    return 0


def cmd_injury(settings, conn, args) -> int:
    from . import analysis

    try:
        out = analysis.set_injury_note(conn, settings, args.name, args.status, args.until, args.note)
    except analysis.AnalysisError as exc:
        print(f"HATA: {exc}")
        return 1
    print(f"Kaydedildi: {out}")
    return 0


def cmd_opponent(settings, conn, args) -> int:
    from . import analysis

    try:
        out = analysis.set_opponent(conn, settings, args.league, args.opponent, args.team)
    except analysis.AnalysisError as exc:
        print(f"HATA: {exc}")
        return 1
    print(f"{out['league']}: {out['team']} vs {out['opponent']} (hafta {out['week'][0]} / {out['week'][1]})")
    return 0


def cmd_matchup(settings, conn, args) -> int:
    from . import matchup

    lg = _league(settings, args.league)
    team = args.team or lg.my_team
    if not team:
        print("Kendi takımın tanımlı değil (config.toml'da my_team ya da --team).")
        return 1
    try:
        state = adddrop.load_league(conn, lg.slug, min_games=settings.min_games)
        opp = args.opponent or snapshots.get_opponent(conn, lg.slug, state.ctx.today, team)
        if not opp:
            print("Bu haftanın rakibi kayıtlı değil: uv run nbafa opponent "
                  f"{lg.slug} \"Rakip Takım\" ya da CSV'ye opponent sütunu ekle.")
            return 1
        print(matchup.format_matchup(matchup.project(state, team, opp, punt=lg.punt)))
    except LookupError as exc:
        print(f"HATA: {exc}")
        return 1
    return 0


def cmd_tool(settings, conn, args) -> int:
    """MCP araçlarının döndürdüğü paketi terminalde görmek için (hata ayıklama)."""
    from . import analysis
    from .mcp_server import to_json

    fns = {"overview": analysis.overview, "team_analysis": analysis.team_analysis,
           "matchup": analysis.matchup_analysis, "add_drop": analysis.add_drop,
           "free_agents": analysis.free_agents, "player_report": analysis.player_report,
           "compare_players": analysis.compare_players, "roster_moves": analysis.roster_moves,
           "standings": analysis.standings}
    if args.name not in fns:
        print(f"Araçlar: {', '.join(fns)}")
        return 1
    kwargs: dict = {}
    for item in args.args:
        if "=" not in item:
            print(f"Argümanlar ad=değer biçiminde olmalı: {item!r}")
            return 1
        k, _, v = item.partition("=")
        kwargs[k] = v.split(",") if k in ("names", "punt") else int(v) if v.isdigit() else v
    try:
        print(to_json(fns[args.name](conn, settings, **kwargs)))
    except analysis.AnalysisError as exc:
        print(f"HATA: {exc}")
        return 1
    return 0


def cmd_mcp(settings, conn, args) -> int:
    conn.close()
    from .mcp_server import create_server

    create_server(settings).run("stdio")
    return 0


def cmd_mcp_config(settings, conn, args) -> int:
    import json
    import shutil

    uv = shutil.which("uv") or "uv"
    cfg = {"mcpServers": {"nbafa": {"command": uv,
                                    "args": ["--directory", str(settings.root), "run", "nbafa-mcp"]}}}
    print("Claude masaüstü uygulaması: Ayarlar > Geliştirici > Yapılandırmayı düzenle "
          "(claude_desktop_config.json) ve şunu ekle:\n")
    print(json.dumps(cfg, indent=2, ensure_ascii=False))
    return 0


def _league(settings, slug: str):
    for lg in settings.leagues:
        if lg.slug == slug or lg.name.lower() == slug.lower():
            return lg
    raise SystemExit(f"Bilinmeyen lig: {slug}. Seçenekler: {', '.join(l.slug for l in settings.leagues)}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nbafa", description="NBA Yahoo fantasy asistanı — veri temeli")
    p.add_argument("--root", type=Path, help="proje kökü (varsayılan: depo klasörü)")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="veritabanını ve imports/ klasörlerini oluştur")

    d = sub.add_parser("daily", help="günlük çalıştırma (zamanlanmış görev bunu çağırır)")
    d.add_argument("--skip-nba", action="store_true", help="stats.nba.com çağrısı yapma")
    d.add_argument("--skip-injuries", action="store_true", help="ESPN sakatlık raporunu çekme")
    d.add_argument("--date", help="çalıştırma günü (YYYY-MM-DD), varsayılan bugün")
    d.add_argument("--no-report", action="store_true", help="reports/ altına dosya yazma")

    i = sub.add_parser("import", help="yalnızca imports/ klasörünü içe aktar")
    i.add_argument("--force", action="store_true", help="daha önce işlenmiş dosyaları da yeniden işle")

    nb = sub.add_parser("nba", help="NBA verisini güncelle (havuz, istatistik, maç kütüğü, takvim, sakatlık)")
    nb.add_argument("--skip-injuries", action="store_true", help="ESPN sakatlık raporunu çekme")

    h = sub.add_parser("health", help="sağlık kontrolü")
    h.add_argument("--strict", action="store_true", help="uyarı varsa çıkış kodu 2")

    df = sub.add_parser("diff", help="iki günün kadrosunu karşılaştır")
    df.add_argument("league")
    df.add_argument("--from", dest="from_date")
    df.add_argument("--to", dest="to_date")

    z = sub.add_parser("zscores", help="9-Cat z-score listesi")
    z.add_argument("--top", type=int, default=30)
    z.add_argument("--date")
    z.add_argument("--recompute", action="store_true")

    u = sub.add_parser("unmatched", help="eşleşmeyen oyuncuları listele")
    u.add_argument("--league")

    s = sub.add_parser("search", help="NBA oyuncu kimliği ara")
    s.add_argument("name")

    t = sub.add_parser("teams", help="bir ligdeki takım adlarını listele")
    t.add_argument("league")

    a = sub.add_parser("add-drop", help="serbest oyuncu add-drop önerileri")
    a.add_argument("league")
    a.add_argument("--team", help="kendi takımın (varsayılan: config.toml'daki my_team)")
    a.add_argument("--top", type=int, default=10)
    a.add_argument("--per-add", type=int, default=1, help="her aday için kaç bırakma seçeneği")
    a.add_argument("--punt", nargs="*", help="bırakılan kategoriler, ör. --punt FT%% TO (config'i ezer)")
    a.add_argument("--horizon", choices=["ros", "week_rem", "next_week"], default="ros",
                   help="ros: sezonun kalanı (varsayılan), week_rem: bu haftanın kalanı")

    j = sub.add_parser("injury", help="elle sakatlık notu (ESPN'den önceliklidir)")
    j.add_argument("name")
    j.add_argument("status", choices=["out", "season", "available", "clear"])
    j.add_argument("--until", help="bu tarihte döner (YYYY-MM-DD), status=out ile")
    j.add_argument("--note")

    sd = sub.add_parser("standings", help="Yahoo sezon kategori toplamları ve sıralar")
    sd.add_argument("league")

    o = sub.add_parser("opponent", help="bu haftanın rakibini kaydet")
    o.add_argument("league")
    o.add_argument("opponent")
    o.add_argument("--team")

    mu = sub.add_parser("matchup", help="bu haftanın eşleşme projeksiyonu")
    mu.add_argument("league")
    mu.add_argument("--opponent")
    mu.add_argument("--team")

    tl = sub.add_parser("tool", help="bir MCP aracının çıktısını JSON olarak göster")
    tl.add_argument("name")
    tl.add_argument("args", nargs="*", help="ad=değer argümanlar, ör. league=bum horizon=week_rem")

    sub.add_parser("mcp", help="MCP sunucusunu çalıştır (stdio)")
    sub.add_parser("mcp-config", help="Claude masaüstü uygulaması için ayar metnini yazdır")

    m = sub.add_parser("map", help="elle eşleme ekle: Yahoo adı → NBA kimliği")
    m.add_argument("yahoo_name")
    m.add_argument("nba_id", type=int)
    m.add_argument("--team", help="yalnızca bu NBA takımındayken geçerli")
    m.add_argument("--note")
    m.add_argument("--allow-unknown", action="store_true")
    return p


COMMANDS = {
    "init": cmd_init, "daily": cmd_daily, "import": cmd_import, "nba": cmd_nba,
    "health": cmd_health, "diff": cmd_diff, "zscores": cmd_zscores,
    "unmatched": cmd_unmatched, "search": cmd_search, "map": cmd_map,
    "teams": cmd_teams, "add-drop": cmd_adddrop, "injury": cmd_injury, "opponent": cmd_opponent,
    "matchup": cmd_matchup, "standings": cmd_standings, "tool": cmd_tool, "mcp": cmd_mcp, "mcp-config": cmd_mcp_config,
}


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    args = build_parser().parse_args(argv)
    settings = load_settings(args.root)
    conn = db.connect(settings.db_path)
    try:
        return COMMANDS[args.command](settings, conn, args)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
