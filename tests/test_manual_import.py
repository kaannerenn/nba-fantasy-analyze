from datetime import date

import pytest

from nbafa.config import League
from nbafa.sources import ManualImportSource, SourceError
from nbafa.sources.manual import parse_csv, parse_text

YAHOO_TEXT = """\
## Kaan'ın Takımı
Pos	Players	Opp	Status
PG Stephen Curry GS - PG,SG
SG  Luka Dončić Dal - PG,SG
Player Note
C Jaren Jackson Jr. Mem - PF,C  INJ
BN Fred VanVleet Hou - PG
IL Paolo Banchero Orl - PF  O
Team: Rakip Takım
G Jalen Brunson NY - PG
Util Victor Wembanyama SA - PF,C
"""


def test_parse_text_yahoo_copy():
    entries = parse_text(YAHOO_TEXT)
    assert [e.player_name for e in entries] == [
        "Stephen Curry", "Luka Dončić", "Jaren Jackson Jr.", "Fred VanVleet",
        "Paolo Banchero", "Jalen Brunson", "Victor Wembanyama",
    ]
    curry = entries[0]
    assert (curry.team_name, curry.nba_team, curry.positions, curry.slot) == (
        "Kaan'ın Takımı", "GSW", "PG,SG", "PG")
    jjj = entries[2]
    assert jjj.status == "INJ" and jjj.positions == "PF,C"
    assert entries[4].slot == "IL" and entries[4].status == "O"
    assert entries[5].team_name == "Rakip Takım" and entries[5].nba_team == "NYK"
    assert entries[6].nba_team == "SAS"


def test_parse_text_requires_team_header():
    with pytest.raises(SourceError):
        parse_text("PG Stephen Curry GS - PG,SG\n")


def test_parse_csv_with_turkish_headers_and_semicolon():
    text = "takim;oyuncu;nba_takim;pozisyon\nKaan;Nikola Jokić;Den;C\nKaan;Devin Booker;PHO;SG/SF\n"
    entries = parse_csv(text)
    assert entries[0].player_name == "Nikola Jokić"
    assert entries[1].nba_team == "PHX" and entries[1].positions == "SG,SF"


def test_parse_csv_missing_columns():
    with pytest.raises(SourceError):
        parse_csv("foo,bar\n1,2\n")


def test_source_reads_league_folders_and_dates(tmp_path):
    folder = tmp_path / "sertfantazi"
    folder.mkdir()
    (folder / "2026-12-09.txt").write_text(YAHOO_TEXT, encoding="utf-8")
    (folder / "kadro.csv").write_text("team,player\nKaan,Stephen Curry\n", encoding="utf-8")
    # Windows'ta Not Defteri ile ANSI (cp1254) kaydedilmiş dosya
    (folder / "2026-12-08.csv").write_bytes("team,player\nKaan Takımı,Luka Doncic\n".encode("cp1254"))
    (folder / "bos.txt").write_text("hiç oyuncu yok\n", encoding="utf-8")

    src = ManualImportSource(tmp_path, today=lambda: date(2026, 12, 11))
    batches = src.fetch_rosters([League("sertfantazi", "sertfantazi"), League("bum", "BUM")])
    assert [b.snapshot_date for b in batches] == [date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 11)]
    assert all(b.fingerprint for b in batches)
    assert batches[0].entries[0].team_name == "Kaan Takımı"
    assert len(src.errors) == 1 and "bos.txt" in src.errors[0]


def test_date_formats_in_file_names():
    from nbafa.sources.manual import date_from_name

    assert date_from_name("2026-12-14") == date(2026, 12, 14)
    assert date_from_name("14-12-2026") == date(2026, 12, 14)
    assert date_from_name("kadro_14.12.2026") == date(2026, 12, 14)
    assert date_from_name("1-2-2027") == date(2027, 2, 1)
    assert date_from_name("32-13-2026") is None
    assert date_from_name("kadro") is None
