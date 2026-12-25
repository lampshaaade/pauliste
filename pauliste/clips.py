"""The visualizer's music videos: the clip of the track playing and of the next one, asked ahead.

The first Mopidy's container finds and downloads them (deploy/mopidy/clips.py) into the status folder, which
Pauliste reads. Nothing is asked while the visualizer is off. Without a clip, the TV shows the cover."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .match import official_clip
from .models import Track
from .party import Party

log = logging.getLogger(__name__)

PORT = 6678
EVERY_S = 2
RETRY_S = 60
KNOWN = 500
VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


class Clips:
    def __init__(self, party: Party, http: httpx.AsyncClient, mopidy_url: str, folder: Path | str, clock=time.monotonic):
        self.party, self.http, self.clock = party, http, clock
        self.base = f"http://{urlsplit(mopidy_url).hostname}:{PORT}"
        self.folder = Path(folder)
        self._ids: OrderedDict[str, str | None] = OrderedDict()  # track URI -> its clip, None: it has none
        self._later: dict[str, float] = {}  # track URI -> not asked again before

    def file(self, video_id: str) -> Path | None:
        f = self.folder / f"{video_id}.mp4"
        return f if VIDEO_ID.match(video_id) and f.is_file() else None

    def _wanted(self) -> list[Track]:
        party = self.party
        following = next(iter(party.queue.ordered()), None) or party.auto_next
        return [i.track for i in (party.now_playing, following) if i is not None]

    async def tick(self) -> None:
        if not self.party.visualizer or self.party.closed:
            return
        ready = {}
        for track in self._wanted():
            try:
                video = await self._ready(track)
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
                log.info("no clip for %s: %s", track.uri, type(e).__name__)
                self._later[track.uri] = self.clock() + RETRY_S
                continue
            if video:
                ready[track.uri] = video
        self.party.set_clips(ready)

    async def _ready(self, track: Track) -> str | None:
        """The track's clip once it is downloaded."""
        if track.uri in self._ids:
            video = self._ids[track.uri]
            if video is None or self.file(video):
                return video
        if self.clock() < self._later.get(track.uri, 0):
            return None
        self._later.pop(track.uri, None)
        if track.uri not in self._ids:
            r = await self.http.get(self.base + "/search", params={"q": f"{track.artist} {track.title}".strip()}, timeout=20)
            r.raise_for_status()
            found = official_clip(track, [
                Track(f"youtube:video:{c['id']}", c["title"], (c["artists"] or [""])[0], "youtube", artists=tuple(c["artists"]))
                for c in r.json()])
            self._ids[track.uri] = found.uri.rsplit(":", 1)[1] if found else None
            while len(self._ids) > KNOWN:
                self._ids.popitem(last=False)
        video = self._ids[track.uri]
        if video is None:
            return None
        r = await self.http.post(self.base + "/fetch", params={"id": video}, timeout=10)
        r.raise_for_status()
        state = r.json()["state"]
        if state in ("failed", "blocked"):
            self._later[track.uri] = self.clock() + RETRY_S
        return video if state == "ready" and self.file(video) else None

    async def run(self) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # a clip must never stop the party
                log.warning("clips", exc_info=True)
            await asyncio.sleep(EVERY_S)
