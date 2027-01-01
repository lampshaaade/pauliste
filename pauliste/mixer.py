"""Mixes the sound of two Mopidy decks, for crossfades between tracks.

Each deck sends raw PCM (S16LE, stereo, 48 kHz) in real time. The "lead" deck
drives the output: each time it sends n frames, n mixed frames go out, made of
its frames and of the other deck's waiting frames, each with its own gain. The
lead is the deck fading out until the fade is over, then the live deck; if the
lead goes quiet while the other deck plays, the other deck takes the lead.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections import deque
from typing import Callable

import numpy as np

from .audio import RATE, RETRY_S, SLOW_AFTER_S, SLOW_RETRY_S
from .spectrum import RATE as SPECTRUM_RATE
from .spectrum import keep_alive

log = logging.getLogger(__name__)

CHANNELS = 2
FRAME_BYTES = 4
MAX_WAITING_S = 0.5  # frames of the non-lead deck kept, the oldest dropped
LEAD_SILENT_S = 0.1  # the lead sent nothing for this long: the other deck leads
PUMP_S = 0.05
HEARD_S = 5.0  # a deck that sent sound this recently is playing
QUIET_DB = 18.0  # last second this far under the track's average: the end is quiet
QUIET_MIN_S = 5.0  # sound needed before judging


class _Level:
    """Loudness of one deck: last second, and average since the track started."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.total_energy = 0.0
        self.total_frames = 0
        self.recent: deque[tuple[int, float]] = deque()  # (frames, energy) per chunk
        self.recent_frames = 0

    def add(self, block: np.ndarray) -> None:
        frames = len(block) // CHANNELS
        if not frames:
            return
        energy = float(np.square(block, dtype=np.float64).sum())
        self.total_energy += energy
        self.total_frames += frames
        self.recent.append((frames, energy))
        self.recent_frames += frames
        while self.recent_frames - self.recent[0][0] >= RATE:
            self.recent_frames -= self.recent.popleft()[0]

    def quiet(self) -> bool:
        if self.total_frames < QUIET_MIN_S * RATE or not self.recent_frames:
            return False
        average = self.total_energy / self.total_frames
        last = sum(e for _, e in self.recent) / self.recent_frames
        if average <= 0:
            return False
        return last <= 0 or 10 * math.log10(average / last) >= QUIET_DB


