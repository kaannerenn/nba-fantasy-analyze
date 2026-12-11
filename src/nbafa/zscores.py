"""9-Cat z-score hesabı.

İlkeler (tüm araçlar için ortak, tek yer burası):
  * Havuz: o günün istatistik anlık görüntüsünde en az `min_games` (5) maç
    oynamış TÜM oyuncular. Pozisyona göre ayrı havuz/z-score YOK; pozisyon
    yalnızca kadro kısıtıdır.
  * Sayısal kategoriler (PTS, REB, AST, STL, BLK, 3PM): maç başı ortalamanın
    havuz ortalaması ve standart sapmasına göre z'si.
  * TO: aynı şekilde, işareti ters (az top kaybı iyidir).
  * FG% ve FT%: hacim ağırlıklı. Önce etki = (oyuncu% - havuz%) * deneme/maç,
    havuz% = toplam isabet / toplam deneme (havuz geneli). Sonra etkinin z'si.
    Böylece 2 denemede %100 atan oyuncu, 20 denemede %55 atandan öne geçmez.
"""

from __future__ import annotations

import sqlite3
import statistics
from dataclasses import dataclass

COUNTING = (("pts", "z_pts"), ("reb", "z_reb"), ("ast", "z_ast"), ("stl", "z_stl"),
            ("blk", "z_blk"), ("fg3m", "z_3pm"))
Z_COLUMNS = ("z_pts", "z_reb", "z_ast", "z_stl", "z_blk", "z_3pm", "z_fg", "z_ft", "z_to")
CATEGORY_LABELS = dict(zip(Z_COLUMNS, ("PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%", "FT%", "TO")))


@dataclass(frozen=True)
class PlayerZ:
    nba_id: int
    gp: int
    z: dict[str, float]

    @property
    def total(self) -> float:
        return sum(self.z.values())


def _z(values: list[float]) -> list[float]:
    mean = statistics.fmean(values)
    sd = statistics.pstdev(values) if len(values) > 1 else 0.0
    if sd == 0:
        return [0.0] * len(values)
    return [(v - mean) / sd for v in values]


def load_pool(conn: sqlite3.Connection, snapshot_date: str, min_games: int = 5) -> list[sqlite3.Row]:
    """Tüm araçların kullandığı TEK z havuzu."""
    return conn.execute(
        "SELECT * FROM player_stats_snapshots WHERE snapshot_date = ? AND gp >= ? ORDER BY nba_id",
        (snapshot_date, min_games),
    ).fetchall()


def compute_zscores(rows: list) -> list[PlayerZ]:
    """`rows`: sezon toplamları (gp, pts, reb, ..., fgm, fga, ftm, fta, tov) içeren kayıtlar."""
    if not rows:
        return []
    gp = [r["gp"] for r in rows]
    pg = lambda col: [r[col] / g for r, g in zip(rows, gp)]  # noqa: E731

    cols: dict[str, list[float]] = {}
    for stat, zcol in COUNTING:
        cols[zcol] = _z(pg(stat))
    cols["z_to"] = [-v for v in _z(pg("tov"))]

    for made, att, zcol in (("fgm", "fga", "z_fg"), ("ftm", "fta", "z_ft")):
        m_pg, a_pg = pg(made), pg(att)
        total_a = sum(a_pg)
        league_pct = sum(m_pg) / total_a if total_a else 0.0
        impact = [
            ((m / a) - league_pct) * a if a else 0.0
            for m, a in zip(m_pg, a_pg)
        ]
        cols[zcol] = _z(impact)

    return [
        PlayerZ(r["nba_id"], r["gp"], {c: cols[c][i] for c in Z_COLUMNS})
        for i, r in enumerate(rows)
    ]


def compute_and_store(conn: sqlite3.Connection, snapshot_date: str, min_games: int = 5) -> int:
    result = compute_zscores(load_pool(conn, snapshot_date, min_games))
    conn.execute("DELETE FROM player_zscores WHERE snapshot_date = ?", (snapshot_date,))
    for p in result:
        conn.execute(
            f"""INSERT INTO player_zscores(snapshot_date, nba_id, gp, {", ".join(Z_COLUMNS)}, z_total)
                VALUES (?, ?, ?, {", ".join("?" * len(Z_COLUMNS))}, ?)""",
            (snapshot_date, p.nba_id, p.gp, *(p.z[c] for c in Z_COLUMNS), p.total),
        )
    conn.commit()
    return len(result)


def top_players(conn: sqlite3.Connection, snapshot_date: str, limit: int = 25) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT z.*, p.full_name, p.team_abbr FROM player_zscores z
           JOIN nba_players p USING (nba_id)
           WHERE z.snapshot_date = ? ORDER BY z.z_total DESC LIMIT ?""",
        (snapshot_date, limit),
    ).fetchall()
