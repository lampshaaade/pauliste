"""Thin async client for Mopidy's HTTP JSON-RPC API."""

from __future__ import annotations

import itertools
import re
from dataclasses import replace
from typing import Any

import httpx

from .models import Source, Track

_SOURCES: dict[str, Source] = {
    "spotify": "spotify",
    "youtube": "youtube",
    "yt": "youtube",
    "ytmusic": "youtube",
    "subidy": "subsonic",
    "navidrome": "subsonic",  # the second library
    "subsonic": "subsonic",
    "bandcamp": "bandcamp",
}


class MopidyError(Exception):
    """Mopidy unreachable or returned an error."""


class MopidyBusy(MopidyError):
    """Mopidy did not answer in time: busy (e.g. resolving a YouTube track), not necessarily gone."""


class MopidyLoadError(MopidyError):
    """Mopidy is fine but cannot load this URI (track unplayable)."""


NO_ALBUM = "YouTube Playlist"  # what Mopidy-YouTube says of a video without an album


def _artist_names(d: dict) -> tuple[str, ...]:
    """Every artist, the main one first. Mopidy keeps them in a set, so their order means nothing:
    the album's artists are put first, those the title names as guests (« feat. … ») last."""
    names = {a["name"] for a in d.get("artists") or [] if a.get("name")}
    main = {a.get("name") for a in (d.get("album") or {}).get("artists") or []}
    guests = re.search(r"[(\[].*|\b(feat|ft)\b.*", (d.get("name") or "").casefold())
    title = guests.group() if guests else ""
    return tuple(sorted(names, key=lambda n: (n not in main, n.casefold() in title, n.casefold(), n)))


def track_from_mopidy(d: dict) -> Track:
    uri = d["uri"]
    scheme = uri.split(":", 1)[0]
    if scheme not in _SOURCES:
        raise ValueError(f"source inconnue : {uri}")
    artists = _artist_names(d)
    album = (d.get("album") or {}).get("name") or None
    return Track(
        uri=uri,
        title=d.get("name") or uri,
        artist=artists[0] if artists else "",
        source=_SOURCES[scheme],
        duration_ms=d.get("length"),
        isrc=d.get("isrc"),
        album=None if album == NO_ALBUM else album,
        artists=artists if len(artists) > 1 else (),
    )


# Starting a YouTube track runs yt-dlp inside these calls: page, anti-bot check, then a wait
# YouTube imposes before the download (about 6 s). Mopidy is fine meanwhile, just slow.
SLOW_CALL_S = 45.0
SLOW_METHODS = frozenset({"core.playback.play", "core.tracklist.add"})


