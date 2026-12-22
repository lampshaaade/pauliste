"""Optional: publishes an evening as a playlist on a Gerbeur site, in the host's name.

Goes through the site's MCP address, which holds the key of the host's account: it is never
logged nor sent to a page. A playlist there holds posts, one per link, so a track nobody posted
yet is posted first. Everything can be run again: what is already there is found, not doubled.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections import Counter
from typing import Awaitable, Callable
from urllib.parse import urlsplit

import httpx

from .exports import YouTubeMatcher, youtube_id
from .genres import Genres, same_name
from .history import History
from .match import VERSION_WORDS, VIDEO_WORDS, _words

log = logging.getLogger(__name__)

CHOICES = ("guests", "all", "likes")
MAX_PAGES = 100
MATCH_ROUNDS = 20
WAITS = 5  # times the site may ask to slow down, for one request
REFUSED_IN_A_ROW = 3  # then it is not about the track
_BANDCAMP = "bandcamp:track:"
_VERSION = VERSION_WORDS | VIDEO_WORDS | {"remaster", "remastered", "version", "edit", "radio", "session", "mix", "original", "at", "from", "the", "in"}


class PublishError(Exception):
    """signed_out or network. Never carries the address."""


class Refused(Exception):
    """The site answered no to this request, in its own words."""


class _Hide(logging.Filter):
    """httpx logs every address it calls."""

    def __init__(self, secret: str):
        super().__init__()
        self.secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        return self.secret not in record.getMessage()


class GerbeurAccount:
    def __init__(self, url: str, http: httpx.AsyncClient, sleep: Callable[[float], Awaitable] = asyncio.sleep):
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("GERBEUR_MCP_URL : adresse https attendue / https address expected")
        self.site = parts.hostname
        self._url = url
        self._http = http
        self._sleep = sleep
        logger = logging.getLogger("httpx")
        if not any(isinstance(f, _Hide) and f.secret == url for f in logger.filters):
            logger.addFilter(_Hide(url))

    async def call(self, tool: str, **arguments) -> dict:
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
        for _ in range(WAITS):
            try:
                r = await self._http.post(self._url, json=body, headers=headers, timeout=45, follow_redirects=False)
            except httpx.HTTPError:
                raise PublishError("network") from None
            if r.status_code != 429:
                break
            wait = r.headers.get("retry-after", "")
            await self._sleep(min(60, int(wait)) if wait.isdigit() else 10)
        if r.status_code in (401, 403, 404):  # the address was revoked
            raise PublishError("signed_out")
        try:
            if r.status_code != 200:
                raise ValueError(r.status_code)
            result = _message(r)["result"]
            text = "".join(c.get("text", "") for c in result.get("content") or [])
            if result.get("isError"):
                raise Refused(text[:200])
            data = result.get("structuredContent") or json.loads(text or "{}")
            if not isinstance(data, dict):
                raise ValueError("unexpected answer")
            return data
        except (ValueError, KeyError, TypeError, AttributeError):
            log.warning("gerbeur: %s answered HTTP %s, not understood", tool, r.status_code)
            raise PublishError("network") from None


def _message(r: httpx.Response) -> dict:
    if r.headers.get("content-type", "").startswith("text/event-stream"):
        return json.loads([line[5:] for line in r.text.splitlines() if line.startswith("data:")][-1])
    return r.json()


def choose(rows: list[dict], what: str) -> list[dict]:
    if what == "guests":
        return [r for r in rows if r["guest_id"]]
    if what == "likes":
        return [r for r in rows if r["likes"]]
    return rows


def rows_key(rows: list[dict]) -> str:
    """Tells whether tracks came since the playlist was published."""
    return hashlib.sha1("\n".join(sorted({r["uri"] for r in rows})).encode()).hexdigest()


def link_for(row: dict) -> str | None:
    if row["uri"].startswith(_BANDCAMP):
        return row["uri"].removeprefix(_BANDCAMP)
    vid = youtube_id(row)
    return f"https://www.youtube.com/watch?v={vid}" if vid else None


def _names_artist(title: str) -> bool:
    """« Daft Punk - Get Lucky », but not « F it Up - Live 2019 »."""
    _, dash, rest = title.partition(" - ")
    return bool(dash) and any(w not in _VERSION and not w.isdigit() for w in _words(rest))


def title_for(row: dict) -> str:
    """Artist - Title, as people write them there."""
    title, artist = row["title"], row["artist"] or ""
    if row["source"] == "youtube":  # often the video's name, and the channel's
        artist = artist.removesuffix(" - Topic")
        if _names_artist(title) or artist.lower() in title.lower():
            artist = ""
    return (f"{artist} - {title}" if artist else title)[:200]


class Publisher:
    """One evening at a time, in the background: a hundred tracks take minutes."""

    def __init__(self, account: GerbeurAccount, history: History, matcher: YouTubeMatcher, genres: Genres):
        self.account = account
        self.genres = genres
        self._allowed: set[str] = set()  # the categories the site has
        self._votes: dict[str, str | None] = {}  # artist -> the members' choice
        self.history = history
        self.matcher = matcher
        self.job: dict | None = None
        self.task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self.task is not None and not self.task.done()

    def view(self, evening: int, rows: list[dict]) -> dict:
        out = []
        for what in CHOICES:
            chosen = choose(rows, what)
            known = self.history.publication(evening, what)
            out.append({"what": what, "count": len({r["uri"] for r in chosen}), "url": known["url"] if known else None,
                        "current": bool(known) and known["key"] == rows_key(chosen)})
        job = self.job if self.job and self.job["evening"] == evening else None
        return {"site": self.account.site, "choices": out, "job": job, "busy": self.running}

    def start(self, evening: int, what: str, rows: list[dict], title: str, description: str) -> bool:
        """False when another one is under way."""
        if self.running:
            return False
        self.job = {"evening": evening, "what": what, "running": True, "done": 0, "total": 0,
                    "missing": [], "pending": 0, "error": None}
        self.task = asyncio.create_task(self._run(self.job, choose(rows, what), title, description))
        return True

    async def _run(self, job: dict, rows: list[dict], title: str, description: str) -> None:
        try:
            await self._publish(job, rows, title, description)
        except PublishError as e:
            job["error"] = str(e)
        except Refused as e:
            log.warning("gerbeur refused: %s", e)
            job["error"] = "refused"
        except Exception:
            log.exception("evening not published")
            job["error"] = "refused"
        finally:
            job["running"] = False

    async def _publish(self, job: dict, rows: list[dict], title: str, description: str) -> None:
        evening, what = job["evening"], job["what"]
        key = rows_key(rows)
        me = (await self.account.call("whoami")).get("handle")  # a dead address shows before the long search
        await self._match(rows)
        tracks: dict[str, dict] = {}
        for row in rows:
            link = link_for(row)
            if link:
                tracks.setdefault(link, row)
            else:
                self._missing(job, row)
        job["total"] = len(tracks)
        await self._categories()
        if not tracks:
            return
        playlist, inside = await self._playlist(evening, what, title, description)
        order: dict[str, None] = {}
        refused = in_a_row = 0
        for link, row in reversed(tracks.items()):  # each one goes on top: the first played ends up first
            try:
                dump = await self._dump(link, row, me, inside)
                if dump not in inside:
                    await self.account.call("set_in_playlist", playlist=playlist, dump=dump, included=True)
                    inside.append(dump)
                order[dump] = None
                in_a_row = 0
            except Refused as e:
                log.warning("gerbeur refused a track: %s", e)
                refused, in_a_row = refused + 1, in_a_row + 1
                self._missing(job, row)
                if in_a_row >= REFUSED_IN_A_ROW:
                    raise
            job["done"] += 1
        await self._sort(playlist, list(order)[::-1])
        if not refused:
            self.history.set_publication_key(evening, what, key)

    @staticmethod
    def _missing(job: dict, row: dict) -> None:
        entry = {"title": row["title"], "artist": row["artist"]}
        if entry not in job["missing"]:
            job["missing"].append(entry)

    async def _match(self, rows: list[dict]) -> None:
        rows = [r for r in rows if not link_for(r)]
        before = len(rows) + 1
        for _ in range(MATCH_ROUNDS):  # each round has its own time limit
            if not rows:
                return
            _, _, pending = await self.matcher.match(rows)
            if not pending or pending > before:
                return
            before = pending

    async def _contents(self, playlist: str) -> list[str]:
        ids: list[str] = []
        for page in range(1, MAX_PAGES + 1):
            data = await self.account.call("get_playlist", playlist=playlist, page=page)
            ids += [d["id"] for d in data.get("dumpList") or []]
            if not data.get("hasMore"):
                break
        return ids

    async def _playlist(self, evening: int, what: str, title: str, description: str) -> tuple[str, list[str]]:
        known = self.history.publication(evening, what)
        if known:
            try:
                return known["playlist"], await self._contents(known["playlist"])
            except Refused as e:
                if "not found" not in str(e).lower():
                    raise
                # deleted on the site since: a new one
        made = await self.account.call("create_playlist", title=title[:100], description=description, public=True)
        id_, url = made.get("id"), made.get("url") or ""
        if not id_ or urlsplit(url).scheme != "https" or urlsplit(url).hostname != self.account.site:
            log.warning("gerbeur: new playlist not understood")
            raise PublishError("network")
        self.history.set_publication(evening, what, id_, url)
        return id_, []

    async def _dump(self, link: str, row: dict, me: str | None, inside: list[str]) -> str:
        """The post of this link: the one already there, whoever posted it, or a new one."""
        found = (await self.account.call("find_link", link=link)).get("dumps") or []
        for d in found:
            if d["id"] in inside:
                return d["id"]
        for d in sorted(found, key=lambda d: d.get("poster") == me):
            if d.get("poster") != me or not (await self.account.call("get_dump", dump=d["id"])).get("private"):
                return d["id"]  # a private one of the host's would not show to the others
        category = await self._category(row)
        made = await self.account.call("create_dump", link=link, title=title_for(row),
                                       **({"categories": [category]} if category else {}))
        if not made.get("id"):
            log.warning("gerbeur: new post not understood")
            raise PublishError("network")
        return made["id"]

    async def _categories(self) -> None:
        self.genres.begin()
        self._votes = {}
        try:
            data = await self.account.call("list_categories")
            self._allowed = {c["slug"] for c in data.get("dump") or []}
        except Refused:
            self._allowed = set()  # posted without a category

    async def _category(self, row: dict) -> str | None:
        """What members chose for the same artist, or what the music databases say."""
        artist, dash, title = title_for(row).partition(" - ")
        if not self._allowed or not dash:
            return None
        key = artist.casefold()
        if key not in self._votes:
            self._votes[key] = await self._members_choice(artist)
        return self._votes[key] or await self.genres.find(artist, title, self._allowed)

    async def _members_choice(self, artist: str) -> str | None:
        try:
            found = (await self.account.call("search", query=artist)).get("dumps") or []
        except Refused:
            return None
        votes = Counter(c for d in found if same_name((d.get("title") or "").partition(" - ")[0], artist)
                        for c in d.get("categories") or [] if c in self._allowed)
        top = votes.most_common(1)
        return top[0][0] if top else None

    async def _sort(self, playlist: str, order: list[str]) -> None:
        """Tracks added on a later run belong between the others."""
        try:
            now = await self._contents(playlist)
            ours = [d for d in order if d in now]
            wanted = ours + [d for d in now if d not in ours]
            if wanted != now:
                await self.account.call("reorder_playlist", playlist=playlist, dumps=wanted)
        except Refused as e:
            log.warning("gerbeur playlist not sorted: %s", e)
