"""nba_api (stats.nba.com) kaynağı: oyuncu havuzu ve sezon toplamları.

* Her istek arasında en az `delay` saniye (varsayılan 1 sn) beklenir.
* Ağ hatalarında `retries` kez artan beklemeyle yeniden denenir.
* Testlerde canlı çağrı yapılmaz: `fetcher` parametresiyle sahte veri verilir.
  (stats.nba.com bulut IP'lerine yanıt vermiyor; gerçek çağrı yalnızca
  Kaan'ın bilgisayarında yapılır.)
"""

from __future__ import annotations

import os
import re
import ssl
import time
from collections.abc import Callable
from typing import Any

from ..matching import normalize_team
from ..models import GameLog, NbaPlayer, ScheduledGame, StatLine
from .base import GAMELOGS, PLAYERS, SCHEDULE, STATS, DataSource, SourceError

# fetcher(endpoint_adı, parametreler, timeout) -> nba_api get_dict() biçimi
Fetcher = Callable[[str, dict[str, Any], int], dict]


_TRUSTSTORE_DONE = False

SSL_HINT = (
    "SSL sertifikası doğrulanamadı. Genellikle antivirüsün 'HTTPS/SSL tarama' özelliği "
    "ya da kurum proxy'si araya kendi sertifikasını koyar. nbafa Windows sertifika deposunu "
    "kullanıyor; sorun sürerse README'deki 'SSL sertifika hatası' bölümüne bakın."
)


def use_system_trust_store() -> bool:
    """HTTPS doğrulamasında işletim sisteminin sertifika deposunu kullan (truststore).

    Python/requests varsayılan olarak kendi (certifi) listesini kullanır; Windows'un
    güvendiği kök sertifikaları (antivirüs/kurum sertifikaları dahil) görmez.
    Doğrulama kapatılmaz, yalnızca güven kaynağı değişir.
    NBAFA_SYSTEM_CERTS=0 ile kapatılabilir.
    """
    global _TRUSTSTORE_DONE
    if _TRUSTSTORE_DONE:
        return True
    if os.environ.get("NBAFA_SYSTEM_CERTS", "1").strip().lower() in {"0", "false", "no", "hayir"}:
        return False
    try:
        import truststore
    except ImportError:
        return False
    truststore.inject_into_ssl()
    _TRUSTSTORE_DONE = True
    return True


def nba_api_fetcher(endpoint: str, params: dict[str, Any], timeout: int) -> dict:
    """Gerçek nba_api çağrısı. İçe aktarma burada; testler nba_api'ye dokunmaz."""
    use_system_trust_store()
    from nba_api.stats import endpoints

    if endpoint == "scheduleleaguev2":
        # V2 uç noktası iç içe JSON döndürür; nba_api'nin düzleştirdiği tabloyu
        # diğer uç noktalarla aynı resultSets biçimine çeviriyoruz.
        ep = endpoints.ScheduleLeagueV2(**params, timeout=timeout)
        table = ep.season_games.get_dict()
        return {"resultSets": [{"name": "SeasonGames", "headers": table["headers"],
                                "rowSet": table["data"]}]}
    cls = {
        "commonallplayers": endpoints.CommonAllPlayers,
        "leaguedashplayerstats": endpoints.LeagueDashPlayerStats,
        "leaguegamelog": endpoints.LeagueGameLog,
    }[endpoint]
    return cls(**params, timeout=timeout).get_dict()


def result_set(payload: dict, name: str | None = None) -> list[dict[str, Any]]:
    """nba_api yanıtındaki bir sonuç kümesini sözlük listesine çevirir."""
    sets = payload.get("resultSets") or payload.get("resultSet") or []
    if isinstance(sets, dict):
        sets = [sets]
    for rs in sets:
        if name is None or rs.get("name") == name:
            headers = rs["headers"]
            return [dict(zip(headers, row)) for row in rs.get("rowSet", [])]
    raise SourceError(f"yanıtta '{name}' sonuç kümesi yok")


def _iso_day(value) -> str:
    """'2026-12-14T00:00:00Z' ya da '12/14/2026 00:00:00' -> '2026-12-14'."""
    text = str(value or "").strip()
    if len(text) >= 10 and text[4] == "-":
        return text[:10]
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if m:
        return f"{int(m.group(3)):04d}-{int(m.group(1)):02d}-{int(m.group(2)):02d}"
    return ""


def _is_ssl_error(exc: BaseException | None) -> bool:
    seen = 0
    while exc is not None and seen < 10:
        if isinstance(exc, ssl.SSLError) or "CERTIFICATE_VERIFY_FAILED" in str(exc) or "SSLError" in repr(exc):
            return True
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return False


