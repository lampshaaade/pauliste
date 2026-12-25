"""Pick the YouTube version of a track known from Spotify or Deezer."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import replace

from .models import Track

MIN_TITLE = 0.6
MIN_ARTIST = 0.5  # more than that: « DJ Snake » is not « DJ Khaled »
MAX_GAP_S = 15
MAX_GAP_RATIO = 0.08
GAP_STEP_S = 4  # smaller differences are ties: YouTube's own order decides
VERSION_WORDS = {
    "live", "remix", "rmx", "karaoke", "cover", "tribute", "instrumental", "acoustic", "acoustique",
    "sped", "slowed", "nightcore", "lullaby", "8d", "extended", "reprise", "demo", "mixx",
}

EDITION_WORDS = {"remaster", "remastered", "version", "edit", "mix", "mono", "stereo", "radio", "single", "edition"}
VIDEO_WORDS = {"official", "officiel", "officielle", "music", "video", "audio", "clip", "lyrics", "lyric", "paroles", "hd", "hq", "4k",
               "visualizer", "visualiser"}
PLAIN_WORDS = {"audio", "lyrics", "lyric", "paroles", "visualizer", "visualiser"}  # little to see: taken last


# French and English. Not « un », « une »: mostly articles (« Un autre monde »)
NUMBERS = {word: n for n, words in {
    0: "zero", 1: "one", 2: "deux two", 3: "trois three", 4: "quatre four", 5: "cinq five", 6: "six", 7: "sept seven",
    8: "huit eight", 9: "neuf nine", 10: "dix ten", 11: "onze eleven", 12: "douze twelve", 13: "treize thirteen",
    14: "quatorze fourteen", 15: "quinze fifteen", 16: "seize sixteen", 17: "seventeen", 18: "eighteen", 19: "nineteen",
    20: "vingt twenty", 30: "trente thirty", 40: "quarante forty", 50: "cinquante fifty", 60: "soixante sixty",
    70: "seventy", 80: "eighty", 90: "ninety", 100: "cent hundred", 1000: "mille thousand",
}.items() for word in words.split()}


def _spelled(s: str) -> list[str]:
    s = unicodedata.normalize("NFKD", s.casefold()).replace("'", "").replace("’", "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.findall(r"\w+", s) or s.split()


def _words(s: str) -> list[str]:
    """Words of s, numbers in digits: « Trois nuits » and « 3 nuits », « Twenty-One » and « 21 »."""
    out: list[str] = []
    tens = 0  # 20 to 90 just read in words: a unit in words may follow
    for word in _spelled(s):
        n = NUMBERS.get(word)
        if tens and n is not None and 0 < n < 10:
            out[-1] = str(tens + n)
        else:
            out.append(word if n is None else str(n))
        tens = n if n is not None and 20 <= n < 100 and out[-1] == str(n) else 0
    return out


def _bare(title: str) -> str:
    """Without what is in brackets, brackets inside brackets included."""
    while (less := re.sub(r"\([^()\[\]]*\)|\[[^()\[\]]*\]", " ", title)) != title:
        title = less
    return title


def _core(title: str, credits=()) -> set[str]:
    """Words of the title without « (feat. …) », « [Radio Edit] » or « - Remastered », nor the
    artist YouTube videos often start with: « ABBA - Dancing Queen »."""
    artist, dash, song = _bare(title).partition(" - ")
    words = set(_words(song))
    # « Iron Maiden - 2015 Remaster » is the song Iron Maiden
    if dash and words and not words & (VERSION_WORDS | EDITION_WORDS) and set() < set(_words(artist)) <= set(_words(" ".join(credits))):
        title = song
    return set(_words(re.sub(r" - .*$", " ", _bare(title)))) or set(_words(title))


def _version(title: str) -> set[str]:
    return VERSION_WORDS & set(_words(title))


def _credited(track: Track, words: set[str]) -> bool:
    """One of the track's artists is among these words. One is enough: Spotify, Deezer and YouTube
    do not list the same guests, nor in the same order."""
    names = [set(_words(n)) for n in track.credits]
    names = [n - {"the"} or n for n in names]
    return any(n and len(n & words) / len(n) > MIN_ARTIST for n in names)


def _own_channel(song: Track, other: Track) -> bool:
    """other comes from the channel of one of song's artists, its name in one word: « AbbaVEVO »."""
    channels = {re.sub(r"^official|(vevo|official|officiel|music|channel|tv)$", "", "".join(_spelled(c))) for c in other.credits}
    return bool(channels & {"".join(_spelled(a)) for a in song.credits} - {""})


def best_match(wanted: Track, candidates: list[Track]) -> Track | None:
    """Best of the candidates (in YouTube order), None if none is reliable."""
    version = _version(wanted.title)
    has_artist = bool(_words(" ".join(wanted.credits)))
    ranked = []
    for rank, c in enumerate(candidates):
        names = (*wanted.credits, *c.credits)
        title, other = _core(wanted.title, names), _core(c.title, names)
        if not title or not other or len(title & other) / max(len(title), len(other)) < MIN_TITLE:
            continue
        if any(w.isdigit() for w in title ^ other):  # « Part 1 » is not « Part 2 »
            continue
        if has_artist and not _credited(wanted, set(_words(" ".join(c.credits)))):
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
    artist = set(_words(" ".join(song.credits)))
    version = _version(song.title)
    if not artist or version != _version(other.title):
        return False
    if not _own_channel(song, other) and not _credited(song, set(_words(" ".join((*other.credits, other.title))))):
        return False
    if version:  # two remixes only differ inside the brackets
        title, rest = set(_words(song.title)), set(_words(other.title))
    else:
        title, rest = _core(song.title, (*song.credits, *other.credits)), set(_words(re.sub(r" - remaster.*$", " ", _bare(other.title), flags=re.I)))
    return title <= rest and not rest - title - artist - VIDEO_WORDS


def same_song(a: Track, b: Track) -> bool:
    """Same song and version, whatever the source or the video."""
    return _is(a, b) or _is(b, a)


def official_clips(wanted: Track, candidates: list[Track]) -> list[Track]:
    """The official videos of this song, best first, whatever their length: a clip often has its own edit.
    Only the picture is used, so an extended version will do for want of another."""
    def version(t: Track) -> set[str]:
        return _version(t.title) - {"extended"}

    def plain(t: Track) -> Track:
        return replace(t, title=re.sub(r"\bextended\b", " ", t.title, flags=re.I), duration_ms=None)

    found = [c for c in candidates if version(c) == version(wanted)
             and (same_song(plain(wanted), plain(c)) or best_match(plain(wanted), [plain(c)]))]
    return sorted(found, key=lambda c: (
        c.uri != wanted.uri, _version(c.title) != _version(wanted.title), bool(PLAIN_WORDS & (set(_words(c.title)) - set(_words(wanted.title))))))
