"""Sakatlık bilgisi: ESPN raporları + Yahoo durumu + elle notlar.

Öncelik: elle not > ESPN (en güncel rapor) > Yahoo durumu (kadro dosyasından).

`availability(day)` bir oyuncunun o günkü maçta oynama olasılığını verir:
  * sezonu kapattı                        -> 0
  * Out + dönüş tarihi                     -> dönüşten önce 0, sonra 1
  * Out, tarih yok                         -> ilk 3 gün 0, sonrası 0.7 (belirsiz)
  * Doubtful / D                           -> ilk 3 gün 0.25, sonra 1
  * Day-To-Day / Questionable / GTD / Q    -> ilk 3 gün 0.6, sonra 1
  * Probable / P                           -> ilk 3 gün 0.9, sonra 1
  * Askıda (SUSP)                          -> ilk 3 gün 0, sonra 1
Uzun süreli: dönüşe 21 günden fazla var ya da sezonu kapattı.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date

from .matching import PlayerMatcher, normalize_name
from .models import InjuryReport

LONG_TERM_DAYS = 21
UNKNOWN_WINDOW_DAYS = 3


@dataclass(frozen=True)
class InjuryInfo:
    kind: str                 # season / out / doubtful / dtd / probable / susp / available
    status: str               # kaynaktaki ham durum
    source: str               # manual / espn / yahoo
    as_of: date
    return_date: date | None = None
    detail: str | None = None

    @property
    def long_term(self) -> bool:
        if self.kind == "season":
            return True
        return bool(self.return_date and (self.return_date - self.as_of).days > LONG_TERM_DAYS)

    def availability(self, day: date) -> float:
        early = (day - self.as_of).days < UNKNOWN_WINDOW_DAYS
        if self.kind == "available":
            return 1.0
        if self.kind == "season":
            return 0.0
        if self.kind == "out":
            if self.return_date:
                return 0.0 if day < self.return_date else 1.0
            return 0.0 if early else 0.7
        factor = {"doubtful": 0.25, "dtd": 0.6, "probable": 0.9, "susp": 0.0}.get(self.kind, 1.0)
        return factor if early else 1.0

    def summary(self) -> str:
        parts = [self.status]
        if self.return_date:
            parts.append(f"tahmini dönüş {self.return_date.isoformat()}")
        if self.long_term:
            parts.append("uzun süreli")
        if self.detail:
            parts.append(self.detail)
        return f"{', '.join(parts)} [{self.source}]"


def classify(status: str | None) -> str | None:
    if not status:
        return None
    s = status.strip().lower()
    if "season" in s or s in {"ofs", "out for season"}:
        return "season"
    if s in {"out", "o", "inj", "il", "out indefinitely", "injured reserve"} or s.startswith("out"):
        return "out"
    if s in {"doubtful", "d"}:
        return "doubtful"
    if s in {"day-to-day", "dtd", "questionable", "q", "gtd", "game-time decision"}:
        return "dtd"
    if s in {"probable", "p"}:
        return "probable"
    if s in {"susp", "suspension", "suspended"}:
        return "susp"
    if s in {"active", "available"}:
        return "available"
    return "dtd"   # tanınmayan bir sakatlık durumu: temkinli davran


def store_reports(conn: sqlite3.Connection, reports: list[InjuryReport], report_date: date) -> tuple[int, int]:
    """Bir günün raporunu yazar (o günün aynı kaynaklı eski kaydını yeniler).
    Döndürür: (kayıt sayısı, NBA kimliğiyle eşleşmeyen sayısı)."""
    d = report_date.isoformat()
    sources = {r.source for r in reports} or {"espn"}
    for src in sources:
        conn.execute("DELETE FROM injury_reports WHERE report_date = ? AND source = ?", (d, src))
    matcher = PlayerMatcher(conn)
    unmatched = 0
    for r in reports:
        res = matcher.match(r.player_name, r.team_abbr)
        unmatched += res.nba_id is None
        conn.execute(
            """INSERT OR REPLACE INTO injury_reports(report_date, source, norm_name, player_name, nba_id,
                   team_abbr, status, return_date, detail) VALUES (?,?,?,?,?,?,?,?,?)""",
            (d, r.source, normalize_name(r.player_name), r.player_name, res.nba_id, r.team_abbr,
             r.status, r.return_date, r.detail),
        )
    conn.commit()
    return len(reports), unmatched


def set_note(conn: sqlite3.Connection, nba_id: int, status: str, *, out_until: date | None = None,
             note: str | None = None, created_at: str) -> None:
    if status not in {"out", "season", "available"}:
        raise ValueError("durum out / season / available olmalı")
    conn.execute(
        """INSERT INTO injury_notes(nba_id, status, out_until, note, created_at) VALUES (?,?,?,?,?)
           ON CONFLICT(nba_id) DO UPDATE SET status=excluded.status, out_until=excluded.out_until,
               note=excluded.note, created_at=excluded.created_at""",
        (nba_id, status, out_until.isoformat() if out_until else None, note, created_at),
    )
    conn.commit()


def clear_note(conn: sqlite3.Connection, nba_id: int) -> bool:
    cur = conn.execute("DELETE FROM injury_notes WHERE nba_id = ?", (nba_id,))
    conn.commit()
    return cur.rowcount > 0


def _d(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value[:10]) if value else None
    except ValueError:
        return None


def resolve(conn: sqlite3.Connection, nba_ids: list[int], today: date,
            yahoo_status: dict[int, str] | None = None, max_report_age_days: int = 3) -> dict[int, InjuryInfo]:
    """Her oyuncu için geçerli sakatlık bilgisi (sakat olmayanlar sözlükte yer almaz)."""
    ids = list({i for i in nba_ids if i is not None})
    out: dict[int, InjuryInfo] = {}
    if not ids:
        return out
    marks = ",".join("?" * len(ids))

    # 1) elle notlar
    for r in conn.execute(f"SELECT * FROM injury_notes WHERE nba_id IN ({marks})", ids):
        until = _d(r["out_until"])
        if r["status"] == "out" and until and until <= today:
            continue   # süresi dolmuş not: dikkate alma
        kind = {"out": "out", "season": "season", "available": "available"}[r["status"]]
        out[r["nba_id"]] = InjuryInfo(kind, r["status"], "manual", today, until, r["note"])

    # 2) en güncel ESPN raporu (çok eskiyse kullanma)
    latest = conn.execute("SELECT MAX(report_date) FROM injury_reports").fetchone()[0]
    if latest and (today - date.fromisoformat(latest)).days <= max_report_age_days:
        for r in conn.execute(
            f"SELECT * FROM injury_reports WHERE report_date = ? AND nba_id IN ({marks})", [latest, *ids]
        ):
            if r["nba_id"] in out:
                continue
            kind = classify(r["status"])
            if kind:
                ret = _d(r["return_date"])
                if ret and ret <= today and kind == "out":
                    kind = "dtd"   # dönüş tarihi geçmiş ama hâlâ listede: belirsiz
                    ret = None
                out[r["nba_id"]] = InjuryInfo(kind, r["status"], r["source"], today, ret, r["detail"])

    # 3) Yahoo durumu (kadro dosyasından)
    for nba_id, status in (yahoo_status or {}).items():
        if nba_id in out or nba_id not in ids:
            continue
        kind = classify(status)
        if kind and kind != "available":
            out[nba_id] = InjuryInfo(kind, status, "yahoo", today)
    return {k: v for k, v in out.items() if v.kind != "available" or v.source == "manual"}


def expected_games(info: InjuryInfo | None, game_days: list[str]) -> float:
    if info is None:
        return float(len(game_days))
    return sum(info.availability(date.fromisoformat(d)) for d in game_days)


def return_note(info: InjuryInfo | None, game_days: list[str]) -> str | None:
    """Dönüş tarihinden sonra kaç maç kaldığını anlatan kısa not."""
    if info is None or not info.return_date:
        return None
    after = [d for d in game_days if date.fromisoformat(d) >= info.return_date]
    return f"{info.return_date.isoformat()} sonrası {len(after)} maç"


__all__ = ["InjuryInfo", "classify", "clear_note", "expected_games", "resolve", "return_note",
           "set_note", "store_reports"]
