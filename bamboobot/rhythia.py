"""Small async client for the public Rhythia API.

Every endpoint is a POST to https://production.rhythia.com/api/<name> with a
JSON body. Public reads accept an empty ``session``.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

import aiohttp

API_BASE = os.environ.get("RHYTHIA_API_URL") or "https://production.rhythia.com/api"
MAP_URL = "https://www.rhythia.com/maps/{id}"
PLAYER_URL = "https://www.rhythia.com/player/{id}"


class RhythiaError(Exception):
    pass


@dataclass
class Beatmap:
    page_id: int
    title: str
    note_count: int
    star_rating: float | None
    # Hashes a score's ``beatmapHash`` can carry for this map. Legacy maps store
    # scores under an older hash than ``mapHash``, so we collect both.
    hashes: set[str] = field(default_factory=set)

    @property
    def url(self) -> str:
        return MAP_URL.format(id=self.page_id)

    def matches(self, score: dict) -> bool:
        h = score.get("beatmapHash") or score.get("songId")
        if h and h in self.hashes:
            return True
        # Fallback: same title and same note count.
        return (
            (score.get("beatmapTitle") or "").strip().lower() == self.title.strip().lower()
            and score.get("beatmapNotes") == self.note_count
        )


def parse_timestamp(value: str) -> datetime:
    """Parse Rhythia timestamps (ISO, sometimes without a timezone; always UTC)."""
    value = value.replace("Z", "+00:00")
    # Python < 3.11 can't parse 6+ fractional digits mixed with offsets reliably.
    m = re.match(r"^(.*?)(\.\d+)?([+-]\d\d:\d\d)?$", value)
    base, frac, tz = m.group(1), m.group(2) or "", m.group(3) or "+00:00"
    frac = frac[:7].ljust(7, "0") if frac else ""
    dt = datetime.fromisoformat(f"{base}{frac}{tz}")
    return dt.astimezone(timezone.utc)


def parse_map_id(text: str) -> int:
    """Accepts ``4469`` or ``https://www.rhythia.com/maps/4469``."""
    m = re.search(r"(\d+)\s*/?\s*$", text.strip())
    if not m:
        raise ValueError(f"não entendi o mapa: {text!r}")
    return int(m.group(1))


def parse_player_id(text: str) -> int:
    """Accepts ``147`` or ``https://www.rhythia.com/player/147``."""
    m = re.search(r"(\d+)\s*/?\s*$", text.strip())
    if not m:
        raise ValueError(f"não entendi o jogador: {text!r}")
    return int(m.group(1))


class RhythiaClient:
    def __init__(self, base: str | None = None, session: aiohttp.ClientSession | None = None):
        self.base = (base or API_BASE).rstrip("/")
        self._session = session

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    async def call(self, name: str, **body) -> dict:
        body.setdefault("session", "")
        http = await self._http()
        async with http.post(f"{self.base}/{name}", json=body) as resp:
            if resp.status >= 400:
                raise RhythiaError(f"{name}: HTTP {resp.status}")
            data = await resp.json(content_type=None)
        if isinstance(data, dict) and data.get("error"):
            raise RhythiaError(f"{name}: {data['error']}")
        return data

    async def get_username(self, user_id: int) -> str | None:
        data = await self.call("getProfile", id=user_id)
        user = data.get("user") or {}
        return user.get("username")

    async def get_beatmap(self, page_id: int) -> Beatmap:
        data = await self.call("getBeatmapPage", id=page_id, limit=50)
        bm = data.get("beatmap")
        if not bm:
            raise RhythiaError(f"mapa {page_id} não encontrado")
        hashes = {h for h in [bm.get("mapHash")] if h}
        for s in data.get("scores") or []:
            if s.get("songId"):
                hashes.add(s["songId"])
        return Beatmap(
            page_id=page_id,
            title=bm.get("title") or f"Map {page_id}",
            note_count=int(bm.get("noteCount") or 0),
            star_rating=bm.get("starRating"),
            hashes=hashes,
        )

    async def get_recent_scores(self, user_id: int, limit: int = 50) -> list[dict]:
        """Most recent passed scores of a player (normal, spin and VR lists merged)."""
        data = await self.call("getUserScores", id=user_id, limit=limit)
        scores: dict[int, dict] = {}
        for key in ("lastDay", "spinRecent", "vrRecent"):
            for s in data.get(key) or []:
                if "id" in s:
                    scores[s["id"]] = s
        return list(scores.values())
