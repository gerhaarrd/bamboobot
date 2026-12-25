"""The commands must keep working when Discord refuses to edit the round message."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from bamboobot import bot as bot_module
from bamboobot.bot import CANT_UPDATE, Bamboobot
from tests.test_match import BEATMAP, OPEN, make_match, score

pytestmark = pytest.mark.asyncio


def http_error(cls, status, code, text):
    return cls(SimpleNamespace(status=status, reason=text), {"code": code, "message": text})


FORBIDDEN = http_error(discord.Forbidden, 403, 50001, "Missing Access")
NOT_FOUND = http_error(discord.NotFound, 404, 10008, "Unknown Message")


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(bot_module, "DATA_DIR", str(tmp_path))
    bot = Bamboobot()
    m = make_match()
    r = m.open_round(BEATMAP, now=OPEN)
    r.message_id = 10
    bot.store.save(m)
    bot.api.get_recent_scores = AsyncMock(side_effect=lambda pid: [score(pid, pid, 1)])

    message = MagicMock(edit=AsyncMock())
    channel = MagicMock(send=AsyncMock(return_value=SimpleNamespace(id=11)))
    channel.get_partial_message.return_value = message
    bot.get_channel = lambda _id: channel

    itx = MagicMock(channel_id=m.channel_id)
    itx.user.id = m.ref_id
    itx.response.defer = AsyncMock()
    itx.response.send_message = AsyncMock()
    itx.followup.send = AsyncMock()
    return SimpleNamespace(bot=bot, m=m, r=r, message=message, channel=channel, itx=itx)


async def run(s, name, **kwargs):
    group = s.bot.tree.get_command("track")
    await group.get_command(name).callback(group, s.itx, **kwargs)


async def test_refresh_edits_the_round_message(setup):
    await run(setup, "refresh")
    setup.message.edit.assert_awaited_once()
    setup.itx.followup.send.assert_awaited_once_with("2 new attempt(s).", ephemeral=True)


async def test_refresh_without_channel_access_shows_scores_in_the_reply(setup):
    setup.message.edit.side_effect = setup.channel.send.side_effect = FORBIDDEN
    await run(setup, "refresh")
    call = setup.itx.followup.send.await_args
    assert "2 new attempt(s)." in call.args[0] and CANT_UPDATE in call.args[0]
    assert "98.62%" in call.kwargs["embed"].fields[0].value


async def test_close_without_channel_access_still_replies(setup):
    setup.message.edit.side_effect = setup.channel.send.side_effect = FORBIDDEN
    await run(setup, "close")
    first, second = setup.itx.followup.send.await_args_list
    assert first.kwargs["content"] == "Round 1 closed."
    assert second.args[0] == CANT_UPDATE
    assert not setup.r.is_open


async def test_swap_without_channel_access_still_replies(setup):
    setup.message.edit.side_effect = setup.channel.send.side_effect = FORBIDDEN
    await setup.bot.fetch_round(setup.m, setup.r)
    await run(setup, "swap", player="tony", attempt=1)
    setup.itx.response.send_message.assert_awaited_once()
    setup.itx.followup.send.assert_awaited_once_with(CANT_UPDATE, ephemeral=True)


async def test_deleted_round_message_is_posted_again(setup):
    setup.message.edit.side_effect = NOT_FOUND
    assert await setup.bot.show_round(setup.m, setup.r)
    assert setup.r.message_id == 11


async def test_uncached_channel_is_still_updated(setup):
    setup.bot.get_channel = lambda _id: None
    setup.bot.get_partial_messageable = lambda _id: setup.channel
    assert await setup.bot.show_round(setup.m, setup.r)
    setup.message.edit.assert_awaited_once()


async def test_poller_survives_errors(setup):
    setup.message.edit.side_effect = RuntimeError("boom")
    await setup.bot.poller.coro(setup.bot)
