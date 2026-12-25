"""Music videos for the visualizer of the TV screen: found and downloaded for Pauliste, without their sound.

python3 clips.py <folder shared with Pauliste> <max MB>

Reachable from Pauliste only, like Mopidy itself, on $CLIPS_PORT (6678):
  GET /search?q=<text>   official videos on YouTube Music: [{"id", "title", "artists"}]
  POST /fetch?id=<id>    {"state": "ready" | "loading" | "failed" | "blocked"}, the file being <folder>/<id>.mp4

One download at a time, at low priority: the music comes first. When YouTube says it has had enough, nothing
more is asked for a while, so that the tracks themselves can still be fetched.
"""

from __future__ import annotations

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
FORMAT = "bv[height<=360][vcodec^=avc1][ext=mp4]/bv[height<=360][ext=mp4]"
OFFICIAL = "MUSIC_VIDEO_TYPE_OMV"
MAX_FILE = "60M"
TIMEOUT_S = 240
PAUSE_S = 1800
RETRY_S = 3600
BLOCKED = re.compile(r"not a bot|rate.limit|try again later|HTTP Error (403|429)", re.I)


def official(results: list[dict]) -> list[dict]:
    return [{"id": r["videoId"], "title": r.get("title") or "", "artists": [a["name"] for a in r.get("artists") or [] if a.get("name")]}
            for r in results if r.get("videoType") == OFFICIAL and ID.match(r.get("videoId") or "")]


def search_youtube(text: str) -> list[dict]:
    from ytmusicapi import YTMusic  # slow to import, and only here in the image

    return YTMusic().search(text, filter="videos", limit=10)


class Clips:
    def __init__(self, folder: Path | str, max_bytes: int, cookies: Path | str | None = None, search=search_youtube,
                 run=subprocess.run, clock=time.time):
        self.folder, self.max_bytes = Path(folder), max_bytes
        self.cookies = Path(cookies) if cookies else None
        self._search, self._run, self.clock = search, run, clock
        self.paused_until = 0.0
        self._loading: set[str] = set()
        self._failed: dict[str, float] = {}
        self._todo: queue.Queue[str] = queue.Queue()
        self._lock = threading.Lock()
        self.folder.mkdir(parents=True, exist_ok=True)
        for part in self.folder.glob("*.part*"):  # cut short by a restart
            part.unlink(missing_ok=True)

    def file(self, vid: str) -> Path:
        return self.folder / f"{vid}.mp4"

    def search(self, text: str) -> list[dict]:
        return official(self._search(text))

    def fetch(self, vid: str) -> str:
        with self._lock:
            try:
                os.utime(self.file(vid))  # wanted again: the last to go
                return "ready"
            except OSError:
                pass
            if vid in self._loading:
                return "loading"
            if self.clock() < self.paused_until:
                return "blocked"
            if self.clock() < self._failed.get(vid, 0):
                return "failed"
            self._loading.add(vid)
        self._todo.put(vid)
        return "loading"

    def work(self) -> None:
        while True:
            self.work_once()

    def work_once(self) -> None:
        vid = self._todo.get()
        try:
            if self.clock() >= self.paused_until and not self._download(vid):
                self._failed[vid] = self.clock() + RETRY_S
            self.trim(keep=vid)
        except Exception as e:  # the next clip still has its chance
            self._failed[vid] = self.clock() + RETRY_S
            print(f"clips: {vid}: {type(e).__name__}", file=sys.stderr, flush=True)
        finally:
            with self._lock:
                self._loading.discard(vid)

    def _download(self, vid: str) -> bool:
        part = self.folder / f"{vid}.part.mp4"
        cmd = ["nice", "-n", "15", "yt-dlp", "--no-playlist", "--quiet", "--no-warnings", "--no-part", "--max-filesize", MAX_FILE,
               "-f", FORMAT, "-o", str(part)]
        if self.cookies and self.cookies.exists():  # a copy: yt-dlp rewrites the file, and Mopidy uses it too
            own = self.cookies.with_name("clips-cookies.txt")
            shutil.copyfile(self.cookies, own)
            cmd += ["--cookies", str(own)]
        try:
            done = self._run([*cmd, "--", f"https://www.youtube.com/watch?v={vid}"], capture_output=True, text=True, timeout=TIMEOUT_S)
            if done.returncode == 0 and part.exists():
                os.replace(part, self.file(vid))
                return True
            if BLOCKED.search(done.stderr or ""):
                self.paused_until = self.clock() + PAUSE_S
                print("clips: refused by YouTube, no more for half an hour", file=sys.stderr, flush=True)
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f"clips: {vid}: {type(e).__name__}", file=sys.stderr, flush=True)
        part.unlink(missing_ok=True)
        return False

    def trim(self, keep: str) -> None:
        files = sorted(self.folder.glob("*.mp4"), key=lambda f: f.stat().st_mtime)
        total = sum(f.stat().st_size for f in files)
        for f in files:
            if total <= self.max_bytes:
                return
            if f != self.file(keep):
                total -= f.stat().st_size
                f.unlink(missing_ok=True)


def serve(clips: Clips, address: tuple[str, int]) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def _answer(self, status: int, data) -> None:
            body = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _asked(self, name: str) -> str:
            return (parse_qs(urlsplit(self.path).query).get(name) or [""])[0]

        def do_GET(self):
            text = self._asked("q").strip()[:200]
            if urlsplit(self.path).path != "/search" or not text:
                return self._answer(404, {})
            try:
                self._answer(200, clips.search(text))
            except Exception as e:
                print(f"clips: search: {type(e).__name__}", file=sys.stderr, flush=True)
                self._answer(502, {})

        def do_POST(self):
            vid = self._asked("id")
            if urlsplit(self.path).path != "/fetch" or not ID.match(vid):
                return self._answer(404, {})
            self._answer(200, {"state": clips.fetch(vid)})

        def log_message(self, *_):
            pass

    return ThreadingHTTPServer(address, Handler)


if __name__ == "__main__":
    found = Clips(sys.argv[1], int(float(sys.argv[2]) * 1_000_000), os.environ.get("YOUTUBE_COOKIEFILE") or None)
    threading.Thread(target=found.work, daemon=True).start()
    serve(found, ("0.0.0.0", int(os.environ.get("CLIPS_PORT") or 6678))).serve_forever()
