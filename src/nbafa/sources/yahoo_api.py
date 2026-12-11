"""Yahoo Fantasy API kaynağı — İSKELET.

Yahoo geliştirici onayı gelene kadar boş. Onay gelince:
  * OAuth2 anahtarları .env'den okunacak (YAHOO_CLIENT_ID / YAHOO_CLIENT_SECRET),
    token dosyası data/ altında tutulacak (ikisi de .gitignore'da).
  * fetch_rosters: league/{key}/teams/roster çağrısı -> RosterBatch.
Arayüz ManualImportSource ile aynı olduğu için günlük akışta değişiklik
gerekmeyecek; yalnızca kaynak seçimi değişecek.
"""

from __future__ import annotations

from collections.abc import Iterable

from ..config import League
from ..models import RosterBatch
from .base import ROSTERS, DataSource, SourceNotSupported


class YahooApiSource(DataSource):
    name = "yahoo_api"
    capabilities = frozenset({ROSTERS})

    def __init__(self, client_id: str | None = None, client_secret: str | None = None):
        self.client_id = client_id
        self.client_secret = client_secret

    def fetch_rosters(self, leagues: Iterable[League]) -> list[RosterBatch]:
        raise SourceNotSupported(
            "Yahoo API henüz etkin değil (geliştirici onayı bekleniyor); "
            "kadrolar için ManualImportSource kullanın."
        )
