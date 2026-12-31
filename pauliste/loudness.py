"""Volume levelling: one gain per track, from its loudness measured ahead of time.

Each Mopidy deck measures the YouTube and Bandcamp tracks it has downloaded and the Subsonic ones it has loaded
(deploy/mopidy/loudness.py, EBU R128)
and writes <status dir>/loudness/<video id>.json. Before a track starts, its gain brings it to
TARGET_LUFS. The gain is fixed for the whole track: nothing pumps during a song, and a soft
intro stays soft (R128 leaves quiet passages out of the measure). A track not measured yet plays
as it is.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

from .models import Track

TARGET_LUFS = -14.0  # the streaming services' level
MAX_BOOST_DB = 6.0  # a very quiet track is raised this much at most
MAX_CUT_DB = 12.0
START_MAX_S = 10.0  # silence skipped at most
MIN_KEPT_S = 30.0  # a jingle plays whole
CEILING_DB = -1.0  # a boost never takes the true peak above this

_VIDEO = re.compile(r"^(?:youtube|yt):video:([A-Za-z0-9_-]{11})$")


def file_key(uri: str) -> str | None:
    """Name of the track's file in Mopidy's cache (for Bandcamp: file_key in deploy/mopidy/bandcamp)."""
    if uri.startswith("bandcamp:track:"):
        return "bc" + hashlib.sha1(uri.encode()).hexdigest()[:16]
    if uri.startswith(("subidy:song:", "navidrome:song:")):  # streamed, no file: only its loudness has this name
        return "sb" + hashlib.sha1(uri.encode()).hexdigest()[:16]
    m = _VIDEO.match(uri)
    return m.group(1) if m else None


def gain_db(lufs: float, peak_db: float | None) -> float:
    gain = max(-MAX_CUT_DB, min(MAX_BOOST_DB, TARGET_LUFS - lufs))
    if gain > 0 and peak_db is not None:
        gain = max(0.0, min(gain, CEILING_DB - peak_db))
    return gain


class Loudness:
    def __init__(self, folder: Path | str | None):
        self.folder = Path(folder) if folder else None

    def measured(self, track: Track) -> dict | None:
        key = file_key(track.uri)
        if self.folder is None or not key:
            return None
        try:
            data = json.loads((self.folder / f"{key}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        lufs = data.get("lufs") if isinstance(data, dict) else None
        if not isinstance(lufs, (int, float)) or not math.isfinite(lufs):
            return None
        def number(key):
            v = data.get(key)
            return float(v) if isinstance(v, (int, float)) and math.isfinite(v) else None

        return {"lufs": float(lufs), "peak_db": number("peak_db"), "start": number("start"), "end": number("end")}

    def ends(self, track: Track) -> tuple[float, float | None]:
        """Where the sound really starts and where it dies away (s): (0, None) when unknown."""
        m = self.measured(track)
        if m is None or m["end"] is None or m["end"] < MIN_KEPT_S:
            return 0.0, None
        return min(START_MAX_S, max(0.0, m["start"] or 0.0)), m["end"]

    def gain(self, track: Track) -> float:
        """Linear gain for this track: 1.0 when its loudness is unknown."""
        m = self.measured(track)
        if m is None:
            return 1.0
        return 10 ** (gain_db(m["lufs"], m["peak_db"]) / 20)
