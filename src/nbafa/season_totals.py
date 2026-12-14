"""Yahoo sezon kategori toplamları (bugüne kadar gerçekleşen) ve lig puan durumu.

Dosyalar: imports/<lig>/sezon/<tarih>.csv  (kadro dosyalarından ayrı alt klasör)
Başlık satırı zorunlu; sütunlar (büyük/küçük harf önemsiz):
    team | takim                                   (zorunlu)
    PTS, REB, AST, ST|STL, BLK, 3PTM|3PM, TO|TOV    (sayısal kategoriler)
    FG%, FT%                                       (0.475, .475, 47.5 ya da %47,5)
    FGM/FGA, FTM/FTA                               (isteğe bağlı, "1234/2600")
    W, L, T  ya da  W-L-T | record                 (isteğe bağlı, "10-3-1")

Bu veri GEÇMİŞİ gösterir (sezon başından bugüne, o tarihlerde oynatılan
oyuncularla). Projeksiyon ise mevcut kadronun GELECEĞİNİ gösterir; ikisi
farklı sorulara yanıt verir.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
from dataclasses import dataclass

from .snapshots import team_key

COLS = {"PTS": "pts", "REB": "reb", "AST": "ast", "STL": "stl", "BLK": "blk", "3PM": "fg3m",
        "FG%": "fg_pct", "FT%": "ft_pct", "TO": "tov"}
HEADER_ALIASES = {
    "team": "team", "takim": "team", "takım": "team", "team name": "team",
    "pts": "PTS", "reb": "REB", "ast": "AST", "st": "STL", "stl": "STL", "blk": "BLK",
    "3ptm": "3PM", "3pm": "3PM", "3p": "3PM", "fg3m": "3PM", "to": "TO", "tov": "TO",
    "fg%": "FG%", "fg_pct": "FG%", "ft%": "FT%", "ft_pct": "FT%",
    "fgm/fga": "FGM/FGA", "ftm/fta": "FTM/FTA",
    "w": "W", "l": "L", "t": "T", "w-l-t": "WLT", "record": "WLT", "kayit": "WLT", "kayıt": "WLT",
}


class SeasonTotalsError(ValueError):
    pass


@dataclass(frozen=True)
class SeasonTotalRow:
    team_name: str
    values: dict[str, float | None]          # kategori -> değer (FG%/FT% 0-1 arası)
    fgm: float | None = None
    fga: float | None = None
    ftm: float | None = None
    fta: float | None = None
    wins: int | None = None
    losses: int | None = None
    ties: int | None = None


def _num(text: str | None, pct: bool = False) -> float | None:
    if text is None:
        return None
    t = text.strip().replace("%", "").replace(" ", "")
    if not t or t in {"-", "—"}:
        return None
    if pct:
        t = t.replace(",", ".")
    else:
        t = t.replace(",", "")
    try:
        v = float(t)
    except ValueError as exc:
        raise SeasonTotalsError(f"sayı okunamadı: {text!r}") from exc
    if pct and v > 1:
        v /= 100
    return v


def _pair(text: str | None) -> tuple[float | None, float | None]:
    if not text or "/" not in text:
        return None, None
    a, _, b = text.partition("/")
    return _num(a), _num(b)


def parse_csv(text: str) -> list[SeasonTotalRow]:
    try:
        dialect = csv.Sniffer().sniff(text[:2048], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.DictReader(io.StringIO(text), dialect=dialect)
    if not reader.fieldnames:
        return []
    fields = {f: HEADER_ALIASES.get(f.strip().lower()) for f in reader.fieldnames}
    present = set(fields.values())
    if "team" not in present:
        raise SeasonTotalsError("başlıkta 'team' (ya da 'takim') sütunu yok")
    if not present & set(COLS):
        raise SeasonTotalsError("başlıkta hiç kategori sütunu yok (PTS, REB, ...)")
    rows = []
    for raw in reader:
        rec = {fields[k]: (v or "").strip() for k, v in raw.items() if k in fields and fields[k]}
        if not rec.get("team"):
            continue
        values = {c: _num(rec.get(c), pct=c in ("FG%", "FT%")) for c in COLS if c in rec}
        fgm, fga = _pair(rec.get("FGM/FGA"))
        ftm, fta = _pair(rec.get("FTM/FTA"))
        if values.get("FG%") is None and fgm is not None and fga:
            values["FG%"] = fgm / fga
        if values.get("FT%") is None and ftm is not None and fta:
            values["FT%"] = ftm / fta
        w = l = t = None
        if rec.get("WLT"):
            parts = re.findall(r"\d+", rec["WLT"])
            if len(parts) >= 2:
                w, l = int(parts[0]), int(parts[1])
                t = int(parts[2]) if len(parts) > 2 else 0
        else:
            w = int(_num(rec["W"])) if rec.get("W") else None
            l = int(_num(rec["L"])) if rec.get("L") else None
            t = int(_num(rec["T"])) if rec.get("T") else None
        rows.append(SeasonTotalRow(rec["team"], values, fgm, fga, ftm, fta, w, l, t))
    return rows


def store(conn: sqlite3.Connection, league_slug: str, snapshot_date: str, rows: list[SeasonTotalRow],
          *, source: str, imported_at: str) -> list[str]:
    """Kaydeder; kadrolarda bulunmayan takım adlarını döndürür (uyarı için)."""
    conn.execute("DELETE FROM season_category_totals WHERE league_slug = ? AND snapshot_date = ?",
                 (league_slug, snapshot_date))
    known = {r[0] for r in conn.execute("SELECT team_key FROM teams WHERE league_slug = ?", (league_slug,))}
    unknown = []
    for r in rows:
        tk = team_key(r.team_name)
        if known and tk not in known:
            unknown.append(r.team_name)
        v = r.values
        conn.execute(
            """INSERT OR REPLACE INTO season_category_totals(snapshot_date, league_slug, team_key, team_name,
                   pts, reb, ast, stl, blk, fg3m, fg_pct, ft_pct, tov, fgm, fga, ftm, fta,
                   wins, losses, ties, source, imported_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (snapshot_date, league_slug, tk, r.team_name, v.get("PTS"), v.get("REB"), v.get("AST"),
             v.get("STL"), v.get("BLK"), v.get("3PM"), v.get("FG%"), v.get("FT%"), v.get("TO"),
             r.fgm, r.fga, r.ftm, r.fta, r.wins, r.losses, r.ties, source, imported_at),
        )
    conn.commit()
    return unknown


