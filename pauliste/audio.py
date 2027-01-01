"""Sound for the laptop: Mopidy's raw PCM (TCP) relayed to one browser.

Mopidy sends nothing between two tracks or while paused. AudioHub fills those
gaps with silence so that the stream always runs in real time: otherwise the
browser's buffer would shrink a little at every track. The gaps also absorb the
drift between the server's clock and the laptop's sound card.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Callable

from .spectrum import keep_alive

log = logging.getLogger(__name__)

RATE = 48000
FRAME_BYTES = 4  # S16LE stereo
ABSENT_AFTER_S = 5.0
QUEUE_S = 2.0  # sound kept for a slow network, the oldest is dropped
GAP_S = 0.2
CHUNK_FRAMES = RATE // 50
# Mopidy closes its output between two tracks and does not wait for us to start
# the next one: every delay here is cut from the beginning of a song.
RETRY_S = 0.05
SLOW_RETRY_S = 1.0  # Mopidy has been away for a while
SLOW_AFTER_S = 120.0
SETTLE_S = 4.0  # after a flush the browser refills: its level says nothing about drift
DRIFT_S = 0.25  # tolerated before correcting
MAX_SHIFT_S = 0.5  # per gap


class Listener:
    """One connected laptop."""

    def __init__(self, client_id: str, now: float):
        self.client_id = client_id
        self.t0 = now
        self.since = now
        self.settled_at = now + SETTLE_S
        self.sent = 0  # frames since t0, dropped ones included
        self.last_report: float | None = None
        self.buffer_s: float | None = None
        self.underruns = 0
        self._items: deque[bytes | dict] = deque()
        self._frames = 0
        self._ready = asyncio.Event()

    async def get(self) -> bytes | dict:
        """PCM bytes, or a message such as {"type": "flush"}."""
        while not self._items:
            self._ready.clear()
            await self._ready.wait()
        item = self._items.popleft()
        if isinstance(item, bytes):
            self._frames -= len(item) // FRAME_BYTES
        return item

    def push(self, pcm: bytes) -> None:
        self._items.append(pcm)
        self._frames += len(pcm) // FRAME_BYTES
        while self._frames > QUEUE_S * RATE:
            old = next(i for i, item in enumerate(self._items) if isinstance(item, bytes))
            self._frames -= len(self._items[old]) // FRAME_BYTES
            del self._items[old]
        self._ready.set()

    def message(self, message: dict) -> None:
        """Drop the waiting sound and send this next."""
        self._items = deque(i for i in self._items if isinstance(i, dict))
        self._frames = 0
        self._items.append(message)
        self._ready.set()


class AudioHub:
    def __init__(self, buffer_s: float = 1.5, clock: Callable[[], float] = time.monotonic):
        self.buffer_s = buffer_s
        self.clock = clock
        self.tap: Callable[[bytes], None] | None = None  # the radio gets the same sound
        self._listener: Listener | None = None
        self._rest = b""  # start of a frame cut between two TCP chunks
        self._in_gap = False
        self._last_feed = float("-inf")

    # ---- sound --------------------------------------------------------
    def feed(self, data: bytes) -> None:
        data = self._rest + data
        cut = len(data) - len(data) % FRAME_BYTES
        self._rest = data[cut:]
        self._in_gap = False
        self._last_feed = self.clock()
        self._push(data[:cut])
        if self.tap:
            self.tap(data[:cut])

    def pad(self) -> None:
        a = self._listener
        if a is None:
            return
        now = self.clock()
        if now - self._last_feed <= GAP_S:
            return  # music is flowing, at worst a little late: never cut into it
        missing = int((now - a.t0) * RATE) - a.sent
        if missing <= GAP_S * RATE:
            return
        if not self._in_gap:
            self._in_gap = True
            if a.buffer_s is not None and now >= a.settled_at:
                drift = self.buffer_s - a.buffer_s  # > 0: the laptop plays faster than we send
                if abs(drift) > DRIFT_S:
                    a.t0 -= max(-MAX_SHIFT_S, min(MAX_SHIFT_S, drift))
                    missing = int((now - a.t0) * RATE) - a.sent
                    if missing <= 0:
                        return
        useful = min(missing, int(QUEUE_S * RATE))
        a.sent += missing - useful
        while useful > 0:
            n = min(useful, CHUNK_FRAMES)
            self._push(bytes(n * FRAME_BYTES))
            useful -= n

    def _push(self, pcm: bytes) -> None:
        if pcm and self._listener:
            self._listener.sent += len(pcm) // FRAME_BYTES
            self._listener.push(pcm)

    def flush(self) -> None:
        if self._listener:
            self._listener.message({"type": "flush"})
            self._listener.settled_at = self.clock() + SETTLE_S

    # ---- who is listening ---------------------------------------------
    def attach(self, client_id: str, force: bool = False) -> Listener | None:
        """None when another laptop is playing, unless forced."""
        now, old = self.clock(), self._listener
        if old:
            busy = self.listening() or now - old.since < ABSENT_AFTER_S
            if busy and not force and old.client_id != client_id:
                return None
            old.message({"type": "replaced"})
        self._listener = Listener(client_id, now)
        if old and old.client_id == client_id:
            self._listener.last_report = old.last_report  # back from a Wi-Fi drop: not an absence
        return self._listener

    def detach(self, listener: Listener) -> None:
        if self._listener is listener:
            self._listener = None

    def report(self, listener: Listener, buffer_s: float, underruns: int) -> None:
        listener.last_report = self.clock()
        listener.buffer_s = buffer_s
        listener.underruns = underruns

    def listening(self) -> bool:
        a = self._listener
        return bool(a and a.last_report is not None and self.clock() - a.last_report <= ABSENT_AFTER_S)

    def status(self) -> dict:
        if not self.listening():
            return {"connected": False, "buffer_s": None, "underruns": 0, "delay_s": 0.0}
        a = self._listener
        buffer_s = a.buffer_s or 0.0
        # What the laptop plays now left the server this long ago: shown with this delay.
        delay_s = round(buffer_s + a._frames / RATE, 2)
        return {"connected": True, "buffer_s": buffer_s, "underruns": a.underruns, "delay_s": delay_s}

    # ---- loops --------------------------------------------------------
    async def run(self, host: str, port: int) -> None:
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._read(host, port))
            tasks.create_task(self.pad_loop())

    async def pad_loop(self) -> None:
        """Fills silences so the browser never sees a dead socket; run by hub.run or, with two decks, by the app."""
        while True:
            self.pad()
            await asyncio.sleep(0.05)

    async def _read(self, host: str, port: int) -> None:
        last_seen = time.monotonic()
        while True:
            try:
                reader, writer = await asyncio.open_connection(host, port)
                keep_alive(writer)
                log.debug("audio: connected to %s:%s", host, port)  # at every track
                self._rest = b""
                try:
                    while data := await reader.read(CHUNK_FRAMES * FRAME_BYTES):
                        self.feed(data)
                finally:
                    last_seen = time.monotonic()
                    writer.close()
            except OSError:
                pass
            await asyncio.sleep(RETRY_S if time.monotonic() - last_seen < SLOW_AFTER_S else SLOW_RETRY_S)
