"""Reads a Bandcamp track page, and downloads what its own player plays (MP3, 128 kbit/s)."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
from pathlib import Path

PREFIX = "bandcamp:track:"
MAX_BYTES = 200_000_000  # a DJ set of three hours; anything bigger is not a track
_DATA = re.compile(r'data-tralbum="([^"]*)"')


class PageError(Exception):
    """Not a Bandcamp track page, or a track that its artist does not let people hear."""


def page_url(uri: str) -> str | None:
    url = uri.removeprefix(PREFIX)
    return url if uri.startswith(PREFIX) and url.startswith("https://") else None


def file_key(uri: str) -> str:
    """Name of the track in the cache. Same rule in pauliste/loudness.py, which reads its loudness."""
    return "bc" + hashlib.sha1(uri.encode()).hexdigest()[:16]


def parse(text: str) -> dict:
    m = _DATA.search(text)
    if not m:
        raise PageError("no track on this page")
    try:
        data = json.loads(html.unescape(m[1]))
        track = next((t for t in data.get("trackinfo") or [] if (t.get("file") or {}).get("mp3-128")), None)
    except (ValueError, AttributeError) as e:
        raise PageError("page not understood") from e
    if track is None:
        raise PageError("no sound offered for this track")
    art = data.get("art_id")
    return {
        "title": track.get("title") or "",
        "artist": track.get("artist") or data.get("artist") or "",
        "duration_ms": int((track.get("duration") or 0) * 1000) or None,
        "image": f"https://f4.bcbits.com/img/a{int(art):010d}_10.jpg" if art else None,
        "stream": track["file"]["mp3-128"],
    }


def read(http, uri: str) -> dict:
    url = page_url(uri)
    if url is None:
        raise PageError("not a Bandcamp track address")
    r = http.get(url)
    r.raise_for_status()
    return parse(r.text)


def download(http, uri: str, folder: Path) -> Path:
    """The track's file, kept in folder. Bandcamp's sound addresses expire: the page is read again each time."""
    folder = Path(folder)
    target = folder / f"{file_key(uri)}.mp3"
    if target.exists():
        return target
    stream = read(http, uri)["stream"]
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f"{target.stem}.{os.getpid()}.part"
    size = 0
    try:
        with http.stream("GET", stream) as r, part.open("wb") as out:
            r.raise_for_status()
            for chunk in r.iter_bytes():
                size += len(chunk)
                if size > MAX_BYTES:
                    raise PageError("file too big")
                out.write(chunk)
        if not size:
            raise PageError("empty file")
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)
    return target
