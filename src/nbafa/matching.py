"""Oyuncu eşleme: Yahoo adı <-> NBA oyuncu kimliği.

Sıra:
  1. Elle düzeltme tablosu (player_map_overrides) — önce ad+takım, sonra yalnız ad.
  2. Normalleştirilmiş adda tam eşleşme (tek aday).
  3. Birden çok aday varsa takım bilgisiyle ayırma.
  4. Bulanık eşleşme (difflib): önce aynı takımdaki oyuncular, sonra tüm havuz
     (yüksek eşik, tek ve açık ara aday şartıyla).
Eşleşmeyenler NULL kalır; sağlık kontrolü bunları sayar, `nbafa map` ile
elle düzeltilir.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
import unicodedata
from dataclasses import dataclass

SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}

# Yahoo / diğer siteler -> NBA kısaltması
TEAM_ALIASES = {
    "ATL": "ATL", "BOS": "BOS", "BKN": "BKN", "BRK": "BKN", "BK": "BKN", "NJN": "BKN",
    "CHA": "CHA", "CHO": "CHA", "CHI": "CHI", "CLE": "CLE", "DAL": "DAL", "DEN": "DEN",
    "DET": "DET", "GS": "GSW", "GSW": "GSW", "HOU": "HOU", "IND": "IND", "LAC": "LAC",
    "LAL": "LAL", "MEM": "MEM", "MIA": "MIA", "MIL": "MIL", "MIN": "MIN",
    "NO": "NOP", "NOP": "NOP", "NOR": "NOP", "NY": "NYK", "NYK": "NYK", "OKC": "OKC",
    "ORL": "ORL", "PHI": "PHI", "PHO": "PHX", "PHX": "PHX", "POR": "POR", "SAC": "SAC",
    "SA": "SAS", "SAS": "SAS", "TOR": "TOR", "UTA": "UTA", "UTAH": "UTA", "WAS": "WAS",
    "WSH": "WAS",
}

# Yaygın takma ad farkları (normalleştirilmiş biçimde). Gerisi için override tablosu.
NICKNAMES = {
    "nicolas claxton": "nic claxton",
    "cameron thomas": "cam thomas",
    "herbert jones": "herb jones",
    "kenyon martin": "kj martin",
    "moe wagner": "moritz wagner",
    "alexandre sarr": "alex sarr",
}

FUZZY_TEAM_CUTOFF = 0.85
FUZZY_GLOBAL_CUTOFF = 0.92


def normalize_name(name: str) -> str:
    """'Luka Dončić' -> 'luka doncic', 'Jaren Jackson Jr.' -> 'jaren jackson'."""
    text = unicodedata.normalize("NFKD", name)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.replace("ı", "i").replace("ø", "o").replace("đ", "d").replace("ł", "l")
    text = text.lower()
    text = re.sub(r"[.'’`]", "", text)          # "D'Angelo" -> "dangelo", "P.J." -> "pj"
    text = re.sub(r"[^a-z0-9]+", " ", text)
    parts = [p for p in text.split() if p]
    while len(parts) > 2 and parts[-1] in SUFFIXES:
        parts.pop()
    norm = " ".join(parts)
    return NICKNAMES.get(norm, norm)


def normalize_team(abbr: str | None) -> str | None:
    if not abbr:
        return None
    return TEAM_ALIASES.get(abbr.strip().upper().rstrip("."), abbr.strip().upper())


@dataclass(frozen=True)
class MatchResult:
    nba_id: int | None
    method: str | None
    candidates: tuple[int, ...] = ()


class PlayerMatcher:
    """Veritabanındaki oyuncu havuzu + override tablosu üzerinde eşleme yapar."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.reload()

    def reload(self) -> None:
        rows = self.conn.execute("SELECT nba_id, norm_name, team_abbr FROM nba_players").fetchall()
        self.by_name: dict[str, list[tuple[int, str | None]]] = {}
        self.by_team: dict[str, dict[str, int]] = {}
        for r in rows:
            self.by_name.setdefault(r["norm_name"], []).append((r["nba_id"], r["team_abbr"]))
            if r["team_abbr"]:
                self.by_team.setdefault(r["team_abbr"], {})[r["norm_name"]] = r["nba_id"]
        self.overrides = {
            (r["norm_name"], r["nba_team"]): r["nba_id"]
            for r in self.conn.execute("SELECT norm_name, nba_team, nba_id FROM player_map_overrides")
        }

    def match(self, name: str, team: str | None = None) -> MatchResult:
        norm = normalize_name(name)
        team = normalize_team(team)

        for key in ((norm, team or ""), (norm, "")):
            if key in self.overrides:
                return MatchResult(self.overrides[key], "override")

        cands = self.by_name.get(norm, [])
        if len(cands) == 1:
            return MatchResult(cands[0][0], "exact")
        if len(cands) > 1:
            same_team = [c for c in cands if team and c[1] == team]
            if len(same_team) == 1:
                return MatchResult(same_team[0][0], "exact+team")
            return MatchResult(None, None, tuple(c[0] for c in cands))

        if team and team in self.by_team:
            names = self.by_team[team]
            close = difflib.get_close_matches(norm, names.keys(), n=1, cutoff=FUZZY_TEAM_CUTOFF)
            if close:
                return MatchResult(names[close[0]], "fuzzy+team")

        close = difflib.get_close_matches(norm, self.by_name.keys(), n=2, cutoff=FUZZY_GLOBAL_CUTOFF)
        if close:
            best = self.by_name[close[0]]
            clear_winner = len(close) == 1 or (
                difflib.SequenceMatcher(None, norm, close[0]).ratio()
                - difflib.SequenceMatcher(None, norm, close[1]).ratio()
                >= 0.03
            )
            if len(best) == 1 and clear_winner:
                return MatchResult(best[0][0], "fuzzy")
        return MatchResult(None, None)


def add_override(
    conn: sqlite3.Connection,
    yahoo_name: str,
    nba_id: int,
    *,
    team: str | None = None,
    note: str | None = None,
    created_at: str,
) -> None:
    conn.execute(
        """INSERT INTO player_map_overrides(norm_name, nba_team, nba_id, note, created_at)
           VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(norm_name, nba_team) DO UPDATE SET nba_id=excluded.nba_id, note=excluded.note""",
        (normalize_name(yahoo_name), normalize_team(team) or "", nba_id, note, created_at),
    )
    conn.commit()


def rematch_rosters(conn: sqlite3.Connection, *, only_unmatched: bool = False) -> int:
    """Kadro kayıtlarını yeniden eşler (override eklendikten / havuz güncellendikten sonra).

    Yalnızca kimlik ve yöntem sütunları güncellenir; anlık görüntüler silinmez.
    Döndürür: kimliği değişen satır sayısı.
    """
    matcher = PlayerMatcher(conn)
    where = "WHERE nba_id IS NULL" if only_unmatched else ""
    rows = conn.execute(
        f"SELECT rowid, player_name, nba_team, nba_id, match_method FROM roster_snapshots {where}"
    ).fetchall()
    changed = 0
    for r in rows:
        res = matcher.match(r["player_name"], r["nba_team"])
        if res.nba_id is None and r["nba_id"] is not None:
            continue  # havuzda geçici olarak yoksa mevcut eşleşmeyi koru
        if res.nba_id != r["nba_id"] or res.method != r["match_method"]:
            conn.execute(
                "UPDATE roster_snapshots SET nba_id=?, match_method=? WHERE rowid=?",
                (res.nba_id, res.method, r["rowid"]),
            )
            changed += res.nba_id != r["nba_id"]
    conn.commit()
    return changed
