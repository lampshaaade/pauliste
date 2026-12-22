"""Finds the category of a track on a Gerbeur site.

The site only has its list of categories. Members' own choices for the same artist come first
(see gerbeur_publish.py); this module asks public music databases for the others: MusicBrainz,
whose genres are precise, then iTunes. No answer, or one too vague ("electronic"): no category.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import Counter
from typing import Awaitable, Callable

import httpx

from .match import _words

log = logging.getLogger(__name__)

MUSICBRAINZ = "https://musicbrainz.org/ws/2/artist"
ITUNES = "https://itunes.apple.com/search"
PAUSE_S = {MUSICBRAINZ: 1.1, ITUNES: 3.0}  # what they accept: one request per second, 20 per minute
TRIES = 4  # it often answers that it is busy
FAILURES = 3  # in a row: that database is left alone for this evening

# The first line that fits a genre gives its category: "trip hop" is not hip-hop, nor "garage rock" garage.
_RULES = [(re.compile(p), slug) for p, slug in (
    (r"trip.?hop|downtempo", "trip-hop"),
    (r"hip.?hop|\brap\b|\btrap\b|boom bap|g.funk|\bgrime\b", "hip-hop"),
    (r"drum.?(and|n|&).{0,2}bass|\bd ?n ?b\b", "drum-and-bass"),
    (r"\bjungle\b", "jungle"),
    (r"footwork|\bjuke\b", "footwork"),
    (r"dubstep", "dubstep"),
    (r"techno", "techno"),
    (r"garage (rock|punk)", "rock"),
    (r"garage|2.step", "garage"),
    (r"house", "house"),
    (r"\bdub\b", "dub"),
    (r"reggae|\bska\b|dancehall|rocksteady|ragga", "reggae"),
    (r"(uk|future) bass|bass music|bassline", "bass"),
    (r"punk", "punk"),
    (r"(folk|blues|jazz|funk|soul|pop) rock", "rock"),
    (r"disco", "disco"),
    (r"jazz|\bbop\b|bossa", "jazz"),
    (r"funk", "funk"),
    (r"soul|r&b|r ?n ?b|rhythm (and|&) blues|motown", "soul"),
    (r"blues", "blues"),
    (r"folk|singer.songwriter|americana", "folk"),
    (r"pop\b|chanson", "pop"),
    (r"rock|metal|grunge|shoegaze", "rock"),
)]
_TOGETHER = re.compile(r"\s+(?:&|x|vs\.?|feat\.?|ft\.?|featuring|with|and|et)\s+|\s*[,/;]\s*", re.I)


def slug_of(genre: str) -> str | None:
    g = genre.casefold()
    return next((slug for rule, slug in _RULES if rule.search(g)), None)


def best(genres: list[tuple[str, int]], allowed: set[str]) -> str | None:
    """The category with the most votes among those the site has."""
    votes: Counter[str] = Counter()
    for name, count in genres:
        slug = slug_of(name)
        if slug in allowed:
            votes[slug] += max(0, count)
    top = votes.most_common(1)
    return top[0][0] if top and top[0][1] > 0 else None


def same_name(a: str, b: str) -> bool:
    return "".join(_words(a)) == "".join(_words(b))


def names(artist: str) -> list[str]:
    """The artist as written, then the first of several."""
    first = _TOGETHER.split(artist)[0].strip()
    return [artist] + ([first] if first and first != artist else [])


class Genres:
    def __init__(self, http: httpx.AsyncClient, sleep: Callable[[float], Awaitable] = asyncio.sleep):
        self.http = http
        self._sleep = sleep
        self._artists: dict[str, list[tuple[str, int]]] = {}
        self._failed: Counter[str] = Counter()
        self._last: dict[str, float] = {}

    def begin(self) -> None:
        """A new evening: databases that were down get another chance."""
        self._failed.clear()

    async def find(self, artist: str, title: str, allowed: set[str]) -> str | None:
        if not artist:
            return None
        for name in names(artist):
            slug = best(await self._musicbrainz(name), allowed)
            if slug:
                return slug
        return best(await self._itunes(artist, title), allowed)

    async def _get(self, url: str, params: dict, tries: int) -> dict | None:
        if self._failed[url] >= FAILURES:
            return None
        for _ in range(tries):
            wait = self._last.get(url, float("-inf")) + PAUSE_S[url] - time.monotonic()
            if wait > 0:
                await self._sleep(wait)
            self._last[url] = time.monotonic()
            try:
                r = await self.http.get(url, params=params, timeout=10, follow_redirects=True)
                if r.status_code == 200:
                    data = r.json()
                    if isinstance(data, dict):
                        self._failed[url] = 0
                        return data
                if r.status_code not in (429, 503):
                    break
            except (httpx.HTTPError, ValueError):
                pass
        self._failed[url] += 1
        log.info("no genre from %s", url)
        return None

    async def _musicbrainz(self, artist: str) -> list[tuple[str, int]]:
        key = "".join(_words(artist))
        if key in self._artists:
            return self._artists[key]
        quoted = artist.replace("\\", " ").replace('"', " ")
        data = await self._get(MUSICBRAINZ, {"query": f'artist:"{quoted}"', "fmt": "json", "limit": 8}, TRIES)
        if data is None:
            return []  # not remembered: asked again next time
        found: list[tuple[str, int]] = []
        for a in data.get("artists") or []:  # several artists may share a name: the best known one
            tags = [(t["name"], t.get("count") or 0) for t in a.get("tags") or []]
            if same_name(a.get("name", ""), artist) and sum(n for _, n in tags) > sum(n for _, n in found):
                found = tags
        self._artists[key] = found
        return found

    async def _itunes(self, artist: str, title: str) -> list[tuple[str, int]]:
        data = await self._get(ITUNES, {"term": f"{artist} {title}"[:200], "entity": "song", "limit": 5, "country": "US"}, 1)
        wanted = {"".join(_words(n)) for n in names(artist)}
        return [(s.get("primaryGenreName") or "", 1) for s in (data or {}).get("results") or []
                if wanted & {"".join(_words(n)) for n in names(s.get("artistName") or "")}]
