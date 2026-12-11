"""upload_csv against fake hosts that answer like catbox/litterbox."""

import pytest
from aiohttp import web

from bamboobot.bot import stop_message
from bamboobot.upload import configured_hosts, upload_csv


@pytest.fixture
async def hosts():
    seen = []
    state = {"catbox": "ok", "litterbox": "ok"}

    async def handler(request):
        host = request.match_info["host"]
        form = await request.post()
        f = form["fileToUpload"]
        seen.append((host, form["reqtype"], form.get("time"), f.filename, f.file.read()))
        if state[host] == "down":
            return web.Response(status=503, text="Service Unavailable")
        return web.Response(text=f"https://files.{host}.test/abc.csv\n")

    app = web.Application()
    app.router.add_post("/{host}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    urls = {h: f"http://127.0.0.1:{port}/{h}" for h in ("catbox", "litterbox")}
    yield urls, seen, state
    await runner.cleanup()


async def test_uploads_to_catbox(hosts):
    urls, seen, _ = hosts
    got = await upload_csv(b"a,b\n1,2\n", "m.csv", ["catbox", "litterbox"], urls)
    assert got == ("catbox", "https://files.catbox.test/abc.csv")
    assert seen == [("catbox", "fileupload", None, "m.csv", b"a,b\n1,2\n")]


async def test_falls_back_to_litterbox(hosts):
    urls, seen, state = hosts
    state["catbox"] = "down"
    got = await upload_csv(b"x", "m.csv", ["catbox", "litterbox"], urls)
    assert got == ("litterbox", "https://files.litterbox.test/abc.csv")
    assert seen[1][2] == "72h"


async def test_all_down_returns_none(hosts):
    urls, _, state = hosts
    state.update(catbox="down", litterbox="down")
    assert await upload_csv(b"x", "m.csv", ["catbox", "litterbox"], urls) is None


async def test_unreachable_host_returns_none():
    assert await upload_csv(b"x", "m.csv", ["catbox"], {"catbox": "http://127.0.0.1:1/"}, timeout=2) is None


def test_configured_hosts(monkeypatch):
    monkeypatch.delenv("UPLOAD_HOSTS", raising=False)
    assert configured_hosts() == ["catbox", "litterbox"]
    monkeypatch.setenv("UPLOAD_HOSTS", "off")
    assert configured_hosts() == []
    monkeypatch.setenv("UPLOAD_HOSTS", "litterbox, bogus")
    assert configured_hosts() == ["litterbox"]


def test_stop_message():
    msg = stop_message(3, 12, ("catbox", "https://files.catbox.moe/abc.csv"))
    assert "https://files.catbox.moe/abc.csv" in msg and '=IMPORTDATA("https://files.catbox.moe/abc.csv")' in msg
    assert "72h" in stop_message(1, 1, ("litterbox", "https://litter.catbox.moe/x.csv"))
    assert "File > Import" in stop_message(1, 1, None)
