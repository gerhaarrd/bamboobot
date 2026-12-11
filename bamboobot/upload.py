"""Upload the match CSV to a free, no-account file host so the ref gets a link.

Hosts are tried in order: catbox.moe (permanent link), then litterbox (same people,
link expires after 72h). If every host fails, the caller falls back to the Discord
attachment only.
"""

from __future__ import annotations

import logging
import os

import aiohttp

log = logging.getLogger("bamboobot.upload")

CATBOX_URL = "https://catbox.moe/user/api.php"
LITTERBOX_URL = "https://litterbox.catbox.moe/resources/internals/api.php"

# UPLOAD_HOSTS=catbox,litterbox (default) · UPLOAD_HOSTS=litterbox · UPLOAD_HOSTS=off
HOSTS = {
    "catbox": (CATBOX_URL, {}),
    "litterbox": (LITTERBOX_URL, {"time": "72h"}),
}


def configured_hosts() -> list[str]:
    raw = os.environ.get("UPLOAD_HOSTS", "catbox,litterbox").strip().lower()
    if raw in ("", "off", "none", "0", "false"):
        return []
    return [h.strip() for h in raw.split(",") if h.strip() in HOSTS]


async def _post(session: aiohttp.ClientSession, url: str, extra: dict, data: bytes, filename: str) -> str:
    form = aiohttp.FormData()
    form.add_field("reqtype", "fileupload")
    for k, v in extra.items():
        form.add_field(k, v)
    form.add_field("fileToUpload", data, filename=filename, content_type="text/csv")
    async with session.post(url, data=form) as resp:
        text = (await resp.text()).strip()
        if resp.status != 200 or not text.startswith("https://"):
            raise RuntimeError(f"HTTP {resp.status}: {text[:200]}")
        return text


async def upload_csv(
    data: bytes,
    filename: str,
    hosts: list[str] | None = None,
    urls: dict[str, str] | None = None,
    timeout: float = 30,
) -> tuple[str, str] | None:
    """Return (host, link) from the first host that accepts the file, or None."""
    hosts = configured_hosts() if hosts is None else hosts
    urls = urls or {}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
        for host in hosts:
            url, extra = HOSTS[host]
            try:
                return host, await _post(session, urls.get(host, url), extra, data, filename)
            except Exception as e:  # network error, timeout, host refused the file
                log.warning("CSV upload to %s failed: %s", host, e)
    return None
