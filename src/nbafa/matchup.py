"""Haftalık eşleşme projeksiyonu: takımın bu haftaki rakibine karşı.

Rakip, kadro dosyasındaki `opponent` sütunundan ya da `nbafa opponent`
komutuyla (veya MCP aracıyla) kaydedilir.

Her kategori için iki takımın kalan maçlardaki beklenen toplamı ve kazanma
olasılığı:
    P = Φ((benim - rakip) / sqrt(var_ben + var_rakip))
Varyans, oyuncuların maç kütüğündeki maçtan maça dalgalanmasından gelir
(var_takım = Σ beklenen_maç x maç_başı_varyans). FG%/FT% için isabetin,
lig ortalamasına göre artık değerinin varyansı kullanılır.

Not: Yahoo'daki o anki skor (haftanın oynanmış kısmı) henüz bilinmiyor;
projeksiyon yalnızca kalan maçları kapsar (`week_rem`). Hafta başında
(pazartesi) bu, haftanın tamamıdır.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .adddrop import COUNT_COLS, LeagueState, Player, find_team, team_totals
from .config import CATEGORIES


@dataclass
class CategoryOutlook:
    cat: str
    mine: float
    theirs: float
    win_prob: float
    punted: bool

    @property
    def label(self) -> str:
        if self.punted:
            return "punt"
        p = self.win_prob
        return ("güçlü önde" if p >= 0.8 else "önde" if p >= 0.6 else "başa baş" if p > 0.4
                else "geride" if p > 0.2 else "güçlü geride")


@dataclass
class MatchupProjection:
    league_slug: str
    week_start: str
    week_end: str
    horizon: str
    my_key: str
    my_name: str
    opp_key: str
    opp_name: str
    my_games: float
    opp_games: float
    categories: list[CategoryOutlook]

    @property
    def expected_cats(self) -> float:
        return sum(c.win_prob for c in self.categories if not c.punted)

    @property
    def win_prob_matchup(self) -> float:
        """9 kategoriden çoğunu (berabere = yarım) alma olasılığı (kategoriler bağımsız varsayımıyla)."""
        probs = [c.win_prob for c in self.categories if not c.punted]
        dist = [1.0]
        for p in probs:
            nxt = [0.0] * (len(dist) + 1)
            for k, v in enumerate(dist):
                nxt[k] += v * (1 - p)
                nxt[k + 1] += v * p
            dist = nxt
        n = len(probs)
        return sum(v for k, v in enumerate(dist) if k > n - k) + 0.5 * sum(
            v for k, v in enumerate(dist) if k == n - k)


def team_variance(players: list[Player], horizon: str) -> dict[str, float]:
    var = {c: 0.0 for c in CATEGORIES}
    fga = fta = 0.0
    for p in players:
        if not p.proj:
            continue
        g = p.proj.games_for(horizon)
        for cat, col in COUNT_COLS.items():
            var[cat] += g * p.proj.var.get(col, 0.0)
        var["FG%"] += g * p.proj.var.get("fg_res", 0.0)
        var["FT%"] += g * p.proj.var.get("ft_res", 0.0)
        fga += g * p.proj.rate.get("fga", 0.0)
        fta += g * p.proj.rate.get("fta", 0.0)
    var["FG%"] = var["FG%"] / fga ** 2 if fga else 0.0
    var["FT%"] = var["FT%"] / fta ** 2 if fta else 0.0
    return var


def _prob(diff: float, sd: float) -> float:
    if sd <= 0:
        return 1.0 if diff > 0 else 0.5 if diff == 0 else 0.0
    return 0.5 * (1 + math.erf(diff / (sd * math.sqrt(2))))


def project(state: LeagueState, my_team: str, opponent: str, *, horizon: str = "week_rem",
            punt: tuple[str, ...] = ()) -> MatchupProjection:
    mk, ok = find_team(state, my_team), find_team(state, opponent)
    mine, theirs = state.teams[mk], state.teams[ok]
    mt, ot = team_totals(mine, horizon), team_totals(theirs, horizon)
    mv, ov = team_variance(mine, horizon), team_variance(theirs, horizon)
    cats = []
    for c in CATEGORIES:
        diff = mt[c] - ot[c]
        if c == "TO":
            diff = -diff
        cats.append(CategoryOutlook(c, mt[c], ot[c], _prob(diff, math.sqrt(mv[c] + ov[c])), c in punt))
    games = lambda ps: sum(p.proj.games_for(horizon) for p in ps if p.proj)  # noqa: E731
    ctx = state.ctx
    return MatchupProjection(
        state.league_slug,
        ctx.week_start.isoformat() if ctx else "", ctx.week_end.isoformat() if ctx else "",
        horizon, mk, state.team_names.get(mk, mk), ok, state.team_names.get(ok, ok),
        games(mine), games(theirs), cats,
    )


def format_matchup(m: MatchupProjection) -> str:
    span = "kalan maçlar" if m.horizon == "week_rem" else m.horizon
    out = [f"{m.my_name} vs {m.opp_name} — hafta {m.week_start} / {m.week_end} ({span})",
           f"  Beklenen maç (sakatlık ayarlı): {m.my_games:.1f} - {m.opp_games:.1f}",
           f"  Beklenen kategori: {m.expected_cats:.1f}   Eşleşmeyi kazanma olasılığı: "
           f"%{m.win_prob_matchup * 100:.0f}"]
    for c in m.categories:
        fmt = (lambda v: f"{v:.3f}") if c.cat in ("FG%", "FT%") else (lambda v: f"{v:.1f}")
        out.append(f"  {c.cat:<4} {fmt(c.mine):>7} - {fmt(c.theirs):<7} %{c.win_prob * 100:>3.0f}  {c.label}")
    return "\n".join(out)
