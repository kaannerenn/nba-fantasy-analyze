"""Add-drop önerileri (H2H 9-Cat).

Yöntem
------
1. Lig durumu: her takımın son kadro anlık görüntüsü + son istatistik görüntüsünden
   maç başı ortalamalar. IL/IL+ slotundaki oyuncular takım gücüne katılmaz ve
   bırakma adayı sayılmaz.
2. Takım profili: aktif oyuncuların maç başı toplamları; FG% ve FT% takımın toplam
   isabet / toplam denemesinden (hacim ağırlığı kendiliğinden gelir).
3. Haftalık beklenen kategori galibiyeti: takımın ligdeki her rakibe karşı her
   kategoride kazanma olasılığı
       P = Φ((benim - rakip) / ölçek_kategori)
   (TO'da işaret ters; ölçek = o kategoride takımlar arası standart sapma),
   rakipler üzerinden ortalaması ve kategoriler üzerinden toplamı (0-9).
   `punt` kategorileri toplamdan çıkarılır.
4. Öneri: her serbest oyuncu (lig kadrolarında olmayan, z havuzundaki oyuncu —
   z-score ile AYNI havuz) x her bırakılabilir oyuncun için takas sonrası
   beklenen galibiyet farkı (Δ). Zaten çok önde/geride olduğun kategorideki
   kazanç küçük kalır; H2H'nin doğası budur.

Sınırlar (sonraki adımlar): haftalık maç sayısı (takvim), son 14/30 gün formu,
serbest oyuncuların sakatlık durumu ve waiver bilgisi henüz hesaba katılmıyor.
"""

from __future__ import annotations

import math
import sqlite3
import statistics
from dataclasses import dataclass, field

from .config import CATEGORIES
from .snapshots import team_key

COUNT_COLS = {"PTS": "pts", "REB": "reb", "AST": "ast", "STL": "stl", "BLK": "blk",
              "3PM": "fg3m", "TO": "tov"}
RAW_COLS = ("pts", "reb", "ast", "stl", "blk", "fg3m", "tov", "fgm", "fga", "ftm", "fta")
IL_SLOTS = {"IL", "IL+", "IR", "IR+"}
POS_GROUPS = {"G": {"PG", "SG", "G"}, "F": {"SF", "PF", "F"}, "C": {"C"}}


@dataclass
class Player:
    key: str
    name: str
    nba_id: int | None
    nba_team: str | None = None
    positions: str | None = None
    slot: str | None = None
    status: str | None = None
    pg: dict[str, float] = field(default_factory=dict)   # maç başı ham değerler
    gp: int = 0
    z_total: float | None = None

    @property
    def active(self) -> bool:
        return (self.slot or "").upper() not in IL_SLOTS

    @property
    def has_stats(self) -> bool:
        return self.gp > 0

    def groups(self) -> set[str] | None:
        if not self.positions:
            return None
        pos = {p.strip().upper() for p in self.positions.split(",")}
        return {g for g, members in POS_GROUPS.items() if pos & members}


@dataclass
class LeagueState:
    league_slug: str
    roster_date: str
    stats_date: str
    teams: dict[str, list[Player]]
    team_names: dict[str, str]
    free_agents: list[Player]


def team_totals(players: list[Player]) -> dict[str, float]:
    act = [p for p in players if p.active]
    sums = {c: sum(p.pg.get(c, 0.0) for p in act) for c in RAW_COLS}
    out = {cat: sums[col] for cat, col in COUNT_COLS.items()}
    out["FG%"] = sums["fgm"] / sums["fga"] if sums["fga"] else 0.0
    out["FT%"] = sums["ftm"] / sums["fta"] if sums["fta"] else 0.0
    return out


def win_prob(mine: float, theirs: float, scale: float, cat: str) -> float:
    diff = mine - theirs
    if cat == "TO":
        diff = -diff
    if scale <= 0:
        return 1.0 if diff > 0 else 0.5 if diff == 0 else 0.0
    return 0.5 * (1 + math.erf(diff / (scale * math.sqrt(2))))


def category_scales(all_totals: list[dict[str, float]]) -> dict[str, float]:
    if len(all_totals) < 2:
        return {c: 0.0 for c in CATEGORIES}
    return {c: statistics.pstdev([t[c] for t in all_totals]) for c in CATEGORIES}


def expected_wins(mine: dict[str, float], opponents: list[dict[str, float]],
                  scales: dict[str, float], cats: tuple[str, ...]) -> tuple[float, dict[str, float]]:
    if not opponents:
        return 0.0, {c: 0.0 for c in cats}
    per_cat = {
        c: sum(win_prob(mine[c], o[c], scales[c], c) for o in opponents) / len(opponents)
        for c in cats
    }
    return sum(per_cat.values()), per_cat


