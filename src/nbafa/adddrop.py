"""Add-drop önerileri (H2H 9-Cat).

Yöntem
------
1. Lig durumu: her takımın son kadro anlık görüntüsü; her oyuncu için
   projeksiyon (projections.py): form harmanlı maç başı oran x sakatlık ayarlı
   beklenen maç sayısı.
     * IL'deki oyuncu artık otomatik dışlanmaz: kısa sakatlıkta döndüğü günden
       itibaren katkı verir; uzun sakatlıkta (21+ gün / sezon) ufuk içinde
       oynayacağı maç kadar (çoğu zaman 0) sayılır.
2. Ufuklar: `ros` (sezonun kalanı, ortalama haftaya çevrilmiş — varsayılan),
   `week_rem` (bu haftanın kalanı, "stream" kararları için), `next_week`.
3. Takım profili: katkıların toplamı; FG%/FT% toplam isabet/deneme.
4. Haftalık beklenen kategori galibiyeti: her rakibe karşı her kategoride
       P = Φ((benim - rakip) / ölçek)   (TO ters; ölçek = takımlar arası std)
   rakipler üzerinden ortalama, kategoriler üzerinden toplam (0-9). `punt`
   kategorileri hariç.
5. Öneri: z havuzundaki (en az 5 maç) ve ligde kadrolu olmayan her oyuncu x
   kadrondaki her oyuncu için takas sonrası farkı (Δ).
"""

from __future__ import annotations

import math
import sqlite3
import statistics
from dataclasses import dataclass, field
from datetime import date

from .config import CATEGORIES
from .projections import RAW, PlayerProjection, ProjectionContext, build_context, build_projections
from .snapshots import team_key

COUNT_COLS = {"PTS": "pts", "REB": "reb", "AST": "ast", "STL": "stl", "BLK": "blk",
              "3PM": "fg3m", "TO": "tov"}
RAW_COLS = RAW
IL_SLOTS = {"IL", "IL+", "IR", "IR+"}
POS_GROUPS = {"G": {"PG", "SG", "G"}, "F": {"SF", "PF", "F"}, "C": {"C"}}
HORIZON_LABELS = {"ros": "sezonun kalanı (ortalama hafta)", "week_rem": "bu haftanın kalanı",
                  "next_week": "gelecek hafta"}


@dataclass
class Player:
    key: str
    name: str
    nba_id: int | None
    nba_team: str | None = None
    positions: str | None = None
    slot: str | None = None
    status: str | None = None
    proj: PlayerProjection | None = None
    z_total: float | None = None

    @property
    def on_il(self) -> bool:
        return (self.slot or "").upper() in IL_SLOTS

    @property
    def has_stats(self) -> bool:
        return self.proj is not None

    @property
    def gp(self) -> int:
        return self.proj.gp if self.proj else 0

    def contribution(self, horizon: str) -> dict[str, float]:
        if self.proj is None:
            return {c: 0.0 for c in RAW}
        return self.proj.contribution(horizon)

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
    ctx: ProjectionContext | None = None

    def all_players(self) -> list[Player]:
        return [p for ps in self.teams.values() for p in ps]


