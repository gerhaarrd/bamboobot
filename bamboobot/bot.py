"""Discord bot: /track commands for refereeing Rhythia matches."""

from __future__ import annotations

import asyncio
import io
import logging
import os
from datetime import datetime, timezone

import aiohttp
import discord
from discord import app_commands
from discord.ext import tasks

from .match import (
    TEAM_COLORS,
    TEAM_EMOJI,
    Match,
    MatchError,
    MatchStore,
    GuildSettings,
    Player,
    Round,
    format_mods,
    parse_roster,
)
from .rhythia import PLAYER_URL, RhythiaClient, RhythiaError, parse_map_id
from .upload import upload_csv

log = logging.getLogger("bamboobot")

POLL_SECONDS = int(os.environ.get("POLL_SECONDS", "20"))
DATA_DIR = os.environ.get("DATA_DIR", "data")
REF_ROLE = os.environ.get("REF_ROLE", "").strip().lower()  # optional role name


# --------------------------------------------------------------------------- #
# Rendering
# --------------------------------------------------------------------------- #

def attempt_line(r: Round, p: Player) -> str:
    attempts = r.attempts_of(p.id)
    a = r.pick(p.id)
    if not a:
        return f"**{p.name}** · _no score yet_"
    idx = attempts.index(a) + 1
    acc = "?" if a.accuracy is None else f"{a.accuracy:.2f}%"
    parts = [
        f"**{p.name}** · {acc}",
        f"{a.misses}x miss",
        f"{a.speed:g}x" if a.speed else "",
        "spin" if a.spin else "",
        format_mods(a.mods),
        f"{a.rp:g} RP" if a.rp is not None else "",
    ]
    tag = " (ref)" if str(p.id) in r.overrides else ""
    parts.append(f"attempt {idx}/{len(attempts)}{tag}")
    return " · ".join(x for x in parts if x)


def round_embed(m: Match, r: Round) -> discord.Embed:
    status = "🟢 open" if r.is_open else "🔒 closed"
    e = discord.Embed(
        title=f"Round {r.number}: {r.map_title}",
        url=f"https://www.rhythia.com/maps/{r.map_id}",
        description=f"{status} · {r.note_count} notes · map `{r.map_id}`",
        color=0x2ECC71 if r.is_open else 0x95A5A6,
    )
    for team, players in m.teams().items():
        e.add_field(
            name=f"{TEAM_EMOJI.get(team, '')} {team.title()}",
            value="\n".join(attempt_line(r, p) for p in players)[:1024],
            inline=False,
        )
    if r.is_open:
        e.set_footer(text=f"Updates every {POLL_SECONDS}s. Picked: each player's most recent score.")
    else:
        e.set_footer(text="Use /track swap to change the picked score.")
    return e


def roster_embed(m: Match) -> discord.Embed:
    e = discord.Embed(title="Match started", color=0x5865F2)
    for team, players in m.teams().items():
        e.add_field(
            name=f"{TEAM_EMOJI.get(team, '')} {team.title()}",
            value="\n".join(f"[{p.name}]({PLAYER_URL.format(id=p.id)}) (`{p.id}`)" for p in players),
            inline=True,
        )
    e.set_footer(text="Next step: /track next <map>")
    return e


# --------------------------------------------------------------------------- #
# Bot
# --------------------------------------------------------------------------- #