class Mixer:
    def __init__(self, out: Callable[[bytes], None], analyzer=None, clock: Callable[[], float] = time.monotonic):
        self.out = out
        self.analyzer = analyzer
        self.clock = clock
        self._live = 0
        self._lead = 0
        self._rest = [b"", b""]  # start of a frame cut between two chunks
        self._waiting = [np.zeros(0, np.int16), np.zeros(0, np.int16)]
        self._last_data = [float("-inf"), float("-inf")]
        self._levels = [_Level(), _Level()]
        self._fade_from = 0
        self._fade_total = 0  # frames; 0 = not fading
        self._fade_done = 0
        self._an_pos = 0.0  # resampling position for the spectrum, in input frames
        self._trim = [1.0, 1.0]  # volume levelling: each deck's gain for the track it plays

    # ---- control ------------------------------------------------------
    @property
    def live(self) -> int:
        return self._live

    @property
    def fading(self) -> bool:
        return self._fade_total > 0

    def set_live(self, deck: int) -> None:
        self._live = deck
        self._fade_total = self._fade_done = 0
        self._switch_lead(deck)

    def crossfade(self, to: int, seconds: float) -> None:
        if seconds <= 0:
            self.set_live(to)
            return
        self._fade_from = 1 - to
        self._live = to
        self._fade_total = max(1, round(seconds * RATE))
        self._fade_done = 0
        self._lead = self._fade_from

    def set_trim(self, deck: int, gain: float) -> None:
        """Gain of this deck's track (volume levelling), set before it is heard."""
        self._trim[deck] = float(gain)

    def trim(self, deck: int) -> float:
        return self._trim[deck]

    def reset_level(self, deck: int) -> None:
        self._levels[deck].reset()

    def heard(self, deck: int) -> bool:
        """Its sound still arrives, whatever Mopidy answers."""
        return self.clock() - self._last_data[deck] < HEARD_S

    def quiet(self, deck: int) -> bool:
        return self._levels[deck].quiet()

    # ---- sound --------------------------------------------------------
    def feed(self, deck: int, data: bytes) -> None:
        data = self._rest[deck] + data
        cut = len(data) - len(data) % FRAME_BYTES
        self._rest[deck] = data[cut:]
        if not cut:
            return
        block = np.frombuffer(data[:cut], dtype="<i2")
        self._last_data[deck] = self.clock()
        self._levels[deck].add(block)
        if deck == self._lead:
            self._emit(block)
        else:
            w = np.concatenate((self._waiting[deck], block))
            cap = int(MAX_WAITING_S * RATE) * CHANNELS
            self._waiting[deck] = w[-cap:] if len(w) > cap else w

    def pump(self) -> None:
        other = 1 - self._lead
        if len(self._waiting[other]) and self.clock() - self._last_data[self._lead] > LEAD_SILENT_S:
            self._switch_lead(other)

    def _switch_lead(self, deck: int) -> None:
        self._lead = deck
        waiting, self._waiting[deck] = self._waiting[deck], np.zeros(0, np.int16)
        if len(waiting):
            self._emit(waiting)

    def _gains(self, frames: int) -> tuple[np.ndarray | float, np.ndarray | float]:
        """Gains of deck 0 and deck 1 for the next frames."""
        if not self._fade_total:
            return (1.0, 0.0) if self._live == 0 else (0.0, 1.0)
        p = np.minimum((self._fade_done + np.arange(frames)) / self._fade_total, 1.0)
        g_to, g_from = np.sin(p * math.pi / 2), np.cos(p * math.pi / 2)
        self._fade_done += frames
        if self._fade_done >= self._fade_total:
            self._fade_total = self._fade_done = 0
        return (g_from, g_to) if self._fade_from == 0 else (g_to, g_from)

    def _emit(self, lead_block: np.ndarray) -> None:
        frames = len(lead_block) // CHANNELS
        other = 1 - self._lead
        w = self._waiting[other]
        take = min(len(w), len(lead_block))
        other_block = np.zeros(len(lead_block), np.float32)
        other_block[:take] = w[:take]
        self._waiting[other] = w[take:]
        decks = [None, None]
        decks[self._lead] = lead_block.astype(np.float32)
        decks[other] = other_block
        g0, g1 = self._gains(frames)
        if isinstance(g0, np.ndarray):
            g0, g1 = np.repeat(g0, CHANNELS), np.repeat(g1, CHANNELS)
        mixed = decks[0] * (g0 * self._trim[0]) + decks[1] * (g1 * self._trim[1])
        pcm = np.clip(np.rint(mixed), -32768, 32767).astype("<i2")
        self.out(pcm.tobytes())
        self._to_spectrum(pcm)
        if not self._fade_total and self._lead != self._live:
            self._switch_lead(self._live)  # the fade is over: the new track leads

    def _to_spectrum(self, pcm: np.ndarray) -> None:
        if self.analyzer is None:
            return
        mono = (pcm[0::2].astype(np.float32) + pcm[1::2]) / 2
        n = len(mono)
        step = RATE / SPECTRUM_RATE
        pos = np.arange(self._an_pos, n, step)
        if len(pos):
            values = np.interp(pos, np.arange(n), mono)
            self._an_pos = pos[-1] + step - n
            self.analyzer.feed(np.rint(values).astype("<i2").tobytes())
        else:
            self._an_pos -= n

    # ---- loops --------------------------------------------------------
    async def run(self, sources: list[tuple[str, int]]) -> None:
        async with asyncio.TaskGroup() as tasks:
            for deck, (host, port) in enumerate(sources):
                tasks.create_task(self._read(deck, host, port))
            tasks.create_task(self._pump_loop())

    async def _pump_loop(self) -> None:
        while True:
            try:
                self.pump()
            except Exception:
                log.exception("sound of the decks")
            await asyncio.sleep(PUMP_S)

    async def _read(self, deck: int, host: str, port: int) -> None:
        last_seen = time.monotonic()
        while True:
            try:
                reader, writer = await asyncio.open_connection(host, port)
                keep_alive(writer)
                self._rest[deck] = b""
                try:
                    while data := await reader.read(3840):
                        try:
                            self.feed(deck, data)
                        except Exception:  # one bad chunk must not end the sound of both decks
                            log.exception("sound of deck %d", deck + 1)
                finally:
                    last_seen = time.monotonic()
                    writer.close()
            except OSError:
                pass
            await asyncio.sleep(RETRY_S if time.monotonic() - last_seen < SLOW_AFTER_S else SLOW_RETRY_S)
