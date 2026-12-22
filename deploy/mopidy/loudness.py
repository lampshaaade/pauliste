"""Measure the loudness of the YouTube tracks in Mopidy's cache, for Pauliste's volume levelling.

python3 loudness.py <cache folder> <results folder> [--once]

Each finished download (<video id>.<ext>) is measured once with ffmpeg's EBU R128 meter: the
integrated loudness ignores quiet passages (gating), so a soft intro does not make a track look
quiet. The result goes to <results folder>/<video id>.json, {"lufs": -9.1, "peak_db": 0.4}, which
Pauliste reads before playing the track. Both decks may measure the same track: same result.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

AUDIO = (".webm", ".m4a", ".mp3", ".ogg", ".opus")
SCAN_S = 5
TIMEOUT_S = 300
SETTLE_S = 2  # a file this fresh may still be moving into place

_SUMMARY_I = re.compile(r"Integrated loudness:\s*\n\s*I:\s*(-?[\d.]+|-inf)\s*LUFS")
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


def measure(path: Path) -> dict | None:
    cmd = ["nice", "-n", "15", "ffmpeg", "-nostdin", "-hide_banner", "-nostats", "-threads", "1",
           "-i", str(path), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return parse(done.stderr) if done.returncode == 0 else None


def pending(cache: Path, results: Path, now: float) -> list[tuple[str, Path]]:
    """Finished downloads not measured yet, newest first (the next tracks to play)."""
    found = []
    for f in cache.iterdir() if cache.is_dir() else []:
        if f.suffix not in AUDIO or not f.is_file():
            continue
        vid = f.name.split(".", 1)[0]
        if (results / f"{vid}.json").exists():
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
        if (results / f"{vid}.json").exists():
            continue  # the other deck was quicker
        data = measure(f)
        write(results, vid, data if data is not None else {"failed": True})
        n += 1
    return n


if __name__ == "__main__":
    cache_dir, results_dir = Path(sys.argv[1]), Path(sys.argv[2])
    while True:
        try:
            scan(cache_dir, results_dir)
        except OSError as e:
            print(f"volume : analyse impossible ({e})", file=sys.stderr, flush=True)
        if "--once" in sys.argv:
            break
        time.sleep(SCAN_S)