class MopidyClient:
    def __init__(self, base_url: str, http: httpx.AsyncClient, timeout: float = 10.0):
        self._url = base_url.rstrip("/") + "/mopidy/rpc"
        self._http = http
        self._timeout = timeout
        self._ids = itertools.count(1)

    async def call(self, method: str, **params: Any) -> Any:
        payload = {"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params}
        try:
            timeout = max(self._timeout, SLOW_CALL_S) if method in SLOW_METHODS else self._timeout
            r = await self._http.post(self._url, json=payload, timeout=timeout)
            r.raise_for_status()
            body = r.json()
        except httpx.TimeoutException as e:
            raise MopidyBusy(f"{method}: {e!r}") from e
        except (httpx.HTTPError, ValueError) as e:
            raise MopidyError(f"{method}: {e}") from e
        if "error" in body:
            err = body["error"]
            raise MopidyError(f"{method}: {err.get('message', err)}")
        return body.get("result")

    async def lookup(self, uri: str) -> Track | None:
        res = await self.call("core.library.lookup", uris=[uri])
        tracks = (res or {}).get(uri) or []
        if not tracks:
            return None
        try:
            track = track_from_mopidy(tracks[0])
        except ValueError:
            return None
        image = await self.image(uri)
        if image:
            track = replace(track, image=image)
        return track

    async def image(self, uri: str) -> str | None:
        """Largest image Mopidy has for a track, album or playlist URI."""
        try:
            res = await self.call("core.library.get_images", uris=[uri])
        except MopidyError:
            return None
        images = (res or {}).get(uri) or []
        if not images:
            return None
        return max(images, key=lambda i: i.get("width") or 0).get("uri")

    async def get_images(self, uris: list[str]) -> dict[str, str]:
        """Largest image per URI, for those that have one."""
        res = await self.call("core.library.get_images", uris=uris)
        out = {}
        for uri, images in (res or {}).items():
            if images:
                out[uri] = max(images, key=lambda i: i.get("width") or 0).get("uri")
        return out

    async def search(self, query: dict[str, list[str]], uris: list[str]) -> list[Track]:
        res = await self.call("core.library.search", query=query, uris=uris, exact=False)
        out: list[Track] = []
        for result in res or []:
            for t in result.get("tracks") or []:
                try:
                    out.append(track_from_mopidy(t))
                except ValueError:
                    pass
        return out

    async def load_and_play(self, uri: str) -> int:
        """Play this now, forgetting the rest. Returns its tracklist id."""
        await self.call("core.tracklist.clear")
        added = await self.call("core.tracklist.add", uris=[uri])
        if not added:
            raise MopidyLoadError(f"impossible de charger {uri}")
        await self.call("core.playback.play", tlid=added[0]["tlid"])
        return added[0]["tlid"]

    async def length(self) -> int:
        """Tracks in its list: none after a restart."""
        return await self.call("core.tracklist.get_length") or 0

    async def enqueue(self, uri: str) -> int | None:
        """Put a track after the others: Mopidy downloads it ahead (YouTube) and plays it without a gap."""
        added = await self.call("core.tracklist.add", uris=[uri])
        return added[0]["tlid"] if added else None

    async def keep_after_current(self, uris: list[str]) -> None:
        """Make these the tracks after the current one, for Mopidy-YouTube to download them ahead.
        Single mode: Mopidy stops at the end of the current track and never plays them by itself."""
        await self.call("core.tracklist.set_single", value=True)
        current = await self.call("core.playback.get_current_tlid")
        if current is None:
            return
        tl = await self.call("core.tracklist.get_tl_tracks") or []
        at = next((n for n, t in enumerate(tl) if t["tlid"] == current), None)
        if at is None:
            return
        after = tl[at + 1:]
        same = 0
        while same < min(len(after), len(uris)) and after[same]["track"]["uri"] == uris[same]:
            same += 1
        stale = [t["tlid"] for t in tl[:at]] + [t["tlid"] for t in after[same:]]
        if stale:
            await self.call("core.tracklist.remove", criteria={"tlid": stale})
        for uri in uris[same:]:  # one by one: each takes seconds, and a pause or a skip goes in between
            await self.call("core.tracklist.add", uris=[uri])

    async def dequeue(self, tlids: list[int]) -> None:
        if tlids:
            await self.call("core.tracklist.remove", criteria={"tlid": tlids})

    async def play_tlid(self, tlid: int) -> bool:
        """Play a track put with enqueue(). False if Mopidy has forgotten it."""
        if await self.call("core.tracklist.index", tlid=tlid) is None:
            return False
        await self.call("core.playback.play", tlid=tlid)
        return True

    async def current_tlid(self) -> int | None:
        return await self.call("core.playback.get_current_tlid")

    async def stop(self) -> None:
        await self.call("core.playback.stop")

    async def seek(self, ms: int) -> bool:
        """False when the track cannot be moved in (some streams)."""
        return bool(await self.call("core.playback.seek", time_position=ms))

    async def pause(self) -> None:
        await self.call("core.playback.pause")

    async def resume(self) -> None:
        await self.call("core.playback.resume")

    async def state(self) -> str:
        return await self.call("core.playback.get_state")

    async def position_ms(self) -> int:
        return (await self.call("core.playback.get_time_position")) or 0

    async def current_uri(self) -> str | None:
        t = await self.call("core.playback.get_current_track")
        return t.get("uri") if t else None

    async def get_volume(self) -> int:
        return (await self.call("core.mixer.get_volume")) or 0

    async def set_volume(self, level: int) -> None:
        await self.call("core.mixer.set_volume", volume=max(0, min(100, int(level))))

    async def list_playlists(self) -> list[dict]:
        """Playlists Mopidy knows (the host's Spotify and Subsonic playlists)."""
        refs = await self.call("core.playlists.as_list")
        return [{"uri": r["uri"], "name": r.get("name") or r["uri"]} for r in refs or []]

    async def playlist_name(self, uri: str) -> str | None:
        pl = await self.call("core.playlists.lookup", uri=uri)
        return pl.get("name") if pl else None

    async def expand(self, uri: str) -> list[str]:
        items = await self.call("core.playlists.get_items", uri=uri)
        if items:
            return [i["uri"] for i in items]
        res = await self.call("core.library.lookup", uris=[uri])
        return [t["uri"] for t in (res or {}).get(uri) or []]
