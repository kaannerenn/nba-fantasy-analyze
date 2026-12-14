"""Tüm veri kaynaklarının uyguladığı ortak arayüz.

Her kaynak üç yetenekten desteklediklerini uygular; desteklemediği bir
yetenek çağrılırsa `SourceNotSupported` fırlatır. Böylece günlük akış hangi
kaynağın neyi sağladığını bilmeden `capabilities` üzerinden çalışabilir.
"""

from __future__ import annotations

from abc import ABC
from collections.abc import Iterable

from ..config import League
from ..models import GameLog, InjuryReport, NbaPlayer, RosterBatch, ScheduledGame, StatLine

PLAYERS = "players"
STATS = "stats"
ROSTERS = "rosters"
GAMELOGS = "gamelogs"
SCHEDULE = "schedule"
INJURIES = "injuries"


class SourceNotSupported(NotImplementedError):
    pass


class SourceError(RuntimeError):
    pass


class DataSource(ABC):
    name: str = "base"
    capabilities: frozenset[str] = frozenset()

    def supports(self, capability: str) -> bool:
        return capability in self.capabilities

    def fetch_players(self) -> list[NbaPlayer]:
        """Güncel NBA oyuncu havuzu (kimlik, ad, takım)."""
        raise SourceNotSupported(f"{self.name}: oyuncu havuzu sağlamıyor")

    def fetch_season_stats(self, season: str) -> list[StatLine]:
        """Sezon toplam istatistikleri."""
        raise SourceNotSupported(f"{self.name}: istatistik sağlamıyor")

    def fetch_game_logs(self, season: str) -> list[GameLog]:
        """Sezonun tüm oyuncu maç kayıtları."""
        raise SourceNotSupported(f"{self.name}: maç kütüğü sağlamıyor")

    def fetch_schedule(self, season: str) -> list[ScheduledGame]:
        """Normal sezon takvimi."""
        raise SourceNotSupported(f"{self.name}: takvim sağlamıyor")

    def fetch_injuries(self) -> list[InjuryReport]:
        """Güncel sakatlık raporu."""
        raise SourceNotSupported(f"{self.name}: sakatlık raporu sağlamıyor")

    def fetch_rosters(self, leagues: Iterable[League]) -> list[RosterBatch]:
        """Liglerin kadroları (her biri bir günlük anlık görüntü)."""
        raise SourceNotSupported(f"{self.name}: kadro sağlamıyor")
