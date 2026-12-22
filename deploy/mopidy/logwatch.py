"""Run Mopidy and watch what it prints for problems the host should hear about.

python3 logwatch.py <command...>

Everything is passed on unchanged. When a known problem shows up (expired YouTube cookies, Spotify offline),
it is written to $STATUS_DIR/$PAULISTE_DECK.json, which Pauliste reads to warn the host.
Starting again starts with a clean slate: new cookies mean a restart.
"""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

PATTERNS = {"youtube_cookies": "cookies are no longer valid",
            "spotify_offline": "Failed to load Spotify user profile"}
SOLVED = {"spotify_offline": "Spotify reconnected"}  # printed by patch_spotify.py


class Watch:
    def __init__(self, path: Path, clock=time.time):
        self.path, self.clock, self.problems = Path(path), clock, {}
        self._write()

    def line(self, text: str) -> None:
        for key, pattern in PATTERNS.items():
            if pattern in text and key not in self.problems:
                self.problems[key] = self.clock()
                self._write()
        for key, pattern in SOLVED.items():
            if pattern in text and self.problems.pop(key, None) is not None:
                self._write()

    def _write(self) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"problems": self.problems}))
            os.replace(tmp, self.path)
        except OSError:
            pass  # no status folder: the music matters more than the warning


def run(cmd: list[str], watch: Watch) -> int:
    proc = subprocess.Popen(cmd, stderr=subprocess.PIPE)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda s, _f: proc.send_signal(s))
    out = sys.stderr.buffer if hasattr(sys.stderr, "buffer") else None
    for raw in proc.stderr:
        if out:
            out.write(raw)
            out.flush()
        else:
            sys.stderr.write(raw.decode(errors="replace"))
        watch.line(raw.decode(errors="replace"))
    return proc.wait()


if __name__ == "__main__":
    status = Path(os.environ.get("STATUS_DIR", "/var/lib/pauliste-status"))
    sys.exit(run(sys.argv[1:], Watch(status / f"{os.environ.get('PAULISTE_DECK', 'deck')}.json")))
