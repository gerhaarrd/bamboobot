"""Discord bot: /track commands for refereeing Rhythia matches."""

from __future__ import annotations

import asyncio
import io
import logging
import os
from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import tasks

from .match import (
    TEAM_COLORS,
    TEAM_EMOJI,
    Match,
    MatchError,
    MatchStore,
    Player,
    Round,
    format_mods,
    parse_roster,
)
from .rhythia import PLAYER_URL, RhythiaClient, RhythiaError, parse_map_id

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
        return f"**{p.name}** · _sem score ainda_"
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
    parts.append(f"tentativa {idx}/{len(attempts)}{tag}")
    return " · ".join(x for x in parts if x)


def round_embed(m: Match, r: Round) -> discord.Embed:
    status = "🟢 aberto" if r.is_open else "🔒 fechado"
    e = discord.Embed(
        title=f"Round {r.number}: {r.map_title}",
        url=f"https://www.rhythia.com/maps/{r.map_id}",
        description=f"{status} · {r.note_count} notas · mapa `{r.map_id}`",
        color=0x2ECC71 if r.is_open else 0x95A5A6,
    )
    for team, players in m.teams().items():
        e.add_field(
            name=f"{TEAM_EMOJI.get(team, '')} {team.title()}",
            value="\n".join(attempt_line(r, p) for p in players)[:1024],
            inline=False,
        )
    if r.is_open:
        e.set_footer(text=f"Atualiza a cada {POLL_SECONDS}s. Escolha: score mais recente de cada jogador.")
    else:
        e.set_footer(text="Use /track swap para trocar o score escolhido.")
    return e


def roster_embed(m: Match) -> discord.Embed:
    e = discord.Embed(title="Partida iniciada", color=0x5865F2)
    for team, players in m.teams().items():
        e.add_field(
            name=f"{TEAM_EMOJI.get(team, '')} {team.title()}",
            value="\n".join(f"[{p.name}]({PLAYER_URL.format(id=p.id)}) (`{p.id}`)" for p in players),
            inline=True,
        )
    e.set_footer(text="Próximo passo: /track next <mapa>")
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
        self.locks: dict[int, asyncio.Lock] = {}
        self.tree.add_command(TrackGroup(self))

        @self.tree.command(name="help", description="Lista os comandos do bot")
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
                except (RhythiaError, OSError, asyncio.TimeoutError) as exc:
                    log.warning("scores of %s failed: %s", p.id, exc)
                    return 0
            return len(r.add_scores(p.id, scores))

        added = sum(await asyncio.gather(*(one(p) for p in m.players)))
        if added:
            self.store.save(m)
        return added

    async def show_round(self, m: Match, r: Round) -> None:
        """Edit the round's message, or post a new one if it is gone."""
        channel = self.get_channel(m.channel_id)
        if channel is None:
            return
        embed = round_embed(m, r)
        if r.message_id:
            try:
                msg = channel.get_partial_message(r.message_id)
                await msg.edit(embed=embed)
                return
            except discord.HTTPException:
                pass
        msg = await channel.send(embed=embed)
        r.message_id = msg.id
        self.store.save(m)

    @tasks.loop(seconds=POLL_SECONDS)
    async def poller(self) -> None:
        for m in list(self.store.matches.values()):
            r = m.current_round
            if not r:
                continue
            async with self.lock(m.channel_id):
                if m.current_round is not r:
                    continue
                if await self.fetch_round(m, r):
                    await self.show_round(m, r)

    @poller.before_loop
    async def _wait_ready(self) -> None:
        await self.wait_until_ready()


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

HELP_COMMANDS = [
    ("/track start players: red: 147 5, blue: 158090 7446",
     "Começa a partida com 2 a 12 jogadores (IDs ou links do Rhythia) em times por cor. "
     "Sem cores, alterna red e blue. Quem usa vira o ref."),
    ("/track next map: 4469", "Abre o round com o mapa (ID ou link). Só vale score feito depois disso; "
     "a mensagem do round se atualiza sozinha."),
    ("/track close", "Faz uma última busca, trava o round e mostra os scores escolhidos."),
    ("/track swap player: tony attempt: 2", "Troca o score escolhido. Sem `attempt` volta para o mais recente; "
     "use `round: 3` para um round antigo."),
    ("/track attempts player: tony", "Lista as tentativas do jogador no round (👉 = escolhida)."),
    ("/track refresh", "Busca os scores agora, sem esperar o intervalo."),
    ("/track status", "Mostra os times e o round atual (só você vê)."),
    ("/track stop", "Termina a partida e envia o CSV para importar no Google Sheets."),
    ("/help", "Mostra esta ajuda."),
]


