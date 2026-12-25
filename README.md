# Bamboobot

Discord bot that tracks [Rhythia](https://www.rhythia.com) matches: the ref picks the map for each round, the bot grabs each player's most recent score on that map, the ref can swap the picked score, and at the end a CSV comes out for Google Sheets.

## v1 scope

- `/track start` with 1 to 12 Rhythia IDs, split into teams by color (1 player works for a quals lobby)
- the ref sets the map for each round (`/track next`) and closes it manually (`/track close`)
- the bot takes each player's most recent score on that map, shows what it picked, and the ref can swap it (`/track swap`)
- each score has: player, team, accuracy, misses, speed, spin, mods, RP, passed, timestamp
- all mods are accepted, including FM
- all attempts are kept
- `/track stop` ends the match, uploads the CSV to a free file host and replies with a copy-paste link (the CSV is also attached)
- `/track setrole` sets which role can act as ref
- `/help` (or `/track help`) lists every command

## Ref guide

1. **Start the match** in the match channel:
   ```
   /track start players: red: 147 5, blue: 158090 7446
   ```
   Use Rhythia IDs (the number at the end of `rhythia.com/player/147`); links work too. Accepted colors: red, blue, green, yellow, purple, orange, pink, cyan, white, black. If you pass only IDs, without colors, the bot alternates red and blue.
   Whoever runs `/track start` becomes the ref. Anyone with "Manage Server", or the role set with `/track setrole role: @Refs` (or `REF_ROLE`), can also use the ref commands. `/track setrole` with no role clears it; only members with "Manage Server" can run it.

   Teams can have different sizes, and any number of the colors can be used in the same match.

   **Building the command in Google Sheets.** The command is a single line, so a cell can generate it for the ref to copy:
   ```
   ="/track start players: red: "&TEXTJOIN(" ",TRUE,A2:A13)&", blue: "&TEXTJOIN(" ",TRUE,B2:B13)
   ```
   Replace the ranges with the cells that hold the Rhythia IDs and repeat the `", color: "&TEXTJOIN(...)` part for more teams. A color with no IDs is ignored, so the formula can always print every color. If the command contains anything that isn't an ID or a player link (a player name, a `#N/A`), the bot refuses it and says what it couldn't read. If Discord doesn't recognize the whole pasted line, type `/track start` and paste only the part after `players: `.

2. **Open the round** with the map:
   ```
   /track next map: 4469
   ```
   or the link `https://www.rhythia.com/maps/4469`. Only scores set **after** this command count. The bot posts a round message and updates it by itself every 20 s with each player's most recent score.

3. **Players play the map.** They can play as many times as they like; every attempt is kept. To update right away, use `/track refresh`.

4. **Close the round** when everyone is done:
   ```
   /track close
   ```
   The bot does one last fetch, locks the round and shows the picked scores. It tells you who has no score.

5. **Swap a score if needed** (for example, the player made an extra attempt after the agreed one):
   ```
   /track attempts player: tony
   /track swap player: tony attempt: 2
   ```
   `/track attempts` lists the numbered attempts (👉 marks the picked one). `/track swap` without `attempt` reverts to the most recent. To change an older round, pass `round: 3`. You can swap while the round is open or closed.

6. **Repeat** `/track next` → `/track close` for each round.

7. **Finish** with:
   ```
   /track stop
   ```
   If a round is still open, it is closed. The bot sends `bamboobot-YYYY-MM-DD-HHMM.csv`. In Google Sheets: **File > Import > Upload**, comma separator.

`/track status` shows the teams and the latest round, visible only to you.

### What the ref needs to know

- **Fails and quits don't show up.** The Rhythia server doesn't save plays with a fail, and the API only returns scores that passed (`passed = true`). A player who failed or quit has "no score" for that round; decide on the spot what counts.
- **NoFail counts as a pass.** A NoFail play that reaches the end shows up normally, with the `nofail` mod on the score.
- **There is no points "score".** The API only has misses and RP. Accuracy is calculated: `(notes - misses) / notes`.
- **No expected delay.** The API cache is cleared when a score is submitted, so the score appears on the bot's next fetch (up to 20 s).
- **Multiplayer: not tested yet.** Judging by the API code, there is nothing multiplayer-specific: if multiplayer mode submits scores like a normal play, they show up. Test before the first match that matters.

## CSV

On `/track stop` the bot uploads the CSV to [catbox.moe](https://catbox.moe) (permanent link, no account needed). If catbox is down it tries [litterbox](https://litterbox.catbox.moe) (link expires after 72h). The reply has the link and a ready `=IMPORTDATA("link")` formula to paste in a Google Sheets cell. The file is always attached to the message too, so nothing is lost if both uploads fail. Note that anyone with the link can open the file.

One row per attempt, with these columns:

| column | content |
|---|---|
| `round`, `map_id`, `map_title` | round and map |
| `player_id`, `player`, `team` | player and team color |
| `score_id` | score ID on Rhythia |
| `accuracy` | in %, two decimals (e.g. `98.62`) |
| `misses`, `speed`, `spin` | |
| `mods` | joined with `+`, without the `mod_` prefix (e.g. `mirror+hardrock`); `NM` for no mods |
| `rp` | RP of that play (`awarded_sp`) |
| `passed` | `TRUE`/`FALSE` |
| `timestamp` | UTC, `YYYY-MM-DD HH:MM:SS` |
| `picked` | `TRUE` on the attempt that counts for the round |

To see only the scores that count, filter `picked = TRUE`.

## Installation

Requires Python 3.10+.

1. Create the app at <https://discord.com/developers/applications>, go to **Bot**, generate the token. No "Privileged Gateway Intent" is needed.
2. Invite the bot with the `bot` and `applications.commands` scopes, and the **View Channels**, **Send Messages**, **Embed Links** and **Attach Files** permissions. In a private channel, also add the bot (or its role) to that channel: commands reply there without it, but the round message can't be updated.
3. Run:
   ```
   git clone https://github.com/gerhaarrd/bamboobot
   cd bamboobot
   python -m venv .venv
   source .venv/bin/activate        # Windows: .venv\Scripts\activate
   pip install -r requirements.txt
   cp .env.example .env             # and fill in DISCORD_TOKEN
   python -m bamboobot
   ```
   Set `GUILD_ID` in `.env` so the commands show up instantly on your server (without it Discord can take up to an hour).

Match state lives in `data/` (one JSON per channel), so restarting the bot mid-match loses nothing.

### Configuration (`.env`)

| variable | default | |
|---|---|---|
| `DISCORD_TOKEN` | | required |
| `GUILD_ID` | | syncs commands only to that server (faster) |
| `REF_ROLE` | | name of a role that can also act as ref (the `/track setrole` role is saved in `data/settings.json` and works in addition) |
| `POLL_SECONDS` | `20` | fetch interval while a round is open |
| `DATA_DIR` | `data` | state folder |
| `UPLOAD_HOSTS` | `catbox,litterbox` | hosts tried in order for the CSV link; `off` disables uploading |
| `RHYTHIA_API_URL` | `https://production.rhythia.com/api` | |

## Development

```
pip install -r requirements-dev.txt
pytest
```

### How the bot uses the Rhythia API

All endpoints are `POST https://production.rhythia.com/api/<name>` with JSON and `"session": ""`.

- `getProfile {id}` → player name for `/track start`.
- `getBeatmapPage {id}` → the map's title, `noteCount` and `mapHash`.
- `getUserScores {id, limit: 50}` → `lastDay` (most recent normal plays; despite the name it isn't only the last day) and `spinRecent` (spin). Each item has `beatmapHash`, `misses`, `mods`, `speed`, `spin`, `awarded_sp`, `passed`, `created_at`.

Old ("legacy") maps store the score under a hash different from the page's `mapHash`. So the bot accepts a score if the hash is the `mapHash`, the hash used in the map's leaderboard, or if the title and note count match.
