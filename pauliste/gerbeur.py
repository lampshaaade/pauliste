"""Public playlists of a Gerbeur site (people sharing links to tracks), used as backup playlists.

YouTube links play as they are, Bandcamp ones through the bandcamp module of the Mopidy image. Any
other track (SoundCloud), or one that cannot be read there, is looked for on YouTube by its name.
"""

from __future__ import annotations

import re
import time
from dataclasses import replace
from typing import Callable
from urllib.parse import unquote, urlparse

import httpx

from .links import parse_link
from .models import Track
from .mopidy import MopidyError

PREFIX = "gerbeur:playlist:"
TRACK_PREFIX = "gerbeur:track:"  # not playable: only its name is known
FRESH_S = 600
RETRY_S = 60  # the site is left alone this long after a failure
MAX_PAGES = 20
_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


class GerbeurError(MopidyError):
    """The site does not answer: treated like a source of Mopidy that is away."""


class Gerbeur:
    def __init__(self, url: str, http: httpx.AsyncClient, clock: Callable[[], float] = time.monotonic):
        self.url = url.rstrip("/")
        self.http = http
        self.clock = clock
        self._answers: dict[str, tuple[float, dict]] = {}
        self._failed: dict[str, float] = {}
        self._tracks: dict[str, Track] = {}  # what the site says of each track

    @staticmethod
    def owns(uri: str) -> bool:
        return uri.startswith(PREFIX)

    async def _get(self, path: str) -> dict:
        now = self.clock()
        at, old = self._answers.get(path, (float("-inf"), None))
        if now - at < FRESH_S:
            return old
        if now - self._failed.get(path, float("-inf")) >= RETRY_S:
            try:
                r = await self.http.get(self.url + path, timeout=10, follow_redirects=True)
                r.raise_for_status()
                data = r.json()["data"]
                if not isinstance(data, dict):
                    raise ValueError("unexpected answer")
                self._answers[path] = (now, data)
                self._failed.pop(path, None)
                return data
            except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
                self._failed[path] = now
                error = e
        else:
            error = "failed a moment ago"
        if old is not None:
            return old  # yesterday's list is better than silence
        raise GerbeurError(f"{path}: {error}")

    async def _playlist(self, uri: str) -> dict:
        id_ = uri.removeprefix(PREFIX)
        if not _ID.match(id_):
            raise GerbeurError("bad playlist id")
        return await self._get(f"/api/playlists/{id_}")

    async def _all(self) -> list[dict]:
        found = []
        for page in range(1, MAX_PAGES + 1):
            data = await self._get(f"/api/playlists?page={page}")
            found += [p for p in data.get("items") or [] if p.get("isPublic")]
            if not data.get("hasMore"):
                break
        return found

    async def list_playlists(self) -> list[dict]:
        return [{"uri": PREFIX + p["id"], "name": p["title"]} for p in await self._all()]

    async def find(self, text: str) -> str | None:
        """The playlist whose page address was pasted."""
        u = urlparse(text.strip())
        parts = [unquote(s) for s in u.path.split("/") if s]
        if u.hostname != urlparse(self.url).hostname or len(parts) < 2 or parts[-2] != "playlists":
            return None
        same = [p for p in await self._all() if p["slug"] == parts[-1]]
        same.sort(key=lambda p: p.get("ownerUsername", "") not in parts[0])
        return PREFIX + same[0]["id"] if same else None

    async def playlist_name(self, uri: str) -> str | None:
        return (await self._playlist(uri)).get("title")

    async def image(self, uri: str) -> str | None:
        return None  # each track has its own

    async def expand(self, uri: str) -> list[str]:
        out = []
        for d in (await self._playlist(uri)).get("dumps") or []:
            track = _track(d)
            if track is not None:
                self._tracks[track.uri] = track
                out.append(track.uri)
        return out

    def named(self, uri: str) -> Track | None:
        """The track as the site names it, to look for it on YouTube."""
        known = self._tracks.get(uri)
        return replace(known, source="web") if known else None

    def dress(self, track: Track) -> Track:
        """A track read elsewhere, with the names people gave it on the site."""
        known = self._tracks.get(track.uri)
        if known is None:
            return track
        names = {"title": known.title, "artist": known.artist} if known.artist else {}
        return replace(track, **names, image=track.image or known.image)


def _track(d: dict) -> Track | None:
    url, rich = d.get("url") or "", d.get("richContent") or {}
    name = d.get("title") or rich.get("title") or ""
    if d.get("kind") != "url" or d.get("isPrivate") or not url.startswith("https://") or not name:
        return None
    artist, dash, title = name.partition(" - ")
    if not dash:
        artist, title = "", name
    link, uri, source = parse_link(url), f"{TRACK_PREFIX}{d.get('id')}", "web"
    if link and link.kind == "youtube" and re.fullmatch(r"[A-Za-z0-9_-]{11}", link.id):
        uri, source = f"youtube:video:{link.id}", "youtube"
    elif rich.get("type") == "bandcamp" and "/track/" in urlparse(url).path and not re.search(r"\s", url):
        uri, source = f"bandcamp:track:{url}", "bandcamp"
    image = rich.get("thumbnailUrl") or ""
    return Track(uri, title.strip(), artist.strip(), source, image=image if image.startswith("https://") else None)
