from datetime import date

from nbafa import snapshots
from nbafa.models import RosterBatch, RosterEntry


def batch(d, teams, fp=None):
    entries = tuple(RosterEntry(team, name, nba) for team, players in teams.items() for name, nba in players)
    return RosterBatch("sertfantazi", d, entries, origin="test", fingerprint=fp)


DAY1 = {
    "Kaan": [("Stephen Curry", "GSW"), ("Luka Doncic", "DAL"), ("Fred VanVleet", "HOU")],
    "Rakip": [("Jalen Brunson", "NYK"), ("Jarrett Allen", "CLE")],
}
DAY2 = {
    # Kaan VanVleet'i bıraktı, Wembanyama'yı aldı; Allen takasla Kaan'a geçti, Luka rakibe.
    "Kaan": [("Stephen Curry", "GSW"), ("Victor Wembanyama", "SAS"), ("Jarrett Allen", "CLE")],
    "Rakip": [("Jalen Brunson", "NYK"), ("Luka Dončić", "DAL")],
}


def test_snapshots_are_kept_per_day(seeded):
    snapshots.store_roster_batch(seeded, batch(date(2026, 12, 9), DAY1), source="t", imported_at="x")
    snapshots.store_roster_batch(seeded, batch(date(2026, 12, 10), DAY2), source="t", imported_at="x")
    assert snapshots.snapshot_dates(seeded, "sertfantazi") == ["2026-12-09", "2026-12-10"]
    # aynı gün yeniden içe aktarma yalnızca o günü yeniler, önceki gün durur
    snapshots.store_roster_batch(seeded, batch(date(2026, 12, 10), DAY2), source="t", imported_at="y")
    counts = dict(seeded.execute(
        "SELECT snapshot_date, COUNT(*) FROM roster_snapshots GROUP BY snapshot_date").fetchall())
    assert counts == {"2026-12-09": 5, "2026-12-10": 5}


def test_same_file_not_imported_twice(seeded):
    b = batch(date(2026, 12, 9), DAY1, fp="abc")
    assert not snapshots.store_roster_batch(seeded, b, source="t", imported_at="x").skipped
    assert snapshots.store_roster_batch(seeded, b, source="t", imported_at="x").skipped


def test_diff_adds_drops_and_transfers(seeded):
    snapshots.store_roster_batch(seeded, batch(date(2026, 12, 9), DAY1), source="t", imported_at="x")
    snapshots.store_roster_batch(seeded, batch(date(2026, 12, 10), DAY2), source="t", imported_at="x")
    diff = snapshots.latest_diff(seeded, "sertfantazi")
    teams = diff.by_team()
    kaan_add = {m.player_name: m.other_team for m in teams["kaan"]["add"]}
    kaan_drop = {m.player_name: m.other_team for m in teams["kaan"]["drop"]}
    assert kaan_add == {"Victor Wembanyama": None, "Jarrett Allen": "rakip"}
    assert kaan_drop == {"Fred VanVleet": None, "Luka Doncic": "rakip"}
    # aksanlı/aksansız yazım aynı oyuncu (NBA kimliği üzerinden) sayılır
    assert {m.player_name for m in teams["rakip"]["add"]} == {"Luka Dončić"}
    assert {m.player_name for m in teams["rakip"]["drop"]} == {"Jarrett Allen"}

    assert snapshots.store_diff(seeded, diff) == 6
    assert snapshots.store_diff(seeded, diff) == 6  # tekrar yazmak çoğaltmaz
    assert seeded.execute("SELECT COUNT(*) FROM roster_moves").fetchone()[0] == 6


def test_latest_diff_needs_two_days(seeded):
    snapshots.store_roster_batch(seeded, batch(date(2026, 12, 9), DAY1), source="t", imported_at="x")
    assert snapshots.latest_diff(seeded, "sertfantazi") is None
