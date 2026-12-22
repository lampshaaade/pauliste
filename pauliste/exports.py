"""The evening or someone's likes as a file, or as a YouTube playlist link."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import logging
import re
import time
from datetime import datetime, timedelta, timezone

from .history import History
from .i18n import tr
from .models import Track
from .mopidy import MopidyError
from .resolve import ResolveError, Resolver

log = logging.getLogger(__name__)

LINK_MAX = 50  # YouTube keeps the first 50 videos of such a link
LOOKUP_BUDGET_S = 20.0  # songs of the Subsonic library are searched on YouTube, within this time
RETRY_S = 600  # a song not found is searched again after that long
TRIES = 2  # searches without an answer before a song counts as not found
FAILURES_IN_A_ROW = 3  # then YouTube or the player is down: stop there
_VIDEO = re.compile(r"^(?:youtube|yt):video:([A-Za-z0-9_-]{11})$")


def youtube_id(row: dict) -> str | None:
    m = _VIDEO.match(row["uri"])
    return m.group(1) if m else row.get("youtube_id")


def known_ids(rows: list[dict]) -> list[str]:
    return list(dict.fromkeys(vid for r in rows if (vid := youtube_id(r))))


def ids_key(ids: list[str]) -> str:
    """Tells whether a saved playlist still has the same tracks."""
    return hashlib.sha1(",".join(ids).encode()).hexdigest()


def link_of(row: dict) -> str:
    vid = youtube_id(row)
    return f"https://youtu.be/{vid}" if vid else ""


def playlist_links(ids: list[str]) -> list[tuple[str, int]]:
    """(address, number of tracks): opens a YouTube playlist, no account needed."""
    chunks = [ids[i:i + LINK_MAX] for i in range(0, len(ids), LINK_MAX)]
    return [("https://www.youtube.com/watch_videos?video_ids=" + ",".join(c), len(c)) for c in chunks]


def local_time(at: float, offset_min: int) -> datetime:
    return datetime.fromtimestamp(at, timezone(timedelta(minutes=offset_min)))


def added_by(row: dict) -> str:
    return row["guest_name"] or (tr("Playlist : {name}", name=row["playlist"]) if row["playlist"] else tr("Playlist de secours"))


def _cell(value) -> str:
    text = str(value or "")
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text  # never a formula


def to_csv(rows: list[dict], offset_min: int) -> str:
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\r\n", quoting=csv.QUOTE_ALL)
    w.writerow(["title", "artist", "album", "isrc", "played_at", "added_by", "likes", "link"])
    for r in rows:
        w.writerow([_cell(r["title"]), _cell(r["artist"]), _cell(r["album"]), _cell(r["isrc"]),
                    local_time(r["played_at"], offset_min).strftime("%Y-%m-%d %H:%M"), _cell(added_by(r)),
                    r["likes"], link_of(r)])
    return "\ufeff" + out.getvalue()  # the mark Excel needs to read accents


def to_text(heading: str, rows: list[dict], offset_min: int) -> str:
    lines = [heading, ""]
    for n, r in enumerate(rows, 1):
        lines.append(f"{n}. " + " – ".join(p for p in (r["artist"], r["title"]) if p))
        about = [r["album"], local_time(r["played_at"], offset_min).strftime("%H:%M"), added_by(r), link_of(r)]
        lines.append("   " + " · ".join(p for p in about if p))
    return "\n".join(lines) + "\n"


class YouTubeMatcher:
    """Finds the YouTube version of the tracks that are not from YouTube, and remembers it."""

    def __init__(self, history: History, resolver: Resolver, budget_s: float = LOOKUP_BUDGET_S):
        self.history = history
        self.resolver = resolver
        self.budget_s = budget_s
        self._missed: dict[str, float] = {}  # uri -> when it was not found
        self._tries: dict[str, int] = {}  # uri -> searches without an answer
        self._lock = asyncio.Lock()  # one export searches at a time: the players come first

    async def match(self, rows: list[dict]) -> tuple[list[str], list[dict], int]:
        """(video ids in order, tracks not on YouTube, tracks not searched yet)"""
        try:
            async with asyncio.timeout(self.budget_s), self._lock:
                failures = 0
                # those that failed before go last: one bad song must not use up the time of all the others
                for row in sorted(rows, key=lambda r: self._tries.get(r["uri"], 0)):
                    if youtube_id(row) or self._recently_missed(row["uri"]):
                        continue
                    failures = 0 if await self._search(row, rows) else failures + 1
                    if failures >= FAILURES_IN_A_ROW:
                        break
        except TimeoutError:
            log.info("youtube search for an export cut short")
        missing, pending = [], 0
        for row in rows:
            if youtube_id(row):
                continue
            if self._recently_missed(row["uri"]):
                missing.append({"title": row["title"], "artist": row["artist"]})
            else:
                pending += 1
        return known_ids(rows), missing, pending

    def _recently_missed(self, uri: str) -> bool:
        return time.monotonic() - self._missed.get(uri, float("-inf")) < RETRY_S

    async def _search(self, row: dict, rows: list[dict]) -> bool:
        """False when the search got no answer."""
        uri = row["uri"]
        self._tries[uri] = self._tries.get(uri, 0) + 1  # counted first: the time may run out
        if self._tries[uri] >= TRIES:
            self._missed[uri] = time.monotonic()  # unless this last try finds it
        track = Track(row["uri"], row["title"], row["artist"], row["source"], row["duration_ms"])
        try:
            found = _VIDEO.match((await self.resolver.to_youtube(track)).uri)
        except MopidyError:
            return False
        except ResolveError:
            found = None
        self._tries.pop(uri, None)
        if not found:
            self._missed[uri] = time.monotonic()
            return True
        self._missed.pop(uri, None)
        self.history.set_youtube_id(row["uri"], found.group(1))
        for r in rows:
            if r["uri"] == row["uri"]:
                r["youtube_id"] = found.group(1)
        return True
