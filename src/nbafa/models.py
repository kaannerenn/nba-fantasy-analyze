"""Kaynaklar arasında taşınan sade veri tipleri."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class NbaPlayer:
    nba_id: int
    full_name: str
    team_abbr: str | None
    is_active: bool = True


@dataclass(frozen=True)
class StatLine:
    """Sezon toplamları (ortalama değil)."""

    nba_id: int
    name: str
    team_abbr: str | None
    gp: int
    min: float
    fgm: float
    fga: float
    ftm: float
    fta: float
    fg3m: float
    pts: float
    reb: float
    ast: float
    stl: float
    blk: float
    tov: float


@dataclass(frozen=True)
class RosterEntry:
    team_name: str
    player_name: str
    nba_team: str | None = None      # NBA kısaltması (GSW, NYK ...)
    positions: str | None = None     # "PG,SG"
    slot: str | None = None          # PG / BN / IL ...
    status: str | None = None        # INJ / O / GTD ...


@dataclass(frozen=True)
class RosterBatch:
    """Bir ligin belirli bir günkü tam kadrosu."""

    league_slug: str
    snapshot_date: date
    entries: tuple[RosterEntry, ...]
    origin: str                      # dosya yolu ya da kaynak açıklaması
    fingerprint: str | None = None   # tekrar içe aktarmayı önlemek için
