"""Real-time spectrum of what the speakers play.

Mopidy tees its audio output to a raw PCM TCP stream (S16LE, mono, 22050 Hz);
pcm_client() reads it into an Analyzer, and spectrum_events() pushes bar heights
to the TV screen over SSE.
"""

from __future__ import annotations

import asyncio
import socket
import logging
import time
from typing import AsyncIterator, Awaitable, Callable

import numpy as np

log = logging.getLogger(__name__)

RATE = 22050
WINDOW = 2048
F_MIN, F_MAX = 40.0, 11000.0
DB_FLOOR = -60.0
DECAY = 0.85  # per frame: bars rise instantly, fall smoothly
SILENCE_S = 0.3


def band_edges(n_bands: int) -> np.ndarray:
    return np.geomspace(F_MIN, F_MAX, n_bands + 1)


def compute_bands(samples: np.ndarray, n_bands: int, rate: int = RATE) -> list[float]:
    """Band levels in 0..1 (0 = DB_FLOOR or quieter, 1 = full scale)."""
    x = samples.astype(np.float64) / 32768.0
    if not x.any():
        return [0.0] * n_bands
    w = np.hanning(len(x))
    spec = np.abs(np.fft.rfft(x * w)) / (w.sum() / 2)
    freqs = np.fft.rfftfreq(len(x), 1 / rate)
    edges = band_edges(n_bands)
    out = []
    for lo, hi in zip(edges[:-1], edges[1:]):
        sel = spec[(freqs >= lo) & (freqs < hi)]
        level = sel.max() if sel.size else spec[np.argmin(np.abs(freqs - (lo * hi) ** 0.5))]
        db = 20 * np.log10(max(float(level), 1e-9))
        out.append(float(np.clip((db - DB_FLOOR) / -DB_FLOOR, 0.0, 1.0)))
    return out


class Analyzer:
    def __init__(self, bands: int = 48, clock: Callable[[], float] = time.monotonic):
        self.n_bands = bands
        self.clock = clock
        self._buf = np.zeros(WINDOW, dtype="<i2")
        self._rest = b""
        self._last_feed = -1e9
        self._out = [0.0] * bands

    def feed(self, data: bytes) -> None:
        data = self._rest + data
        cut = len(data) - len(data) % 2
        self._rest = data[cut:]
        samples = np.frombuffer(data[:cut], dtype="<i2")
        if samples.size >= WINDOW:
            self._buf = samples[-WINDOW:].copy()
        elif samples.size:
            self._buf = np.concatenate([self._buf[samples.size:], samples])
        self._last_feed = self.clock()

    def frame(self) -> list[float]:
        if self.clock() - self._last_feed > SILENCE_S:
            target = [0.0] * self.n_bands
        else:
            target = compute_bands(self._buf, self.n_bands)
        self._out = [max(t, o * DECAY) for t, o in zip(target, self._out)]
        return list(self._out)


def keep_alive(writer: asyncio.StreamWriter) -> None:
    """A deck gone without a goodbye is noticed in about 20 s: a silent deck sends nothing either."""
    sock = writer.get_extra_info("socket")
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
    for option, value in (("TCP_KEEPIDLE", 10), ("TCP_KEEPINTVL", 3), ("TCP_KEEPCNT", 3)):
        if hasattr(socket, option):
            sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, option), value)


async def pcm_client(host: str, port: int, analyzer: Analyzer, retry_s: float = 2.0) -> None:
    """Read Mopidy's PCM tee forever, reconnecting when Mopidy restarts."""
    while True:
        try:
            reader, writer = await asyncio.open_connection(host, port)
            keep_alive(writer)
            log.info("spectrum: connected to %s:%s", host, port)
            try:
                while data := await reader.read(8192):
                    analyzer.feed(data)
            finally:
                writer.close()
        except (OSError, asyncio.IncompleteReadError):
            pass
        await asyncio.sleep(retry_s)


async def spectrum_events(
    analyzer: Analyzer, is_disconnected: Callable[[], Awaitable[bool]], fps: float = 25
) -> AsyncIterator[str]:
    while not await is_disconnected():
        bars = ",".join(str(int(round(v * 100))) for v in analyzer.frame())
        yield f"data: [{bars}]\n\n"
        await asyncio.sleep(1 / fps)
