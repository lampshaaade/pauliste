"""DJ transitions, made ahead: finds the two audio files, runs djmix.py on them, keeps the result.

The decks' download caches are read directly (YouTube and Bandcamp; a Subsonic track has no file here).
No file, no Rubber Band program, too slow, tracks that cannot be mixed: want() gives nothing and the
player does its usual crossfade.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from .loudness import file_key
from .models import Track

log = logging.getLogger(__name__)

AUDIO = (".webm", ".m4a", ".mp3", ".ogg", ".opus")
SETTLE_S = 2  # a file this fresh may still be moving into place
LOOK_EVERY_S = 2.0
TIMEOUT_S = 300
KEEP_STUDIES = 300


@dataclass
class Passage:
    """One transition, ready to play. Times in seconds, from its own start unless said otherwise."""

    pcm: np.ndarray  # int16, stereo
    a0: float  # where it starts in the first track
    head: float  # the first track alone, exactly as in its file
    swap: float  # from here the second track is the one playing
    b_swap: float  # ...and is there in its own time
    out: float  # from here, the second track exactly as in its file
    b_out: float
    length: float
    gain_b: float
    kind: str = ""

    def b_at(self, x: float) -> float:
        """Where the second track is, in its own time (exact from `out` on)."""
        if x >= self.out:
            return self.b_out + x - self.out
        return self.b_swap + (x - self.swap) * (self.b_out - self.b_swap) / max(0.1, self.out - self.swap)


class PassageMaker:
    def __init__(self, caches: list[Path], work: Path, exe: str | None = None, clock: Callable[[], float] = time.monotonic):
        self.caches = [Path(c) for c in caches]
        self.work = Path(work)
        self.exe = exe or shutil.which("rubberband")
        self.clock = clock
        self._key: tuple | None = None
        self._task: asyncio.Task | None = None
        self._ready: Passage | None = None
        self._look_at = 0.0
        self._n = 0

    @property
    def available(self) -> bool:
        return self.exe is not None and any(c.is_dir() for c in self.caches)

    @property
    def state(self) -> str | None:
        if self._key is None:
            return None
        return "ready" if self._ready else "preparing" if self._task and not self._task.done() else None

    def find(self, track: Track) -> Path | None:
        """The finished download of this track, on either deck."""
        key = file_key(track.uri)
        if not key:
            return None
        for folder in self.caches:
            try:
                for f in folder.glob(f"{key}.*"):
                    if f.suffix in AUDIO and time.time() - f.stat().st_mtime >= SETTLE_S:
                        return f
            except OSError:
                continue
        return None

    def want(self, a: Track, b: Track, gain_a: float, gain_b: float) -> Passage | None:
        """Called at every tick: starts the work when both files are there, gives the passage once it is ready."""
        key = (a.uri, b.uri, round(gain_a, 3), round(gain_b, 3))
        if key == self._key:
            return self._ready
        self.cancel()
        now = self.clock()
        if now < self._look_at:
            return None
        self._look_at = now + LOOK_EVERY_S
        fa, fb = self.find(a), self.find(b)
        if fa is None or fb is None:
            return None
        self._key = key
        self._task = asyncio.get_running_loop().create_task(self._make(key, a, b, fa, fb))
        return None

    def cancel(self) -> None:
        self._key = self._ready = None
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None

    async def _make(self, key: tuple, a: Track, b: Track, fa: Path, fb: Path) -> None:
        began = self.clock()
        try:
            self._n += 1
            out = self.work / f"mix{self._n % 3}.pcm"  # the one playing, the one ready, the one being made
            job = {"a": {"file": str(fa), "key": file_key(a.uri), "gain": key[2]}, "b": {"file": str(fb), "key": file_key(b.uri), "gain": key[3]},
                   "out": str(out), "cache": str(self.work), "rubberband": self.exe}
            await asyncio.to_thread(self._clean, out)
            path = out.with_suffix(".job")
            path.write_text(json.dumps(job), encoding="utf-8")
            meta = await self._run(path)
            if "none" in meta:
                log.info("no DJ transition from %s to %s: %s", a.uri, b.uri, meta["none"])
                return
            pcm = await asyncio.to_thread(np.fromfile, out, "<i2")
            if key == self._key:
                fields = {k: meta[k] for k in ("a0", "head", "swap", "b_swap", "out", "b_out", "length", "gain_b", "kind")}
                self._ready = Passage(pcm.reshape(-1, 2), **fields)
                log.info("DJ transition ready in %.0f s (%s, speed %.3f, %.0f s)", self.clock() - began, meta["kind"], meta["speed"], meta["seconds"])
        except asyncio.CancelledError:
            raise
        except Exception:  # the usual crossfade will do
            log.warning("DJ transition not made", exc_info=True)

    def _clean(self, out: Path) -> None:
        self.work.mkdir(parents=True, exist_ok=True)
        for f in (out, out.with_suffix(".json"), out.with_suffix(".job")):
            f.unlink(missing_ok=True)
        studies = sorted(self.work.glob("*.study.json"), key=lambda f: f.stat().st_mtime)
        for f in studies[:-KEEP_STUDIES]:
            f.unlink(missing_ok=True)

    async def _run(self, job: Path) -> dict:
        nice = ["nice", "-n", "15"] if shutil.which("nice") else []
        env = {**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}
        p = await asyncio.create_subprocess_exec(*nice, sys.executable, "-m", "pauliste.djmix", str(job), env=env,
                                                 stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        try:
            _, err = await asyncio.wait_for(p.communicate(), TIMEOUT_S)
        except (asyncio.CancelledError, TimeoutError):
            if p.returncode is None:
                p.kill()
            raise
        if p.returncode:
            raise RuntimeError(err.decode("utf-8", "replace")[-800:])
        return json.loads(job.with_suffix(".json").read_text(encoding="utf-8"))
