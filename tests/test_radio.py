"""The radio: one MP3 stream for several listeners (radio.py and its routes)."""

import asyncio
import contextlib
import socket

import httpx
import numpy as np
import pytest
import uvicorn

from pauliste.app import build_radio, create_app, someone_listening
from pauliste.audio import FRAME_BYTES, RATE, AudioHub
from pauliste.config import Settings
from pauliste.fairqueue import FairQueue
from pauliste.models import QueueItem, Track
from pauliste.party import Party
from pauliste.player import Player
from pauliste.radio import (BACKLOG_FRAMES, BURST_FRAMES, FRAMES_PER_S, KEPT_FRAMES, KEPT_S, MAX_LISTENERS, MP3_FRAME, Radio, RadioListener, icy_block,
                            with_titles)
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy

BASE = "https://testserver"
SONG = Track("youtube:video:y1", "L'été; encore", "Zoé", "youtube", 200000)


class Clock:
    t = 100.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


def make(clock, on=True):
    state = {"on": on, "title": "A - B"}
    return Radio(lambda: state["on"], lambda: state["title"], clock), state


def sound(seconds):
    n = int(RATE * seconds)
    wave = (np.sin(np.arange(n) * 2 * np.pi * 440 / RATE) * 8000).astype("<i2")
    return np.repeat(wave, 2).tobytes()


async def taken(listener):
    data, _ = await anext(listener.chunks())
    return data


async def test_off_or_full_means_no_listener(clock):
    radio, state = make(clock, on=False)
    assert radio.attach() is None and not radio.listening()
    state["on"] = True
    listeners = [radio.attach() for _ in range(MAX_LISTENERS)]
    assert all(listeners) and radio.attach() is None
    radio.detach(listeners[0])
    assert radio.count == MAX_LISTENERS - 1 and radio.attach() is not None


async def test_everyone_gets_the_burst_then_the_same_whole_frames(clock):
    radio, _ = make(clock)
    a = radio.attach()
    burst = await taken(a)
    assert len(burst) == BURST_FRAMES * MP3_FRAME
    radio.feed(sound(1))
    b = radio.attach()
    assert len(b) == BURST_FRAMES
    first = await taken(a)
    await taken(b)  # the silence before the song
    assert await taken(b) == first
    radio.feed(sound(1))
    more = await taken(a)
    assert more == await taken(b) and 38 <= len(more) / MP3_FRAME <= 44
    for i in range(0, len(more), MP3_FRAME):
        assert more[i] == 0xFF and more[i + 1] & 0xE0 == 0xE0


async def test_silence_fills_the_gaps_in_real_time(clock):
    radio, _ = make(clock)
    a = radio.attach()
    await taken(a)
    for _ in range(100):  # 5 s without a sound from Mopidy
        clock.t += 0.05
        radio.pad()
    assert abs(len(a) / (RATE / 1152) - 5) < 0.4
    before = len(a)
    radio.feed(sound(0.02))
    clock.t += 0.1
    radio.pad()  # music flowing, a little late: nothing in between
    assert len(a) - before <= 1


async def test_nothing_is_encoded_without_listeners(clock):
    radio, _ = make(clock)
    radio.feed(sound(1))
    radio.pad()
    assert radio._encoder is None


async def test_a_listener_that_stopped_reading_is_dropped(clock):
    radio, _ = make(clock)
    gone, here = radio.attach(), radio.attach()
    for _ in range(12):
        radio.feed(sound(1))
        await taken(here)
    assert gone.closed and radio.count == 1 and BACKLOG_FRAMES < 12 * RATE / 1152
    assert [x async for x in gone.chunks()] == []


async def test_a_short_drop_is_not_an_absence(clock):
    radio, state = make(clock)
    a = radio.attach()
    assert radio.listening()
    radio.detach(a)
    clock.t += 4
    assert radio.listening()
    clock.t += 2
    assert not radio.listening()
    radio.attach()
    state["on"] = False
    assert not radio.listening()


