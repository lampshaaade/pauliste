"""Prepares one DJ transition from two audio files: python -m pauliste.djmix job.json

Runs in its own process, at low priority, while the first track plays: nothing here touches the
sound going out. The result is one stretch of sound (raw PCM) that starts as the first track, exactly,
and ends as the second track, exactly, so that the mixer can step into it and out of it unheard:

  HEAD_S of the first track | the mix | the second track coming back to its speed | TAIL_S of it as it is

Two ways to mix, tried on real parties:
- both tracks keep a steady beat and their tempos are within 8 %: the new one takes the old one's tempo
  (same pitch), over 8 or 16 bars starting on a phrase, 4 bars when their notes clash;
- otherwise a shorter mix, on a beat when there is one.
In both the bass changes hands on a beat, the old track leaves before it dies away, a whispered start is skipped.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

RATE = 48000
N = 960  # block, 20 ms
HEAD_S = 10.0
TAIL_S = 14.0
MAX_TRACK_S = 15 * 60
MIN_TRACK_S = 75
WIDE = 0.08  # tempo change allowed, pitch kept
NARROW = 0.04  # the same, turntable style (the pitch follows)
MAX_CUT_S = 30.0  # of the first track's end
CLASH = 0.2  # notes heard together agree less than this: short mix
GLIDE_S = 16.0  # back to the second track's own speed
LIFT_S = 12.0

# ---- filters and gains -------------------------------------------------------
TAPS = 2049  # linear phase: 21 ms late, made up for in render()
HALF = TAPS // 2
BASS_HZ = 180.0
_n = np.arange(TAPS) - HALF
_win = np.hamming(TAPS)


class NoMix(Exception):
    """These two tracks get the usual crossfade."""


def lowpass(fc: float) -> np.ndarray:
    h = np.sinc(2 * fc / RATE * _n) * _win
    return (h / h.sum()).astype(np.float32)


def ease(p: float, a: float, b: float) -> float:
    x = min(1.0, max(0.0, (p - a) / (b - a)))
    return x * x * (3 - 2 * x)


class HighPass:
    """High pass whose cutoff and depth move without clicks: old and new filter cross-faded in each block."""

    def __init__(self) -> None:
        self.past = np.zeros((TAPS - 1, 2), np.float32)
        self.size = 1 << math.ceil(math.log2(N + 2 * TAPS))
        self.old = None

    def __call__(self, x: np.ndarray, fc: float, depth: float):
        buf = np.concatenate((self.past, x))
        self.past = buf[-(TAPS - 1):]
        spec = np.fft.rfft(buf, self.size, axis=0)
        fc = round(fc, 1)
        kernel = self.old[2] if self.old and self.old[0] == fc else np.fft.rfft(lowpass(fc), self.size)[:, None]
        new = (fc, depth, kernel)
        old = self.old or new
        cut = slice(TAPS - 1, TAPS - 1 + len(x))
        low = np.fft.irfft(spec * new[2], self.size, axis=0)[cut]
        low_old = low if old[2] is new[2] else np.fft.irfft(spec * old[2], self.size, axis=0)[cut]
        r = np.linspace(0, 1, len(x), endpoint=False, dtype=np.float32)[:, None]
        self.old = new
        return buf[HALF:HALF + len(x)] - (low_old * old[1] * (1 - r) + low * new[1] * r), low


def gains(p):
    """Old and new track's gains along the mix (p: 0 to 1)."""
    return np.cos(np.pi / 2 * np.clip((p - 0.2) / 0.8, 0, 1)), np.sin(np.pi / 2 * np.clip(p / 0.7, 0, 1))


class Blend:
    """The bass changes hands, then the old track gets thinner and thinner."""

    def __init__(self, seconds: float, beat: float = 0.0) -> None:
        self.a, self.b = HighPass(), HighPass()
        self.total, self.done = seconds * RATE, 0
        self.step = beat / seconds
        self.low_a = self.low_b = 0.0
        self.swap: float | None = None  # when the bass changes hands (0..1)
        self.last = (1.0, 0.0)

    def __call__(self, xa: np.ndarray, xb: np.ndarray, mixing: bool) -> np.ndarray:
        p = min(1.0, self.done / self.total) if mixing else 0.0
        if self.swap is None and mixing and (p >= 0.45 or (p > 0.12 and self.low_a < self.low_b - 9)):
            self.swap = math.ceil(p / self.step - 1e-6) * self.step if self.step else p  # sooner if the old bass is gone
        s = ease(p, self.swap, self.swap + (self.step or 0.14)) if self.swap is not None else 0.0
        thin = ease(p, max(0.5, self.swap or 0.5), 1.0)
        ya, la = self.a(xa, BASS_HZ * (2600 / BASS_HZ) ** thin, s)
        yb, lb = self.b(xb, BASS_HZ * (420 / BASS_HZ) ** (1 - ease(p, 0.0, 0.4)), 1 - s)
        self.low_a += 0.06 * (10 * math.log10(float(np.mean(la**2)) + 1e-9) - self.low_a)
        self.low_b += 0.06 * (10 * math.log10(float(np.mean(lb**2)) + 1e-9) - self.low_b)
        g = tuple(float(v) for v in gains(p))
        r = np.linspace(0, 1, len(xa), endpoint=False, dtype=np.float32)[:, None]
        out = ya * (self.last[0] + (g[0] - self.last[0]) * r) + yb * (self.last[1] + (g[1] - self.last[1]) * r)
        self.last = g
        if mixing:
            self.done += len(xa)
        return out


