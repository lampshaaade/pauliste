"""Measure the loudness of the YouTube tracks in Mopidy's cache, for Pauliste's volume levelling.

python3 loudness.py <cache folder> <results folder> [--once]

Each finished download (<video id>.<ext>) is measured once with ffmpeg's EBU R128 meter: the
integrated loudness ignores quiet passages (gating), so a soft intro does not make a track look
quiet. The result goes to <results folder>/<video id>.json, {"lufs": -9.1, "peak_db": 0.4, "start": 1.2, "end": 201.5}, which
Pauliste reads before playing the track. Both decks may measure the same track: same result.

Subsonic (gonic) and Navidrome tracks are streamed, never kept: the ones loaded on this deck, so the next one while
the current one plays, are read once by ffmpeg straight from the server. Nothing is written to disk.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

AUDIO = (".webm", ".m4a", ".mp3", ".ogg", ".opus")
SCAN_S = 5
TIMEOUT_S = 300
LIBRARY_S = 15  # the deck is asked for its Subsonic tracks this often
LIBRARY_MAX_MS = 20 * 60_000  # longer ones play as they are
RETRY_S = 600
MOPIDY = "http://127.0.0.1:6680/mopidy/rpc"
LIBRARIES = {"subidy:song:": "SUBSONIC", "navidrome:song:": "NAVIDROME"}  # track address -> its server's settings
SETTLE_S = 2  # a file this fresh may still be moving into place

_SUMMARY_I = re.compile(r"Integrated loudness:\s*\n\s*I:\s*(-?[\d.]+|-inf)\s*LUFS")
_MOMENT = re.compile(r"\bt:\s*([\d.]+)\s.*?\bM:\s*(-?[\d.]+|-?inf|nan)")
QUIET_START = 20.0  # LU under the track's loudness: nothing worth hearing yet
QUIET_END = 12.0  # the track is dying away
START_MAX_S = 10.0  # never skipped or cut more than this
END_MAX_S = 15.0
_SUMMARY_PEAK = re.compile(r"True peak:\s*\n\s*Peak:\s*(-?[\d.]+|-inf)\s*dBFS")


def parse(stderr: str) -> dict | None:
    """Loudness and true peak from ffmpeg's ebur128 summary, or None if missing or silent."""
    i, peak = _SUMMARY_I.search(stderr), _SUMMARY_PEAK.search(stderr)
    if not i or i.group(1) == "-inf":
        return None
    out = {"lufs": float(i.group(1))}
    if peak and peak.group(1) != "-inf":
        out["peak_db"] = float(peak.group(1))
    return out


def ends(stderr: str, lufs: float) -> dict:
    """Where the sound really starts, and where it dies away (s), from the level ffmpeg prints every 0.1 s."""
    levels = [(float(t), float(m)) for t, m in _MOMENT.findall(stderr)]
    if not levels:
        return {"start": None, "end": None}
    last = levels[-1][0]
    start = next((t for t, m in levels if m >= lufs - QUIET_START), 0.0) - 0.5  # the level lags a little
    end = next((t for t, m in reversed(levels) if m >= lufs - QUIET_END), last)
    return {"start": round(min(START_MAX_S, max(0.0, start)), 1), "end": round(max(last - END_MAX_S, end), 1)}


def known(result: Path) -> bool:
    """Measured already, by a version that notes the ends too."""
    try:
        data = json.loads(result.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return "end" in data or "failed" in data


def measure(path: Path | str) -> dict | None:
    cmd = ["nice", "-n", "15", "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-threads", "1",
           "-i", str(path), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = parse(done.stderr) if done.returncode == 0 else None
    return found and found | ends(done.stderr, found["lufs"])


def pending(cache: Path, results: Path, now: float) -> list[tuple[str, Path]]:
    """Finished downloads not measured yet, newest first (the next tracks to play)."""
    found = []
    for f in cache.iterdir() if cache.is_dir() else []:
        if f.suffix not in AUDIO or not f.is_file():
            continue
        vid = f.name.split(".", 1)[0]
        if known(results / f"{vid}.json"):
            continue
        mtime = f.stat().st_mtime
        if now - mtime >= SETTLE_S:
            found.append((mtime, vid, f))
    return [(vid, f) for _, vid, f in sorted(found, reverse=True)]


def write(results: Path, vid: str, data: dict) -> None:
    tmp = results / f".{vid}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, results / f"{vid}.json")


def scan(cache: Path, results: Path, measure=measure, now: float | None = None) -> int:
    results.mkdir(parents=True, exist_ok=True)
    n = 0
    for vid, f in pending(cache, results, time.time() if now is None else now):
        if known(results / f"{vid}.json"):
            continue  # the other deck was quicker
        data = measure(f)
        write(results, vid, data if data is not None else {"failed": True})
        n += 1
    return n


def loaded() -> list[tuple[str, int | None]]:
    """Address and length of the tracks loaded on this deck."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "core.tracklist.get_tracks"}).encode()
    request = urllib.request.Request(MOPIDY, body, {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as r:
        return [(t["uri"], t.get("length")) for t in json.load(r).get("result") or []]


def file_key(uri: str) -> str:
    """Name of a Subsonic track's result. Same rule in pauliste/loudness.py."""
    return "sb" + hashlib.sha1(uri.encode()).hexdigest()[:16]


def stream_url(uri: str, env=os.environ) -> str | None:
    """Where the track's sound is, or None when it is not from a library set up here."""
    prefix = next((p for p in LIBRARIES if uri.startswith(p)), None)
    if prefix is None or not env.get(LIBRARIES[prefix] + "_URL"):
        return None
    name = LIBRARIES[prefix]
    salt = secrets.token_hex(6)
    token = hashlib.md5((env.get(name + "_PASSWORD", "") + salt).encode()).hexdigest()
    query = {"u": env.get(name + "_USER", ""), "t": token, "s": salt, "v": "1.15.0", "c": "pauliste", "id": uri.removeprefix(prefix)}
    return env[name + "_URL"].rstrip("/") + "/rest/stream?" + urlencode(query)


def scan_library(results: Path, tracks, failed: dict[str, float], measure=measure, now: float | None = None) -> int:
    """Measure the Subsonic tracks not measured yet. A failure (server away) is tried again later."""
    now, n = time.time() if now is None else now, 0
    for uri, length in tracks:
        url = stream_url(uri)
        if url is None or (length or 0) > LIBRARY_MAX_MS or now - failed.get(uri, float("-inf")) < RETRY_S:
            continue
        key = file_key(uri)
        if known(results / f"{key}.json"):
            continue
        data = measure(url)
        if data is None:
            failed[uri] = now
            continue
        results.mkdir(parents=True, exist_ok=True)
        write(results, key, data)
        n += 1
    return n


if __name__ == "__main__":
    cache_dir, results_dir = Path(sys.argv[1]), Path(sys.argv[2])
    library_at, library_failed = 0.0, {}
    while True:
        try:
            scan(cache_dir, results_dir)
            if any(os.environ.get(n + "_URL") for n in LIBRARIES.values()) and time.monotonic() >= library_at:
                library_at = time.monotonic() + LIBRARY_S
                try:
                    scan_library(results_dir, loaded(), library_failed)
                except (OSError, ValueError, KeyError, TypeError):
                    pass  # Mopidy starting or busy: asked again
        except OSError as e:
            print(f"volume : analyse impossible ({e})", file=sys.stderr, flush=True)
        if "--once" in sys.argv:
            break
        time.sleep(SCAN_S)