# ---- pause, then go on where it was ------------------------------------------
async def test_a_pause_loses_nothing_and_the_past_comes_in_real_time(clock):
    radio, _ = make(clock)
    other, me = radio.attach(), radio.attach()
    await taken(me)
    here = radio.head
    radio.detach(me)
    heard = b""
    for _ in range(60):
        clock.t += 1
        radio.feed(sound(1))
        heard += await taken(other) if len(other) < 200 else b""
    back = radio.attach(here)
    got = await taken(back)
    assert len(got) == BURST_FRAMES * MP3_FRAME and heard[len(heard) - 60 * 42 * MP3_FRAME:].find(got[:4800]) >= 0
    for _ in range(100):  # far behind, but it reads: not dropped, and still as late
        clock.t += 1
        radio.feed(sound(1))
        await taken(other)
        assert 38 <= len(await taken(back)) / MP3_FRAME <= 44
    assert not back.closed and abs((radio.head - back.pos) / FRAMES_PER_S - 58) < 0.5


async def test_alone_the_radio_waits_with_the_listener(clock):
    radio, _ = make(clock)
    me = radio.attach()
    radio.feed(sound(1))
    await taken(me)
    radio.detach(me)
    here = me.pos
    radio.feed(sound(1))  # the player pauses the music a few seconds after
    clock.t += 600
    assert not radio.listening()
    back = radio.attach(here)
    assert back.pos == here and 40 <= len(back) <= 84
    head = radio.head
    clock.t += 1
    radio.pad()  # what follows is now, not the ten minutes in between
    assert 30 <= radio.head - head <= 44


async def test_too_long_a_pause_starts_at_the_oldest_kept(clock):
    radio, _ = make(clock)
    radio.attach()
    first = radio.head
    for _ in range(KEPT_FRAMES + 500):
        radio._frames[radio.head % KEPT_FRAMES] = (b"x" * MP3_FRAME, "")
        radio.head += 1
    assert radio.attach(first).pos == radio.oldest == radio.head - KEPT_FRAMES
    assert radio.attach(radio.head + 999).pos == radio.head  # never in the future
    assert radio.attach(-5).pos == radio.oldest


async def test_the_past_is_forgotten_when_it_is_no_longer_useful(clock):
    radio, state = make(clock)
    radio.detach(radio.attach())
    clock.t += KEPT_S + 1
    head = radio.head
    radio.feed(sound(1))
    assert radio.head == head
    task = asyncio.create_task(radio.run())
    await asyncio.sleep(0.01)
    task.cancel()
    assert radio.oldest == radio.head and not any(radio._frames)
    radio.attach()
    radio.close_all()  # the host turned it off
    assert radio.oldest == radio.head and radio.attach(0).pos == radio.head


def unblock(data, metaint):
    """What a player does: (sound, titles)."""
    out, titles = b"", []
    while len(data) > metaint:
        out, size = out + data[:metaint], data[metaint] * 16
        if size:
            titles.append(data[metaint + 1:metaint + 1 + size].rstrip(b"\0").decode())
        data = data[metaint + 1 + size:]
    return out + data, titles


async def test_titles_are_mixed_in_at_the_right_places():
    async def chunks():
        yield b"a" * 250, "Un"
        yield b"b" * 30, "Deux"
        yield b"c" * 220, "Deux"

    data = b"".join([x async for x in with_titles(chunks(), 100)])
    out, titles = unblock(data, 100)
    assert out == b"a" * 250 + b"b" * 30 + b"c" * 220
    assert titles == ["StreamTitle='Un';", "StreamTitle='Deux';"]


@pytest.mark.parametrize("title", ["L'été; encore\n'", "é" * 5000, ""])
def test_any_title_makes_a_valid_block(title):
    block = icy_block(title)
    assert len(block) == 1 + block[0] * 16
    text = block[1:].rstrip(b"\0").decode()
    assert text.startswith("StreamTitle='") and text.endswith("';")
    assert "'" not in text[13:-2] and ";" not in text[13:-2]


# ---- routes ---------------------------------------------------------------
@pytest.fixture
async def env(tmp_path, request):
    fake = FakeMopidy([SONG])
    async with httpx.AsyncClient() as http:
        resolver = Resolver(fake, http)
        party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
        hub = AudioHub()
        radio = build_radio(party, hub)
        player = Player(party, fake, resolver, [], listening=someone_listening(hub, radio))
        settings = Settings(host_pin="1234", party_code="fete", cookie_secret="s", data_dir=str(tmp_path),
                            public_url="https://pauliste.example.org", secure_cookies=False,
                            **getattr(request, "param", {}))
        app = create_app(settings, party, player, start_player=False, hub=hub, radio=radio)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
            yield client, party, radio, hub, app, player, fake


