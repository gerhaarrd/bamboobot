import csv
import io
from datetime import datetime, timedelta, timezone

import pytest

from bamboobot.match import Match, MatchError, MatchStore, Player, format_mods, parse_roster
from bamboobot.rhythia import Beatmap, parse_map_id, parse_player_id, parse_timestamp

OPEN = datetime(2026, 12, 5, 16, 0, tzinfo=timezone.utc)
HASH = "8fd855f576aabf324783acbd6f56559a29af5a6678c675d4348f10917e94bb1b"
BEATMAP = Beatmap(21523, "pamela, yaxzerothree - NASTYGIRL//RUDEBOY", 2108, 5.1, {HASH})


def score(id, user, minutes, misses=29, beatmap_hash=HASH, mods=None, **kw):
    """Shaped like getUserScores.lastDay items from the live API."""
    s = {
        "awarded_sp": 544,
        "beatmapHash": beatmap_hash,
        "created_at": (OPEN + timedelta(minutes=minutes)).isoformat(),
        "id": id,
        "misses": misses,
        "mods": mods or [],
        "passed": True,
        "songId": beatmap_hash,
        "userId": user,
        "beatmapDifficulty": 5,
        "beatmapNotes": 2108,
        "beatmapTitle": "pamela, yaxzerothree - NASTYGIRL//RUDEBOY",
        "speed": 1.350000023841858,
        "spin": False,
    }
    s.update(kw)
    return s


def make_match():
    return Match(
        channel_id=1, guild_id=2, ref_id=3,
        players=[Player(147, "G1ngyyy", "red"), Player(5, "tony", "blue")],
        started_at=OPEN.isoformat(),
    )


# ---- parsing ----

def test_roster_with_colors():
    assert parse_roster("red: 147 5, blue: 158090, 7446") == [
        (147, "red"), (5, "red"), (158090, "blue"), (7446, "blue")
    ]


def test_roster_links():
    roster = parse_roster("red: https://www.rhythia.com/player/147 | blue: 5")
    assert roster == [(147, "red"), (5, "blue")]


def test_single_player_for_quals():
    assert parse_roster("147") == [(147, "red")]
    assert parse_roster("blue: 147") == [(147, "blue")]


def test_roster_without_colors_alternates():
    assert parse_roster("1 2 3 4") == [(1, "red"), (2, "blue"), (3, "red"), (4, "blue")]


@pytest.mark.parametrize("text", ["", " ".join(str(i) for i in range(13)), "red: 1 1", "magenta: 1 2"])
def test_roster_rejects(text):
    with pytest.raises(MatchError):
        parse_roster(text)


def test_eight_teams_of_different_sizes():
    roster = parse_roster(
        "red: 1 2 3, blue: 4, green: 5 6, yellow: 7, purple: 8, orange: 9, pink: 10, cyan: 11 12"
    )
    m = Match(1, 2, 3, [Player(pid, str(pid), team) for pid, team in roster], OPEN.isoformat())
    assert {team: len(players) for team, players in m.teams().items()} == {
        "red": 3, "blue": 1, "green": 2, "yellow": 1, "purple": 1, "orange": 1, "pink": 1, "cyan": 2,
    }


def test_empty_colors_from_a_sheet_are_ignored():
    text = "red: 147, blue: 265282, green: , yellow: , purple: , orange: , pink: , cyan:"
    assert parse_roster(text) == [(147, "red"), (265282, "blue")]


def test_links_without_scheme():
    text = "red: rhythia.com/player/147, blue: <https://www.rhythia.com/player/5?a=1>"
    assert parse_roster(text) == [(147, "red"), (5, "blue")]


@pytest.mark.parametrize("text", [
    "red: 147, blue: #N/A", "red: 147 #REF! 5, blue: 7", "9 red: 1, blue: 2",
    "red: 147 tony, blue: 5", "red: 147.5, blue: 5",
])
def test_unreadable_players_are_never_dropped(text):
    with pytest.raises(MatchError, match="can't read"):
        parse_roster(text)


def test_ids_and_timestamps():
    assert parse_map_id("https://www.rhythia.com/maps/4469") == 4469
    assert parse_map_id("4469") == 4469
    assert parse_player_id("https://rhythia.com/player/147/") == 147
    # leaderboard timestamps come without timezone; they're UTC
    assert parse_timestamp("2025-03-16T19:48:26.97599") == datetime(2025, 3, 16, 19, 48, 26, 975990, tzinfo=timezone.utc)
    assert parse_timestamp("2026-12-05T16:10:26.213767+00:00").minute == 10


