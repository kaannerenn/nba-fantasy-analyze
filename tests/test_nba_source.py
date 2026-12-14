import pytest

from nbafa.config import season_for
from nbafa.sources import NbaStatsSource, SourceError, SourceNotSupported, YahooApiSource
from nbafa.sources.base import PLAYERS, ROSTERS, STATS

from .conftest import FakeFetcher


class FakeClock:
    def __init__(self):
        self.t = 100.0
        self.sleeps: list[float] = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def test_parses_players_and_stats():
    src = NbaStatsSource(fetcher=FakeFetcher(), delay=0, sleep=lambda s: None)
    players = src.fetch_players()
    assert any(p.full_name == "Luka Dončić" and p.team_abbr == "DAL" for p in players)
    stats = {s.nba_id: s for s in src.fetch_season_stats("2026-27")}
    curry = stats[201939]
    assert (curry.gp, curry.fg3m, curry.tov, curry.pts) == (20, 90, 60, 550)


def test_requests_send_totals_and_season():
    f = FakeFetcher()
    NbaStatsSource(fetcher=f, delay=0, sleep=lambda s: None).fetch_season_stats("2026-27")
    endpoint, params = f.calls[0]
    assert endpoint == "leaguedashplayerstats"
    assert params["season"] == "2026-27" and params["per_mode_detailed"] == "Totals"


def test_waits_one_second_between_requests():
    clock = FakeClock()
    src = NbaStatsSource(fetcher=FakeFetcher(), delay=1.0, sleep=clock.sleep, clock=clock.now)
    src.fetch_players()
    assert clock.sleeps == []          # ilk istek beklemez
    src.fetch_season_stats("2026-27")
    assert clock.sleeps == [pytest.approx(1.0)]
    assert src.request_count == 2


def test_retries_then_succeeds():
    clock = FakeClock()
    src = NbaStatsSource(fetcher=FakeFetcher(fail_times=2), delay=1.0, retries=3,
                         sleep=clock.sleep, clock=clock.now)
    assert src.fetch_players()
    assert src.request_count == 3
    assert all(s >= 1.0 for s in clock.sleeps)


def test_gives_up_after_retries():
    src = NbaStatsSource(fetcher=FakeFetcher(fail_times=10), delay=0, retries=2, sleep=lambda s: None)
    with pytest.raises(SourceError):
        src.fetch_players()


def test_capabilities_and_yahoo_skeleton():
    assert NbaStatsSource().capabilities == {PLAYERS, STATS}
    with pytest.raises(SourceNotSupported):
        NbaStatsSource().fetch_rosters([])
    y = YahooApiSource()
    assert y.supports(ROSTERS)
    with pytest.raises(SourceNotSupported):
        y.fetch_rosters([])


def test_season_label():
    from datetime import date

    assert season_for(date(2026, 12, 11)) == "2026-27"
    assert season_for(date(2027, 3, 1)) == "2026-27"
    assert season_for(date(2027, 10, 20)) == "2027-28"


def test_ssl_error_gets_turkish_hint():
    import ssl

    def failing(endpoint, params, timeout):
        raise ConnectionError("HTTPSConnectionPool(...): SSLError(SSLCertVerificationError(1, "
                              "'[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed'))")

    src = NbaStatsSource(fetcher=failing, delay=0, retries=1, sleep=lambda s: None)
    with pytest.raises(SourceError, match="İpucu: SSL sertifikası"):
        src.fetch_players()

    def other(endpoint, params, timeout):
        raise TimeoutError("zaman aşımı")

    with pytest.raises(SourceError) as info:
        NbaStatsSource(fetcher=other, delay=0, retries=1, sleep=lambda s: None).fetch_players()
    assert "İpucu" not in str(info.value)
    assert ssl  # kullanılmayan import uyarısı olmasın


def test_system_trust_store_can_be_disabled(monkeypatch):
    from nbafa.sources import nba_stats

    monkeypatch.setattr(nba_stats, "_TRUSTSTORE_DONE", False)
    monkeypatch.setenv("NBAFA_SYSTEM_CERTS", "0")
    assert nba_stats.use_system_trust_store() is False


def test_system_trust_store_injects_once(monkeypatch):
    import sys
    import types

    from nbafa.sources import nba_stats

    calls = []
    fake = types.SimpleNamespace(inject_into_ssl=lambda: calls.append(1))
    monkeypatch.setitem(sys.modules, "truststore", fake)
    monkeypatch.setattr(nba_stats, "_TRUSTSTORE_DONE", False)
    monkeypatch.delenv("NBAFA_SYSTEM_CERTS", raising=False)
    assert nba_stats.use_system_trust_store() and nba_stats.use_system_trust_store()
    assert calls == [1]


def test_dotenv_exports_ssl_settings(tmp_path, monkeypatch):
    import os

    from nbafa.config import load_settings

    monkeypatch.delenv("NBAFA_SYSTEM_CERTS", raising=False)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", "ortamdaki.pem")
    (tmp_path / ".env").write_text("NBAFA_SYSTEM_CERTS=0\nREQUESTS_CA_BUNDLE=dosyadaki.pem\n", encoding="utf-8")
    load_settings(tmp_path)
    assert os.environ["NBAFA_SYSTEM_CERTS"] == "0"
    assert os.environ["REQUESTS_CA_BUNDLE"] == "ortamdaki.pem"   # ortam önceliklidir
