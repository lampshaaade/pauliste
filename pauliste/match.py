"""Pick the YouTube version of a track known from Spotify or Deezer."""

from __future__ import annotations

import re
import unicodedata

from .models import Track

MIN_TITLE = 0.6
MIN_ARTIST = 0.5
MAX_GAP_S = 15
MAX_GAP_RATIO = 0.08
GAP_STEP_S = 4  # smaller differences are ties: YouTube's own order decides
VERSION_WORDS = {
    "live", "remix", "rmx", "karaoke", "cover", "tribute", "instrumental", "acoustic", "acoustique",
    "sped", "slowed", "nightcore", "lullaby", "8d", "extended", "reprise", "demo", "mixx",
}

VIDEO_WORDS = {"official", "officiel", "officielle", "music", "video", "audio", "clip", "lyrics", "lyric", "paroles", "hd", "hq", "4k"}


def _words(s: str) -> list[str]:
    s = unicodedata.normalize("NFKD", s.casefold()).replace("'", "").replace("’", "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.findall(r"\w+", s) or s.split()


def _core(title: str) -> set[str]:
    """Words of the title without « (feat. …) », « [Radio Edit] » or « - Remastered »."""
    return set(_words(re.sub(r"[(\[].*?[)\]]| - .*$", " ", title))) or set(_words(title))


def _version(title: str) -> set[str]:
    return VERSION_WORDS & set(_words(title))


def best_match(wanted: Track, candidates: list[Track]) -> Track | None:
    """Best of the candidates (in YouTube order), None if none is reliable."""
    title, artist, version = _core(wanted.title), set(_words(wanted.artist)), _version(wanted.title)
    ranked = []
    for rank, c in enumerate(candidates):
        other = _core(c.title)
        if not title or not other or len(title & other) / max(len(title), len(other)) < MIN_TITLE:
            continue
        if any(w.isdigit() for w in title ^ other):  # « Part 1 » is not « Part 2 »
            continue
        if artist and len(artist & set(_words(c.artist))) / len(artist) < MIN_ARTIST:
            continue
        gap = 0.0
        if wanted.duration_ms:
            if not c.duration_ms:
                continue
            gap = abs(wanted.duration_ms - c.duration_ms) / 1000
            if gap > max(MAX_GAP_S, wanted.duration_ms / 1000 * MAX_GAP_RATIO):
                continue
        ranked.append((len(version ^ _version(c.title)), len(title ^ other), gap // GAP_STEP_S, rank, c))
    return min(ranked, key=lambda r: r[:4])[4] if ranked else None


def _is(song: Track, other: Track) -> bool:
    """other is song, possibly written YouTube's way: « ABBA - Dancing Queen (Official Video) » by AbbaVEVO."""
    artist = set(_words(song.artist))
    version = _version(song.title)
    if not artist or version != _version(other.title):
        return False
    channel = set(_words(other.artist)) | set(_words(other.title))
    if len(artist & channel) / len(artist) < MIN_ARTIST and "".join(_words(song.artist)) not in "".join(_words(other.artist)):
        return False
    if version:  # two remixes only differ inside the brackets
        title, rest = set(_words(song.title)), set(_words(other.title))
    else:
        title, rest = _core(song.title), set(_words(re.sub(r"[(\[].*?[)\]]| - remaster.*$", " ", other.title, flags=re.I)))
    return title <= rest and not rest - title - artist - VIDEO_WORDS


def same_song(a: Track, b: Track) -> bool:
    """Same song and version, whatever the source or the video."""
    return _is(a, b) or _is(b, a)