def latest(conn: sqlite3.Connection, league_slug: str) -> tuple[str | None, dict[str, sqlite3.Row]]:
    d = conn.execute("SELECT MAX(snapshot_date) FROM season_category_totals WHERE league_slug = ?",
                     (league_slug,)).fetchone()[0]
    if not d:
        return None, {}
    rows = conn.execute("SELECT * FROM season_category_totals WHERE league_slug = ? AND snapshot_date = ?",
                        (league_slug, d)).fetchall()
    return d, {r["team_key"]: r for r in rows}


def ranks(rows: dict[str, sqlite3.Row]) -> dict[str, dict[str, int]]:
    """Her takımın her kategorideki sırası (1 = en iyi; TO'da az olan iyi)."""
    out: dict[str, dict[str, int]] = {k: {} for k in rows}
    for cat, col in COLS.items():
        vals = {k: r[col] for k, r in rows.items() if r[col] is not None}
        for k, v in vals.items():
            better = sum(1 for o in vals.values() if (o < v if cat == "TO" else o > v))
            out[k][cat] = better + 1
    return out


def standings(conn: sqlite3.Connection, league_slug: str) -> dict:
    d, rows = latest(conn, league_slug)
    if not d:
        return {"available": False}
    rk = ranks(rows)
    teams = []
    for k, r in rows.items():
        rec = None
        if r["wins"] is not None:
            rec = f"{r['wins']}-{r['losses'] or 0}-{r['ties'] or 0}"
        teams.append({
            "team": r["team_name"], "record": rec,
            "totals": {c: (round(r[col], 3) if c in ("FG%", "FT%") else r[col])
                       for c, col in COLS.items() if r[col] is not None},
            "ranks": rk[k],
            "avg_rank": round(sum(rk[k].values()) / len(rk[k]), 2) if rk[k] else None,
        })
    def win_pct(t):
        r = rows_by_name[t["team"]]
        g = (r["wins"] or 0) + (r["losses"] or 0) + (r["ties"] or 0)
        return ((r["wins"] or 0) + 0.5 * (r["ties"] or 0)) / g if g else -1

    rows_by_name = {r["team_name"]: r for r in rows.values()}
    teams.sort(key=lambda t: (-win_pct(t), t["avg_rank"] or 99))
    return {"available": True, "as_of": d, "teams": teams}


__all__ = ["SeasonTotalRow", "SeasonTotalsError", "latest", "parse_csv", "ranks",
           "standings", "store"]
