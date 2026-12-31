import asyncio

import pytest

from pauliste import audio
from pauliste.audio import FRAME_BYTES, RATE, AudioHub
from pauliste.config import Settings

ENV = {"HOST_PIN": "1", "PARTY_CODE": "x", "COOKIE_SECRET": "s"}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def hub(clock):
    return AudioHub(clock=clock)


def pcm(seconds: float, byte: int = 7) -> bytes:
    return bytes([byte]) * (round(seconds * RATE) * FRAME_BYTES)


async def drain(listener) -> list:
    out = []
    while True:
        try:
            out.append(await asyncio.wait_for(listener.get(), 0.01))
        except asyncio.TimeoutError:
            return out


async def sound(listener) -> bytes:
    return b"".join(x for x in await drain(listener) if isinstance(x, bytes))


async def test_unaligned_chunks_are_reframed(hub):
    a = hub.attach("a")
    hub.feed(b"\x01\x02\x03")
    hub.feed(b"\x04\x05")
    assert await sound(a) == b"\x01\x02\x03\x04"
    hub.feed(b"\x06\x07\x08")
    assert await sound(a) == b"\x05\x06\x07\x08"


async def test_gap_is_filled_with_silence(hub, clock):
    a = hub.attach("a")
    hub.feed(pcm(1))
    clock.t += 2
    hub.pad()
    got = await sound(a)
    assert abs(len(got) - 2 * RATE * FRAME_BYTES) <= FRAME_BYTES
    assert got[: len(pcm(1))] == pcm(1)
    assert not any(got[len(pcm(1)):])


async def test_no_padding_below_gap_threshold(hub, clock):
    a = hub.attach("a")
    hub.feed(pcm(1))
    clock.t += 1.1
    hub.pad()
    assert len(await sound(a)) == len(pcm(1))


async def test_queue_is_bounded_and_drops_oldest(hub):
    a = hub.attach("a")
    for i in range(50):
        hub.feed(pcm(0.1, i))
    got = await sound(a)
    assert 1.5 * RATE * FRAME_BYTES <= len(got) <= 2 * RATE * FRAME_BYTES
    assert got.endswith(pcm(0.1, 49))


async def test_long_gap_does_not_overflow_queue(hub, clock):
    a = hub.attach("a")
    clock.t += 3600  # laptop suspended, loop frozen
    hub.pad()
    assert len(await sound(a)) <= 2 * RATE * FRAME_BYTES


async def test_flush_empties_queue(hub):
    a = hub.attach("a")
    hub.feed(pcm(1))
    hub.flush()
    assert await drain(a) == [{"type": "flush"}]


async def test_second_client_refused_unless_forced(hub):
    a = hub.attach("a")
    hub.report(a, 1.5, 0)
    assert hub.attach("b") is None
    b = hub.attach("b", force=True)
    assert b is not None
    assert await a.get() == {"type": "replaced"}
    hub.feed(pcm(0.1))
    assert await sound(b) == pcm(0.1)
    assert await sound(a) == b""


async def test_new_client_waits_for_a_fresh_one_but_not_for_a_dead_one(hub, clock):
    hub.attach("a")
    assert hub.attach("b") is None  # "a" has just arrived, not reported yet
    clock.t += 5.1
    assert hub.attach("b") is not None


async def test_same_client_takes_its_place_back(hub):
    a = hub.attach("a")
    hub.report(a, 1.5, 0)
    again = hub.attach("a")
    assert again is not None and again is not a
    assert await a.get() == {"type": "replaced"}


async def test_detach_of_replaced_listener_is_ignored(hub):
    a = hub.attach("a")
    b = hub.attach("b", force=True)
    hub.detach(a)
    hub.report(b, 1.5, 0)
    assert hub.listening()
    hub.detach(b)
    assert not hub.listening()


async def test_report_of_replaced_listener_is_ignored(hub):
    a = hub.attach("a")
    hub.attach("b", force=True)
    hub.report(a, 1.5, 0)
    assert not hub.listening()


async def test_listening_expires_after_5s_without_report(hub, clock):
    assert not hub.listening()
    a = hub.attach("a")
    assert not hub.listening()
    hub.report(a, 1.4, 2)
    clock.t += 4.9
    assert hub.listening()
    assert hub.status() == {"connected": True, "buffer_s": 1.4, "underruns": 2, "delay_s": 1.4}
    clock.t += 0.2
    assert not hub.listening()
    assert hub.status() == {"connected": False, "buffer_s": None, "underruns": 0, "delay_s": 0.0}
    hub.report(a, 1.5, 2)
    assert hub.listening()


