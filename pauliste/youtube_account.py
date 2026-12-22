"""Optional: saves an evening as a real, unlisted playlist on the host's YouTube account.

Signs in with the cookies.txt already used for playback, and only when that file is handed to
the app (see compose.yml). Same request as YouTube Music's own page.
"""

from __future__ import annotations

import hashlib
import logging
import time
from pathlib import Path

import httpx

log = logging.getLogger(__name__)

ORIGIN = "https://music.youtube.com"
AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"


class AccountError(Exception):
    """signed_out, refused or network. Never carries the cookies."""


class YouTubeAccount:
    def __init__(self, cookies: str | Path):
        self.path = Path(cookies)

    @property
    def enabled(self) -> bool:
        try:
            return self.path.is_file()
        except OSError:
            return False

    def _cookies(self) -> dict[str, str]:
        jar = {}
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            raise AccountError("signed_out") from e
        for line in text.splitlines():
            parts = line.removeprefix("#HttpOnly_").split("\t")
            if len(parts) == 7 and parts[0].lstrip(".") == "youtube.com":
                jar[parts[5]] = parts[6].strip()
        return jar

    async def create(self, title: str, description: str, video_ids: list[str]) -> str:
        """The new playlist's address."""
        jar = self._cookies()
        key = jar.get("__Secure-3PAPISID") or jar.get("SAPISID")
        if not key or not "".join(jar.values()).isascii():
            raise AccountError("signed_out")
        now = int(time.time())
        digest = hashlib.sha1(f"{now} {key} {ORIGIN}".encode()).hexdigest()
        headers = {
            "User-Agent": AGENT, "Origin": ORIGIN, "X-Goog-AuthUser": "0",
            "Authorization": f"SAPISIDHASH {now}_{digest}",
            "Cookie": "; ".join(f"{k}={v}" for k, v in jar.items()),
        }
        version = "1." + time.strftime("%Y%m%d", time.gmtime()) + ".01.00"
        body = {
            "context": {"client": {"clientName": "WEB_REMIX", "clientVersion": version, "hl": "fr"}, "user": {}},
            "title": title.replace("<", "").replace(">", ""), "description": description,
            "privacyStatus": "UNLISTED", "videoIds": video_ids,
        }
        try:
            async with httpx.AsyncClient() as http:  # its own: the account's cookies stay out of the others
                r = await http.post(ORIGIN + "/youtubei/v1/playlist/create", params={"alt": "json"},
                                    json=body, headers=headers, timeout=30)
        except httpx.HTTPError:
            raise AccountError("network") from None
        if r.status_code in (401, 403):
            raise AccountError("signed_out")
        try:
            playlist = r.json().get("playlistId") if r.status_code == 200 else None
        except (ValueError, AttributeError):
            playlist = None
        if not isinstance(playlist, str) or not playlist:
            log.warning("youtube refused the playlist: HTTP %s", r.status_code)
            raise AccountError("refused")
        return f"https://www.youtube.com/playlist?list={playlist}"
