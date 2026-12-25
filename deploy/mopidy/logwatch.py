"""Run Mopidy and watch what it prints for problems the host should hear about.

python3 logwatch.py <command...>

Everything is passed on unchanged. When a known problem shows up (expired YouTube cookies, Spotify offline),
it is written to $STATUS_DIR/$PAULISTE_DECK.json, which Pauliste reads to warn the host.
Videos YouTube refuses are written there too, with the reason, so that Pauliste skips them at once.
Starting again starts with a clean slate: new cookies mean a restart.

POST /restart on $CONTROL_PORT (6679), reachable from Pauliste only like Mopidy itself, ends Mopidy and
this process: Docker then starts the container again. It works even when Mopidy no longer answers.
"""

import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PATTERNS = {"youtube_cookies": "cookies are no longer valid",
            "spotify_offline": "Failed to load Spotify user profile"}
SOLVED = {"spotify_offline": "Spotify reconnected"}  # printed by patch_spotify.py

# yt-dlp: "ERROR: [youtube] <video id>: <reason>". The first match wins.
REFUSED = re.compile(r"ERROR: \[youtube[^\]]*\] ([\w-]{11}): (.+)")
REASONS = [(key, re.compile(pattern, re.I)) for key, pattern in (
    ("blocked", r"not a bot|try again later|rate.limit"),  # for now only: worth trying again
    ("age", r"confirm your age|age.restricted"),
    ("private", r"private video|video is private"),
    ("region", r"in your country|in your location"),
    ("members", r"members.only|join this channel|available to this channel's members"),
    ("live", r"live event will begin|premieres in|live stream recording is not available"),
    ("removed", r"has been removed|been terminated|no longer available"),
    ("unavailable", r"unavailable|not available"),
)]
LIVE = re.compile(r"Skipping YouTube live/upcoming playback resolution: ([\w-]{11})")
REFUSED_KEPT = 50
GRACE_S = 5  # for Mopidy to stop by itself


def refusal(text: str) -> tuple[str, str] | None:
    """(video id, reason) if this line says that YouTube refuses a video."""
    if m := LIVE.search(text):
        return m[1], "live"
    if m := REFUSED.search(text):
        for key, pattern in REASONS:
            if pattern.search(m[2]):
                return m[1], key
    return None


class Watch:
    def __init__(self, path: Path, clock=time.time):
        self.path, self.clock, self.problems = Path(path), clock, {}
        self.refused: dict[str, tuple[str, float]] = {}
        self._write()

    def line(self, text: str) -> None:
        for key, pattern in PATTERNS.items():
            if pattern in text and key not in self.problems:
                self.problems[key] = self.clock()
                self._write()
        for key, pattern in SOLVED.items():
            if pattern in text and self.problems.pop(key, None) is not None:
                self._write()

        if found := refusal(text):
            vid, reason = found
            self.refused.pop(vid, None)
            self.refused[vid] = (reason, self.clock())
            while len(self.refused) > REFUSED_KEPT:
                del self.refused[next(iter(self.refused))]
            self._write()

    def _write(self) -> None:
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"problems": self.problems, **({"refused": self.refused} if self.refused else {})}))
            os.replace(tmp, self.path)
        except OSError:
            pass  # no status folder: the music matters more than the warning


def _end(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(GRACE_S)
    except subprocess.TimeoutExpired:
        proc.kill()
    os._exit(1)  # not sys.exit: a download still running would keep the main thread reading


def listen(address: tuple[str, int], proc: subprocess.Popen) -> None:
    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def do_POST(self):
            wanted = self.path == "/restart"
            self.send_response(200 if wanted else 404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            if wanted:
                print("logwatch: restart asked by the host", file=sys.stderr, flush=True)
                threading.Thread(target=_end, args=(proc,), daemon=True).start()

        def log_message(self, *_):
            pass

    try:
        server = HTTPServer(address, Handler)
    except OSError as e:
        print(f"logwatch: no restart from the host page: {e}", file=sys.stderr, flush=True)
        return
    print(f"logwatch: control port {server.server_port}", file=sys.stderr, flush=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def run(cmd: list[str], watch: Watch, control: tuple[str, int] | None = None) -> int:
    proc = subprocess.Popen(cmd, stderr=subprocess.PIPE)
    if control:
        listen(control, proc)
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
    sys.exit(run(sys.argv[1:], Watch(status / f"{os.environ.get('PAULISTE_DECK', 'deck')}.json"),
                 control=("0.0.0.0", int(os.environ.get("CONTROL_PORT") or 6679))))