async def test_feed_without_listener_is_harmless(hub):
    hub.feed(pcm(1))
    hub.pad()
    hub.flush()
    assert not hub.listening()


async def test_run_reconnects(monkeypatch):
    monkeypatch.setattr(audio, "RETRY_S", 0.01)
    hub, connections = AudioHub(), 0

    async def serve(reader, writer):
        nonlocal connections
        connections += 1
        # The first connection ends in the middle of a frame.
        writer.write(b"\x09" if connections == 1 else b"\x01\x02\x03\x04")
        await writer.drain()
        if connections > 1:
            await asyncio.sleep(5)
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    a = hub.attach("a")
    task = asyncio.create_task(hub.run(*server.sockets[0].getsockname()[:2]))
    try:
        assert await asyncio.wait_for(a.get(), 2) == b"\x01\x02\x03\x04"
    finally:
        task.cancel()
        server.close()


def test_settings_audio_source():
    s = Settings.from_env({**ENV, "AUDIO_SOURCE": "mopidy:5556", "AUDIO_BUFFER_S": "2"})
    assert s.audio_source == ("mopidy", 5556) and s.audio_buffer_s == 2.0
    s = Settings.from_env(ENV)
    assert s.audio_source is None and s.audio_buffer_s == 1.5


async def test_start_of_next_track_is_not_missed():
    """Mopidy closes its output between two tracks: come back at once, with the real delays."""
    hub, times = AudioHub(), []

    async def serve(reader, writer):
        times.append(asyncio.get_running_loop().time())
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    task = asyncio.create_task(hub.run(*server.sockets[0].getsockname()[:2]))
    await asyncio.sleep(0.6)
    task.cancel()
    server.close()
    assert len(times) >= 3 and times[1] - times[0] < 0.2


async def test_same_client_stays_present_when_it_reconnects(hub, clock):
    a = hub.attach("a")
    hub.report(a, 1.5, 0)
    clock.t += 1
    hub.attach("a")
    assert hub.listening()
    clock.t += 4.5
    assert not hub.listening()  # still has to report


async def play_with_gaps(hub, clock, a, buffer_s, minutes=1):
    """Alternate 20 s of music and a 1 s gap; returns the seconds received minus the seconds elapsed."""
    t0, frames = clock.t, 0
    for _ in range(minutes * 3):
        for step in range(210):
            clock.t += 0.1
            if step < 200:
                hub.feed(pcm(0.1))
            hub.pad()
            if step % 10 == 0:
                hub.report(a, buffer_s, 0)
            frames += len(await sound_now(a)) // FRAME_BYTES
    return frames / RATE - (clock.t - t0)


async def sound_now(listener) -> bytes:
    out = b""
    while listener._items:
        item = await listener.get()
        out += item if isinstance(item, bytes) else b""
    return out


@pytest.mark.parametrize("buffer_s,low,high", [(1.4, -0.25, 0.05), (0.9, 0.3, 2), (2.3, -2, -0.6)])
async def test_clock_drift_is_corrected_between_tracks(hub, clock, buffer_s, low, high):
    a = hub.attach("a")
    assert low <= await play_with_gaps(hub, clock, a, buffer_s) <= high


async def test_no_drift_correction_right_after_a_flush(hub, clock):
    a = hub.attach("a")
    clock.t += 10
    hub.pad()
    hub.flush()
    hub.report(a, 0.0, 0)  # refilling, not drifting
    clock.t += 1
    hub.pad()
    assert abs(len(await sound_now(a)) / RATE / FRAME_BYTES - 1) < 0.01


async def test_late_chunk_after_a_gap_does_not_cut_the_music(hub, clock):
    a = hub.attach("a")
    clock.t += 1
    hub.pad()
    await sound_now(a)
    clock.t += 0.17  # the next track starts just before the gap would be filled again
    for late in (0, 0.03, 0, 0):
        clock.t += 0.02 + late
        hub.pad()
        hub.feed(pcm(0.02))
    assert await sound_now(a) == pcm(0.08)


async def test_delay_counts_the_sound_not_sent_yet(hub, clock):
    a = hub.attach("a")
    hub.report(a, 1.5, 0)
    a.push(bytes(FRAME_BYTES * RATE // 2))
    assert hub.status()["delay_s"] == 2.0


def test_navidrome_settings_are_optional():
    s = Settings.from_env({**ENV, "NAVIDROME_URL": "https://n.example", "NAVIDROME_USER": "me", "NAVIDROME_PASSWORD": "pw"})
    assert (s.navidrome_url, s.navidrome_user, s.navidrome_password) == ("https://n.example", "me", "pw")
    assert Settings.from_env({**ENV, "NAVIDROME_URL": ""}).navidrome_url is None