def limit(x: np.ndarray, top: float = 31000.0) -> np.ndarray:
    """Peaks held back smoothly, one block ahead."""
    peaks = np.abs(x).reshape(-1, N * 2).max(axis=1)
    g = np.minimum(1, top / np.maximum(peaks, 1))
    g = np.minimum(g, np.minimum(np.append(g[1:], 1), np.append(1, g[:-1])))
    for i in range(1, len(g)):
        g[i] = min(g[i], g[i - 1] + 0.012)
    curve = np.interp(np.arange(len(x)), np.arange(len(g)) * N + N / 2, g)
    return x * curve[:, None].astype(np.float32)


def read(x: np.ndarray, pos: np.ndarray) -> np.ndarray:
    """The sound at fractional positions (cubic), silence outside."""
    i = np.floor(pos).astype(np.int64)
    f = (pos - i).astype(np.float32)[:, None]

    def at(k):
        inside = ((i + k >= 0) & (i + k < len(x)))[:, None]
        return np.where(inside, x[np.clip(i + k, 0, len(x) - 1)], 0).astype(np.float32)

    a, b, c, d = at(-1), at(0), at(1), at(2)
    return b + 0.5 * f * (c - a + f * (2 * a - 5 * b + 4 * c - d + f * (3 * (b - c) + d - a)))


# ---- rhythm and harmony --------------------------------------------------------
HOP = 256
FPS = RATE / HOP