def team_totals(players: list[Player], horizon: str = "ros") -> dict[str, float]:
    sums = {c: 0.0 for c in RAW}
    for p in players:
        for c, v in p.contribution(horizon).items():
            sums[c] += v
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
def load_league(conn: sqlite3.Connection, league_slug: str, *, min_games: int = 5,
                roster_date: str | None = None, stats_date: str | None = None,
                today: date | None = None, ctx: ProjectionContext | None = None) -> LeagueState:
    roster_date = roster_date or conn.execute(
        "SELECT MAX(snapshot_date) FROM roster_snapshots WHERE league_slug = ?", (league_slug,)
    ).fetchone()[0]
    stats_date = stats_date or conn.execute(
        "SELECT MAX(snapshot_date) FROM player_stats_snapshots").fetchone()[0]
    if not roster_date:
        raise LookupError(f"{league_slug}: kadro yok (önce içe aktarın)")
    if not stats_date:
        raise LookupError("NBA istatistiği yok (önce `nbafa nba`)")
    ctx = ctx or build_context(conn, today)

    z = {r["nba_id"]: r["z_total"] for r in conn.execute(
        "SELECT nba_id, z_total FROM player_zscores WHERE snapshot_date = ?", (stats_date,))}
    rows = conn.execute(
        "SELECT * FROM roster_snapshots WHERE league_slug = ? AND snapshot_date = ? ORDER BY rowid",
        (league_slug, roster_date),
    ).fetchall()
    rostered = {r["nba_id"] for r in rows if r["nba_id"] is not None}
    pool_ids = [r[0] for r in conn.execute(
        "SELECT nba_id FROM player_stats_snapshots WHERE snapshot_date = ? AND gp >= ?",
        (stats_date, min_games))]
    fa_ids = [i for i in pool_ids if i not in rostered]
    yahoo_status = {r["nba_id"]: r["status"] for r in rows if r["nba_id"] is not None and r["status"]}
    projs = build_projections(conn, [*rostered, *fa_ids], ctx, yahoo_status)

    teams: dict[str, list[Player]] = {}
    for r in rows:
        nba_id = r["nba_id"]
        teams.setdefault(r["team_key"], []).append(Player(
            key=f"nba:{nba_id}" if nba_id is not None else f"name:{r['norm_name']}",
            name=r["player_name"], nba_id=nba_id, nba_team=r["nba_team"], positions=r["positions"],
            slot=r["slot"], status=r["status"], proj=projs.get(nba_id), z_total=z.get(nba_id),
        ))
    team_names = {r["team_key"]: r["team_name"] for r in conn.execute(
        "SELECT team_key, team_name FROM teams WHERE league_slug = ?", (league_slug,))}

    known_pos = {r["nba_id"]: r["positions"] for r in conn.execute(
        """SELECT nba_id, positions FROM roster_snapshots
           WHERE nba_id IS NOT NULL AND positions IS NOT NULL ORDER BY snapshot_date""")}
    free_agents = [
        Player(key=f"nba:{i}", name=projs[i].name, nba_id=i, nba_team=projs[i].team,
               positions=known_pos.get(i), proj=projs[i], z_total=z.get(i))
        for i in fa_ids if i in projs
    ]
    return LeagueState(league_slug, roster_date, stats_date, teams, team_names, free_agents, ctx)


def find_team(state: LeagueState, name: str) -> str:
    key = team_key(name)
    if key in state.teams:
        return key
    matches = [k for k in state.teams if key and key in k]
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
    horizon: str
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
        others = [p for p in roster if p is not drop and not p.on_il and (p.groups() or set()) & {g}]
        if others:
            continue
        if ag is None:
            out.append(f"{g} oynayabilen son oyuncu gidiyor (yeni oyuncunun pozisyonu bilinmiyor)")
        elif g not in ag:
            out.append(f"{g} oynayabilen oyuncu kalmıyor")
    return out


def team_profile(state: LeagueState, mine_key: str, horizon: str, punt: tuple[str, ...] = ()):
    totals = {k: team_totals(ps, horizon) for k, ps in state.teams.items()}
    my_tot = totals[mine_key]
    opp_tots = [t for k, t in totals.items() if k != mine_key]
    scales = category_scales(list(totals.values()))
    profile = []
    for c in CATEGORIES:
        better = sum(1 for o in opp_tots if (o[c] < my_tot[c] if c == "TO" else o[c] > my_tot[c]))
        prob = expected_wins(my_tot, opp_tots, scales, (c,))[0]
        profile.append(CategoryProfile(c, my_tot[c], better + 1, prob, c in punt))
    return my_tot, opp_tots, scales, profile


