"""Match state: players, teams, rounds and attempts. No Discord code here."""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .rhythia import Beatmap, parse_timestamp

TEAM_COLORS = {
    "red": 0xE74C3C,
    "blue": 0x3498DB,
    "green": 0x2ECC71,
    "yellow": 0xF1C40F,
    "purple": 0x9B59B6,
    "orange": 0xE67E22,
    "pink": 0xFF6FB5,
    "cyan": 0x1ABC9C,
    "white": 0xECF0F1,
    "black": 0x2C3E50,
}
TEAM_EMOJI = {
    "red": "🟥", "blue": "🟦", "green": "🟩", "yellow": "🟨", "purple": "🟪",
    "orange": "🟧", "pink": "🩷", "cyan": "🩵", "white": "⬜", "black": "⬛",
}

MIN_PLAYERS = 1
MAX_PLAYERS = 12

CSV_COLUMNS = [
    "round", "map_id", "map_title", "player_id", "player", "team",
    "score_id", "accuracy", "misses", "speed", "spin", "mods", "rp",
    "passed", "timestamp", "picked",
]


class MatchError(Exception):
    pass


def normalize_color(name: str) -> str:
    c = name.strip().lower()
    if c not in TEAM_COLORS:
        raise MatchError(
            f"unknown color: {name!r}. Use: {', '.join(TEAM_COLORS)}"
        )
    return c


def parse_roster(text: str) -> list[tuple[int, str]]:
    """Parse the players string of /track start.

    Formats accepted:
      ``red: 147 5, blue: 158090 7446``   (teams by color)
      ``red: 147 5 | blue: 158090 7446``
      ``147 5 158090 7446``               (no colors: alternate red/blue)
    Player links (rhythia.com/player/123) are accepted in place of ids.
    A color with no ids is ignored, so a sheet can always print every color.
    Anything unreadable (e.g. ``#N/A`` from a sheet) is an error, never skipped.
    """
    text = re.sub(r"<?(?:https?://)?[\w./-]+/player/(\d+)[^\s,;|]*", r"\1", text)
    roster: list[tuple[int, str]] = []
    team: str | None = None
    has_colors = ":" in text
    for color, pid, junk in re.findall(r"([A-Za-z]+)\s*:|(\d+)|([^\s,;|]+)", text):
        if color:
            team = normalize_color(color)
        elif junk or (has_colors and team is None):
            raise MatchError(
                f"can't read {junk or pid!r} in the players list. "
                "E.g.: `red: 147 5, blue: 158090 7446`"
            )
        else:
            roster.append((int(pid), team or ("red" if len(roster) % 2 == 0 else "blue")))

    seen = set()
    for pid, _ in roster:
        if pid in seen:
            raise MatchError(f"duplicate player {pid}")
        seen.add(pid)
    if not MIN_PLAYERS <= len(roster) <= MAX_PLAYERS:
        raise MatchError(
            f"need {MIN_PLAYERS} to {MAX_PLAYERS} players (got {len(roster)})"
        )
    return roster


def format_mods(mods) -> str:
    if not mods:
        return "NM"
    if isinstance(mods, dict):
        mods = [k for k, v in mods.items() if v]
    return "+".join(str(m).removeprefix("mod_") for m in mods) or "NM"


@dataclass
class Player:
    id: int
    name: str
    team: str


@dataclass
class Attempt:
    score_id: int
    player_id: int
    misses: int | None
    note_count: int | None
    speed: float | None
    spin: bool
    mods: list
    rp: float | None
    passed: bool | None
    timestamp: str  # ISO 8601 UTC

    @property
    def accuracy(self) -> float | None:
        if not self.note_count or self.misses is None:
            return None
        return round((self.note_count - self.misses) / self.note_count * 100, 2)

    @property
    def time(self) -> datetime:
        return parse_timestamp(self.timestamp)

    @classmethod
    def from_api(cls, s: dict, note_count: int | None) -> "Attempt":
        speed = s.get("speed")
        return cls(
            score_id=int(s["id"]),
            player_id=int(s.get("userId") or 0),
            misses=s.get("misses"),
            note_count=s.get("beatmapNotes") or note_count,
            speed=round(float(speed), 2) if speed is not None else None,
            spin=bool(s.get("spin")),
            mods=list(s.get("mods") or []),
            rp=s.get("awarded_sp"),
            passed=s.get("passed"),
            timestamp=parse_timestamp(s["created_at"]).isoformat(),
        )


