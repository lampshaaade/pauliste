"""Music videos for the visualizer of the TV screen: found and downloaded for Pauliste, without their sound.

python3 clips.py <folder shared with Pauliste> <max MB>

Reachable from Pauliste only, like Mopidy itself, on $CLIPS_PORT (6678):
  GET /search?q=<text>   official videos on YouTube Music: [{"id", "title", "artists"}]
  POST /fetch?id=<id>    {"state": "ready" | "loading" | "failed" | "blocked" | "still"}, the file being
                         <folder>/<id>.mp4. still: only a picture (the cover, often) all along, not kept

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
# H.264: every computer decodes it without effort. A long 1080p video is too big: 720p then.
FORMAT = "/".join(("bv[height<=1080][vcodec^=avc1][ext=mp4][filesize<150M]", "bv[height<=720][vcodec^=avc1][ext=mp4]", "bv[height<=720][ext=mp4]"))
OFFICIAL = "MUSIC_VIDEO_TYPE_OMV"
MAX_FILE = "150M"
TIMEOUT_S = 240
PAUSE_S = 1800
RETRY_S = 3600
STILL_GAP = 4  # mean difference (0 to 255) under which two pictures are the same
PREVIEW_GAP = 8  # the same between two thumbnails, which are more compressed
STILL_PART = 0.8  # part of the video showing the same one
BLOCKED = re.compile(r"not a bot|rate.limit|try again later|HTTP Error (403|429)", re.I)


def official(results: list[dict]) -> list[dict]:
    return [{"id": r["videoId"], "title": r.get("title") or "", "artists": [a["name"] for a in r.get("artists") or [] if a.get("name")]}
            for r in results if r.get("videoType") == OFFICIAL and ID.match(r.get("videoId") or "")]


def search_youtube(text: str) -> list[dict]:
    from ytmusicapi import YTMusic  # slow to import, and only here in the image

    return YTMusic().search(text, filter="videos", limit=10)


def same_picture(frames: list[bytes], size: int, gap: float = STILL_GAP) -> bool:
    """Whether these small grey pictures, taken all along a video, are nearly all the same."""
    if len(frames) < 3:
        return False  # not enough to tell
    middle = frames[len(frames) // 2]
    same = sum(sum(abs(a - b) for a, b in zip(f, middle)) / size < gap for f in frames)
    return same >= STILL_PART * len(frames)


def _sheet(picture: bytes, width: int, height: int) -> list[bytes]:
    """The thumbnails of a sheet, small and grey. Its last rows may be missing, or its last cells black."""
    w, h = 32, 18
    size = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", "-"],
                          input=picture, capture_output=True, timeout=20).stdout.decode().strip().split(",")
    cols, rows = round(int(size[0]) / width), round(int(size[1]) / height)
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", "-", "-vf", f"scale={cols * w}:{rows * h},format=gray", "-frames:v", "1",
                          "-f", "rawvideo", "-"], input=picture, capture_output=True, timeout=20).stdout
    line = cols * w
    cells = [b"".join(out[(y * h + n) * line + x * w:(y * h + n) * line + (x + 1) * w] for n in range(h))
             for y in range(rows) for x in range(cols)]
    while cells and max(cells[-1], default=0) < 24:
        cells.pop()
    return cells


def fetch_picture(url: str) -> bytes:
    import requests  # comes with ytmusicapi

    r = requests.get(url, timeout=10)
    r.raise_for_status()
    return r.content


def preview_is_still(about: dict, get=fetch_picture) -> bool:
    """Judged from the thumbnails YouTube shows over the seek bar: about 50 KB for the whole video.
    False when they cannot be read: the file itself is looked at once downloaded."""
    sheets = [f for f in about.get("formats") or [] if str(f.get("format_id")).startswith("sb") and f.get("fragments")
              and f.get("width") and f.get("height")]
    if not sheets:
        return False
    best = min(sheets, key=lambda f: abs(f["width"] - 80))
    try:
        cells = [c for part in best["fragments"][:6] for c in _sheet(get(part["url"]), best["width"], best["height"])]
    except Exception as e:  # only a shortcut
        print(f"clips: thumbnails: {type(e).__name__}", file=sys.stderr, flush=True)
        return False
    return same_picture(cells, 32 * 18, PREVIEW_GAP)


def is_still(file: Path) -> bool:
    """YouTube Music also calls « official video » a track published with its cover for only picture."""
    w, h = 32, 18
    cmd = ["nice", "-n", "15", "ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-skip_frame", "nokey", "-i", str(file),
           "-vf", f"scale={w}:{h},format=gray", "-fps_mode", "passthrough", "-f", "rawvideo", "-"]
    try:
        out = subprocess.run(cmd, capture_output=True, timeout=60).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return same_picture([out[i:i + w * h] for i in range(0, len(out) - w * h + 1, w * h)], w * h)


class Clips:
    def __init__(self, folder: Path | str, max_bytes: int, cookies: Path | str | None = None, search=search_youtube,
                 run=subprocess.run, clock=time.time, still=is_still,
                 preview=preview_is_still):
        self.folder, self.max_bytes = Path(folder), max_bytes
        self.cookies = Path(cookies) if cookies else None
        self._search, self._run, self.clock, self._is_still, self._preview = search, run, clock, still, preview
        self._still: set[str] = set()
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
            if vid in self._still:
                return "still"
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
        part, page = self.folder / f"{vid}.part.mp4", self.folder / f"{vid}.part.json"
        base = ["nice", "-n", "15", "yt-dlp", "--no-playlist", "--quiet", "--no-warnings", "-f", FORMAT]
        if self.cookies and self.cookies.exists():  # a copy: yt-dlp rewrites the file, and Mopidy uses it too
            own = self.cookies.with_name("clips-cookies.txt")
            shutil.copyfile(self.cookies, own)
            base += ["--cookies", str(own)]
        try:
            # What YouTube says of the video first, thumbnails included: a still picture is not downloaded.
            about = self._yt_dlp([*base, "--skip-download", "--dump-single-json", "--", f"https://www.youtube.com/watch?v={vid}"])
            if about is None:
                return False
            if self._preview(json.loads(about)):
                self._still.add(vid)
                return True
            page.write_text(about, encoding="utf-8")  # not asked twice
            if self._yt_dlp([*base, "--no-part", "--max-filesize", MAX_FILE, "-o", str(part), "--load-info-json", str(page)]) is None \
                    or not part.exists():
                return False
            if self._is_still(part):  # no thumbnails, or misleading ones
                self._still.add(vid)
            else:
                os.replace(part, self.file(vid))
            return True
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            print(f"clips: {vid}: {type(e).__name__}", file=sys.stderr, flush=True)
            return False
        finally:
            part.unlink(missing_ok=True)
            page.unlink(missing_ok=True)

    def _yt_dlp(self, cmd: list[str]) -> str | None:
        done = self._run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S)
        if done.returncode == 0:
            return done.stdout
        if BLOCKED.search(done.stderr or ""):
            self.paused_until = self.clock() + PAUSE_S
            print("clips: refused by YouTube, no more for half an hour", file=sys.stderr, flush=True)
        return None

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
