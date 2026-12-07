"""RhythiaClient against a fake server that answers like the live API."""

import pytest
from aiohttp import web

from bamboobot.rhythia import RhythiaClient, RhythiaError

BEATMAP_PAGE = {
    "scores": [{"id": 1, "songId": "ss_archive_captain_lou_albano_-_do_the_mario", "userId": 1858}],
    "beatmap": {
        "id": 4469, "title": "Captain Lou Albano - Do the Mario", "noteCount": 147,
        "starRating": 1.91, "mapHash": "9c7d49",
    },
}
USER_SCORES = {
    "lastDay": [{"id": 10, "spin": False}, {"id": 11, "spin": False}],
    "spinRecent": [{"id": 12, "spin": True}],
    "vrRecent": [],
    "top": [{"id": 99}],
}


@pytest.fixture
async def client():
    seen = []

    async def handler(request):
        name = request.match_info["name"]
        body = await request.json()
        seen.append((name, body))
        if name == "getBeatmapPage":
            return web.json_response(BEATMAP_PAGE if body["id"] == 4469 else {})
        if name == "getUserScores":
            return web.json_response(USER_SCORES)
        if name == "getProfile":
            return web.json_response({"user": {"id": body["id"], "username": "tony"}})
        return web.json_response({"error": "nope"}, status=400)

    app = web.Application()
    app.router.add_post("/api/{name}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    c = RhythiaClient(f"http://127.0.0.1:{port}/api")
    c.seen = seen
    yield c
    await c.close()
    await runner.cleanup()


async def test_beatmap_collects_legacy_hashes(client):
    bm = await client.get_beatmap(4469)
    assert bm.title.startswith("Captain") and bm.note_count == 147
    assert bm.hashes == {"9c7d49", "ss_archive_captain_lou_albano_-_do_the_mario"}
    assert client.seen[0] == ("getBeatmapPage", {"id": 4469, "limit": 50, "session": ""})


async def test_missing_beatmap(client):
    with pytest.raises(RhythiaError):
        await client.get_beatmap(1)


async def test_recent_scores_merge_normal_and_spin(client):
    scores = await client.get_recent_scores(5)
    assert sorted(s["id"] for s in scores) == [10, 11, 12]


async def test_username_and_errors(client):
    assert await client.get_username(5) == "tony"
    with pytest.raises(RhythiaError):
        await client.call("nope")