@dataclass
class Round:
    number: int
    map_id: int
    map_title: str
    note_count: int
    map_hashes: list[str]
    opened_at: str
    closed_at: str | None = None
    attempts: dict[str, list[Attempt]] = field(default_factory=dict)  # player id -> attempts
    overrides: dict[str, int] = field(default_factory=dict)  # player id -> score id
    message_id: int | None = None  # Discord message that shows this round

    @property
    def is_open(self) -> bool:
        return self.closed_at is None

    @property
    def beatmap(self) -> Beatmap:
        return Beatmap(self.map_id, self.map_title, self.note_count, None, set(self.map_hashes))

    def add_scores(self, player_id: int, scores: list[dict]) -> list[Attempt]:
        """Store the player's scores on this map made after the round opened.

        Returns the attempts that are new. Every attempt is kept.
        """
        opened = parse_timestamp(self.opened_at)
        bm = self.beatmap
        known = {a.score_id for a in self.attempts.get(str(player_id), [])}
        new = []
        for s in scores:
            if not bm.matches(s):
                continue
            if parse_timestamp(s["created_at"]) < opened:
                continue
            if int(s["id"]) in known:
                continue
            a = Attempt.from_api(s, self.note_count)
            a.player_id = player_id
            new.append(a)
        new.sort(key=lambda a: a.time)
        if new:
            lst = self.attempts.setdefault(str(player_id), [])
            lst.extend(new)
            lst.sort(key=lambda a: a.time)
        return new

    def attempts_of(self, player_id: int) -> list[Attempt]:
        return self.attempts.get(str(player_id), [])

    def pick(self, player_id: int) -> Attempt | None:
        """The ref's choice if there is one, otherwise the latest attempt."""
        attempts = self.attempts_of(player_id)
        chosen = self.overrides.get(str(player_id))
        if chosen is not None:
            for a in attempts:
                if a.score_id == chosen:
                    return a
        return attempts[-1] if attempts else None

    def swap(self, player_id: int, attempt_number: int | None) -> Attempt | None:
        """Pick attempt #n (1-based) for a player; ``None`` goes back to the latest."""
        if attempt_number is None:
            self.overrides.pop(str(player_id), None)
            return self.pick(player_id)
        attempts = self.attempts_of(player_id)
        if not 1 <= attempt_number <= len(attempts):
            raise MatchError(
                f"attempt {attempt_number} does not exist (there are {len(attempts)})"
            )
        a = attempts[attempt_number - 1]
        self.overrides[str(player_id)] = a.score_id
        return a


