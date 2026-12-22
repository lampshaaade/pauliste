"""Keep Mopidy-YouTube's cache under a size: the tracks downloaded longest ago go first.

python3 cache_trim.py <cache folder> <max MB> [<protect hours>]

A track is its audio file plus the files sharing its video id (picture, details). Anything
downloaded less than <protect hours> ago stays: Mopidy-YouTube remembers a cached file for
6 hours and would fail to play it if it vanished meanwhile.
"""

import sys
import time
from pathlib import Path

AUDIO = (".webm", ".m4a", ".mp3", ".ogg")


def trim(folder: Path, max_bytes: int, protect_s: float = 7 * 3600, now: float | None = None) -> list[str]:
    """Remove the oldest tracks until the folder fits in max_bytes. Returns their video ids."""
    folder, now = Path(folder), time.time() if now is None else now
    if not folder.is_dir():
        return []
    groups: dict[str, list[Path]] = {}
    for f in folder.iterdir():
        if f.is_file():
            groups.setdefault(f.name.split(".", 1)[0], []).append(f)
    tracks = {vid: files for vid, files in groups.items() if any(f.suffix in AUDIO for f in files)}
    total = sum(f.stat().st_size for files in tracks.values() for f in files)
    removed = []
    for vid, files in sorted(tracks.items(), key=lambda kv: max(f.stat().st_mtime for f in kv[1])):
        if total <= max_bytes:
            break
        if now - max(f.stat().st_mtime for f in files) < protect_s:
            break  # sorted oldest first: everything after is recent too
        for f in files:
            total -= f.stat().st_size
            f.unlink(missing_ok=True)
        removed.append(vid)
    return removed


if __name__ == "__main__":
    hours = float(sys.argv[3]) if len(sys.argv) > 3 else 7
    gone = trim(Path(sys.argv[1]), int(float(sys.argv[2]) * 1_000_000), hours * 3600)
    if gone:
        print(f"cache YouTube : {len(gone)} titre(s) ancien(s) supprimé(s)", flush=True)