class Bamboobot(discord.Client):
    def __init__(self) -> None:
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)
        self.api = RhythiaClient()
        self.store = MatchStore(DATA_DIR)
        self.settings = GuildSettings(DATA_DIR)
        self.locks: dict[int, asyncio.Lock] = {}
        self.tree.add_command(TrackGroup(self))

        @self.tree.command(name="help", description="Lists the bot's commands")
        async def help_cmd(itx: discord.Interaction) -> None:
            await itx.response.send_message(embed=help_embed(), ephemeral=True)

    def lock(self, channel_id: int) -> asyncio.Lock:
        return self.locks.setdefault(channel_id, asyncio.Lock())

    async def setup_hook(self) -> None:
        guild_id = os.environ.get("GUILD_ID")
        if guild_id:
            guild = discord.Object(id=int(guild_id))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
        self.poller.start()

    async def close(self) -> None:
        await self.api.close()
        await super().close()

    # ---- score fetching ----
    async def fetch_round(self, m: Match, r: Round) -> int:
        """Pull new scores for every player. Returns how many attempts were added."""
        sem = asyncio.Semaphore(4)

        async def one(p: Player) -> int:
            async with sem:
                try:
                    scores = await self.api.get_recent_scores(p.id)
                except (RhythiaError, aiohttp.ClientError, OSError, asyncio.TimeoutError) as exc:
                    log.warning("scores of %s failed: %s", p.id, exc)
                    return 0
            return len(r.add_scores(p.id, scores))

        added = sum(await asyncio.gather(*(one(p) for p in m.players)))
        if added:
            self.store.save(m)
        return added

    async def show_round(self, m: Match, r: Round) -> bool:
        """Edit the round's message, or post a new one if it is gone.

        Returns False if Discord refused. It never raises for that: slash command
        replies work even in channels the bot can't access, but this does not, and
        the scores are already saved by the time it runs.
        """
        channel = self.get_channel(m.channel_id) or self.get_partial_messageable(m.channel_id)
        embed = round_embed(m, r)
        try:
            if r.message_id:
                try:
                    await channel.get_partial_message(r.message_id).edit(embed=embed)
                    return True
                except discord.NotFound:
                    pass
            msg = await channel.send(embed=embed)
        except discord.HTTPException as exc:
            log.warning("could not update round %s in channel %s: %s", r.number, m.channel_id, exc)
            return False
        r.message_id = msg.id
        self.store.save(m)
        return True

    @tasks.loop(seconds=POLL_SECONDS)
    async def poller(self) -> None:
        for m in list(self.store.matches.values()):
            r = m.current_round
            if not r:
                continue
            try:
                async with self.lock(m.channel_id):
                    if m.current_round is not r:
                        continue
                    if await self.fetch_round(m, r):
                        await self.show_round(m, r)
            except Exception:  # an escaped error would stop the loop for every match
                log.exception("polling channel %s failed", m.channel_id)

    @poller.before_loop
    async def _wait_ready(self) -> None:
        await self.wait_until_ready()


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

HELP_COMMANDS = [
    ("/track start players: red: 147 5, blue: 158090 7446",
     "Starts the match with 1 to 12 players (Rhythia IDs or links) split into color teams. "
     "Without colors, alternates red and blue. Whoever runs it becomes the ref."),
    ("/track next map: 4469", "Opens the round on a map (ID or link). Only scores set after this count; "
     "the round message updates itself."),
    ("/track close", "Does a final fetch, locks the round and shows the picked scores."),
    ("/track swap player: tony attempt: 2", "Changes the picked score. Without `attempt` it reverts to the most recent; "
     "use `round: 3` for an older round."),
    ("/track attempts player: tony", "Lists the player's attempts in the round (👉 = picked)."),
    ("/track refresh", "Fetches scores now, without waiting for the interval."),
    ("/track status", "Shows the teams and the current round (only you see it)."),
    ("/track setrole role: @Refs", "Sets the role that can use the ref commands (needs Manage Server). Empty clears it."),
    ("/track stop", "Ends the match, uploads the CSV and replies with a link (plus the file) for Google Sheets."),
    ("/help", "Shows this help."),
]


def help_embed() -> discord.Embed:
    e = discord.Embed(
        title="Bamboobot — commands",
        description="Tracks Rhythia matches: the ref picks the map for each round, the bot grabs each "
        "player's most recent score and, at the end, generates a CSV.",
        color=0x2ECC71,
    )
    for cmd, desc in HELP_COMMANDS:
        e.add_field(name=f"`{cmd}`", value=desc, inline=False)
    e.add_field(
        name="Who is the ref",
        value="Whoever ran `/track start`, anyone with \"Manage Server\", or the role set with `/track setrole` (or `REF_ROLE`).",
        inline=False,
    )
    e.add_field(
        name="Good to know",
        value="• Fails and quits don't show up (the API only returns passed plays).\n"
        "• NoFail that reaches the end counts as a pass.\n"
        "• Accuracy = (notes - misses) / notes.\n"
        "• All attempts are kept.",
        inline=False,
    )
    return e


CANT_UPDATE = (
    "⚠️ I couldn't update the round message. Check that I have View Channel, Send Messages "
    "and Embed Links in this channel."
)


def stop_message(rounds: int, attempts: int, uploaded: tuple[str, str] | None) -> str:
    head = f"Match ended: {rounds} round(s), {attempts} attempt(s)."
    if not uploaded:
        return f"{head}\nImport the attached CSV in Google Sheets via File > Import."
    host, link = uploaded
    expiry = " (expires in 72h)" if host == "litterbox" else ""
    return (
        f"{head}\n"
        f"CSV link{expiry}:\n```\n{link}\n```\n"
        f"Or paste this in a Google Sheets cell:\n```\n=IMPORTDATA(\"{link}\")\n```\n"
        "The CSV is also attached below."
    )


