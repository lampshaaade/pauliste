"""Covers for tracks that come without one (Subidy gives none for Subsonic songs).

First the own cover of the server it is on (Subsonic or Navidrome), fetched here so its password never reaches a page; then
Deezer's public search by artist and title. Results, misses included, are kept in memory,
unless a source could not be reached: it is then asked again next time.
"""

import logging
import re
from collections import OrderedDict
from dataclasses import dataclass
from urllib.parse import urlencode

import httpx

from .models import Track
from .resolve import SubsonicCreds, subsonic_params

log = logging.getLogger(__name__)

ART_PATH = "/api/art"
DEEZER_SEARCH = "https://api.deezer.com/search"
CACHE_SIZE = 500
_SONG = re.compile(r"^(subidy|navidrome):song:([A-Za-z0-9_-]+)$")


@dataclass(frozen=True)
class Art:
    data: bytes | None = None  # the image itself (Subsonic)
    content_type: str = "image/jpeg"
    url: str | None = None  # or where it is (Deezer)


class SourceDown(Exception):
    """The source did not answer properly: this says nothing about the cover."""


def art_url(track: Track) -> str | None:
    """The track's image, or the address where Pauliste looks one up."""
    if track.image:
        return track.image
    return ART_PATH + "?" + urlencode({"uri": track.uri, "artist": track.artist, "title": track.title})


class ArtFinder:
    def __init__(self, http: httpx.AsyncClient, subsonic: SubsonicCreds | None = None,
                 navidrome: SubsonicCreds | None = None):
        self.http = http
        self.servers = {"subidy": subsonic, "navidrome": navidrome}
        self._cache: OrderedDict[str, Art | None] = OrderedDict()

    async def find(self, uri: str, artist: str, title: str) -> Art | None:
        key = f"{uri}|{artist}|{title}"
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        art, sure = None, True
        m = _SONG.match(uri)
        server = self.servers[m.group(1)] if m else None
        if m and server:
            try:
                art = await self._subsonic(server, m.group(2))
            except SourceDown as e:
                log.warning("library cover for %s: %s", uri, e)
                sure = False
        if art is None and artist and title:
            try:
                art = await self._deezer(artist, title)
            except SourceDown as e:
                log.warning("deezer cover for %s - %s: %s", artist, title, e)
                sure = False
        if not sure:
            return art
        self._cache[key] = art
        while len(self._cache) > CACHE_SIZE:
            self._cache.popitem(last=False)
        return art

    async def _subsonic(self, server: SubsonicCreds, song_id: str) -> Art | None:
        base = server.url.rstrip("/") + "/rest/"
        try:
            r = await self.http.get(base + "getSong", params={**subsonic_params(server), "id": song_id}, timeout=10)
            cover_id = r.json()["subsonic-response"]["song"].get("coverArt")
            if not cover_id:
                return None
            r = await self.http.get(base + "getCoverArt", params={**subsonic_params(server), "id": cover_id, "size": 600}, timeout=15)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            raise SourceDown(type(e).__name__) from e  # not its text: the address carries the login
        if r.status_code >= 500:
            raise SourceDown(f"HTTP {r.status_code}")
        ctype = r.headers.get("content-type", "").split(";")[0]
        if r.status_code != 200 or not ctype.startswith("image/"):
            return None
        return Art(data=r.content, content_type=ctype)

    async def _deezer(self, artist: str, title: str) -> Art | None:
        for q in (f'artist:"{artist}" track:"{title}"', f"{artist} {title}"):
            try:
                r = await self.http.get(DEEZER_SEARCH, params={"q": q[:200], "limit": 1}, timeout=10)
                hits = r.json().get("data") or []
            except (httpx.HTTPError, ValueError, AttributeError) as e:
                raise SourceDown(type(e).__name__) from e
            cover = hits and (hits[0].get("album") or {}).get("cover_big")
            if cover:
                return Art(url=cover)
        return None