@dataclass
class Match:
    channel_id: int
    guild_id: int | None
    ref_id: int
    players: list[Player]
    started_at: str
    rounds: list[Round] = field(default_factory=list)
    stopped_at: str | None = None

    # ---- players ----
    def player(self, query: str) -> Player:
        q = query.strip().lower()
        m = re.search(r"/player/(\d+)", q)
        if m:
            q = m.group(1)
        for p in self.players:
            if str(p.id) == q or p.name.lower() == q:
                return p
        matches = [p for p in self.players if q in p.name.lower()]
        if len(matches) == 1:
            return matches[0]
        raise MatchError(f"player {query!r} is not in the match")

    def teams(self) -> dict[str, list[Player]]:
        out: dict[str, list[Player]] = {}
        for p in self.players:
            out.setdefault(p.team, []).append(p)
        return out

    # ---- rounds ----
    @property
    def current_round(self) -> Round | None:
        if self.rounds and self.rounds[-1].is_open:
            return self.rounds[-1]
        return None

    def get_round(self, number: int | None) -> Round:
        if not self.rounds:
            raise MatchError("no rounds yet. Use `/track next`.")
        if number is None:
            return self.rounds[-1]
        for r in self.rounds:
            if r.number == number:
                return r
        raise MatchError(f"round {number} does not exist")

    def open_round(self, beatmap: Beatmap, now: datetime | None = None) -> Round:
        if self.current_round:
            raise MatchError(
                f"round {self.current_round.number} is still open. Close it with `/track close`."
            )
        now = now or datetime.now(timezone.utc)
        r = Round(
            number=len(self.rounds) + 1,
            map_id=beatmap.page_id,
            map_title=beatmap.title,
            note_count=beatmap.note_count,
            map_hashes=sorted(beatmap.hashes),
            opened_at=now.isoformat(),
        )
        self.rounds.append(r)
        return r

    def close_round(self, now: datetime | None = None) -> Round:
        r = self.current_round
        if not r:
            raise MatchError("there is no open round")
        r.closed_at = (now or datetime.now(timezone.utc)).isoformat()
        return r

    # ---- export ----
    def to_csv(self) -> str:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(CSV_COLUMNS)
        by_id = {p.id: p for p in self.players}
        for r in self.rounds:
            for p in self.players:
                picked = r.pick(p.id)
                for a in r.attempts_of(p.id):
                    w.writerow([
                        r.number, r.map_id, r.map_title, p.id, by_id[p.id].name, p.team,
                        a.score_id,
                        "" if a.accuracy is None else f"{a.accuracy:.2f}",
                        "" if a.misses is None else a.misses,
                        "" if a.speed is None else f"{a.speed:.2f}",
                        "TRUE" if a.spin else "FALSE",
                        format_mods(a.mods),
                        "" if a.rp is None else a.rp,
                        "" if a.passed is None else ("TRUE" if a.passed else "FALSE"),
                        a.time.strftime("%Y-%m-%d %H:%M:%S"),
                        "TRUE" if picked and picked.score_id == a.score_id else "FALSE",
                    ])
        return buf.getvalue()

    # ---- persistence ----
    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=1)

    @classmethod
    def from_json(cls, text: str) -> "Match":
        d = json.loads(text)
        d["players"] = [Player(**p) for p in d["players"]]
        rounds = []
        for r in d["rounds"]:
            r["attempts"] = {k: [Attempt(**a) for a in v] for k, v in r["attempts"].items()}
            rounds.append(Round(**r))
        d["rounds"] = rounds
        return cls(**d)


class MatchStore:
    """One JSON file per channel, so a restart doesn't lose a running match."""

    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.matches: dict[int, Match] = {}
        for f in self.folder.glob("match-*.json"):
            m = Match.from_json(f.read_text(encoding="utf-8"))
            if m.stopped_at is None:
                self.matches[m.channel_id] = m

    def _path(self, m: Match) -> Path:
        return self.folder / f"match-{m.channel_id}.json"

    def get(self, channel_id: int) -> Match | None:
        return self.matches.get(channel_id)

    def save(self, m: Match) -> None:
        self.matches[m.channel_id] = m
        self._path(m).write_text(m.to_json(), encoding="utf-8")

    def finish(self, m: Match) -> Path:
        """Mark as stopped, archive the file and forget it."""
        self.save(m)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        archived = self.folder / f"done-{m.channel_id}-{stamp}.json"
        self._path(m).rename(archived)
        self.matches.pop(m.channel_id, None)
        return archived


class GuildSettings:
    """Per-server settings (currently the ref role), persisted as one JSON file."""

    def __init__(self, folder: str | Path):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / "settings.json"
        self.data: dict[str, dict] = {}
        if self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))

    def ref_role_id(self, guild_id: int) -> int | None:
        return self.data.get(str(guild_id), {}).get("ref_role_id")

    def set_ref_role(self, guild_id: int, role_id: int | None) -> None:
        entry = self.data.setdefault(str(guild_id), {})
        if role_id is None:
            entry.pop("ref_role_id", None)
        else:
            entry["ref_role_id"] = role_id
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
