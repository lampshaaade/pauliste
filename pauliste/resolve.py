"""Resolve a shared link into a Track that Mopidy can play."""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass, replace
from itertools import zip_longest
from typing import Literal, Protocol

import httpx

from .links import LinkRef, parse_link
from .match import best_match
from .models import Track
from .mopidy import MopidyError

# Track URIs a guest may add directly (search results). Nothing else reaches Mopidy.
_TRACK_URI = re.compile(r"^(spotify:track:[A-Za-z0-9]+|youtube:video:[A-Za-z0-9_-]+|(?:subidy|navidrome):song:[A-Za-z0-9_-]+)$")
SEARCH_LIMIT = 10
SEARCH_ENOUGH = 5  # YouTube is only asked when Spotify + Subsonic found fewer than this
# "subsonic" is the library: both servers in one request, which Mopidy sends to them at the same time.
# Mopidy ignores the one that is not set up.
SEARCH_SOURCES = {"spotify": ["spotify:"], "subsonic": ["navidrome:", "subidy:"], "youtube": ["youtube:"]}

ErrorCode = Literal["not_a_track", "not_found", "unsupported", "no_youtube"]


class ResolveError(Exception):
    def __init__(self, code: ErrorCode, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


@dataclass(frozen=True)
class SubsonicCreds:
    url: str
    user: str
    password: str


def subsonic_params(creds: SubsonicCreds) -> dict:
    """Subsonic's token login: the password itself never travels."""
    salt = secrets.token_hex(6)
    token = hashlib.md5((creds.password + salt).encode()).hexdigest()
    return {"u": creds.user, "t": token, "s": salt, "v": "1.16.1", "c": "pauliste", "f": "json"}


class Library(Protocol):
    async def lookup(self, uri: str) -> Track | None: ...
    async def search(self, query: dict[str, list[str]], uris: list[str]) -> list[Track]: ...
    async def get_images(self, uris: list[str]) -> dict[str, str]: ...


class Resolver:
    def __init__(self, mopidy: Library, http: httpx.AsyncClient, subsonic: SubsonicCreds | None = None,
                 navidrome: SubsonicCreds | None = None):
        self.mopidy = mopidy
        self.http = http
        self.subsonic = subsonic
        self.navidrome = navidrome

    async def resolve(self, ref: LinkRef) -> Track:
        kind = ref.kind
        if kind in ("spotify_other", "deezer_other"):
            raise ResolveError("not_a_track")
        if kind == "unknown":
            raise ResolveError("unsupported")
        if kind == "spotify_track":
            return await self.to_youtube(await self._lookup(f"spotify:track:{ref.id}"))
        if kind == "youtube":
            return await self._lookup(f"youtube:video:{ref.id}")
        if kind == "deezer_short":
            return await self._deezer_short(ref)
        if kind == "deezer_track":
            return await self._deezer(ref.id)
        if kind == "subsonic_share":
            return await self._share(self.subsonic, "subidy", ref.id)
        if kind == "navidrome_share":
            return await self._share(self.navidrome, "navidrome", ref.id)
        raise ResolveError("unsupported")

    async def resolve_uri(self, uri: str) -> Track:
        """A track URI picked from search results."""
        if not _TRACK_URI.match(uri):
            raise ResolveError("unsupported")
        track = await self._lookup(uri)
        return await self.to_youtube(track) if track.source == "spotify" else track

    async def search(self, text: str, source: str | None = None, gone=None) -> list[Track]:
        """Spotify first, then the library (Navidrome and Subsonic), then YouTube only if still short of results; or one
        source only (SEARCH_SOURCES). Raises MopidyError only if every source asked failed.
        gone: async, true once the guest has typed on. Mopidy does one thing at a time: no use keeping it busy."""
        if source is not None and source not in SEARCH_SOURCES:
            raise ValueError(f"unknown search source: {source}")
        sources = [SEARCH_SOURCES[source]] if source else list(SEARCH_SOURCES.values())
        found: list[Track] = []
        seen_uri: set[str] = set()
        seen_song: set[tuple[str, str]] = set()
        failures = asked = 0
        for source in sources:
            if source == SEARCH_SOURCES["youtube"] and len(found) >= SEARCH_ENOUGH:
                break
            if asked and gone and await gone():
                return []
            asked += 1
            try:
                hits = await self.mopidy.search({"any": [text]}, source)
            except MopidyError:
                failures += 1
                continue
            for t in _alternate(hits):
                song = _song(t)
                if t.uri in seen_uri or song in seen_song:
                    continue
                seen_uri.add(t.uri)
                seen_song.add(song)
                found.append(t)
        if asked and failures == asked:
            raise MopidyError("search: every source failed")
        found = found[:SEARCH_LIMIT]
        missing = [t.uri for t in found if not t.image]
        if missing:
            try:
                images = await self.mopidy.get_images(missing)
            except MopidyError:
                images = {}
            found = [t if t.image or t.uri not in images else _with_image(t, images[t.uri]) for t in found]
        return found

    async def to_youtube(self, track: Track) -> Track:
        """The track as the guest knows it, played from its YouTube version.
        Spotify refuses its audio to Mopidy (librespot issue 1649)."""
        query = f"{track.artist} {track.title}".strip()
        match = best_match(track, await self.mopidy.search({"any": [query]}, ["youtube:"]))
        if match is None:
            raise ResolveError("no_youtube", query)
        return replace(
            track,
            uri=match.uri,
            duration_ms=match.duration_ms,
            source="youtube",
            image=track.image or match.image,
            album=track.album or match.album,
            origin=track.uri if track.source == "spotify" else None,
        )

    async def _lookup(self, uri: str) -> Track:
        track = await self.mopidy.lookup(uri)
        if track is None:
            raise ResolveError("not_found", uri)
        return track

    async def _deezer_short(self, ref: LinkRef) -> Track:
        try:
            r = await self.http.get(ref.url, follow_redirects=True, timeout=10)
        except httpx.HTTPError as e:
            raise ResolveError("not_found", str(e)) from e
        final = parse_link(str(r.url))
        if final is None or final.kind == "deezer_short":
            raise ResolveError("unsupported")
        return await self.resolve(final)

    async def _deezer(self, deezer_id: str) -> Track:
        try:
            r = await self.http.get(f"https://api.deezer.com/track/{deezer_id}", timeout=10)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise ResolveError("not_found", str(e)) from e
        if "error" in data or "title" not in data:
            raise ResolveError("not_found", f"deezer {deezer_id}")
        names = tuple(dict.fromkeys(c["name"] for c in data.get("contributors") or [] if c.get("name")))
        return await self.to_youtube(Track(
            uri="deezer:" + deezer_id,
            title=data["title"],
            artist=(data.get("artist") or {}).get("name", ""),
            source="youtube",
            duration_ms=int(data.get("duration") or 0) * 1000 or None,
            image=(data.get("album") or {}).get("cover_big"),
            album=(data.get("album") or {}).get("title"),
            artists=names if len(names) > 1 else (),
        ))

    async def _share(self, server: SubsonicCreds | None, scheme: str, share_id: str) -> Track:
        if not server:
            raise ResolveError("unsupported")
        params = subsonic_params(server)
        try:
            r = await self.http.get(f"{server.url.rstrip('/')}/rest/getShares", params=params, timeout=10)
            data = r.json()["subsonic-response"]
        except (httpx.HTTPError, ValueError, KeyError) as e:
            raise ResolveError("not_found", str(e)) from e
        for share in (data.get("shares") or {}).get("share") or []:
            if share.get("id") == share_id or str(share.get("url", "")).rstrip("/").endswith(f"/share/{share_id}"):
                entries = share.get("entry") or []
                if len(entries) != 1:
                    raise ResolveError("not_a_track")
                return await self._lookup(f"{scheme}:song:{entries[0]['id']}")
        raise ResolveError("not_found", f"partage {share_id}")


def _song(t: Track) -> tuple[str, str]:
    return t.artist.casefold().strip(), t.title.casefold().strip()


def _alternate(hits: list[Track]) -> list[Track]:
    """Navidrome's and Subsonic's songs in turn, since the list is cut short and one server would hide
    the other. A song on both is kept from Navidrome. Hits from one server only stay as they are."""
    navi = [t for t in hits if t.uri.startswith("navidrome:")]
    known = {_song(t) for t in navi}
    rest = [t for t in hits if not t.uri.startswith("navidrome:") and _song(t) not in known]
    return [t for pair in zip_longest(navi, rest) for t in pair if t is not None]


def _with_image(track: Track, image: str) -> Track:
    return replace(track, image=image)