def recommend(state: LeagueState, my_team: str, *, punt: tuple[str, ...] = (), top: int = 10,
              per_add: int = 1, min_delta: float = 0.005, horizon: str = "ros") -> Recommendation:
    mine_key = find_team(state, my_team)
    cats = tuple(c for c in CATEGORIES if c not in punt)
    roster = state.teams[mine_key]
    my_tot, opp_tots, scales, profile = team_profile(state, mine_key, horizon, punt)
    base, base_cat = expected_wins(my_tot, opp_tots, scales, cats)

    notes = []
    no_stats = [p.name for p in roster if not p.has_stats]
    if no_stats:
        notes.append("istatistiği olmayan oyuncu(lar): " + ", ".join(no_stats))
    if len(state.teams) < 2:
        notes.append("ligde tek takım var; tüm takımların kadrosunu içe aktarın")
    if state.ctx and not state.ctx.scheduled:
        notes.append("takvim yok: haftada 3.5 maç varsayıldı")

    contrib = {id(p): p.contribution(horizon) for p in roster}
    base_sums = {c: sum(contrib[id(p)][c] for p in roster) for c in RAW}

    def totals_after(drop: Player, add_c: dict[str, float]) -> dict[str, float]:
        sums = {c: base_sums[c] - contrib[id(drop)][c] + add_c[c] for c in RAW}
        out = {cat: sums[col] for cat, col in COUNT_COLS.items()}
        out["FG%"] = sums["fgm"] / sums["fga"] if sums["fga"] else 0.0
        out["FT%"] = sums["ftm"] / sums["fta"] if sums["fta"] else 0.0
        return out

    by_add: dict[str, list[Swap]] = {}
    for fa in state.free_agents:
        add_c = fa.contribution(horizon)
        for d in roster:
            val, cat_vals = expected_wins(totals_after(d, add_c), opp_tots, scales, cats)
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
        state.roster_date, state.stats_date, horizon, base, len(opp_tots), cats, profile,
        swaps[:top], notes,
    )


# --- Biçimlendirme ------------------------------------------------------------
def _fmt_value(cat: str, v: float) -> str:
    return f"{v:.3f}" if cat in ("FG%", "FT%") else f"{v:.1f}"


def _player_tag(p: Player, horizon: str) -> str:
    bits = []
    if p.positions:
        bits.append(p.positions)
    bits.append(p.nba_team or "-")
    if p.z_total is not None:
        bits.append(f"z {p.z_total:+.1f}")
    if p.proj:
        bits.append(f"{p.proj.gp} maç, {p.proj.mpg:.0f} dk")
        if horizon in ("week_rem", "next_week"):
            bits.append(f"bu ufukta {p.proj.games_for(horizon):.1f} maç")
        if p.proj.injury:
            bits.append(p.proj.injury.status)
    return ", ".join(bits)


def format_recommendation(rec: Recommendation, league_name: str, *, show_profile: bool = True) -> str:
    out = [f"{league_name} — {rec.team_name} (kadro {rec.roster_date}, istatistik {rec.stats_date}, "
           f"ufuk: {HORIZON_LABELS.get(rec.horizon, rec.horizon)})"]
    out.append(f"  Haftalık beklenen kategori galibiyeti: {rec.baseline:.2f} / {len(rec.cats)} "
               f"({rec.n_opponents} rakibe karşı ortalama)")
    if show_profile:
        n = rec.n_opponents + 1
        parts = [f"{p.cat} {_fmt_value(p.cat, p.value)} ({p.rank}/{n}, %{p.win_prob * 100:.0f}"
                 f"{' punt' if p.punted else ''})" for p in rec.profile]
        out.append("  Profil — PROJEKSİYON, bugünkü kadro (Yahoo sezon toplamı değil): haftalık beklenen, lig sırası, kazanma olasılığı")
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
        out.append(f"  {i:>2}. +{s.add.name} ({_player_tag(s.add, rec.horizon)})")
        out.append(f"      -{s.drop.name} ({_player_tag(s.drop, rec.horizon)})   Δ {s.delta:+.2f}")
        if detail:
            out.append(f"      {detail}")
        for w in s.warnings:
            out.append(f"      ! {w}")
        for p in (s.add, s.drop):
            if p.proj:
                for fl in p.proj.flags:
                    out.append(f"      · {p.name}: {fl}")
    return "\n".join(out)
