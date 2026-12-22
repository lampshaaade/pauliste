"""The party as a web radio: one MP3 stream for several listeners, a browser or any player.

The sound is encoded once, and only while somebody listens or may come back from a pause:
the last half hour is kept, so that a page can go on where it was. Like the laptop's stream it runs
in real time: silence fills the gaps between tracks and the pauses, so players never starve.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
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
KEPT_S = 30 * 60  # a pause this long loses nothing (about 40 MB)
KEPT_FRAMES = round(KEPT_S * FRAMES_PER_S)
MAX_LISTENERS = 20
BACKLOG_FRAMES = round(10 * FRAMES_PER_S)  # a listener this late is gone, or cannot follow
METAINT = 16000  # bytes of sound between two titles (ICY)


class RadioListener:
    """A place in the radio's recent sound: at the end for the live, further back after a pause."""

    def __init__(self, radio: "Radio", pos: int, late: bool) -> None:
        self.radio = radio
        self.pos = self.start = pos
        self.late = late
        self._since = radio.clock()
        self._ready = asyncio.Event()
        self.closed = False

    def due(self) -> int:
        """Up to where it may hear now. The past is given in real time, not all at once."""
        if not self.late:
            return self.radio.head
        return min(self.radio.head, self.start + BURST_FRAMES + int((self.radio.clock() - self._since) * FRAMES_PER_S))

    def wake(self) -> None:
        self._ready.set()

    def close(self) -> None:
        self.closed = True
        self._ready.set()

    def __len__(self) -> int:
        return max(0, self.due() - self.pos)

    async def chunks(self) -> AsyncIterator[tuple[bytes, str]]:
        """(MP3, title playing at that moment), until closed."""
        while not self.closed:
            end = self.due()
            if self.pos < end:
                self.pos = max(self.pos, self.radio.oldest)
                first, title = self.radio.frame(self.pos)
                data = [first]
                while self.pos + len(data) < end and self.radio.frame(self.pos + len(data))[1] == title:
                    data.append(self.radio.frame(self.pos + len(data))[0])
                self.pos += len(data)
                yield b"".join(data), title
                continue
            self._ready.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._ready.wait(), 0.25 if self.late else None)


class Radio:
    def __init__(self, on: Callable[[], bool], title: Callable[[], str], clock: Callable[[], float] = time.monotonic):
        self.on = on
        self.title = title
        self.clock = clock
        self._listeners: list[RadioListener] = []
        self._frames: list[tuple[bytes, str] | None] = [None] * KEPT_FRAMES  # frame n is at n % KEPT_FRAMES
        # Number of the next frame. Counted from the epoch, so that a page paused while the server
        # restarted never holds a number that means another sound.
        self.head = self._first = int(time.time() * FRAMES_PER_S)
        self._encoder = None
        self._rest = b""  # start of an MP3 frame
        self._t0 = 0.0
        self._sent = 0  # PCM frames encoded since t0
        self._last_feed = float("-inf")
        self._left_at = float("-inf")  # last time the last listener left

    # ---- recent sound -------------------------------------------------
    @property
    def oldest(self) -> int:
        return max(self._first, self.head - KEPT_FRAMES)

    def frame(self, n: int) -> tuple[bytes, str]:
        return self._frames[n % KEPT_FRAMES]

    def _stale(self) -> bool:
        """The last seconds kept are not what plays now."""
        return self.head - self.oldest < BURST_FRAMES or (not self._listeners and self.clock() - self._last_feed > GAP_S)

    def live_start(self) -> int:
        """The first frame a new live listener will get."""
        return self.head if self._stale() else self.head - BURST_FRAMES

    # ---- listeners ----------------------------------------------------
    @property
    def count(self) -> int:
        return len(self._listeners)

    def listening(self) -> bool:
        """A listener who comes back at once (Wi-Fi drop) does not pause the music."""
        return self.on() and (bool(self._listeners) or self.clock() - self._left_at <= ABSENT_AFTER_S)

    def attach(self, start: int | None = None) -> RadioListener | None:
        """Live, or from a frame heard earlier. None when the radio is off or full."""
        if not self.on() or self.count >= MAX_LISTENERS:
            return None
        self._start_encoder()
        if start is None:
            pos = self.live_start()
            if pos == self.head:  # begins with silence, so that the player starts right away
                while self.head - pos < BURST_FRAMES:
                    self._encode(bytes(1152 * FRAME_BYTES), "")
        else:
            pos = min(max(start, self.oldest), self.head)
        if not self._listeners:
            self._t0, self._sent = self.clock(), 0
        listener = RadioListener(self, pos, late=start is not None)
        self._listeners.append(listener)
        return listener

    def detach(self, listener: RadioListener) -> None:
        listener.close()
        if listener in self._listeners:
            self._listeners.remove(listener)
            if not self._listeners:
                self._left_at = self.clock()

    def close_all(self) -> None:
        """The host turned the radio off, or closed the party: nothing is kept."""
        for listener in list(self._listeners):
            self.detach(listener)
        self._forget()

    def _forget(self) -> None:
        self._frames = [None] * KEPT_FRAMES
        self._first = self.head
        self._left_at = float("-inf")

    # ---- sound --------------------------------------------------------
    def _start_encoder(self) -> None:
        if self._encoder is None:
            e = self._encoder = lameenc.Encoder()
            e.set_bit_rate(KBPS)
            e.set_in_sample_rate(RATE)
            e.set_channels(2)
            e.set_quality(5)

    def _wanted(self) -> bool:
        """Somebody listens, or may come back from a pause."""
        return bool(self._listeners) or self.clock() - self._left_at <= KEPT_S

    def feed(self, pcm: bytes) -> None:
        """S16LE stereo 48 kHz, whole frames, in real time."""
        if not pcm or not self._wanted():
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
            self._frames[self.head % KEPT_FRAMES] = (data[i:i + MP3_FRAME], title)
            self.head += 1
        for listener in self._listeners:
            listener.wake()
        for listener in [x for x in self._listeners if len(x) > BACKLOG_FRAMES]:
            log.info("radio: a listener no longer follows, dropped")
            self.detach(listener)

    async def run(self) -> None:
        while True:
            self.pad()
            if self.oldest < self.head and not self._wanted():
                self._forget()  # nobody came back: the memory is given back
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
