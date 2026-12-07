# Bamboobot

Bot de Discord que acompanha partidas de [Rhythia](https://www.rhythia.com): o ref escolhe o mapa de cada round, o bot pega o score mais recente de cada jogador nesse mapa, o ref pode trocar o score escolhido, e no fim sai um CSV para o Google Sheets.

## Escopo da v1

- `/track start` com 2 a 12 IDs do Rhythia, divididos em times por cor
- o ref define o mapa de cada round (`/track next`) e fecha manualmente (`/track close`)
- o bot pega o score mais recente de cada jogador naquele mapa, mostra o que escolheu, e o ref pode trocar (`/track swap`)
- cada score tem: jogador, time, acurácia, misses, speed, spin, mods, RP, passed, horário
- todos os mods são aceitos, incluindo FM
- todas as tentativas são guardadas
- `/track stop` encerra e envia um CSV para o Google Sheets

## Guia do ref

1. **Comece a partida** no canal da partida:
   ```
   /track start players: red: 147 5, blue: 158090 7446
   ```
   Use os IDs do Rhythia (o número no fim de `rhythia.com/player/147`); links também funcionam. Cores aceitas: red, blue, green, yellow, purple, orange, pink, cyan, white, black (ou em português: vermelho, azul, verde...). Se você passar só IDs, sem cores, o bot alterna red e blue.
   Quem deu o `/track start` vira o ref. Quem tem "Gerenciar servidor" (ou o cargo em `REF_ROLE`) também pode usar os comandos de ref.

2. **Abra o round** com o mapa:
   ```
   /track next map: 4469
   ```
   ou o link `https://www.rhythia.com/maps/4469`. Só vale score feito **depois** desse comando. O bot posta uma mensagem do round e atualiza ela sozinho a cada 20 s, com o score mais recente de cada jogador.

3. **Os jogadores jogam o mapa.** Dá para jogar quantas vezes quiser; todas as tentativas ficam guardadas. Se quiser atualizar na hora, use `/track refresh`.

4. **Feche o round** quando todo mundo terminar:
   ```
   /track close
   ```
   O bot faz uma última busca, trava o round e mostra os scores escolhidos. Ele avisa quem ficou sem score.

5. **Troque um score, se precisar** (por exemplo, o jogador fez uma tentativa a mais depois do combinado):
   ```
   /track attempts player: tony
   /track swap player: tony attempt: 2
   ```
   `/track attempts` lista as tentativas numeradas (👉 marca a escolhida). `/track swap` sem `attempt` volta para a mais recente. Para mexer num round antigo, passe `round: 3`. Dá para trocar com o round aberto ou fechado.

6. **Repita** `/track next` → `/track close` para cada round.

7. **Termine** com:
   ```
   /track stop
   ```
   Se ainda houver round aberto, ele é fechado. O bot envia `bamboobot-AAAA-MM-DD-HHMM.csv`. No Google Sheets: **Arquivo > Importar > Upload**, separador vírgula.

`/track status` mostra os times e o último round só para você.

### O que o ref precisa saber

- **Fail e quit não aparecem.** O servidor do Rhythia não salva play com fail, e a API só devolve scores que passaram (`passed = true`). Quem falhou ou saiu fica "sem score" naquele round; decida na hora o que vale.
- **NoFail conta como pass.** Uma play com NoFail que chega ao fim aparece normalmente, com o mod `nofail` no score.
- **Não existe "score" em pontos.** A API só tem misses e RP. A acurácia é calculada: `(notas - misses) / notas`.
- **Sem atraso esperado.** O cache da API é limpo quando um score é enviado, então o score aparece na próxima busca do bot (até 20 s).
- **Multiplayer: ainda não testado.** Pelo código da API, não existe nada específico de multiplayer: se o modo multiplayer enviar scores como uma play normal, eles aparecem. Faça um teste antes da primeira partida valendo.

## CSV

Uma linha por tentativa, com estas colunas:

| coluna | conteúdo |
|---|---|
| `round`, `map_id`, `map_title` | round e mapa |
| `player_id`, `player`, `team` | jogador e cor do time |
| `score_id` | ID do score no Rhythia |
| `accuracy` | em %, duas casas (ex.: `98.62`) |
| `misses`, `speed`, `spin` | |
| `mods` | separados por `+`, sem o prefixo `mod_` (ex.: `mirror+hardrock`); `NM` sem mods |
| `rp` | RP daquela play (`awarded_sp`) |
| `passed` | `TRUE`/`FALSE` |
| `timestamp` | UTC, `AAAA-MM-DD HH:MM:SS` |
| `picked` | `TRUE` na tentativa que conta para o round |

Para ver só os scores que contam, filtre `picked = TRUE`.

## Instalação

Precisa de Python 3.10+.

1. Crie o app em <https://discord.com/developers/applications>, vá em **Bot**, gere o token. Não precisa de nenhum "Privileged Gateway Intent".
2. Convide o bot com os escopos `bot` e `applications.commands`, e as permissões **Send Messages**, **Embed Links** e **Attach Files**.
3. Rode:
   ```
   git clone https://github.com/gerhaarrd/bamboobot
   cd bamboobot
   python -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   cp .env.example .env             # e preencha DISCORD_TOKEN
   python -m bamboobot
   ```
   Coloque `GUILD_ID` no `.env` para os comandos aparecerem na hora no seu servidor (sem isso o Discord pode levar até uma hora).

O estado das partidas fica em `data/` (um JSON por canal), então reiniciar o bot no meio de uma partida não perde nada.

### Configuração (`.env`)

| variável | padrão | |
|---|---|---|
| `DISCORD_TOKEN` | | obrigatório |
| `GUILD_ID` | | sincroniza os comandos só nesse servidor (mais rápido) |
| `REF_ROLE` | | nome de um cargo que também pode ser ref |
| `POLL_SECONDS` | `20` | intervalo de busca com round aberto |
| `DATA_DIR` | `data` | pasta do estado |
| `RHYTHIA_API_URL` | `https://production.rhythia.com/api` | |

## Desenvolvimento

```
pip install -r requirements-dev.txt
pytest
```

### Como o bot usa a API do Rhythia

Todos os endpoints são `POST https://production.rhythia.com/api/<nome>` com JSON e `"session": ""`.

- `getProfile {id}` → nome do jogador no `/track start`.
- `getBeatmapPage {id}` → título, `noteCount` e `mapHash` do mapa.
- `getUserScores {id, limit: 50}` → `lastDay` (plays normais mais recentes, apesar do nome não é só do último dia) e `spinRecent` (spin). Cada item traz `beatmapHash`, `misses`, `mods`, `speed`, `spin`, `awarded_sp`, `passed`, `created_at`.

Mapas antigos ("legacy") guardam o score com um hash diferente do `mapHash` da página. Por isso o bot aceita um score se o hash for o `mapHash`, o hash usado no leaderboard do mapa, ou se título e número de notas forem iguais.