def help_embed() -> discord.Embed:
    e = discord.Embed(
        title="Bamboobot — comandos",
        description="Acompanha partidas de Rhythia: o ref escolhe o mapa de cada round, o bot pega o "
        "score mais recente de cada jogador e, no fim, gera um CSV.",
        color=0x2ECC71,
    )
    for cmd, desc in HELP_COMMANDS:
        e.add_field(name=f"`{cmd}`", value=desc, inline=False)
    e.add_field(
        name="Quem é ref",
        value="Quem deu `/track start`, quem tem \"Gerenciar servidor\" ou o cargo definido em `REF_ROLE`.",
        inline=False,
    )
    e.add_field(
        name="Bom saber",
        value="• Fail e quit não aparecem (a API só devolve plays que passaram).\n"
        "• NoFail que chega ao fim conta como pass.\n"
        "• Acurácia = (notas - misses) / notas.\n"
        "• Todas as tentativas são guardadas.",
        inline=False,
    )
    return e


class TrackGroup(app_commands.Group):
    def __init__(self, bot: Bamboobot) -> None:
        super().__init__(name="track", description="Tracking de partidas de Rhythia")
        self.bot = bot

    # ---- helpers ----
    def match_or_fail(self, itx: discord.Interaction) -> Match:
        m = self.bot.store.get(itx.channel_id)
        if not m:
            raise MatchError("não há partida neste canal. Use `/track start`.")
        return m

    def check_ref(self, itx: discord.Interaction, m: Match) -> None:
        if itx.user.id == m.ref_id:
            return
        member = itx.user if isinstance(itx.user, discord.Member) else None
        if member and member.guild_permissions.manage_guild:
            return
        if member and REF_ROLE and any(role.name.lower() == REF_ROLE for role in member.roles):
            return
        raise MatchError("só o ref desta partida pode fazer isso.")

    async def on_error(self, itx: discord.Interaction, error: app_commands.AppCommandError) -> None:
        err = getattr(error, "original", error)
        if isinstance(err, (MatchError, RhythiaError, ValueError)):
            text = f"⚠️ {err}"
        else:
            log.exception("command failed", exc_info=err)
            text = "⚠️ Algo deu errado. Veja os logs do bot."
        if itx.response.is_done():
            await itx.followup.send(text, ephemeral=True)
        else:
            await itx.response.send_message(text, ephemeral=True)

    # ---- /track start ----
    @app_commands.command(name="start", description="Começa uma partida com 2 a 12 jogadores")
    @app_commands.describe(players="Ex.: red: 147 5, blue: 158090 7446  (ou só IDs: alterna red/blue)")
    async def start(self, itx: discord.Interaction, players: str) -> None:
        if self.bot.store.get(itx.channel_id):
            raise MatchError("já existe uma partida neste canal. Termine com `/track stop`.")
        roster = parse_roster(players)
        await itx.response.defer(thinking=True)

        async def name_of(pid: int) -> str:
            try:
                return await self.bot.api.get_username(pid) or str(pid)
            except RhythiaError:
                raise MatchError(f"jogador {pid} não encontrado no Rhythia")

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
    @app_commands.command(name="next", description="Abre o próximo round num mapa")
    @app_commands.describe(map="ID do mapa ou link rhythia.com/maps/...")
    async def next(self, itx: discord.Interaction, map: str) -> None:
        m = self.match_or_fail(itx)
        self.check_ref(itx, m)
        if m.current_round:
            raise MatchError(f"o round {m.current_round.number} ainda está aberto. Use `/track close` antes.")
        await itx.response.defer(thinking=True)
        beatmap = await self.bot.api.get_beatmap(parse_map_id(map))
        async with self.bot.lock(m.channel_id):
            r = m.open_round(beatmap)
            self.bot.store.save(m)
        msg = await itx.followup.send(embed=round_embed(m, r), wait=True)
        r.message_id = msg.id
        self.bot.store.save(m)

    # ---- /track close ----
    @app_commands.command(name="close", description="Fecha o round atual e mostra os scores escolhidos")
    async def close(self, itx: discord.Interaction) -> None:
        m = self.match_or_fail(itx)
        self.check_ref(itx, m)
        if not m.current_round:
            raise MatchError("não há round aberto")
        await itx.response.defer(thinking=True)
        async with self.bot.lock(m.channel_id):
            r = m.current_round
            await self.bot.fetch_round(m, r)  # last look before closing
            m.close_round()
            self.bot.store.save(m)
        await self.bot.show_round(m, r)
        missing = [p.name for p in m.players if not r.pick(p.id)]
        note = f"\nSem score: {', '.join(missing)}" if missing else ""
        await itx.followup.send(embed=round_embed(m, r), content=f"Round {r.number} fechado.{note}")

    # ---- /track swap ----
    @app_commands.command(name="swap", description="Troca o score escolhido de um jogador")
    @app_commands.describe(
        player="Nome ou ID do jogador",
        attempt="Número da tentativa (veja /track attempts). Vazio = volta para a mais recente",
        round="Número do round (padrão: o último)",
    )
    async def swap(self, itx: discord.Interaction, player: str, attempt: int | None = None,
                   round: int | None = None) -> None:
        m = self.match_or_fail(itx)
        self.check_ref(itx, m)
        async with self.bot.lock(m.channel_id):
            r = m.get_round(round)
            p = m.player(player)
            r.swap(p.id, attempt)
            self.bot.store.save(m)
        await self.bot.show_round(m, r)
        await itx.response.send_message(f"Round {r.number}: {attempt_line(r, p)}")

    # ---- /track attempts ----
    @app_commands.command(name="attempts", description="Lista todas as tentativas de um jogador no round")
    @app_commands.describe(player="Nome ou ID do jogador", round="Número do round (padrão: o último)")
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
        body = "\n".join(lines) or "_nenhuma tentativa ainda_"
        await itx.response.send_message(f"**{p.name}**, round {r.number} ({r.map_title}):\n{body}"[:2000])

    # ---- /track refresh ----
    @app_commands.command(name="refresh", description="Busca scores agora, sem esperar")
    async def refresh(self, itx: discord.Interaction) -> None:
        m = self.match_or_fail(itx)
        r = m.current_round
        if not r:
            raise MatchError("não há round aberto")
        await itx.response.defer(thinking=True, ephemeral=True)
        async with self.bot.lock(m.channel_id):
            added = await self.bot.fetch_round(m, r)
        await self.bot.show_round(m, r)
        await itx.followup.send(f"{added} tentativa(s) nova(s).", ephemeral=True)

    # ---- /track status ----
    @app_commands.command(name="status", description="Mostra os times e o round atual")
    async def status(self, itx: discord.Interaction) -> None:
        m = self.match_or_fail(itx)
        embeds = [roster_embed(m)]
        if m.rounds:
            embeds.append(round_embed(m, m.rounds[-1]))
        await itx.response.send_message(embeds=embeds, ephemeral=True)

    # ---- /track help ----
    @app_commands.command(name="help", description="Lista os comandos do bot")
    async def help(self, itx: discord.Interaction) -> None:
        await itx.response.send_message(embed=help_embed(), ephemeral=True)

    # ---- /track stop ----
    @app_commands.command(name="stop", description="Termina a partida e envia o CSV")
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
        await itx.followup.send(
            f"Partida encerrada: {len(m.rounds)} round(s), {total} tentativa(s). "
            "Importe no Google Sheets em Arquivo > Importar.",
            file=discord.File(io.BytesIO(data), filename=name),
        )


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    token = os.environ.get("DISCORD_TOKEN")
    if not token:
        raise SystemExit("Defina DISCORD_TOKEN (veja .env.example)")
    Bamboobot().run(token, log_handler=None)


if __name__ == "__main__":
    main()
