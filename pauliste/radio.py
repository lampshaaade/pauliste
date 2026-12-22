"""The party as a web radio: one MP3 stream for several listeners, a browser or any player.

The sound is encoded once, and only while somebody listens. Like the laptop's stream it runs
in real time: silence fills the gaps between tracks and the pauses, so players never starve.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import AsyncIterator, Callable

import lameenc
from starlette.responses import StreamingResponse

from .audio import ABSENT_AFTER_S, FRAME_BYTES, GAP_S, QUEUE_S, RATE

log = logging.getLogger(__name__)

KBPS = 160
MP3_FRAME = 480  # bytes: constant bit rate at 48 kHz, 24 ms of sound
FRAMES_PER_S = RATE / 1152
BURST_S = 2.0  # sound given at once to a new listener, so that it starts right away
BURST_FRAMES = round(BURST_S * FRAMES_PER_S)
MAX_LISTENERS = 20
BACKLOG_FRAMES = round(10 * FRAMES_PER_S)  # a listener this late is gone, or cannot follow
METAINT = 16000  # bytes of sound between two titles (ICY)


class RadioListener:
    def __init__(self) -> None:
        self._items: deque[tuple[bytes, str]] = deque()
        self._ready = asyncio.Event()
        self.closed = False

    def push(self, frame: bytes, title: str) -> None:
        self._items.append((frame, title))
        self._ready.set()

    def close(self) -> None:
        self.closed = True
        self._items.clear()
        self._ready.set()

    def __len__(self) -> int:
        return len(self._items)

    async def chunks(self) -> AsyncIterator[tuple[bytes, str]]:
        """(MP3, title playing at that moment), until closed."""
        while True:
            while not self._items and not self.closed:
                self._ready.clear()
                await self._ready.wait()
            if self.closed:
                return
            title = self._items[0][1]
            data = []
            while self._items and self._items[0][1] == title:
                data.append(self._items.popleft()[0])
            yield b"".join(data), title


class Radio:
    def __init__(self, on: Callable[[], bool], title: Callable[[], str], clock: Callable[[], float] = time.monotonic):
        self.on = on
        self.title = title
        self.clock = clock
        self._listeners: list[RadioListener] = []
        self._recent: deque[tuple[bytes, str]] = deque(maxlen=BURST_FRAMES)
        self._encoder = None
        self._rest = b""  # start of an MP3 frame
        self._t0 = 0.0
        self._sent = 0  # PCM frames encoded since t0
        self._last_feed = float("-inf")
        self._left_at = float("-inf")  # last time the last listener left

    # ---- listeners ----------------------------------------------------
    @property
    def count(self) -> int:
        return len(self._listeners)

    def listening(self) -> bool:
        """A listener who comes back at once (Wi-Fi drop) does not pause the music."""
        return self.on() and (bool(self._listeners) or self.clock() - self._left_at <= ABSENT_AFTER_S)

    def attach(self) -> RadioListener | None:
        """None when the radio is off or full."""
        if not self.on() or self.count >= MAX_LISTENERS:
            return None
        if not self._listeners:
            self._start()
        listener = RadioListener()
        for item in self._recent:
            listener.push(*item)
        self._listeners.append(listener)
        return listener

    def detach(self, listener: RadioListener) -> None:
        listener.close()
        if listener in self._listeners:
            self._listeners.remove(listener)
            if not self._listeners:
                self._left_at = self.clock()

    def close_all(self) -> None:
        for listener in list(self._listeners):
            self.detach(listener)

    # ---- sound --------------------------------------------------------
    def _start(self) -> None:
        """First listener: a new stream, that begins with silence."""
        e = self._encoder = lameenc.Encoder()
        e.set_bit_rate(KBPS)
        e.set_in_sample_rate(RATE)
        e.set_channels(2)
        e.set_quality(5)
        self._rest = b""
        self._recent.clear()
        while len(self._recent) < BURST_FRAMES:
            self._encode(bytes(1152 * FRAME_BYTES), "")
        self._t0, self._sent = self.clock(), 0
        self._last_feed = float("-inf")

    def feed(self, pcm: bytes) -> None:
        """S16LE stereo 48 kHz, whole frames, in real time."""
        if not pcm or not self._listeners:
            return
        self._last_feed = self.clock()
        self._sent += len(pcm) // FRAME_BYTES
        self._encode(pcm, self.title())

    def pad(self) -> None:
        if not self._listeners:
            return
        now = self.clock()
        if now - self._last_feed <= GAP_S:
            return
        missing = int((now - self._t0) * RATE) - self._sent
        if missing <= GAP_S * RATE:
            return
        self._sent += missing
        self._encode(bytes(min(missing, int(QUEUE_S * RATE)) * FRAME_BYTES), self.title())

    def _encode(self, pcm: bytes, title: str) -> None:
        data = self._rest + self._encoder.encode(pcm)
        cut = len(data) - len(data) % MP3_FRAME
        self._rest = data[cut:]
        for i in range(0, cut, MP3_FRAME):
            item = (data[i:i + MP3_FRAME], title)
            self._recent.append(item)
            for listener in self._listeners:
                listener.push(*item)
        for listener in [x for x in self._listeners if len(x) > BACKLOG_FRAMES]:
            log.info("radio: a listener no longer follows, dropped")
            self.detach(listener)

    async def run(self) -> None:
        while True:
            self.pad()
            await asyncio.sleep(0.05)


def icy_block(title: str) -> bytes:
    """StreamTitle for the players that show it: one length byte, then text in blocks of 16."""
    clean = " ".join(title.replace("'", "’").replace(";", ",").split())
    text = clean.encode()[:255 * 16 - len("StreamTitle='';")].decode(errors="ignore")
    raw = f"StreamTitle='{text}';".encode()
    blocks = -(-len(raw) // 16)
    return bytes([blocks]) + raw.ljust(blocks * 16, b"\0")


async def with_titles(chunks: AsyncIterator[tuple[bytes, str]], metaint: int = METAINT) -> AsyncIterator[bytes]:
    """The sound with a title block every metaint bytes (empty when the title is the same)."""
    left, shown = metaint, None
    async for data, title in chunks:
        out = []
        while len(data) >= left:
            out += [data[:left], b"\0" if title == shown else icy_block(title)]
            data, left, shown = data[left:], metaint, title
        out.append(data)
        left -= len(data)
        yield b"".join(out)


async def _sound(chunks: AsyncIterator[tuple[bytes, str]]) -> AsyncIterator[bytes]:
    async for data, _ in chunks:
        yield data


HEADERS = {"Cache-Control": "no-store", "X-Accel-Buffering": "no", "icy-name": "Pauliste", "icy-br": str(KBPS)}


class RadioResponse(StreamingResponse):
    """Leaves the radio however the connection ends."""

    def __init__(self, radio: Radio, listener: RadioListener, titles: bool):
        self.radio, self.listener = radio, listener
        headers = {**HEADERS, "icy-metaint": str(METAINT)} if titles else HEADERS
        chunks = listener.chunks()
        super().__init__(with_titles(chunks) if titles else _sound(chunks), media_type="audio/mpeg", headers=headers)

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.radio.detach(self.listener)
