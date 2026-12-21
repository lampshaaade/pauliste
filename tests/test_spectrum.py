import asyncio

import numpy as np
import pytest

from pauliste.spectrum import RATE, Analyzer, band_edges, compute_bands, pcm_client, spectrum_events


def sine(freq, seconds=0.2, amp=0.5):
    t = np.arange(int(RATE * seconds)) / RATE
    return (amp * np.sin(2 * np.pi * freq * t) * 32767).astype("<i2")


def test_band_edges_log_spaced():
    edges = band_edges(48)
    assert len(edges) == 49
    assert edges[0] == pytest.approx(40) and edges[-1] == pytest.approx(11000)
    assert all(b > a for a, b in zip(edges, edges[1:]))


def test_sine_peaks_in_its_band():
    bands = compute_bands(sine(1000)[-2048:], 48)
    edges = band_edges(48)
    expected = next(i for i in range(48) if edges[i] <= 1000 < edges[i + 1])
    assert int(np.argmax(bands)) == expected
    assert bands[expected] > 0.6
    assert max(bands[:10]) < 0.2  # bass bands stay low


def test_silence_is_zero():
    assert max(compute_bands(np.zeros(2048, dtype="<i2"), 48)) == 0


def test_analyzer_feed_and_decay():
    t = [0.0]
    a = Analyzer(bands=48, clock=lambda: t[0])
    a.feed(sine(200).tobytes() + b"\x01")  # odd byte count is tolerated
    first = a.frame()
    assert max(first) > 0.5
    t[0] += 1.0  # no audio for a second: bars fall back to zero
    for _ in range(20):
        last = a.frame()
    assert max(last) < 0.05


async def test_pcm_client_feeds_analyzer():
    a = Analyzer()
    data = sine(500).tobytes()

    async def handle(reader, writer):
        writer.write(data)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    task = asyncio.create_task(pcm_client("127.0.0.1", port, a, retry_s=0.05))
    for _ in range(50):
        await asyncio.sleep(0.02)
        if max(a.frame()) > 0.5:
            break
    task.cancel()
    server.close()
    assert max(a.frame()) > 0.3


async def test_spectrum_events_stream():
    a = Analyzer()
    a.feed(sine(1000).tobytes())
    stop = False

    async def is_disconnected():
        return stop

    gen = spectrum_events(a, is_disconnected, fps=50)
    frame = await asyncio.wait_for(gen.__anext__(), 1)
    assert frame.startswith("data: [") and frame.endswith("]\n\n")
    values = [int(v) for v in frame[7:-3].split(",")]
    assert len(values) == 48 and max(values) > 50 and all(0 <= v <= 100 for v in values)
    stop = True
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(gen.__anext__(), 1)