class TrackGroup(app_commands.Group):
    def __init__(self, bot: Bamboobot) -> None:
        super().__init__(name="track", description="Rhythia match tracking")
        self.bot = bot

    # ---- helpers ----
    def match_or_fail(self, itx: discord.Interaction) -> Match:
        m = self.bot.store.get(itx.channel_id)
        if not m:
            raise MatchError("there is no match in this channel. Use `/track start`.")
        return m

    def check_ref(self, itx: discord.Interaction, m: Match) -> None:
        if itx.user.id == m.ref_id:
            return
        member = itx.user if isinstance(itx.user, discord.Member) else None
        if member and member.guild_permissions.manage_guild:
            return
        if member:
            role_id = self.bot.settings.ref_role_id(member.guild.id)
            if role_id and any(role.id == role_id for role in member.roles):
                return
            if REF_ROLE and any(role.name.lower() == REF_ROLE for role in member.roles):
                return
        raise MatchError("only this match's ref can do that.")

    async def on_error(self, itx: discord.Interaction, error: app_commands.AppCommandError) -> None:
        err = getattr(error, "original", error)
        if isinstance(err, (MatchError, RhythiaError, ValueError)):
            text = f"⚠️ {err}"
        else:
            log.exception("command failed", exc_info=err)
            text = "⚠️ Something went wrong. Check the bot logs."
        if itx.response.is_done():
            await itx.followup.send(text, ephemeral=True)
        else:
            await itx.response.send_message(text, ephemeral=True)

    # ---- /track start ----
    @app_commands.command(name="start", description="Starts a match with 1 to 12 players")
    @app_commands.describe(players="E.g.: red: 147 5, blue: 158090 7446  (or just IDs: alternates red/blue)")
    async def start(self, itx: discord.Interaction, players: str) -> None:
        if self.bot.store.get(itx.channel_id):
            raise MatchError("there is already a match in this channel. End it with `/track stop`.")
        roster = parse_roster(players)
        await itx.response.defer(thinking=True)

        async def name_of(pid: int) -> str:
            try:
                return await self.bot.api.get_username(pid) or str(pid)
            except RhythiaError:
                raise MatchError(f"player {pid} not found on Rhythia")

        names = await asyncio.gather(*(name_of(pid) for pid, _ in roster))
        m = Match(
            channel_id=itx.channel_id,
            guild_id=itx.guild_id,
            ref_id=itx.user.id,
            players=[Player(pid, name, team) for (pid, team), name in zip(roster, names)],
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        self.bot.store.save(m)
        await itx.followup.send(f"Ref: {itx.user.mention}", embed=roster_embed(m))

    # ---- /track next ----
    @app_commands.command(name="next", description="Opens the next round on a map")
    @app_commands.describe(map="Map ID or rhythia.com/maps/... link")
    async def next(self, itx: discord.Interaction, map: str) -> None:
        m = self.match_or_fail(itx)
        self.check_ref(itx, m)
        if m.current_round:
            raise MatchError(f"round {m.current_round.number} is still open. Use `/track close` first.")
        await itx.response.defer(thinking=True)
        beatmap = await self.bot.api.get_beatmap(parse_map_id(map))
        async with self.bot.lock(m.channel_id):
            r = m.open_round(beatmap)
            self.bot.store.save(m)
        msg = await itx.followup.send(embed=round_embed(m, r), wait=True)
        r.message_id = msg.id
        self.bot.store.save(m)

    # ---- /track close ----
    @app_commands.command(name="close", description="Closes the current round and shows the picked scores")
    async def close(self, itx: discord.Interaction) -> None:
        m = self.match_or_fail(itx)
        self.check_ref(itx, m)
        if not m.current_round:
            raise MatchError("there is no open round")
        await itx.response.defer(thinking=True)
        async with self.bot.lock(m.channel_id):
            r = m.current_round
            await self.bot.fetch_round(m, r)  # last look before closing
            m.close_round()
            self.bot.store.save(m)
        shown = await self.bot.show_round(m, r)
        missing = [p.name for p in m.players if not r.pick(p.id)]
        note = f"\nNo score: {', '.join(missing)}" if missing else ""
        await itx.followup.send(embed=round_embed(m, r), content=f"Round {r.number} closed.{note}")
        if not shown:
            await itx.followup.send(CANT_UPDATE, ephemeral=True)

    # ---- /track swap ----
    @app_commands.command(name="swap", description="Changes a player's picked score")
    @app_commands.describe(
        player="Player name or ID",
        attempt="Attempt number (see /track attempts). Empty = back to the most recent",
        round="Round number (default: the latest)",
    )
    async def swap(self, itx: discord.Interaction, player: str, attempt: int | None = None,
                   round: int | None = None) -> None:
        m = self.match_or_fail(itx)
        self.check_ref(itx, m)
        r = m.get_round(round)
        p = m.player(player)
        r.swap(p.id, attempt)
        self.bot.store.save(m)
        await itx.response.send_message(f"Round {r.number}: {attempt_line(r, p)}")
        if not await self.bot.show_round(m, r):
            await itx.followup.send(CANT_UPDATE, ephemeral=True)

    # ---- /track attempts ----
    @app_commands.command(name="attempts", description="Lists all of a player's attempts in the round")
    @app_commands.describe(player="Player name or ID", round="Round number (default: the latest)")
    async def attempts(self, itx: discord.Interaction, player: str, round: int | None = None) -> None:
        m = self.match_or_fail(itx)
        r = m.get_round(round)
        p = m.player(player)
        picked = r.pick(p.id)
        lines = []
        for i, a in enumerate(r.attempts_of(p.id), 1):
            mark = "👉 " if picked and a.score_id == picked.score_id else ""
            acc = "?" if a.accuracy is None else f"{a.accuracy:.2f}%"
            speed = f"{a.speed:g}x" if a.speed else "?x"
            rp = f"{a.rp:g} RP" if a.rp is not None else "? RP"
            lines.append(
                f"{mark}**#{i}** · {acc} · {a.misses}x miss · {speed} · "
                f"{format_mods(a.mods)} · {rp} · <t:{int(a.time.timestamp())}:T>"
            )
        body = "\n".join(lines) or "_no attempts yet_"
        await itx.response.send_message(f"**{p.name}**, round {r.number} ({r.map_title}):\n{body}"[:2000])

    # ---- /track refresh ----
    @app_commands.command(name="refresh", description="Fetches scores now, without waiting")
    async def refresh(self, itx: discord.Interaction) -> None:
        m = self.match_or_fail(itx)
        r = m.current_round
        if not r:
            raise MatchError("there is no open round")
        await itx.response.defer(thinking=True, ephemeral=True)
        async with self.bot.lock(m.channel_id):
            added = await self.bot.fetch_round(m, r)
        text = f"{added} new attempt(s)."
        if await self.bot.show_round(m, r):
            await itx.followup.send(text, ephemeral=True)
        else:  # the reply still works, so show the scores there
            await itx.followup.send(f"{text}\n{CANT_UPDATE}", embed=round_embed(m, r), ephemeral=True)

    # ---- /track status ----
    @app_commands.command(name="status", description="Shows the teams and the current round")
    async def status(self, itx: discord.Interaction) -> None:
        m = self.match_or_fail(itx)
        embeds = [roster_embed(m)]
        if m.rounds:
            embeds.append(round_embed(m, m.rounds[-1]))
        await itx.response.send_message(embeds=embeds, ephemeral=True)

    # ---- /track setrole ----
    @app_commands.command(name="setrole", description="Sets the role that can act as ref (empty = clear)")
    @app_commands.describe(role="Role that can use the ref commands. Leave empty to clear it")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def setrole(self, itx: discord.Interaction, role: discord.Role | None = None) -> None:
        if not itx.user.guild_permissions.manage_guild:
            raise MatchError("you need the \"Manage Server\" permission to do that.")
        self.bot.settings.set_ref_role(itx.guild_id, role.id if role else None)
        text = f"Ref role set to {role.mention}." if role else "Ref role cleared."
        await itx.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    # ---- /track help ----
    @app_commands.command(name="help", description="Lists the bot's commands")
    async def help(self, itx: discord.Interaction) -> None:
        await itx.response.send_message(embed=help_embed(), ephemeral=True)

    # ---- /track stop ----
    @app_commands.command(name="stop", description="Ends the match and sends the CSV")
    async def stop(self, itx: discord.Interaction) -> None:
        m = self.match_or_fail(itx)
        self.check_ref(itx, m)
        await itx.response.defer(thinking=True)
        async with self.bot.lock(m.channel_id):
            r = m.current_round
            if r:
                await self.bot.fetch_round(m, r)
                m.close_round()
                await self.bot.show_round(m, r)
            m.stopped_at = datetime.now(timezone.utc).isoformat()
            data = m.to_csv().encode("utf-8")
            self.bot.store.finish(m)
        name = f"bamboobot-{datetime.now(timezone.utc):%Y-%m-%d-%H%M}.csv"
        total = sum(len(v) for r in m.rounds for v in r.attempts.values())
        uploaded = await upload_csv(data, name)
        await itx.followup.send(
            stop_message(len(m.rounds), total, uploaded),
            file=discord.File(io.BytesIO(data), filename=name),
        )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Set DISCORD_TOKEN (see .env.example)")
    Bamboobot().run(token, log_handler=None)


if __name__ == "__main__":
    main()