# --- Veri yükleme -------------------------------------------------------------
def _player_from_row(r: sqlite3.Row, stats: dict[int, sqlite3.Row], z: dict[int, float]) -> Player:
    nba_id = r["nba_id"]
    p = Player(
        key=f"nba:{nba_id}" if nba_id is not None else f"name:{r['norm_name']}",
        name=r["player_name"], nba_id=nba_id, nba_team=r["nba_team"],
        positions=r["positions"], slot=r["slot"], status=r["status"],
    )
    _fill_stats(p, stats.get(nba_id) if nba_id is not None else None, z)
    return p


def _fill_stats(p: Player, s: sqlite3.Row | None, z: dict[int, float]) -> None:
    if s is not None and s["gp"] > 0:
        p.gp = s["gp"]
        p.pg = {c: s[c] / s["gp"] for c in RAW_COLS}
    p.z_total = z.get(p.nba_id) if p.nba_id is not None else None


def load_league(conn: sqlite3.Connection, league_slug: str, *, min_games: int = 5,
                roster_date: str | None = None, stats_date: str | None = None) -> LeagueState:
    roster_date = roster_date or conn.execute(
        "SELECT MAX(snapshot_date) FROM roster_snapshots WHERE league_slug = ?", (league_slug,)
    ).fetchone()[0]
    stats_date = stats_date or conn.execute(
        "SELECT MAX(snapshot_date) FROM player_stats_snapshots").fetchone()[0]
    if not roster_date:
        raise LookupError(f"{league_slug}: kadro yok (önce içe aktarın)")
    if not stats_date:
        raise LookupError("NBA istatistiği yok (önce `nbafa nba`)")

    stats = {r["nba_id"]: r for r in conn.execute(
        "SELECT * FROM player_stats_snapshots WHERE snapshot_date = ?", (stats_date,))}
    z = {r["nba_id"]: r["z_total"] for r in conn.execute(
        "SELECT nba_id, z_total FROM player_zscores WHERE snapshot_date = ?", (stats_date,))}

    teams: dict[str, list[Player]] = {}
    rostered: set[int] = set()
    for r in conn.execute(
        "SELECT * FROM roster_snapshots WHERE league_slug = ? AND snapshot_date = ? ORDER BY rowid",
        (league_slug, roster_date),
    ):
        teams.setdefault(r["team_key"], []).append(_player_from_row(r, stats, z))
        if r["nba_id"] is not None:
            rostered.add(r["nba_id"])
    team_names = {r["team_key"]: r["team_name"] for r in conn.execute(
        "SELECT team_key, team_name FROM teams WHERE league_slug = ?", (league_slug,))}

    # Serbest oyuncu adayları: z havuzu (en az min_games maç) - bu ligde kadrolu olanlar.
    known_pos = {r["nba_id"]: r["positions"] for r in conn.execute(
        """SELECT nba_id, positions FROM roster_snapshots
           WHERE nba_id IS NOT NULL AND positions IS NOT NULL ORDER BY snapshot_date""")}
    free_agents = []
    for r in conn.execute(
        """SELECT s.*, p.full_name, p.team_abbr AS cur_team FROM player_stats_snapshots s
           JOIN nba_players p USING (nba_id)
           WHERE s.snapshot_date = ? AND s.gp >= ?""",
        (stats_date, min_games),
    ):
        if r["nba_id"] in rostered:
            continue
        p = Player(key=f"nba:{r['nba_id']}", name=r["full_name"], nba_id=r["nba_id"],
                   nba_team=r["cur_team"] or r["team_abbr"], positions=known_pos.get(r["nba_id"]))
        _fill_stats(p, r, z)
        free_agents.append(p)
    return LeagueState(league_slug, roster_date, stats_date, teams, team_names, free_agents)


def find_team(state: LeagueState, name: str) -> str:
    key = team_key(name)
    if key in state.teams:
        return key
    matches = [k for k, n in state.team_names.items() if k in state.teams and key in k]
    if len(matches) == 1:
        return matches[0]
    names = ", ".join(state.team_names.get(k, k) for k in state.teams)
    raise LookupError(f"'{name}' takımı bulunamadı. Takımlar: {names}")


# --- Öneri --------------------------------------------------------------------
@dataclass
class CategoryProfile:
    cat: str
    value: float
    rank: int          # 1 = ligin en iyisi
    win_prob: float    # rakiplere karşı ortalama kazanma olasılığı
    punted: bool


@dataclass
class Swap:
    add: Player
    drop: Player
    delta: float
    cat_delta: dict[str, float]
    warnings: list[str]


@dataclass
class Recommendation:
    league_slug: str
    team_key: str
    team_name: str
    roster_date: str
    stats_date: str
    baseline: float
    n_opponents: int
    cats: tuple[str, ...]
    profile: list[CategoryProfile]
    swaps: list[Swap]
    notes: list[str] = field(default_factory=list)


def _position_warnings(roster: list[Player], drop: Player, add: Player) -> list[str]:
    dg = drop.groups()
    if not dg:
        return []
    ag = add.groups()
    out = []
    for g in sorted(dg):
        others = [p for p in roster if p is not drop and p.active and (p.groups() or set()) & {g}]
        if others:
            continue
        if ag is None:
            out.append(f"{g} oynayabilen son oyuncu gidiyor (yeni oyuncunun pozisyonu bilinmiyor)")
        elif g not in ag:
            out.append(f"{g} oynayabilen oyuncu kalmıyor")
    return out


