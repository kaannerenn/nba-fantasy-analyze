from datetime import date

import pytest

from nbafa import zscores
from nbafa.models import StatLine
from nbafa.snapshots import store_stats


def line(i, gp=10, fgm=50, fga=100, ftm=40, fta=50, **kw):
    base = dict(nba_id=i, name=f"P{i}", team_abbr="BOS", gp=gp, min=300, fgm=fgm, fga=fga,
                ftm=ftm, fta=fta, fg3m=10, pts=150, reb=50, ast=30, stl=10, blk=5, tov=20)
    base.update(kw)
    return StatLine(**base)


def test_pool_uses_min_games(seeded):
    pool = zscores.load_pool(seeded, "2026-12-10", min_games=5)
    ids = {r["nba_id"] for r in pool}
    assert 1631094 not in ids          # Banchero 4 maç -> havuz dışı
    assert len(ids) == 11


def test_counting_z_sums_to_zero_and_to_is_inverted(seeded):
    res = zscores.compute_zscores(zscores.load_pool(seeded, "2026-12-10"))
    for col in zscores.Z_COLUMNS:
        assert sum(p.z[col] for p in res) == pytest.approx(0, abs=1e-9)
    by_id = {p.nba_id: p for p in res}
    # En çok top kaybı yapan (Luka, 4.0/maç) TO z'si en düşük olmalı
    assert min(res, key=lambda p: p.z["z_to"]).nba_id == 1629029
    assert by_id[1629029].z["z_to"] < 0 < by_id[1628386].z["z_to"]


def test_percentages_are_volume_weighted(conn):
    lines = [
        line(1, fgm=20, fga=20),        # %100 ama maç başı 2 deneme
        line(2, fgm=110, fga=200),      # %55, maç başı 20 deneme
        line(3, fgm=80, fga=200),       # %40, maç başı 20 deneme
        line(4, fgm=45, fga=100),
        line(5, fgm=45, fga=100),
    ]
    store_stats(conn, lines, date(2026, 12, 10), "2026-27", "x")
    z = {p.nba_id: p.z for p in zscores.compute_zscores(zscores.load_pool(conn, "2026-12-10"))}
    assert z[2]["z_fg"] > z[1]["z_fg"]       # hacim, yüzdeden ağır basar
    assert z[3]["z_fg"] < 0
    # aynı yüzde ve hacim -> aynı z
    assert z[4]["z_fg"] == pytest.approx(z[5]["z_fg"])


def test_zero_attempts_and_identical_values(conn):
    lines = [line(i, fta=0, ftm=0) for i in range(1, 6)]
    store_stats(conn, lines, date(2026, 12, 10), "2026-27", "x")
    res = zscores.compute_zscores(zscores.load_pool(conn, "2026-12-10"))
    assert all(p.total == 0 for p in res)


def test_no_position_based_z(seeded):
    # z hesabı pozisyon bilgisi almaz: sonuç yalnızca istatistik satırlarına bağlıdır.
    import inspect

    assert list(inspect.signature(zscores.compute_zscores).parameters) == ["rows"]


def test_store_and_top(seeded):
    assert zscores.compute_and_store(seeded, "2026-12-10") == 11
    top = zscores.top_players(seeded, "2026-12-10", 3)
    assert top[0]["z_total"] >= top[1]["z_total"] >= top[2]["z_total"]
    assert top[0]["full_name"] == "Nikola Jokić"
