from nbafa.matching import PlayerMatcher, add_override, normalize_name, normalize_team, rematch_rosters


def test_normalize_name_accents_and_suffixes():
    assert normalize_name("Luka Dončić") == "luka doncic"
    assert normalize_name("Nikola Jokić") == "nikola jokic"
    assert normalize_name("Jaren Jackson Jr.") == "jaren jackson"
    assert normalize_name("Gary Trent Jr") == "gary trent"
    assert normalize_name("Robert Williams III") == "robert williams"
    assert normalize_name("P.J. Washington") == "pj washington"
    assert normalize_name("D'Angelo Russell") == "dangelo russell"
    assert normalize_name("  Shai   Gilgeous-Alexander ") == "shai gilgeous alexander"
    assert normalize_name("Nicolas Claxton") == normalize_name("Nic Claxton")


def test_normalize_team_yahoo_aliases():
    assert normalize_team("GS") == "GSW"
    assert normalize_team("NY") == "NYK"
    assert normalize_team("Pho") == "PHX"
    assert normalize_team("SA") == "SAS"
    assert normalize_team("Uta") == "UTA"
    assert normalize_team(None) is None


def test_exact_and_accent_match(seeded):
    m = PlayerMatcher(seeded)
    assert m.match("Luka Doncic", "Dal").nba_id == 1629029
    assert m.match("Jaren Jackson Jr.", "Mem").method == "exact"
    assert m.match("Nikola Jokic").nba_id == 203999


def test_same_name_disambiguated_by_team(seeded):
    seeded.execute("INSERT INTO nba_players VALUES (999, 'Stephen Curry', 'stephen curry', 'LAL', 1, 'x')")
    m = PlayerMatcher(seeded)
    assert m.match("Stephen Curry", "GS").nba_id == 201939
    assert m.match("Stephen Curry", "GS").method == "exact+team"
    amb = m.match("Stephen Curry")
    assert amb.nba_id is None and set(amb.candidates) == {201939, 999}


def test_fuzzy_match_with_team(seeded):
    res = PlayerMatcher(seeded).match("Victor Wembenyama", "SA")
    assert res.nba_id == 1641705 and res.method == "fuzzy+team"


def test_unknown_player_is_unmatched(seeded):
    assert PlayerMatcher(seeded).match("Hiç Olmayan Oyuncu", "BOS").nba_id is None


def test_override_wins_and_rematch(seeded):
    seeded.execute(
        """INSERT INTO roster_snapshots VALUES ('2026-12-10','sertfantazi','kaan','Steph C.',
           'steph c','GSW',NULL,NULL,NULL,NULL,NULL,'manual','x')"""
    )
    assert PlayerMatcher(seeded).match("Steph C.", "GS").nba_id is None
    add_override(seeded, "Steph C.", 201939, created_at="x")
    assert PlayerMatcher(seeded).match("Steph C.", "GS").method == "override"
    assert rematch_rosters(seeded) == 1
    row = seeded.execute("SELECT nba_id, match_method FROM roster_snapshots").fetchone()
    assert tuple(row) == (201939, "override")