def test_format_mods():
    assert format_mods([]) == "NM"
    assert format_mods(["mod_mirror", "mod_hardrock"]) == "mirror+hardrock"


# ---- rounds ----

def test_latest_score_on_map_is_picked_and_all_kept():
    m = make_match()
    r = m.open_round(BEATMAP, now=OPEN)
    new = r.add_scores(147, [
        score(3, 147, 9, misses=10),
        score(1, 147, -5),                                  # before round: ignored
        score(2, 147, 4, misses=40, mods=["mod_nofail"]),
        score(4, 147, 6, beatmap_hash="other", beatmapTitle="Other", beatmapNotes=10),  # other map
    ])
    assert [a.score_id for a in new] == [2, 3]
    assert r.pick(147).score_id == 3
    assert r.pick(147).accuracy == round((2108 - 10) / 2108 * 100, 2)
    assert r.pick(5) is None
    # polling again doesn't duplicate
    assert r.add_scores(147, [score(3, 147, 9)]) == []
    assert len(r.attempts_of(147)) == 2


def test_legacy_map_matches_by_title_and_notes():
    m = make_match()
    r = m.open_round(BEATMAP, now=OPEN)
    new = r.add_scores(5, [score(7, 5, 1, beatmap_hash="legacy - some name")])
    assert len(new) == 1


def test_swap_and_back():
    m = make_match()
    r = m.open_round(BEATMAP, now=OPEN)
    r.add_scores(147, [score(1, 147, 1, misses=1), score(2, 147, 2, misses=50)])
    assert r.pick(147).score_id == 2
    r.swap(147, 1)
    assert r.pick(147).score_id == 1
    # a newer attempt doesn't undo the ref's choice
    r.add_scores(147, [score(3, 147, 3)])
    assert r.pick(147).score_id == 1
    r.swap(147, None)
    assert r.pick(147).score_id == 3
    with pytest.raises(MatchError):
        r.swap(147, 9)


def test_one_round_at_a_time():
    m = make_match()
    m.open_round(BEATMAP, now=OPEN)
    with pytest.raises(MatchError):
        m.open_round(BEATMAP)
    m.close_round()
    assert m.open_round(BEATMAP).number == 2


def test_player_lookup():
    m = make_match()
    assert m.player("147").name == "G1ngyyy"
    assert m.player("TONY").id == 5
    assert m.player("g1ng").id == 147
    with pytest.raises(MatchError):
        m.player("nobody")


# ---- export / persistence ----

def test_csv_has_every_attempt_and_marks_pick():
    m = make_match()
    r = m.open_round(BEATMAP, now=OPEN)
    r.add_scores(147, [score(1, 147, 1, misses=0, mods=["mod_mirror"]), score(2, 147, 2)])
    r.add_scores(5, [score(3, 5, 3, spin=True)])
    r.swap(147, 1)
    rows = list(csv.DictReader(io.StringIO(m.to_csv())))
    assert len(rows) == 3
    first = rows[0]
    assert first["player"] == "G1ngyyy" and first["team"] == "red"
    assert first["accuracy"] == "100.00" and first["mods"] == "mirror"
    assert first["speed"] == "1.35" and first["rp"] == "544"
    assert [row["picked"] for row in rows] == ["TRUE", "FALSE", "TRUE"]
    assert rows[2]["spin"] == "TRUE"
    assert first["timestamp"] == "2026-12-05 16:01:00"


def test_store_roundtrip(tmp_path):
    store = MatchStore(tmp_path)
    m = make_match()
    r = m.open_round(BEATMAP, now=OPEN)
    r.add_scores(147, [score(1, 147, 1)])
    r.swap(147, 1)
    store.save(m)

    again = MatchStore(tmp_path).get(1)
    assert again.current_round.pick(147).score_id == 1
    assert again.to_csv() == m.to_csv()

    store.finish(m)
    assert MatchStore(tmp_path).get(1) is None


def test_guild_settings_roundtrip(tmp_path):
    from bamboobot.match import GuildSettings

    s = GuildSettings(tmp_path)
    assert s.ref_role_id(1) is None
    s.set_ref_role(1, 42)
    assert GuildSettings(tmp_path).ref_role_id(1) == 42
    s.set_ref_role(1, None)
    assert GuildSettings(tmp_path).ref_role_id(1) is None
