import asyncio
import json
from dataclasses import replace
from datetime import date

import pytest

from nbafa import analysis, injuries, zscores
from nbafa.models import RosterBatch, RosterEntry
from nbafa.snapshots import store_roster_batch
from nbafa.sources import EspnInjurySource

from .conftest import espn_payload

TODAY = date(2026, 12, 15)
ROSTERS = {
    "Kaan": [("Stephen Curry", "GSW", "PG,SG", "IL"), ("Fred VanVleet", "HOU", "PG", "PG"),
             ("Jarrett Allen", "CLE", "C", "C"), ("Jaren Jackson Jr.", "MEM", "PF,C", "IL"),
             ("Devin Booker", "PHX", "PG,SG", "SG")],
    "Rakip": [("Nikola Jokic", "DEN", "C", "C"), ("Jalen Brunson", "NYK", "PG", "PG"),
              ("Anthony Edwards", "MIN", "SG,SF", "SF")],
    "Ucuncu": [("Luka Doncic", "DAL", "PG,SG", "PG"), ("Paolo Banchero", "ORL", "PF", "PF")],
}


@pytest.fixture
def env(full, settings):
    settings.leagues = [replace(settings.leagues[0], my_team="Kaan"), settings.leagues[1]]
    entries = tuple(RosterEntry(t, n, nba, pos, slot)
                    for t, ps in ROSTERS.items() for n, nba, pos, slot in ps)
    store_roster_batch(full, RosterBatch("sertfantazi", TODAY, entries, "t"), source="t", imported_at="x")
    injuries.store_reports(full, EspnInjurySource(fetcher=lambda u, t: espn_payload()).fetch_injuries(), TODAY)
    zscores.compute_and_store(full, "2026-12-10")
    return full, settings


def test_team_analysis_packet(env):
    conn, settings = env
    out = analysis.team_analysis(conn, settings, "sertfantazi", today=TODAY)
    assert out["team"] == "Kaan" and out["n_teams"] == 3
    assert [c["cat"] for c in out["categories"]] == ["PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%", "FT%", "TO"]
    assert len(out["weakest"]) == 3 and len(out["players"]) == 5
    curry = next(p for p in out["players"] if p["name"] == "Stephen Curry")
    assert curry["injury"]["return_date"] == "2026-12-28" and curry["slot"] == "IL"
    assert curry["schedule"]["expected_this_week"] == 0
    assert curry["season_per_game"]["PTS"] == pytest.approx(27.5, abs=0.1)
    assert set(curry["z"]) == {"PTS", "REB", "AST", "STL", "BLK", "3PM", "FG%", "FT%", "TO"}
    jjj = out["long_term_injury_scenarios"]
    assert jjj and jjj[0]["player"] == "Jaren Jackson Jr." and jjj[0]["difference"] >= 0
    json.dumps(out)   # JSON'a çevrilebilmeli


def test_matchup_requires_opponent_then_works(env):
    conn, settings = env
    out = analysis.matchup_analysis(conn, settings, "sertfantazi", today=TODAY)
    assert out["opponent_known"] is False and "set_opponent" in out["how_to"]
    saved = analysis.set_opponent(conn, settings, "sertfantazi", "rakip")
    assert saved["opponent"] == "Rakip"
    out = analysis.matchup_analysis(conn, settings, "sertfantazi", today=TODAY)
    assert out["opponent_known"] and out["opponent"] == "Rakip"
    assert len(out["categories"]) == 9 and 0 <= out["matchup_win_prob"] <= 1
    assert {c["outlook"] for c in out["categories"]} <= {"güçlü önde", "önde", "başa baş", "geride", "güçlü geride"}


def test_add_drop_and_free_agents(env):
    conn, settings = env
    out = analysis.add_drop(conn, settings, "sertfantazi", horizon="ros", today=TODAY)
    assert out["suggestions"] and out["suggestions"][0]["delta"] > 0
    s = out["suggestions"][0]
    assert {"add", "drop", "category_changes", "warnings"} <= set(s)
    week = analysis.add_drop(conn, settings, "sertfantazi", horizon="week_rem", punt=["FT"], today=TODAY)
    assert week["punt"] == ["FT%"]
    fa = analysis.free_agents(conn, settings, "sertfantazi", sort_by="blk", today=TODAY)
    assert fa["sorted_by"] == "BLK" and fa["players"][0]["name"] == "Victor Wembanyama"