async def links(client):
    await client.get("/?code=fete")
    return (await client.get("/api/radio")).json()


async def test_the_link_needs_its_key_and_nothing_else(env):
    client, party, radio, _, app, _, _ = env
    assert (await client.get("/api/radio")).status_code == 403  # guests only
    info = await links(client)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as vlc:  # no cookie
        r = await vlc.get(info["m3u"])
        assert r.status_code == 200 and "mpegurl" in r.headers["content-type"]
        assert r.text.splitlines()[-1] == "https://pauliste.example.org" + info["url"]
        assert "fete" not in r.text
        for bad in ("/radio.mp3", "/radio.m3u", "/radio.mp3?key=é", "/radio.m3u?key=x"):
            assert (await vlc.get(bad)).status_code == 403
        assert (await vlc.get(info["url"])).status_code == 503  # off by default
        assert (await vlc.head(info["url"])).headers["content-type"] == "audio/mpeg"
        assert (await vlc.get("/api/state")).status_code == 403


async def test_host_turns_it_on_and_off(env):
    client, party, radio, *_ = env
    assert (await client.post("/api/host/radio", json={"on": True})).status_code == 401
    await client.post("/api/host/login", json={"pin": "1234"})
    assert (await client.get("/api/host/state")).json()["radio"]["on"] is False
    await client.post("/api/host/radio", json={"on": True})
    listener = radio.attach()
    state = (await client.get("/api/host/state")).json()["radio"]
    assert state["on"] and state["listeners"] == 1 and state["url"].startswith("https://pauliste.example.org/pauliste.m3u?key=")
    assert state["page"].startswith("https://pauliste.example.org/radio?key=")
    assert Party.restore(party.snapshot(), party.resolver, party.store).radio is True
    await client.post("/api/host/radio", json={"on": False})
    assert listener.closed and not radio.listening()
    await client.post("/api/host/radio", json={"on": True})
    listener = radio.attach()
    await client.post("/api/host/closed", json={"closed": True})
    assert listener.closed and radio.attach() is None


async def test_a_radio_listener_is_enough_for_the_music(env):
    _, party, radio, _, _, player, fake = env
    party.add_fallback("youtube:playlist:p", "P", 1)
    fake.playlists["youtube:playlist:p"] = [SONG.uri]
    await player.tick()
    assert party.now_playing is None
    party.set_radio(True)
    await player.tick()
    assert party.now_playing is None  # on, but nobody there
    radio.attach()
    await player.tick()
    assert party.now_playing.track.uri == SONG.uri


@contextlib.asynccontextmanager
async def served(app):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


async def test_a_real_connection_hears_the_laptops_sound_and_leaves(env):
    client, party, radio, hub, app, *_ = env
    url = (await links(client))["url"]
    party.set_radio(True)
    party.now_playing = QueueItem("i", SONG, None, 0.0)
    async with asyncio.timeout(20), served(app) as base, httpx.AsyncClient() as vlc:
        async with vlc.stream("GET", base + url, headers={"Icy-MetaData": "1"}) as r:
            assert r.status_code == 200 and r.headers["content-type"] == "audio/mpeg"
            metaint, data = int(r.headers["icy-metaint"]), b""
            async for chunk in r.aiter_raw():
                data += chunk
                hub.feed(sound(0.5))  # what the mixer gives, for the laptop too
                if len(data) > 60000:
                    break
            assert radio.count == 1
        mp3, titles = unblock(data, metaint)
        assert mp3[0] == 0xFF and "StreamTitle='Zoé - L’été, encore';" in titles
        while radio.count:
            hub.feed(sound(0.02))
            await asyncio.sleep(0.02)
        async with vlc.stream("GET", base + url) as r:  # a browser: no titles; the host turns it off
            assert "icy-metaint" not in r.headers
            radio.close_all()
            assert len(await r.aread()) >= 0
        info = (await client.get("/api/radio")).json()
        assert info["oldest"] <= info["live"] <= info["position"] == radio.head
        assert (await vlc.get(base + url + "&from=x")).status_code == 422
        async with vlc.stream("GET", f"{base}{url}&from={info['position'] - 10}") as r:
            hub.feed(sound(0.5))
            assert len(await anext(r.aiter_raw())) >= MP3_FRAME
            assert radio._listeners[0].late


# ---- the radio page -------------------------------------------------------
def browser(app, base):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base)