def onsets(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Sudden rises of energy: everything (the low end counting as much as the rest), and the low end alone."""
    m = x.astype(np.float32).mean(axis=1) / 32768
    n = 1024
    if len(m) < n:
        return np.zeros(1), np.zeros(1)
    w = np.lib.stride_tricks.sliding_window_view(m, n)[::HOP] * np.hanning(n).astype(np.float32)
    mag = np.log1p(200 * np.abs(np.fft.rfft(w, axis=1)))
    d = np.maximum(0, np.diff(mag, axis=0, prepend=mag[:1]))

    def flat(v):
        v = v - np.convolve(v, np.ones(94) / 94, "same")
        return np.maximum(0, v) / (v.std() + 1e-9)

    low = flat(d[:, 1:5].mean(axis=1))
    return low + flat(d[:, 5:200].mean(axis=1)), low


def comb(on: np.ndarray, period: float) -> tuple[float, float]:
    """Best phase for this period: mean onset on the beats, over the mean everywhere."""
    k = int((len(on) - 2) / period)
    phases = np.arange(0, period, 1.0)
    idx = np.minimum(np.round(phases[:, None] + np.arange(k)[None] * period).astype(int), len(on) - 1)
    s = on[idx].mean(axis=1)
    i = int(s.argmax())
    return s[i] / (on.mean() + 1e-9), phases[i]


def grid(x: np.ndarray, around: float | None = None) -> dict | None:
    """Tempo, a beat and the start of a bar in this stretch; "sure" when the beat is clear."""
    on, low = onsets(x)
    on = np.convolve(on, [0.25, 0.5, 0.25], "same")
    if len(on) < FPS * 8:
        return None
    z = on - on.mean()
    size = 1 << (len(z).bit_length() + 1)
    ac = np.fft.irfft(np.abs(np.fft.rfft(z, size)) ** 2)[: len(z)]
    ac = ac / (ac[0] + 1e-9)
    bpms = np.arange(70, 160, 0.5)
    lag = 60 * FPS / bpms

    def at(lags):
        return np.interp(lags, np.arange(len(ac)), ac)

    s = (at(lag) + 0.7 * at(2 * lag) + 0.5 * at(4 * lag)) * np.exp(-0.5 * (np.log2(bpms / 112) / 0.7) ** 2)
    if around:
        s = np.where(np.abs(bpms / around - 1) < 0.035, s, -9)  # the track's own tempo is known
    coarse = bpms[s.argmax()]
    lows = np.convolve(low, np.ones(5) / 5, "same")

    def weight(b):  # 100 or 150? the one whose beats all carry low end
        return max(comb(lows, 60 * FPS / q)[0] for q in np.arange(b - 0.6, b + 0.6, 0.06))

    near = [b for b in (coarse, coarse * 1.5, coarse / 1.5) if 70 <= b <= 160 and (b == coarse or not around)] or [coarse]
    w = [weight(b) for b in near]
    if max(w) > 1.25 * w[0]:
        coarse = near[int(np.argmax(w))]
    fine = np.arange(coarse - 1.5, coarse + 1.5, 0.03)
    score = [comb(on, 60 * FPS / b)[0] for b in fine]
    i = int(np.argmax(score))
    period = 60 / fine[i]
    kick = np.convolve(low, np.ones(7) / 7, "same")

    def phase(o, k):  # on the beat, not between two: the side with the low end
        q = comb(o, period * FPS)[1]
        side = [q, (q + period * FPS / 2) % (period * FPS)]
        n = int((len(o) - 2) / (period * FPS))
        v = [np.mean([k[min(len(k) - 1, int(c + j * period * FPS))] for j in range(n)]) for c in side]
        return side[int(v[1] > 1.15 * v[0])] / FPS

    first, h = phase(on, kick), len(on) // 2
    drift = ((h / FPS + phase(on[h:], kick[h:])) - phase(on[:h], kick[:h])) % period
    drift = min(drift, period - drift)
    beats = np.arange(first, len(on) / FPS - 0.1, period)
    p = np.array([low[max(0, int(t * FPS) - 3):int(t * FPS) + 5].max() for t in beats])
    bar = int(np.argmax([p[k::4].mean() for k in range(4)])) if len(beats) >= 8 else 0
    return {"bpm": float(fine[i]), "bar": float(first + bar * period),
            "sure": bool(score[i] > 1.9 and drift < 0.035 and s.max() > 0.22)}


def whole_grid(x: np.ndarray) -> dict | None:
    """One steady grid for the whole track: exact tempo, a beat, and how far the music strays from it (ms)."""
    c = 30 * RATE
    m = c // HOP
    on, low = [], []
    for i in range(0, len(x), c):
        part = x[i:i + c + 1024]
        part = np.concatenate((part, np.zeros((c + 1024 - len(part), 2), x.dtype)))
        o = onsets(part)
        on.append(o[0][:m])
        low.append(o[1][:m])
    on, low = np.concatenate(on), np.concatenate(low)
    g = [grid(x[int(len(x) * f):int(len(x) * f) + 30 * RATE]) for f in (0.1, 0.25, 0.4, 0.55, 0.7)]
    g = [q for q in g if q]
    votes = [sum((2 if u["sure"] else 1) for u in g if abs(u["bpm"] / q["bpm"] - 1) < 0.01) for q in g]
    if not votes or max(votes) < 4:
        return None
    rough = g[int(np.argmax(votes))]["bpm"]
    t = np.arange(len(on)) / FPS
    z = on - on.mean()

    def best(tempos):
        power = [sum(abs(np.dot(z, np.exp(-2j * np.pi * h * b / 60 * t))) for h in (1, 2, 4)) for b in tempos]
        return tempos[int(np.argmax(power))]

    rough = best(np.arange(rough * 0.99, rough * 1.01, 0.02))
    bpm = best(np.arange(rough - 0.03, rough + 0.03, 0.002))
    per = 60 / bpm * FPS
    kick = np.convolve(low, np.ones(5) / 5, "same")
    sm = np.convolve(on, [0.25, 0.5, 0.25], "same")
    ph = comb(sm, per)[1]

    def level(p0):
        i = np.round(p0 + np.arange(int((len(kick) - 2 - p0) / per)) * per).astype(int)
        return kick[np.minimum(len(kick) - 1, i)].mean()

    first = max((ph, (ph + per / 2) % per), key=level)
    stray = []
    q = np.arange(-int(per / 4), int(per / 4) + 1)
    for k in range(0, int(len(on) / per) - 32, 16):  # each stretch of 32 beats against the grid
        idx = np.round(first + (k + np.arange(32))[None] * per + q[:, None]).astype(int)
        e = sm[np.clip(idx, 0, len(sm) - 1)].mean(axis=1)
        if e.max() > 1.6 * sm.mean():
            stray.append(q[int(e.argmax())] / FPS * 1000)
    if not stray:
        return None
    off = float(np.median(stray))
    return {"bpm": float(bpm), "first": float(first / FPS) + off / 1000, "stray": float(np.median(np.abs(np.array(stray) - off)))}


def chroma(x: np.ndarray) -> np.ndarray:
    size = 16384
    m = x.astype(np.float32).mean(axis=1)[: len(x) // size * size].reshape(-1, size)
    if not len(m):
        return np.ones(12)
    s = np.abs(np.fft.rfft(m * np.hanning(size).astype(np.float32), axis=1)).mean(axis=0)
    f = np.fft.rfftfreq(size, 1 / RATE)
    ok = (f > 110) & (f < 2000)
    c = np.zeros(12)
    np.add.at(c, np.round(12 * np.log2(f[ok] / 440)).astype(int) % 12, s[ok])
    c -= c.min()
    return c / (np.linalg.norm(c) + 1e-9)


# ---- one track ----------------------------------------------------------------
def levels(x: np.ndarray) -> np.ndarray:
    """Level of each half second, smoothed over 2 s, in dB."""
    h = RATE // 2
    m = x[: len(x) // h * h].astype(np.float32).reshape(-1, h * 2) / 32768
    return 10 * np.log10(np.convolve(np.mean(m**2, axis=1), np.ones(4) / 4, "same") + 1e-9)


def _db(x: np.ndarray) -> float:
    return float(10 * np.log10(np.mean((x.astype(np.float32) / 32768) ** 2) + 1e-9)) if len(x) else -90.0


def _features(x: np.ndarray, first: float, bpm: float) -> tuple[np.ndarray, np.ndarray]:
    """Beat times, and per beat the level of eight bands."""
    p = 60 / bpm
    n0 = int(first / p)
    beats = first - n0 * p + np.arange(int((len(x) / RATE - first) / p) + n0) * p
    bands = ((30, 120), (120, 250), (250, 500), (500, 1000), (1000, 2000), (2000, 4000), (4000, 8000), (8000, 16000))
    out: list = []
    for t in beats:
        s = x[int(max(0, t) * RATE):int((t + p) * RATE)].astype(np.float32).mean(axis=1) / 32768
        if len(s) < 2000:
            out.append(out[-1] if out else [-60.0] * 8)
            continue
        q = np.abs(np.fft.rfft(s * np.hanning(len(s)))) ** 2 / len(s)
        f = np.fft.rfftfreq(len(s), 1 / RATE)
        out.append([10 * np.log10(q[(f >= a) & (f < b)].sum() + 1e-6) for a, b in bands])
    return beats, np.array(out)


def _phrase(f: np.ndarray) -> int:
    """First beat (0-31) of the 8-bar phrases: where the music changes most, every 32 beats."""
    nov = np.zeros(len(f))
    for i in range(4, len(f) - 4):
        nov[i] = np.abs(f[i:i + 4].mean(axis=0) - f[i - 4:i].mean(axis=0)).mean()
    nov = np.minimum(nov, np.percentile(nov, 98))
    bar = np.array([nov[k::4].mean() for k in range(4)])
    return int((np.array([nov[k::32].mean() for k in range(32)]) + np.tile(bar, 8)).argmax())


def study(x: np.ndarray) -> dict:
    """All that has to be known about one track, whatever its volume."""
    d, mid = len(x) / RATE, len(x) // 2
    v = levels(x)
    body = float(np.percentile(v, 60))
    last = max((i for i in range(len(v)) if v[i] > body - 6), default=len(v)) / 2 + 0.5
    out = max(d - MAX_CUT_S, min(d - 10, last - 6))
    cue = float(min(30, max(0, next((i for i in range(len(v)) if v[i] > body - 12), 0) / 2 - 1)))

    def cut(t, u):
        return x[int(t * RATE):int(u * RATE)]

    m = grid(x[mid - 15 * RATE:mid + 15 * RATE])
    own = m["bpm"] if m and m["sure"] else None
    s0 = max(0, out - 14)
    go, gi = grid(cut(s0, min(d, out + 10)), own), grid(cut(cue, cue + 22), own)
    if go:
        go["bar"] += s0
    if gi:
        gi["bar"] += cue
    s = {"dur": d, "out": out, "cue": cue, "go": go, "gi": gi, "co": chroma(cut(out - 8, out + 6)).tolist(),
         "ci": chroma(cut(cue, cue + 14)).tolist(), "lo": _db(cut(out - 8, out)), "li": _db(cut(cue, cue + 8)),
         "env": v.tolist(), "body": body, "last": last, "bpm": None}
    w = whole_grid(x)
    if w is None or w["stray"] > 25:
        return s
    beats, f = _features(x, w["first"], w["bpm"])
    if len(beats) < 96:
        return s
    k, low = _phrase(f), f[:, 0]
    full = np.percentile(low, 70)
    i0 = min(int(np.searchsorted(beats, cue - 0.1)), len(beats) - 9)
    drop = next((i for i in range(i0, min(len(low) - 8, i0 + 140)) if low[i:i + 8].mean() > full - 6), i0)
    s |= {"bpm": w["bpm"], "beats": beats.tolist(), "phrase": k, "i0": i0, "drop": min(len(beats) - 1, round((drop - k) / 4) * 4 + k)}
    return s


# ---- the two together -----------------------------------------------------------
def _ratio(a: float, b: float) -> tuple[float, float]:
    """Speed for a track at b to follow one at a, counting half and double time as the same."""
    f = min((1, 2, 0.5), key=lambda f: abs(math.log(a / (b * f))))
    return a / (b * f), f


def plan_steady(a: dict, b: dict, ga_db: float, gb_db: float, sizes: tuple | None = None) -> dict | None:
    """Tries the ways in and out that fall on phrases, keeps the one without a hole and with little cut."""
    if not a["bpm"] or not b["bpm"]:
        return None
    r, fold = _ratio(a["bpm"], b["bpm"])
    if abs(r - 1) > WIDE:
        return None
    beat = 60 / a["bpm"]
    harmony = float(np.dot(a["co"], b["ci"]))
    lift = float(np.clip(a["lo"] + ga_db - b["li"] - gb_db - 2, 0, 5))
    out, inn = a["beats"], b["beats"]
    ea, eb = np.array(a["env"]) + ga_db, np.array(b["env"]) + gb_db
    floor = min(a["body"] + ga_db, b["body"] + gb_db) - 8

    def env(e, t):
        i = (t * 2).astype(int)
        return np.where((i >= 0) & (i < len(e)), e[np.clip(i, 0, len(e) - 1)], -60)

    ends = [i for i in range(len(out)) if (i - a["phrase"]) % 16 == 0
            and a["last"] - 32 <= out[i] <= min(a["last"] + 4 * beat, a["dur"] - 0.5)] or [len(out) - 1]
    best = None
    for n in sizes or ((32, 64) if harmony >= 0.7 and 64 * beat <= 34 else (32,)):
        nb, length = int(n / fold), n * beat
        starts = {i for i in range(max(0, b["i0"]), len(inn)) if (i - b["phrase"]) % 16 == 0 and inn[i] <= b["cue"] + 30}
        starts.add(min(len(inn) - 1, max(0, b["i0"] + (b["phrase"] - b["i0"]) % 4)))
        if inn[max(0, b["drop"] - nb // 2)] <= b["cue"] + 30:
            starts.add(max(0, b["drop"] - nb // 2))
        t = np.arange(0, length + 14, 0.5)
        ga, gb = gains(np.minimum(1, t / length))
        for e in ends:
            t0 = out[e] - length
            if t0 < HEAD_S + 5:
                continue
            for i in sorted(starts):
                if inn[i] < 0:
                    continue
                level = 10 * np.log10(ga**2 * 10 ** (env(ea, t0 + t) / 10)
                                      + gb**2 * 10 ** ((env(eb, inn[i] + t * r) + lift * (t < length)) / 10) + 1e-9)
                hole = float(np.maximum(0, floor - level).sum() / 6)
                drop = abs(i + nb // 2 - b["drop"]) <= 1 and b["drop"] > b["i0"] + 8  # its bass comes in as the other leaves
                cost = (hole + 0.15 * max(0, inn[i] - b["cue"]) + 0.12 * (a["dur"] - out[e]) - 3 * drop - 2 * (n == 64)
                        + 0.5 * ((e - a["phrase"]) % 32 != 0))
                if best is None or cost < best[0]:
                    best = (cost, n, t0, inn[i], length)
    if best is None:
        return None
    _, n, t0, cue, length = best
    return {"kind": "steady", "ka": 1.0, "kb": r, "beat": beat, "beats": n, "seconds": length, "t0": t0, "cue": cue, "lift": lift}


def plan_free(a: dict, b: dict, ga_db: float, gb_db: float) -> dict:
    """No steady beat in common: a shorter mix, starting on a beat when there is one."""
    go, gi = a["go"], b["gi"]
    sa, sb = bool(go and go["sure"]), bool(gi and gi["sure"])
    harmony = float(np.dot(a["co"], b["ci"]))
    p = {"ka": 1.0, "kb": 1.0, "beat": 0.0, "cue": b["cue"], "t0": a["out"], "lift": float(np.clip(a["lo"] + ga_db - b["li"] - gb_db - 2, 0, 5))}
    if sa:
        bar = 240 / go["bpm"]
        p["t0"] = min(go["bar"] + round((a["out"] - go["bar"]) / bar) * bar, a["dur"] - 6)
        if sb:
            p["cue"] = gi["bar"]
    r = _ratio(go["bpm"], gi["bpm"])[0] if sa and sb else 9.0
    if abs(r - 1) <= NARROW:
        p["kind"] = "matched"
        p["ka"], p["kb"] = (1 / r, 1.0) if r > 1 else (1.0, r)  # the faster one slows down
        p["beat"] = 60 / (go["bpm"] * p["ka"])
        p["seconds"] = (24 if harmony >= 0.65 else 16) * p["beat"]
    elif sa and sb:
        p["kind"], p["beat"] = "clash", 60 / go["bpm"]
        p["seconds"] = max(2, round(7 * go["bpm"] / 240)) * 4 * p["beat"]
    else:
        p["kind"], p["seconds"] = "calm", 12.0 if harmony >= 0.65 else 9.0
    p["seconds"] = float(min(p["seconds"], a["dur"] - p["t0"] + 1))
    return p


def _together(a: np.ndarray, b: np.ndarray, p: dict) -> None:
    """Two readings of the beat may differ by half a beat: both laid over each other, the low end first, decide."""
    k = np.arange(12 * RATE)
    ends = [onsets(read(x, start * RATE + k * v)) for x, start, v in ((a, p["t0"], p["ka"]), (b, p["cue"], p["kb"]))]
    half = int(p["beat"] / 2 * FPS)
    votes = []
    for which in (1, 0):
        u, v = (np.convolve(e[which], np.ones(5) / 5, "same") for e in ends)
        u, v = u - u.mean(), v - v.mean()

        def near(m):
            return max(float(np.dot(u[: len(u) - q], v[q:])) if q >= 0 else float(np.dot(u[-q:], v[: len(v) + q]))
                       for q in range(m - 6, m + 7))

        votes.append((near(0), max(near(half), near(-half))))
    low, full = votes
    if low[1] > 1.1 * low[0] and full[1] > full[0]:
        p["cue"] += p["beat"] / 2 * p["kb"]


def _accord(a: np.ndarray, b: np.ndarray, p: dict) -> float:
    """Do the notes heard together agree? (-1..1)"""
    end = p["t0"] + p["seconds"]
    u = chroma(a[int(p["t0"] * RATE):int(end * RATE)])
    v = chroma(b[int(p["cue"] * RATE):int((p["cue"] + p["seconds"] * p["kb"]) * RATE)])
    return float(np.nan_to_num(np.corrcoef(u, v)[0, 1]))


# ---- stretching ------------------------------------------------------------------
def rubberband(x: np.ndarray, speed: np.ndarray, exe: str) -> np.ndarray:
    """x played at speed[i] (one value per 512 frames), same pitch, with the Rubber Band program (R3 engine)."""
    with tempfile.TemporaryDirectory() as tmp:
        src, dst, points = (os.path.join(tmp, n) for n in ("in.wav", "out.wav", "map.txt"))
        with wave.open(src, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(RATE)
            w.writeframes(x.astype("<i2").tobytes())
        target = np.concatenate(([0.0], np.cumsum(512 / speed)))
        total = float(target[-1]) * len(x) / (512 * len(speed))
        with open(points, "w") as f:
            for i in range(0, len(speed), 24):  # every quarter of a second
                f.write(f"{i * 512} {round(target[i])}\n")
        cmd = [exe, "--fine", "--quiet", "--timemap", points, "--duration", f"{total / RATE:.6f}", src, dst]
        subprocess.run(cmd, check=True, capture_output=True, timeout=180)
        with wave.open(dst, "rb") as w:
            return np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, 2)


def _stray(y: np.ndarray, b: np.ndarray, p: dict) -> list[tuple[float, float]]:
    """How far the stretched track is from where it should be, along the mix (seconds, ms; + = late)."""
    k, m, out = p["kb"], int(0.08 * RATE), []
    for s in np.arange(0, max(0.1, p["seconds"] - 3.9), 2):
        ref = onsets(read(b, (p["cue"] + s * k) * RATE + np.arange(4 * RATE) * k))[0]
        lo = int(s * RATE) - m
        got = onsets(np.concatenate((np.zeros((max(0, -lo), 2), y.dtype), y[max(0, lo):int((s + 4.08) * RATE)])))[0]
        if len(got) < len(ref):
            break
        c = np.correlate(got - got.mean(), ref - ref.mean(), "valid")
        out.append((s + 2, int(c.argmax()) * HOP / 48 - 80))
    return [q for q in out if abs(q[1]) < 70]


def stretched(b: np.ndarray, p: dict, need: float, stretch) -> np.ndarray:
    """The second track from its cue at the first one's tempo, then gliding back to its own over GLIDE_S."""
    k, length = p["kb"], p["seconds"]
    start = max(0.0, p["cue"] - 2)
    x = b[int(start * RATE):int((start + 2 + (need + 4) * 1.1) * RATE)]
    lead = p["cue"] - start
    t = np.arange(0, len(x), 512) / RATE - lead
    y = stretch(x, k + (1 - k) * np.clip((t / k - length) / GLIDE_S, 0, 1))
    at = int(lead / k * RATE)
    q = _stray(y[at:], b, p)
    slope = mid = 0.0
    if q:  # where the beats really landed: made up for turntable style (about 0.1 %, not audible)
        u, v = np.array(q).T
        pairs = [(v[n] - v[m]) / (u[n] - u[m]) for m in range(len(u)) for n in range(m + 1, len(u)) if u[n] - u[m] >= 4]
        slope = float(np.clip(np.median(pairs), -4, 4)) if len(pairs) >= 3 else 0.0
        mid = float(np.median(v - slope * u))
    pos = at + mid * 48 + np.arange(int((len(y) - at) * 0.995)) * (1 + slope / 1000)
    return read(y, pos)


# ---- the whole transition -----------------------------------------------------------
def _back_to_source(y: np.ndarray, b: np.ndarray, t: float, src: float) -> tuple[int, int]:
    """Best place, in the 2 s after t (seconds of y), to go from y to the file itself; src: about where in b."""
    n, m = int(0.06 * RATE), int(0.12 * RATE)
    # rhythm first: within 0.12 s, then the waveform itself
    ref, got = y[int(t * RATE):int((t + 2) * RATE)], b[max(0, int(src * RATE) - m):int((src + 2) * RATE) + m]
    ro, go = onsets(ref)[0], onsets(got)[0]
    c = np.correlate(go - go.mean(), ro - ro.mean(), "valid")
    base = max(0, int(src * RATE) - m) + int(c.argmax()) * HOP
    best = (-2.0, 0, 0)
    w = int(0.012 * RATE)
    bm = b.astype(np.float32).mean(axis=1)
    ym = y.mean(axis=1)
    for i in range(0, 2 * RATE - n, int(0.02 * RATE)):
        u = ym[int(t * RATE) + i:int(t * RATE) + i + n]
        v = bm[max(0, base + i - w):base + i + n + w]
        if len(v) < n + 2 * w or len(u) < n:
            continue
        size = 1 << (len(v).bit_length())
        dots = np.fft.irfft(np.fft.rfft(v, size) * np.conj(np.fft.rfft(u, size)), size)[: len(v) - n + 1]
        s = np.concatenate(([0.0], np.cumsum(v.astype(np.float64) ** 2)))
        r = dots / np.sqrt((s[n:] - s[:-n]) * float(np.dot(u, u)) + 1e3)
        j = int(r.argmax())
        if r[j] > best[0]:
            best = (float(r[j]), int(t * RATE) + i, base + i - w + j)
    return best[1], best[2]


def transition(a: np.ndarray, b: np.ndarray, sa: dict, sb: dict, ga: float, gb: float, stretch) -> tuple[np.ndarray, dict]:
    """The sound of the change from a to b (int16), and where things happen in it."""
    da, db = 20 * math.log10(max(ga, 1e-3)), 20 * math.log10(max(gb, 1e-3))
    rest = GLIDE_S + 0.5

    def inputs(p):
        """Both tracks on the transition's clock, before filters and gains; and where b is at the end of the mix."""
        total = HEAD_S + p["seconds"] + rest + 3
        n = int(total * RATE) // N * N + 2 * N
        t = np.arange(n) / RATE - HEAD_S
        k = round(HEAD_S * RATE)
        if p["kind"] == "steady" and abs(p["kb"] - 1) > 2e-4:
            y = stretched(b, p, p["seconds"] + rest + 4, stretch)[: n - k]
        else:
            vb = 1 + (p["kb"] - 1) * np.clip(1 - (t[k:] - p["seconds"]) / 8, 0, 1)
            pos = np.concatenate(([0.0], np.cumsum(vb)[:-1])) + p["cue"] * RATE
            y = read(b, pos if p["kb"] != 1 else np.round(pos))
        xb = np.zeros((n, 2), np.float32)
        xb[k:k + len(y)] = y
        va = 1 + (p["ka"] - 1) * np.clip((t + 8) / 8, 0, 1)
        first = round((p["t0"] - (HEAD_S if p["ka"] == 1 else float(np.sum(va[:k])) / RATE)) * RATE)
        xa = read(a, first + np.concatenate(([0.0], np.cumsum(va)[:-1])))
        return xa, xb, first

    p = plan_steady(sa, sb, da, db) if stretch else None
    if p:
        if _accord(a, b, p) < CLASH:
            p = plan_steady(sa, sb, da, db, (16,)) or p
    else:
        p = plan_free(sa, sb, da, db)
        if p["kind"] == "matched":
            _together(a, b, p)
        if p["t0"] < HEAD_S + 5:
            raise NoMix("first track too short")
    xa, xb, first = inputs(p)
    length = p["seconds"]
    if first < 0 or p["cue"] < 0 or p["cue"] + length * p["kb"] + rest + 3 + TAIL_S > sb["dur"] - 5:
        raise NoMix("too short")

    n, k = len(xa), round(HEAD_S * RATE)
    t = np.arange(n) / RATE - HEAD_S
    xa *= np.float32(ga)
    xb *= (gb * 10 ** (p["lift"] * np.clip(1 - (t - length) / LIFT_S, 0, 1) / 20)).astype(np.float32)[:, None]
    blend = Blend(length, p["beat"])
    y = np.concatenate([blend(xa[i:i + N], xb[i:i + N], i >= k) for i in range(0, n, N)])
    y[k:] = limit(np.concatenate((y[k:], np.zeros(((-(n - k)) % N, 2), np.float32))))[: n - k]
    y = y[HALF:]  # the filters are that late
    # and back to the file itself, sample for sample
    glide = GLIDE_S if p["kind"] == "steady" else 8.0
    at = length + rest
    src = p["cue"] + length * p["kb"] + (at - length if p["kb"] == 1 else glide * (1 + p["kb"]) / 2 + (at - length - glide))
    i, j = _back_to_source(y / np.float32(gb), b, HEAD_S + at, src)
    tail = b[j:j + int(TAIL_S * RATE)].astype(np.float32) * np.float32(gb)
    fade = int(0.03 * RATE)
    r = np.linspace(0, 1, fade, dtype=np.float32)[:, None]
    tail[:fade] = y[i:i + fade] * (1 - r) + tail[:fade] * r
    pcm = np.clip(np.rint(np.concatenate((y[:i], tail))), -32768, 32767).astype("<i2")
    swap = length / 2
    meta = {"a0": first / RATE, "head": HEAD_S, "swap": HEAD_S + swap, "b_swap": p["cue"] + swap * p["kb"], "out": (i + fade) / RATE,
            "b_out": (j + fade) / RATE, "length": len(pcm) / RATE, "gain_b": gb, "kind": p["kind"], "speed": p["kb"], "seconds": length}
    return pcm, meta


# ---- files -----------------------------------------------------------------------------
def decode(path: str) -> np.ndarray:
    """The whole file as 48 kHz stereo int16."""
    import av

    parts = []
    with av.open(path) as f:
        stream = f.streams.audio[0]
        if f.duration and f.duration / av.time_base > MAX_TRACK_S:
            raise NoMix("too long")
        resampler = av.AudioResampler(format="s16", layout="stereo", rate=RATE)
        for frame in f.decode(stream):
            parts += [q.to_ndarray() for q in resampler.resample(frame)]
        parts += [q.to_ndarray() for q in resampler.resample(None)]
    if not parts:
        raise NoMix("empty")
    x = np.concatenate(parts, axis=1).reshape(-1, 2)
    if len(x) < MIN_TRACK_S * RATE:
        raise NoMix("too short")
    return x


def _known(x: np.ndarray, key: str, cache: Path) -> dict:
    path = cache / f"{key}.study.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        s = study(x)
        _write(path, s)
        return s


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)


def run(job: dict) -> dict:
    out, cache = Path(job["out"]), Path(job["cache"])
    try:
        a, b = decode(job["a"]["file"]), decode(job["b"]["file"])
        exe = job.get("rubberband")
        stretch = (lambda x, speed: rubberband(x, speed, exe)) if exe else None
        pcm, meta = transition(a, b, _known(a, job["a"]["key"], cache), _known(b, job["b"]["key"], cache),
                               job["a"]["gain"], job["b"]["gain"], stretch)
        pcm.tofile(out)
    except NoMix as e:
        meta = {"none": str(e)}
    _write(out.with_suffix(".json"), meta)
    return meta


if __name__ == "__main__":
    print(json.dumps(run(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")))))