def test_player_report_and_compare(env):
    conn, settings = env
    rep = analysis.player_report(conn, settings, "luka doncic", today=TODAY)
    assert rep["name"] == "Luka Dončić" and len(rep["last_games"]) == 10
    own = {o["league"]: o for o in rep["ownership"]}
    assert own["sertfantazi"]["owner"] == "Ucuncu" and not own["sertfantazi"]["is_my_team"]
    assert own["Not Chaos"]["owner"].startswith("serbest")
    cmp = analysis.compare_players(conn, settings, ["Jokic", "Wembanyama"], today=TODAY)
    assert [p["name"] for p in cmp["players"]] == ["Nikola Jokić", "Victor Wembanyama"]


def test_injury_note_tool(env):
    conn, settings = env
    out = analysis.set_injury_note(conn, settings, "Jarrett Allen", "out", "2027-01-20", "kırık")
    assert out["saved"]
    team = analysis.team_analysis(conn, settings, "sertfantazi", today=TODAY)
    allen = next(p for p in team["players"] if p["name"] == "Jarrett Allen")
    assert allen["injury"]["source"] == "manual" and allen["injury"]["long_term"]
    assert analysis.set_injury_note(conn, settings, "Jarrett Allen", "clear")["cleared"]


def test_errors_are_friendly(env):
    conn, settings = env
    with pytest.raises(analysis.AnalysisError, match="Bilinmeyen lig"):
        analysis.team_analysis(conn, settings, "yok-boyle-lig")
    with pytest.raises(analysis.AnalysisError, match="my_team"):
        analysis.team_analysis(conn, settings, "not-chaos")
    with pytest.raises(analysis.AnalysisError, match="ufuk"):
        analysis.add_drop(conn, settings, "sertfantazi", horizon="yarın")
    with pytest.raises(analysis.AnalysisError, match="bulunamadı"):
        analysis.player_report(conn, settings, "Zzz Qqq")


def test_overview(env):
    conn, settings = env
    out = analysis.overview(conn, settings)
    assert out["schedule_loaded"] and out["injury_report_date"] == "2026-12-15"
    assert out["leagues"][0]["my_team"] in ("Kaan", None)


def _call(server, name, args):
    res = asyncio.run(server.call_tool(name, args))
    return res.structured_content


def test_mcp_server_tools(env):
    from nbafa.mcp_server import create_server

    conn, settings = env
    conn.commit()
    server = create_server(settings)
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert {"overview", "team_analysis", "matchup", "add_drop", "player_report", "set_injury_note"} <= names
    out = _call(server, "team_analysis", {"league": "sertfantazi"})
    assert out["team"] == "Kaan" and len(out["categories"]) == 9
    err = _call(server, "team_analysis", {"league": "yok"})
    assert "Bilinmeyen lig" in json.dumps(err, ensure_ascii=False)


def test_cli_tool_and_mcp_config(tmp_path, monkeypatch, capsys):
    from nbafa.cli import main

    for k in ("NBAFA_DB", "NBAFA_IMPORTS", "NBAFA_CONFIG"):
        monkeypatch.delenv(k, raising=False)
    (tmp_path / "config.toml").write_text('[[leagues]]\nslug = "bum"\nname = "BUM"\n', encoding="utf-8")
    assert main(["--root", str(tmp_path), "tool", "overview"]) == 0
    assert '"leagues"' in capsys.readouterr().out
    assert main(["--root", str(tmp_path), "tool", "team_analysis", "league=bum"]) == 1
    assert "my_team" in capsys.readouterr().out
    assert main(["--root", str(tmp_path), "tool", "team_analysis", "bozuk"]) == 1
    assert main(["--root", str(tmp_path), "mcp-config"]) == 0
    out = capsys.readouterr().out
    cfg = json.loads(out[out.index("{"):])
    assert cfg["mcpServers"]["nbafa"]["args"][-1] == "nbafa-mcp"
    assert str(tmp_path) in cfg["mcpServers"]["nbafa"]["args"]
