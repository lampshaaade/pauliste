import numpy as np
import pytest

from pauliste.mixer import Mixer

RATE = 48000


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def tone(frames: int, left: int, right: int | None = None) -> bytes:
    a = np.empty(frames * 2, dtype="<i2")
    a[0::2] = left
    a[1::2] = left if right is None else right
    return a.tobytes()


def samples(chunks: list[bytes]) -> np.ndarray:
    return np.frombuffer(b"".join(chunks), dtype="<i2")


@pytest.fixture
def mix():
    out: list[bytes] = []
    clock = Clock()
    m = Mixer(out.append, clock=clock)
    return m, out, clock


def test_live_deck_passes_through_unchanged(mix):
    m, out, _ = mix
    m.set_live(0)
    data = (np.arange(2000, dtype="<i2") - 1000).tobytes()
    m.feed(0, data)
    assert b"".join(out) == data


def test_idle_deck_is_never_heard(mix):
    m, out, _ = mix
    m.set_live(0)
    m.feed(1, tone(4800, 20000))
    m.feed(0, tone(4800, 0))
    m.feed(1, tone(4800, 20000))
    m.feed(0, tone(4800, 0))
    assert len(out) and not samples(out).any()


def test_unaligned_chunks_are_reframed(mix):
    m, out, _ = mix
    m.set_live(0)
    data = (np.arange(3000, dtype="<i2") * 7).tobytes()
    i, step = 0, 3
    while i < len(data):
        m.feed(0, data[i:i + step])
        i += step
        step = 8 - step  # 3, 5, 3, 5...
    assert b"".join(out) == data


def test_crossfade_is_equal_power(mix):
    m, out, _ = mix
    m.set_live(0)
    m.crossfade(1, 1.0)
    assert m.fading and m.live == 1
    for _ in range(10):  # 1 s, by tenths
        m.feed(1, tone(4800, 10000))
        m.feed(0, tone(4800, 10000))
    s = samples(out)[0::2]
    assert len(s) == RATE
    assert s[RATE // 2] == pytest.approx(14142, abs=40)  # cos + sin of 45°, both at 10000
    assert s[0] == pytest.approx(10000, abs=5)
    assert not m.fading
    out.clear()
    m.feed(0, tone(4800, 10000))  # the old deck is no longer heard
    m.feed(1, tone(4800, 3000))
    assert (samples(out) == 3000).all()


def test_fade_moves_each_deck_in_its_direction(mix):
    m, out, _ = mix
    m.set_live(0)
    m.crossfade(1, 1.0)
    for _ in range(10):
        m.feed(0, tone(4800, 10000))
        m.feed(1, tone(4800, 0))
    s = samples(out)[0::2]
    assert s[0] > s[RATE // 4] > s[RATE // 2] > s[3 * RATE // 4] > s[-1] >= 0


def test_zero_seconds_is_a_cut(mix):
    m, out, _ = mix
    m.set_live(0)
    m.feed(0, tone(480, 5000))
    m.crossfade(1, 0)
    assert not m.fading
    out.clear()
    m.feed(1, tone(480, 2000))
    m.feed(0, tone(480, 5000))
    assert (samples(out) == 2000).all()


def test_lead_moves_to_the_deck_still_playing(mix):
    m, out, clock = mix
    m.set_live(0)
    m.crossfade(1, 4.0)
    m.feed(0, tone(4800, 1000))
    m.feed(1, tone(4800, 1000))
    n = len(samples(out))
    clock.t += 0.15  # deck 0 has nothing more to say
    m.feed(1, tone(4800, 1000))
    m.pump()
    m.feed(1, tone(4800, 1000))
    assert len(samples(out)) - n >= 2 * 9600  # deck 1's sound went on, none lost
    assert samples(out)[n:].min() > 0


def test_buffer_of_the_other_deck_is_capped(mix):
    m, out, _ = mix
    m.set_live(0)
    m.feed(1, tone(RATE * 3, 100))
    m.feed(0, tone(RATE * 2, 0))
    m.crossfade(1, 0)
    out.clear()
    m.feed(1, tone(480, 100))
    assert len(samples(out)) <= (RATE // 2 + 480) * 2


def test_quiet_end_detected(mix):
    m, _, _ = mix
    m.set_live(0)
    m.reset_level(0)
    for _ in range(100):
        m.feed(0, tone(4800, 16000))
    assert not m.quiet(0)
    for _ in range(10):
        m.feed(0, tone(4800, 1000))
    assert m.quiet(0)
    m.reset_level(0)
    assert not m.quiet(0)


def test_quiet_needs_some_sound_first(mix):
    m, _, _ = mix
    m.set_live(0)
    m.reset_level(0)
    for _ in range(10):
        m.feed(0, tone(4800, 0))
    assert not m.quiet(0)


def test_level_is_measured_on_the_deck_itself_during_a_fade(mix):
    m, _, _ = mix
    m.set_live(0)
    m.reset_level(1)
    m.crossfade(1, 12.0)
    for _ in range(60):  # 6 s of loud sound on deck 1, at a low gain at first
        m.feed(0, tone(4800, 0))
        m.feed(1, tone(4800, 16000))
    assert not m.quiet(1)


def test_analyzer_gets_mono_22050(mix):
    got = []

    class FakeAnalyzer:
        def feed(self, data):
            got.append(data)

    m = Mixer(lambda b: None, analyzer=FakeAnalyzer())
    m.set_live(0)
    for _ in range(10):
        m.feed(0, tone(4800, 1000, 3000))
    s = samples(got)
    assert abs(len(s) - 22050) <= 2
    assert (s == 2000).all()
