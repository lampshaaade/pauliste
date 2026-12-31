"""Turn the text an app shares into a typed link reference."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, urlparse

Kind = Literal[
    "spotify_track",
    "spotify_other",
    "deezer_track",
    "deezer_other",
    "deezer_short",
    "youtube",
    "subsonic_share",
    "navidrome_share",
    "unknown",
]

_URL = re.compile(r"https?://[^\s<>\"']+")
_TRAILING = ".,;:!?)»"


@dataclass(frozen=True)
class LinkRef:
    kind: Kind
    id: str
    url: str


def _segments(path: str) -> list[str]:
    return [s for s in path.split("/") if s]


def parse_link(text: str, subsonic_url: str | None = None, navidrome_url: str | None = None) -> LinkRef | None:
    m = _URL.search(text or "")
    if not m:
        return None
    url = m.group(0).rstrip(_TRAILING)
    u = urlparse(url)
    host = (u.hostname or "").lower()
    segs = _segments(u.path)

    servers: list[tuple[Kind, str | None]] = [("navidrome_share", navidrome_url), ("subsonic_share", subsonic_url)]
    for share, server in servers:
        if not server:
            continue
        base = urlparse(server)
        base_segs = _segments(base.path)
        if host == (base.hostname or "").lower() and segs[: len(base_segs)] == base_segs:
            rest = segs[len(base_segs):]
            if len(rest) >= 2 and rest[0] == "share":
                return LinkRef(share, rest[1], url)

    if host == "open.spotify.com":
        segs = [s for s in segs if not s.startswith("intl-")]
        if len(segs) >= 2:
            kind: Kind = "spotify_track" if segs[0] == "track" else "spotify_other"
            return LinkRef(kind, segs[1], url)
        return LinkRef("unknown", "", url)

    if host in ("deezer.page.link", "link.deezer.com", "dzr.page.link"):
        return LinkRef("deezer_short", segs[-1] if segs else "", url)

    if host.endswith("deezer.com"):
        for i, s in enumerate(segs[:-1]):
            if s == "track":
                return LinkRef("deezer_track", segs[i + 1], url)
            if s in ("album", "playlist", "artist", "show", "episode"):
                return LinkRef("deezer_other", segs[i + 1], url)
        return LinkRef("unknown", "", url)

    if host == "youtu.be" and segs:
        return LinkRef("youtube", segs[0], url)
    if host.endswith("youtube.com"):
        v = parse_qs(u.query).get("v")
        if v:
            return LinkRef("youtube", v[0], url)
        if len(segs) >= 2 and segs[0] in ("shorts", "live", "embed"):
            return LinkRef("youtube", segs[1], url)

    return LinkRef("unknown", "", url)


_MOPIDY_PLAYLIST = re.compile(r"^(spotify|youtube|yt|subidy|navidrome|subsonic|m3u|gerbeur):(playlist|album):\S+$")


def parse_playlist(text: str) -> str | None:
    """A pasted playlist/album link (or a Mopidy URI) -> Mopidy URI, else None."""
    text = (text or "").strip()
    if _MOPIDY_PLAYLIST.match(text):
        return text
    m = _URL.search(text)
    if not m:
        return None
    u = urlparse(m.group(0).rstrip(_TRAILING))
    host = (u.hostname or "").lower()
    segs = [s for s in _segments(u.path) if not s.startswith("intl-")]
    if host == "open.spotify.com" and len(segs) >= 2 and segs[0] in ("playlist", "album"):
        return f"spotify:{segs[0]}:{segs[1]}"
    if host.endswith("youtube.com"):
        lst = parse_qs(u.query).get("list")
        if lst:
            return f"youtube:playlist:{lst[0]}"
    return None
