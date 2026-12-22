"""Mixes the sound of two Mopidy decks, for crossfades between tracks.

Each deck sends raw PCM (S16LE, stereo, 48 kHz) in real time. The "lead" deck
drives the output: each time it sends n frames, n mixed frames go out, made of
its frames and of the other deck's waiting frames, each with its own gain. The
lead is the deck fading out until the fade is over, then the live deck; if the
lead goes quiet while the other deck plays, the other deck takes the lead.

A DJ transition (dj.py) is a passage made ahead that starts as one track and ends as the next. The mixer
steps into it, and out of it, by finding in it the very sound the deck has just sent: no seam. In between
the decks are not heard and the passage runs on the clock.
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

log = logging.getLogger(__name__)

CHANNELS = 2
FRAME_BYTES = 4
MAX_WAITING_S = 0.5  # frames of the non-lead deck kept, the oldest dropped
LEAD_SILENT_S = 0.1  # the lead sent nothing for this long: the other deck leads
PUMP_S = 0.05
QUIET_DB = 18.0  # last second this far under the track's average: the end is quiet
QUIET_MIN_S = 5.0  # sound needed before judging
KEEP_S = 1.6  # last sound of each deck, to find our place in a passage
PROBE_S = 0.5
SAME = 0.9  # correlation from which two sounds are the same one
AS_GOOD = 0.003  # a loop repeats: between equals, the place nearest to the expected one
LATE_S = 0.5  # stepping onto a deck sends at once the sound it is ahead by: made up for beforehand,
LATE_PACE = 0.025  # the passage being sent a little slower than it is heard, until it is this late
MAX_BURST_S = 0.5  # after a hiccup, the passage never catches up more than this at once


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


class _Playing:
    """A passage being played."""

    def __init__(self, pcm: np.ndarray, pos: int, volume: float, now: float):
        self.pcm, self.pos = pcm, pos
        self.volume = self.volume_at_start = volume
        self.base, self.sent = now, 0  # frames sent since base
        self.paced = now
        self.held_at: float | None = None
        self.to: int | None = None  # deck it is fading into
        self.fade_total = self.fade_done = 0

    def take(self, frames: int) -> np.ndarray:
        part = self.pcm[self.pos:self.pos + frames].astype(np.float32) * self.volume
        self.pos += frames
        self.sent += frames
        return part if len(part) == frames else np.concatenate((part, np.zeros((frames - len(part), 2), np.float32)))


def locate(sound: np.ndarray, pcm: np.ndarray, expected: int, reach: int) -> tuple[int, float] | None:
    """Where in pcm the last PROBE_S of `sound` ends (frame), and how loud it is compared with pcm."""
    n = int(PROBE_S * RATE)
    if len(sound) < n:
        return None
    probe = sound[-n:].astype(np.float32).sum(axis=1)
    lo = max(0, expected - reach - n)
    ref = pcm[lo:expected + reach].astype(np.float32).sum(axis=1)
    power = float(np.dot(probe, probe))
    if len(ref) < n or power < n:  # nothing there, or silence
        return None
    size = 1 << (len(ref) + n).bit_length()
    dots = np.fft.irfft(np.fft.rfft(ref, size) * np.conj(np.fft.rfft(probe, size)), size)[: len(ref) - n + 1]
    total = np.concatenate(([0.0], np.cumsum(ref.astype(np.float64) ** 2)))
    energy = np.maximum(total[n:] - total[:-n], 1.0)
    r = dots / np.sqrt(energy * power)
    top = float(r.max())
    if top < SAME:
        return None
    good = np.flatnonzero(r >= top - AS_GOOD)
    # neighbours of a peak are nearly as good: keep the peaks themselves
    good = [i for i in good if r[i] == r[max(0, i - 200):i + 201].max()]
    i = min(good, key=lambda i: abs(lo + i + n - expected))
    return int(lo + i + n), float(dots[i] / energy[i])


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
        self._recent: list[deque] = [deque(), deque()]  # last blocks of each deck
        self._recent_len = [0, 0]
        self._playing: _Playing | None = None
        self._over = 0.0  # seconds of sound sent beyond real time, by the passages so far
        self._trim = [1.0, 1.0]  # volume levelling: each deck's gain for the track it plays

    # ---- control ------------------------------------------------------
    @property
    def live(self) -> int:
        return self._live

    @property
    def fading(self) -> bool:
        return self._fade_total > 0 or (self._playing is not None and self._playing.to is not None)

    def set_live(self, deck: int) -> None:
        self._playing = None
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

    # ---- passages made ahead ------------------------------------------
    def enter(self, pcm: np.ndarray, expected_s: float) -> bool:
        """Step into the passage from the live deck, which should be about there in it. False: not found."""
        if self._playing is not None or self._fade_total or self._lead != self._live:
            return False
        found = locate(self._last_sound(self._live), pcm, int(expected_s * RATE), RATE)
        if found is None:
            return False
        # found: how loud the deck is compared with the passage, before its trim (Mopidy's own volume is in it)
        self._playing = _Playing(pcm, found[0], found[1] * self._trim[self._live], self.clock())
        self._waiting = [np.zeros(0, np.int16), np.zeros(0, np.int16)]
        return True

    @property
    def passage_s(self) -> float | None:
        """Where we are in the passage, None when none is playing."""
        return None if self._playing is None else self._playing.pos / RATE

    def leave(self, deck: int) -> float | None:
        """Step out of the passage onto this deck, which plays the same sound. Gives how far ahead of the
        passage the deck is (s): done if it is not negative. None: the deck's sound was not found."""
        p = self._playing
        if p is None or p.to is not None:
            return None
        sound = self._last_sound(deck)
        found = locate(sound, p.pcm, p.pos, 2 * RATE)
        if found is None:
            return None
        ahead = found[0] - p.pos
        if ahead < 0:
            return ahead / RATE
        if ahead > len(sound):
            return None
        self._playing = None
        self._live = self._lead = deck
        self._fade_total = self._fade_done = 0
        self._waiting = [np.zeros(0, np.int16), np.zeros(0, np.int16)]
        if ahead:
            self._over += ahead / RATE
            self._emit(sound[-ahead:].reshape(-1))
        return ahead / RATE

    def leave_fading(self, deck: int, seconds: float) -> None:
        """Fade from the passage to this deck, starting with the deck's first sound."""
        p = self._playing
        if p is None:
            self.crossfade(deck, seconds)
            return
        self._last_data[deck] = float("-inf")
        p.to, p.fade_total, p.fade_done = deck, max(1, round(seconds * RATE)), 0

    def hold(self, on: bool) -> None:
        """Pause: the passage waits."""
        p = self._playing
        if p is None:
            return
        if on and p.held_at is None:
            p.held_at = self.clock()
        elif not on and p.held_at is not None:
            p.base += self.clock() - p.held_at
            p.paced = self.clock()
            p.held_at = None

    def scale(self, factor: float) -> None:
        """The volume moved, to `factor` times what it was on entering: the decks follow by themselves, not the passage."""
        if self._playing is not None:
            self._playing.volume = self._playing.volume_at_start * factor

    def _last_sound(self, deck: int) -> np.ndarray:
        blocks = self._recent[deck]
        return np.concatenate(list(blocks)).reshape(-1, CHANNELS) if blocks else np.zeros((0, 2), np.int16)

    def _remember(self, deck: int, block: np.ndarray) -> None:
        kept = self._recent[deck]
        kept.append(block)
        self._recent_len[deck] += len(block)
        while self._recent_len[deck] - len(kept[0]) >= KEEP_S * RATE * CHANNELS:
            self._recent_len[deck] -= len(kept.popleft())

    def _forget(self, deck: int) -> None:
        self._recent[deck].clear()
        self._recent_len[deck] = 0

    def _play_passage(self) -> None:
        p = self._playing
        if p is None or p.held_at is not None:
            return
        now = self.clock()
        if p.to is not None and now - self._last_data[p.to] <= LEAD_SILENT_S:
            return  # the deck it fades into sets the pace
        late = min((now - p.paced) * LATE_PACE, max(0.0, self._over + LATE_S))
        p.paced = now
        p.base += late
        self._over -= late
        due = int((now - p.base) * RATE) - p.sent
        if due > MAX_BURST_S * RATE:
            skipped = due - int(MAX_BURST_S * RATE)
            p.base += skipped / RATE
            due -= skipped
        if due > 0:
            self._send(p.take(due))

    def _fade_out_of_passage(self, block: np.ndarray) -> None:
        p = self._playing
        deck = p.to
        frames = len(block) // CHANNELS
        r = np.minimum((p.fade_done + np.arange(frames)) / p.fade_total, 1.0)[:, None] * math.pi / 2
        p.fade_done += frames
        self._send(p.take(frames) * np.cos(r) + block.reshape(-1, CHANNELS).astype(np.float32) * self._trim[deck] * np.sin(r))
        if p.fade_done >= p.fade_total:
            self.set_live(deck)

    def _send(self, sound: np.ndarray) -> None:
        pcm = np.clip(np.rint(sound), -32768, 32767).astype("<i2").reshape(-1)
        self.out(pcm.tobytes())
        self._to_spectrum(pcm)

    def set_trim(self, deck: int, gain: float) -> None:
        """Gain of this deck's track (volume levelling), set before it is heard."""
        self._trim[deck] = float(gain)

    def trim(self, deck: int) -> float:
        return self._trim[deck]

    def reset_level(self, deck: int) -> None:
        self._forget(deck)
        self._levels[deck].reset()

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
        self._remember(deck, block)
        if self._playing is not None:
            if deck == self._playing.to and self._playing.held_at is None:
                self._fade_out_of_passage(block)
        elif deck == self._lead:
            self._emit(block)
        else:
            w = np.concatenate((self._waiting[deck], block))
            cap = int(MAX_WAITING_S * RATE) * CHANNELS
            self._waiting[deck] = w[-cap:] if len(w) > cap else w

    def pump(self) -> None:
        if self._playing is not None:
            self._play_passage()
            return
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
        self._send(mixed)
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
            self.pump()
            await asyncio.sleep(PUMP_S if self._playing is None else PUMP_S / 2)

    async def _read(self, deck: int, host: str, port: int) -> None:
        last_seen = time.monotonic()
        while True:
            try:
                reader, writer = await asyncio.open_connection(host, port)
                self._rest[deck] = b""
                try:
                    while data := await reader.read(3840):
                        self.feed(deck, data)
                finally:
                    last_seen = time.monotonic()
                    writer.close()
            except OSError:
                pass
            await asyncio.sleep(RETRY_S if time.monotonic() - last_seen < SLOW_AFTER_S else SLOW_RETRY_S)
