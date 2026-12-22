"""The DJ transition itself, on two made-up tracks."""

import shutil

import numpy as np
import pytest

from pauliste import djmix
from pauliste.djmix import RATE

NOTES = (220.0, 261.6, 329.6)


def song(bpm: float, seconds: float, notes=NOTES, seed: int = 1) -> np.ndarray:
    """A kick on every beat, a hat between two, a chord that changes every 8 bars, a noise for texture."""
    n = int(seconds * RATE)
    t = np.arange(n) / RATE
    beat = 60 / bpm
    since = t % beat
    y = 9000 * np.exp(-since * 25) * np.sin(2 * np.pi * 55 * since)
    rng = np.random.default_rng(seed)
    noise = rng.normal(0, 1, n)
    y += 2500 * np.exp(-((t + beat / 2) % beat) * 80) * noise
    level = 1200 + 500 * ((t // (32 * beat)) % 2)
    y += level * sum(np.sin(2 * np.pi * f * t) for f in notes) + 60 * noise
    return np.repeat(np.rint(y).astype("<i2")[:, None], 2, axis=1)


def turntable(x: np.ndarray, speed: np.ndarray) -> np.ndarray:
    """Stands for Rubber Band: the pitch moves too, the timing is the same."""
    v = np.repeat(speed, 512)[: len(x)]
    at = np.cumsum(v)
    return np.rint(djmix.read(x, at[at < len(x) - 3])).astype("<i2")


@pytest.fixture(scope="module")
def tracks():
    a, b = song(120, 85), song(125, 85, seed=2)
    return a, b, djmix.study(a), djmix.study(b)


def kicks(x: np.ndarray, bpm: float) -> float:
    """How far (ms) the low end is from a steady beat at this tempo, at worst."""
    low = djmix.onsets(x)[1]
    period = 60 / bpm * djmix.FPS
    phase = djmix.comb(low, period)[1]
    hits = [low[int(phase + k * period - 8):int(phase + k * period + 9)].argmax() - 8 for k in range(1, int(len(low) / period) - 1)]
    return float(np.abs(hits).max() / djmix.FPS * 1000)


def test_study_finds_the_tempo(tracks):
    assert tracks[2]["bpm"] == pytest.approx(120, abs=0.05) and tracks[3]["bpm"] == pytest.approx(125, abs=0.05)


def check_ends(pcm, meta, a, b, ga, gb):
    a0, n = round(meta["a0"] * RATE), int((meta["head"] - 1) * RATE)
    assert np.abs(pcm[:n] - a[a0:a0 + n] * ga).max() <= 1  # starts as the first track, sample for sample
    out, b_out = round(meta["out"] * RATE), round(meta["b_out"] * RATE)
    rest = len(pcm) - out
    assert rest > 12 * RATE
    assert np.abs(pcm[out:] - b[b_out:b_out + rest] * gb).max() <= 1  # and ends as the second


def test_close_tempos_are_mixed_on_the_beat(tracks):
    a, b, sa, sb = tracks
    pcm, meta = djmix.transition(a, b, sa, sb, 0.6, 0.5, turntable)
    assert meta["kind"] == "steady" and meta["speed"] == pytest.approx(120 / 125, abs=0.001)
    check_ends(pcm, meta, a, b, 0.6, 0.5)
    k = int(meta["head"] * RATE)
    assert kicks(pcm[k:k + int(meta["seconds"] * RATE)], 120) < 25
    assert meta["head"] < meta["swap"] < meta["out"] and meta["b_swap"] < meta["b_out"]


def test_clashing_notes_get_a_short_mix(tracks):
    a, _, sa, _ = tracks
    far = song(122, 85, notes=(233.1, 277.2, 370.0), seed=3)
    _, meta = djmix.transition(a, far, sa, djmix.study(far), 1.0, 1.0, turntable)
    assert meta["kind"] == "steady" and meta["seconds"] == pytest.approx(8, abs=0.1)  # 4 bars at 120


def test_far_tempos_get_the_simple_mix(tracks):
    a, _, sa, _ = tracks
    b = song(97, 85, seed=4)
    pcm, meta = djmix.transition(a, b, sa, djmix.study(b), 0.7, 0.7, turntable)
    assert meta["kind"] in ("clash", "calm") and meta["speed"] == 1
    check_ends(pcm, meta, a, b, 0.7, 0.7)


def test_second_track_too_short_for_a_passage(tracks):
    a, _, sa, _ = tracks
    b = song(125, 45, seed=2)
    with pytest.raises(djmix.NoMix):
        djmix.transition(a, b, sa, djmix.study(b), 1, 1, turntable)


def test_limit_holds_peaks():
    x = np.zeros((djmix.N * 20, 2), np.float32)
    x[djmix.N * 10:djmix.N * 11] = 60000
    assert np.abs(djmix.limit(x)).max() <= 32000


@pytest.mark.skipif(not shutil.which("rubberband"), reason="Rubber Band program not installed")
def test_rubberband_program_keeps_time_and_pitch(tracks):
    a, b, sa, sb = tracks

    def stretch(x, speed):
        return djmix.rubberband(x, speed, shutil.which("rubberband"))

    x = b[: 20 * RATE]
    y = stretch(x, np.full(-(-len(x) // 512), 0.96))
    assert len(y) / len(x) == pytest.approx(1 / 0.96, abs=0.002)
    peak = np.abs(np.fft.rfft(y[5 * RATE:15 * RATE, 0].astype(float) * np.hanning(10 * RATE)))[2150:2250].argmax() + 2150
    assert peak / 10 == pytest.approx(220, abs=0.3)
    pcm, meta = djmix.transition(a, b, sa, sb, 0.6, 0.5, stretch)
    check_ends(pcm, meta, a, b, 0.6, 0.5)
    k = int(meta["head"] * RATE)
    assert kicks(pcm[k:k + int(meta["seconds"] * RATE)], 120) < 25
