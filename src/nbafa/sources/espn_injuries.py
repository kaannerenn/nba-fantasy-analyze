"""ESPN sakatlık raporu (resmi olmayan, herkese açık JSON).

Adres: site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries
Her oyuncu için durum (Out, Day-To-Day ...), açıklama ve varsa tahmini dönüş
tarihi gelir. Yanıt biçimi resmi olarak belgelenmediği için ayrıştırma
savunmacıdır: tanınmayan kayıtlar atlanır, sayısı `skipped` ile raporlanır.

Testlerde canlı istek atılmaz; `fetcher` ile sahte yanıt verilir.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from ..matching import normalize_team
from ..models import InjuryReport
from .base import INJURIES, DataSource, SourceError

ESPN_INJURIES_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"

JsonFetcher = Callable[[str, int], dict]


def requests_fetcher(url: str, timeout: int) -> dict:
    import requests

    from .nba_stats import use_system_trust_store

    use_system_trust_store()
    resp = requests.get(url, timeout=timeout, headers={"User-Agent": "nbafa/0.1 (personal use)"})
    resp.raise_for_status()
    return resp.json()


def _text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("description") or value.get("name") or value.get("abbreviation")
    text = str(value).strip()
    return text or None


class EspnInjurySource(DataSource):
    name = "espn"
    capabilities = frozenset({INJURIES})

    def __init__(self, *, fetcher: JsonFetcher | None = None, timeout: int = 30, retries: int = 3,
                 delay: float = 1.0, sleep: Callable[[float], None] = time.sleep):
        self.fetcher = fetcher or requests_fetcher
        self.timeout = timeout
        self.retries = max(1, retries)
        self.delay = delay
        self.sleep = sleep
        self.skipped = 0

    def _get(self) -> dict:
        last: Exception | None = None
        for attempt in range(self.retries):
            try:
                return self.fetcher(ESPN_INJURIES_URL, self.timeout)
            except Exception as exc:
                last = exc
                if attempt + 1 < self.retries:
                    self.sleep(self.delay * (2 ** (attempt + 1)))
        raise SourceError(f"ESPN sakatlık raporu alınamadı: {last}")

    def fetch_injuries(self) -> list[InjuryReport]:
        payload = self._get()
        groups = payload.get("injuries")
        if not isinstance(groups, list):
            raise SourceError("ESPN yanıtında 'injuries' listesi yok (biçim değişmiş olabilir)")
        self.skipped = 0
        reports: list[InjuryReport] = []
        for group in groups:
            # Takım grubu: {"displayName": ..., "injuries": [...]} ya da doğrudan kayıt
            items = group.get("injuries") if isinstance(group.get("injuries"), list) else [group]
            group_team = (group.get("team") or {}).get("abbreviation") if isinstance(group.get("team"), dict) else None
            for item in items:
                rep = self._parse(item, group_team)
                if rep is None:
                    self.skipped += 1
                else:
                    reports.append(rep)
        return reports

    def _parse(self, item: dict, group_team: str | None) -> InjuryReport | None:
        athlete = item.get("athlete") or {}
        name = _text(athlete.get("displayName")) or _text(athlete.get("fullName"))
        status = _text(item.get("status")) or _text(item.get("type"))
        if not name or not status:
            return None
        team = None
        if isinstance(athlete.get("team"), dict):
            team = athlete["team"].get("abbreviation")
        team = normalize_team(team or group_team)
        details = item.get("details") or {}
        ret = details.get("returnDate") or item.get("returnDate")
        ret = str(ret)[:10] if ret else None
        detail_parts = [
            _text(details.get("type")),
            _text(details.get("detail")),
            _text(details.get("side")),
        ]
        detail = " ".join(p for p in detail_parts if p and p.lower() != "not specified") or None
        comment = _text(item.get("shortComment")) or _text(item.get("longComment"))
        if comment:
            detail = f"{detail} — {comment}" if detail else comment
        fantasy = _text((details.get("fantasyStatus") or {}))
        if fantasy and fantasy.upper() in {"OFS", "OUT FOR SEASON"}:
            status = "Out For Season"
        return InjuryReport(player_name=name, team_abbr=team, status=status, return_date=ret,
                            detail=(detail or None) and detail[:300], source="espn")