def recommend(state: LeagueState, my_team: str, *, punt: tuple[str, ...] = (),
              top: int = 10, per_add: int = 1, min_delta: float = 0.005) -> Recommendation:
    mine_key = find_team(state, my_team)
    cats = tuple(c for c in CATEGORIES if c not in punt)
    roster = state.teams[mine_key]
    my_tot = team_totals(roster)
    opp_tots = [team_totals(ps) for k, ps in state.teams.items() if k != mine_key]
    scales = category_scales([my_tot, *opp_tots])
    base, base_cat = expected_wins(my_tot, opp_tots, scales, cats)

    profile = []
    for c in CATEGORIES:
        vals = [my_tot[c], *(o[c] for o in opp_tots)]
        better = sum(1 for v in vals[1:] if (v < my_tot[c] if c == "TO" else v > my_tot[c]))
        prob = expected_wins(my_tot, opp_tots, scales, (c,))[0]
        profile.append(CategoryProfile(c, my_tot[c], better + 1, prob, c in punt))

    notes = []
    no_stats = [p.name for p in roster if p.active and not p.has_stats]
    if no_stats:
        notes.append("istatistiği olmayan aktif oyuncu(lar): " + ", ".join(no_stats))
    if len(state.teams) < 2:
        notes.append("ligde tek takım var; tüm takımların kadrosunu içe aktarın")

    droppable = [p for p in roster if p.active]
    by_add: dict[str, list[Swap]] = {}
    for fa in state.free_agents:
        for d in droppable:
            fa_in = Player(**{**fa.__dict__, "slot": d.slot})
            new_roster = [fa_in if p is d else p for p in roster]
            tot = team_totals(new_roster)
            val, cat_vals = expected_wins(tot, opp_tots, scales, cats)
            delta = val - base
            if delta < min_delta:
                continue
            by_add.setdefault(fa.key, []).append(Swap(
                fa, d, delta, {c: cat_vals[c] - base_cat[c] for c in cats},
                _position_warnings(roster, d, fa),
            ))
    swaps = []
    for options in by_add.values():
        options.sort(key=lambda s: (bool(s.warnings), -s.delta))
        swaps += options[:per_add]
    swaps.sort(key=lambda s: -s.delta)
    return Recommendation(
        state.league_slug, mine_key, state.team_names.get(mine_key, mine_key),
        state.roster_date, state.stats_date, base, len(opp_tots), cats, profile, swaps[:top], notes,
    )


# --- Biçimlendirme ------------------------------------------------------------
def _fmt_value(cat: str, v: float) -> str:
    return f"{v:.3f}" if cat in ("FG%", "FT%") else f"{v:.1f}"


def format_recommendation(rec: Recommendation, league_name: str, *, show_profile: bool = True) -> str:
    out = [f"{league_name} — {rec.team_name} (kadro {rec.roster_date}, istatistik {rec.stats_date})"]
    out.append(f"  Haftalık beklenen kategori galibiyeti: {rec.baseline:.2f} / {len(rec.cats)} "
               f"({rec.n_opponents} rakibe karşı ortalama)")
    if show_profile:
        n = rec.n_opponents + 1
        parts = []
        for p in rec.profile:
            tag = " punt" if p.punted else ""
            parts.append(f"{p.cat} {_fmt_value(p.cat, p.value)} ({p.rank}/{n}, %{p.win_prob * 100:.0f}{tag})")
        out.append("  Profil (maç başı, lig sırası, kazanma olasılığı):")
        for i in range(0, len(parts), 3):
            out.append("    " + " | ".join(parts[i:i + 3]))
    for note in rec.notes:
        out.append(f"  ! {note}")
    if not rec.swaps:
        out.append("  Takımını güçlendiren serbest oyuncu bulunamadı.")
        return "\n".join(out)
    out.append("  Öneriler (Δ = haftalık beklenen kategori galibiyetindeki değişim):")
    for i, s in enumerate(rec.swaps, 1):
        gains = sorted(s.cat_delta.items(), key=lambda kv: -abs(kv[1]))
        detail = ", ".join(f"{c} {d:+.2f}" for c, d in gains[:6] if abs(d) >= 0.01)
        z = f"z {s.add.z_total:+.1f}, " if s.add.z_total is not None else ""
        pos = f"{s.add.positions}, " if s.add.positions else ""
        out.append(f"  {i:>2}. +{s.add.name} ({pos}{s.add.nba_team or '-'}, {z}{s.add.gp} maç)"
                   f"  / -{s.drop.name}   Δ {s.delta:+.2f}")
        if detail:
            out.append(f"      {detail}")
        for w in s.warnings:
            out.append(f"      ! {w}")
    return "\n".join(out)