class NbaStatsSource(DataSource):
    name = "nba_stats"
    capabilities = frozenset({PLAYERS, STATS, GAMELOGS, SCHEDULE})

    def __init__(
        self,
        *,
        fetcher: Fetcher | None = None,
        delay: float = 1.0,
        timeout: int = 30,
        retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.fetcher = fetcher or nba_api_fetcher
        self.delay = delay
        self.timeout = timeout
        self.retries = max(1, retries)
        self.sleep = sleep
        self.clock = clock
        self._last_request: float | None = None
        self.request_count = 0

    # --- istek katmanı -------------------------------------------------
    def _throttle(self) -> None:
        if self._last_request is not None:
            wait = self.delay - (self.clock() - self._last_request)
            if wait > 0:
                self.sleep(wait)

    def _request(self, endpoint: str, params: dict[str, Any]) -> dict:
        last_exc: Exception | None = None
        for attempt in range(self.retries):
            self._throttle()
            try:
                self.request_count += 1
                return self.fetcher(endpoint, params, self.timeout)
            except Exception as exc:  # ağ / zaman aşımı / JSON hatası
                last_exc = exc
                if attempt + 1 < self.retries:
                    self.sleep(self.delay * (2 ** (attempt + 1)))
            finally:
                self._last_request = self.clock()
        msg = f"{endpoint} isteği {self.retries} denemede başarısız: {last_exc}"
        if _is_ssl_error(last_exc):
            msg += f"\n  İpucu: {SSL_HINT}"
        raise SourceError(msg)

    # --- DataSource ----------------------------------------------------
    def fetch_players(self) -> list[NbaPlayer]:
        payload = self._request("commonallplayers", {"is_only_current_season": 1})
        players = []
        for row in result_set(payload, "CommonAllPlayers"):
            abbr = (row.get("TEAM_ABBREVIATION") or "").strip() or None
            players.append(
                NbaPlayer(
                    nba_id=int(row["PERSON_ID"]),
                    full_name=str(row["DISPLAY_FIRST_LAST"]).strip(),
                    team_abbr=abbr,
                    is_active=bool(row.get("ROSTERSTATUS", 1)),
                )
            )
        return players

    def fetch_season_stats(self, season: str) -> list[StatLine]:
        payload = self._request(
            "leaguedashplayerstats",
            {"season": season, "per_mode_detailed": "Totals", "season_type_all_star": "Regular Season"},
        )
        lines = []
        for row in result_set(payload, "LeagueDashPlayerStats"):
            f = lambda k: float(row.get(k) or 0)  # noqa: E731
            lines.append(
                StatLine(
                    nba_id=int(row["PLAYER_ID"]),
                    name=str(row["PLAYER_NAME"]),
                    team_abbr=row.get("TEAM_ABBREVIATION") or None,
                    gp=int(row.get("GP") or 0),
                    min=f("MIN"),
                    fgm=f("FGM"),
                    fga=f("FGA"),
                    ftm=f("FTM"),
                    fta=f("FTA"),
                    fg3m=f("FG3M"),
                    pts=f("PTS"),
                    reb=f("REB"),
                    ast=f("AST"),
                    stl=f("STL"),
                    blk=f("BLK"),
                    tov=f("TOV"),
                )
            )
        return lines

    def fetch_game_logs(self, season: str) -> list[GameLog]:
        payload = self._request(
            "leaguegamelog",
            {"season": season, "player_or_team_abbreviation": "P",
             "season_type_all_star": "Regular Season"},
        )
        logs = []
        for row in result_set(payload, "LeagueGameLog"):
            f = lambda k: float(row.get(k) or 0)  # noqa: E731
            logs.append(
                GameLog(
                    game_id=str(row["GAME_ID"]),
                    nba_id=int(row["PLAYER_ID"]),
                    game_date=str(row["GAME_DATE"])[:10],
                    team_abbr=row.get("TEAM_ABBREVIATION") or None,
                    min=f("MIN"), fgm=f("FGM"), fga=f("FGA"), ftm=f("FTM"), fta=f("FTA"),
                    fg3m=f("FG3M"), pts=f("PTS"), reb=f("REB"), ast=f("AST"),
                    stl=f("STL"), blk=f("BLK"), tov=f("TOV"),
                )
            )
        return logs

    def fetch_schedule(self, season: str) -> list[ScheduledGame]:
        payload = self._request("scheduleleaguev2", {"season": season})
        games = []
        for row in result_set(payload, "SeasonGames"):
            gid = str(row.get("gameId") or "")
            # 002 = normal sezon (NBA Cup grup/çeyrek/yarı final maçları dahil);
            # hazırlık, All-Star, play-off ve Cup finali fantasy'de sayılmaz.
            if not gid.startswith("002"):
                continue
            day = _iso_day(row.get("gameDateEst") or row.get("gameDate"))
            home = normalize_team(row.get("homeTeam_teamTricode"))
            away = normalize_team(row.get("awayTeam_teamTricode"))
            if len(day) == 10 and home and away:
                games.append(ScheduledGame(gid, day, home, away))
        return games