async def invitation(client):
    await client.post("/api/host/login", json={"pin": "1234"})
    return (await client.get("/api/host/state")).json()["radio"]


async def test_the_invitation_opens_the_radio_page_and_only_that(env):
    client, _, _, _, app, *_ = env
    invite = (await invitation(client))["page"]
    async with browser(app, "https://pauliste.example.org") as friend:
        assert (await friend.get("/radio")).status_code == 403
        assert (await friend.get("/radio?key=x")).status_code == 403
        r = await friend.get(invite + "&theme=vinyl")
        assert r.status_code == 303 and r.headers["location"] == "/radio?theme=vinyl"
        r = await friend.get("/radio")
        assert r.status_code == 200 and "<body data-radio>" in r.text
        info = (await friend.get("/api/radio")).json()
        assert info["add"] == "https://pauliste.example.org/" and "fete" not in str(info)
        assert "Code de la soirée" in (await friend.get(info["add"])).text  # listening does not let them add
        for closed in ("/", "/screen", "/api/state", "/qr.svg", "/api/host/state"):
            assert (await friend.get(closed)).status_code in (401, 403)


async def test_a_guest_needs_no_invitation(env):
    client, *_ = env
    await client.get("/?code=fete")
    assert (await client.get("/radio")).status_code == 200


@pytest.mark.parametrize("env", [{"radio_url": "https://radio.example.org"}], indirect=True)
async def test_at_its_own_address_there_is_only_the_radio(env):
    client, party, _, _, app, *_ = env
    radio = await invitation(client)
    assert radio["page"].startswith("https://radio.example.org/?key=")
    async with browser(app, "https://radio.example.org") as friend:
        r = await friend.get("/")
        assert r.status_code == 403 and "invitation" in r.text
        r = await friend.get(radio["page"])
        assert r.status_code == 303 and r.headers["location"] == "/"
        assert "<body data-radio>" in (await friend.get("/")).text
        m3u = await friend.get(radio["url"])
        assert m3u.text.splitlines()[-1].startswith("https://radio.example.org/radio.mp3?key=")
        for path in ("/host", "/screen", "/api/host/state", "/?code=fete", "/api/player/status", "/historique"):
            r = await friend.get(path)
            assert r.status_code == 404 or "<body data-radio>" in r.text, path
        assert "party" not in friend.cookies
        party.set_closed(True)  # the page stays, and says that the radio is off
        assert (await friend.get("/")).status_code == 200
        assert (await friend.get("/api/radio")).json()["on"] is False
    async with browser(app, "https://pauliste.example.org") as c:  # the main address is unchanged
        assert (await c.get("/?code=fete")).status_code == 303


@pytest.mark.parametrize("env", [{"radio_url": "https://radio.example.org", "radio_open": True}], indirect=True)
async def test_open_radio_needs_only_its_address(env):
    _, party, _, _, app, *_ = env
    async with browser(app, "https://radio.example.org") as anyone:
        assert "<body data-radio>" in (await anyone.get("/")).text
        assert (await anyone.get("/api/radio")).status_code == 200
        assert (await anyone.get("/pauliste.m3u")).status_code == 200
        assert (await anyone.get("/radio.mp3")).status_code == 503  # still the host's switch
    async with browser(app, "https://pauliste.example.org") as anyone:
        for closed in ("/", "/api/state", "/screen"):
            assert (await anyone.get(closed)).status_code == 403
        assert (await anyone.post("/api/add", json={"text": "x"})).status_code == 403


async def test_the_party_code_can_be_typed_but_not_guessed(env):
    *_, app, _, _ = env
    async with browser(app, "https://pauliste.example.org") as c:
        r = await c.get("/?code=%20fete%20")
        assert r.status_code == 303
    async with browser(app, "https://pauliste.example.org") as c:
        r = await c.get("/?code=<b>")
        assert r.status_code == 403 and "pas le bon code" in r.text and "<b>" not in r.text
        for _ in range(9):
            await c.get("/?code=non")
        r = await c.get("/?code=fete")
        assert r.status_code == 429 and "party" not in c.cookies


def test_radio_address_from_the_environment():
    base = {"HOST_PIN": "1", "PARTY_CODE": "x", "COOKIE_SECRET": "s"}
    assert Settings.from_env(base).radio_url is None
    assert Settings.from_env({**base, "RADIO_URL": "https://r.example.org/"}).radio_url == "https://r.example.org"
