"""One small test per problem found after the New Year's Eve freeze. Each says what should happen."""

import asyncio
import socket

import pytest

from pauliste.decks import DOWN_RETRY_S
from pauliste.mixer import Mixer
from pauliste.models import Track
from pauliste.mopidy import MopidyBusy, MopidyError, MopidyLoadError
from tests.test_party_simulation import Sim, songs, watch_refunds
from tests.test_decks import T, env, prepared  # noqa: F401  (env: fixture)


async def ticks(e, n):
    for _ in range(n):
        await e.tick()


# ---- one track or one deck blocks everything -----------------------------------
async def test_a_track_mopidy_answers_with_an_error_does_not_block_the_party(env):
    """JSON-RPC error for this track only (an exception in a Mopidy backend). Both decks are healthy."""
    e, asked = env, []
    for deck in (e.a, e.b):
        real = deck.load_and_play

        async def load(uri, real=real):
            asked.append(uri)
            if uri == T[0].uri:
                raise MopidyError("core.tracklist.add: KeyError")
            return await real(uri)
        deck.load_and_play = load
    await e.add(T[0], T[1])
    await ticks(e, 400)
    assert T[1].uri in e.a.played + e.b.played and asked.count(T[0].uri) <= 6, f"{asked.count(T[0].uri)} tries of the same track in 100 s"


async def test_a_live_deck_that_answers_but_cannot_load_hands_over(env):
    """get_state works, every load fails: the other deck is free and healthy."""
    e = env

    async def load(uri):
        raise MopidyError("500")
    e.a.load_and_play = load
    await e.add(T[0])
    await ticks(e, 400)
    assert e.b.played == [T[0].uri]


async def test_a_track_slower_than_the_timeout_is_not_started_over_for_ever():
    """Mopidy needs 50 s to start this track, Pauliste waits 45: then it does play, and is loaded again."""
    async with Sim(0) as sim:
        deck, real = sim.decks[0], sim.decks[0].load_and_play

        async def load(uri):
            deck._call()
            deck.loads.append((sim.clock(), uri))
            sim.clock.t += 45
            deck.slow_until = sim.clock() + 5
            deck.uri, deck.playing, deck.base, deck.at = uri, True, 0.0, deck.slow_until
            raise MopidyBusy("core.playback.play")
        deck.load_and_play = load
        await sim.add(1)
        end = sim.clock() + 600
        while sim.clock() < end:
            await sim.step()
        assert len(deck.loads) <= 3, f"loaded {len(deck.loads)} times in 10 min"


# ---- a deck just restarted answers before its library is ready ------------------
async def test_the_queue_survives_a_restart_of_both_players():
    """tracklist.add answers nothing for 30 s: the tracks are good, the deck is not ready."""
    async with Sim(0, ready_mode="refuse") as sim:
        watch_refunds(sim)
        await sim.add(10)
        for _ in range(20):
            await sim.step()
        for d in sim.decks:
            d.crash()
        for _ in range(4 * 90):
            await sim.step()
        assert sim.refunded == [], f"{len(sim.refunded)} of 10 tracks dropped"


async def test_no_track_dropped_when_a_restarted_deck_says_not_playable():
    """The night's case: the track is added but stays stopped until the library is ready (here 35 s)."""
    async with Sim(0, ready_mode="silent", ready_delay=35) as sim:
        watch_refunds(sim)
        await sim.add(10)
        for _ in range(20):
            await sim.step()
        for d in sim.decks:
            d.crash()
        for _ in range(4 * 120):
            await sim.step()
        assert sim.refunded == []


async def test_a_track_lost_by_a_restart_while_it_was_starting_is_loaded_again():
    """B is away for good, A freezes just after the load of the second track. A is restarted and comes back empty and healthy:
    its track was not seen playing yet, so it is called unplayable. Found by the simulation (late calls, seed 38)."""
    async with Sim(0, ready_delay=0) as sim:
        watch_refunds(sim)
        sim.party.remove_fallback("subidy:playlist:p")
        sim.decks[1].down_until = float("inf")
        await sim.add(2)
        while len(sim.decks[0].loads) < 2:
            await sim.step()
        assert sim.decks[0].sounding() and not sim.player._seen_playing  # loaded, not seen playing yet
        sim.decks[0].frozen = True
        while not sim.decks[0].restarts:
            await sim.step()
        for _ in range(4 * 30):
            await sim.step()
        assert sim.refunded == []


async def test_a_deck_that_refuses_everything_does_not_recurse(env):
    """B is live and just restarted, A is healthy and gives the playlist: each refusal picks the next
    track inside the same call. Also met by the simulation ([refuse-8])."""
    e, tries = env, []
    e.party.add_fallback("subidy:playlist:fb", "P", 1)
    e.player.live = 1

    async def load(uri):
        tries.append(uri)
        raise MopidyLoadError(uri)
    e.b.load_and_play = load
    recursion = False
    try:
        await e.tick()
    except RecursionError:
        recursion = True
    assert not recursion and len(tries) < 20, f"RecursionError: {recursion}, {len(tries)} loads in one tick"


# ---- host actions ---------------------------------------------------------------
async def test_skip_while_paused_with_a_frozen_old_deck(env):
    """Paused during a fade, then the old deck freezes: skip must not answer 500."""
    e = env
    await prepared(e)
    await e.tick(e.a, 94000)
    assert await e.player.pause()
    e.a.busy = True
    try:
        await e.player.skip()
    except MopidyError as err:
        pytest.fail(f"skip raised {err!r}; still paused: {e.party.paused_at is not None}")
    assert e.party.paused_at is None


async def test_a_skip_asked_while_the_live_deck_is_frozen_is_kept():
    """It answers 200; then the other deck takes over and plays the skipped track from its start."""
    async with Sim(0, ready_delay=0) as sim:
        await sim.add(2)
        for _ in range(8):
            await sim.step()
        skipped = sim.party.now_playing
        sim.decks[0].frozen = True
        sim.decks[1].crash()  # nothing ready there: a skip cannot fade
        sim.player._forget_idle()
        answer = await sim.player.skip()
        for _ in range(4 * 20):
            await sim.step()
        assert answer and sim.party.now_playing.id != skipped.id, f"played again on B: {sim.decks[1].loads}"


async def test_a_pause_that_timed_out_but_was_done_does_not_stop_the_music_for_ever():
    """The host reads "not paused"; Mopidy pauses a few seconds late. Nobody starts it again."""
    async with Sim(0, late=True, ready_delay=0) as sim:
        await sim.add(3)
        for _ in range(40):
            await sim.step()
        live = sim.decks[sim.player.live]
        live.slow_until = sim.clock() + 15
        assert not await sim.player.pause()
        for _ in range(4 * 600):
            await sim.step()
        assert sim.party.paused_at is None
        assert sim.longest_silence < 180, f"silent {sim.longest_silence:.0f} s, deck {await live.state()}"


async def test_host_page_does_not_wait_for_a_frozen_live_deck():
    """/api/host/state awaits player.get_volume() on the live deck, every time."""
    async with Sim(0) as sim:
        volume = await sim.player.get_volume()
        sim.decks[0].frozen = True
        t = sim.clock()
        assert await sim.player.get_volume() == volume
        assert sim.clock() - t < 5, "10 s for each refresh of the host page"


# ---- deck A is special ------------------------------------------------------------
async def test_guests_can_add_while_deck_a_is_gone(env):
    """The alert says that search goes through the other deck."""
    e = env
    e.a.down = True
    await ticks(e, 2)
    assert e.player.live == 1
    e.party.join("a", "A")
    res = await e.party.add("a", "https://youtu.be/t1")
    assert res.ok, res.error


async def test_fallback_tracks_matched_on_youtube_play_while_deck_a_is_gone(env):
    """Spotify or site playlists are matched through the resolver, which only knows deck A."""
    e = env
    song = Track("spotify:track:s1", "Chanson", "Groupe", "spotify", 100000)
    found = Track("youtube:video:y1", "Chanson", "Groupe", "youtube", 100000)
    for deck in (e.a, e.b):
        deck.add(song, found)
        deck.playlists["spotify:playlist:p"] = [song.uri]
        deck.search_results["youtube:|any=Groupe Chanson"] = [found]
    e.party.add_fallback("spotify:playlist:p", "P", 1)
    e.a.down = True
    await ticks(e, 400)
    assert e.b.played and set(e.b.played) == {found.uri}


async def test_deck_a_frozen_with_nothing_playing_is_still_restarted(env):
    """No playlist, queue empty, B live: nobody asks A any more, and guests cannot add without A."""
    e = env
    asked = []

    async def restart(i):
        asked.append(i)
        return True
    e.player.restart = restart
    e.player.live = 1
    e.a.busy = True
    for _ in range(60):
        e.clock.t += 10
        await e.tick()
    assert asked == [0]


async def test_a_frozen_deck_a_does_not_hold_the_tick_for_a_whole_playlist():
    """Spotify playlist: B does not know its tracks, so each one costs 10 s on A, lock held.
    A freezes while it looks one up, as B plays."""
    async with Sim(0, ready_delay=0) as sim:
        spotify, found = songs(60, "sp", "spotify", "spotify:track:"), songs(60, "y")
        a, b = sim.decks
        b.library = {**b.library, **{t.uri: t for t in found}}
        a.library = {**b.library, **{t.uri: t for t in spotify}}  # B: no Spotify
        sim.party.remove_fallback("subidy:playlist:p")
        a.playlists["spotify:playlist:s"] = [t.uri for t in spotify]

        async def match(track):
            return found[spotify.index(track)]
        sim.player.resolver.to_youtube = match
        sim.party.add_fallback("spotify:playlist:s", "S", 60)
        for _ in range(8):
            await sim.step()
        real, sim.longest_tick = a.lookup, 0

        async def lookup(uri):  # the first one asked from now on
            a.frozen = True
            return await real(uri)
        a.lookup = lookup
        while not a.frozen:  # after the first fade: B is live
            await sim.step()
        for _ in range(8):
            await sim.step()
        assert sim.player.live == 1
        assert sim.longest_tick < 60, f"one tick of {sim.longest_tick:.0f} s"


# ---- state after a restart ---------------------------------------------------------
async def test_the_volume_survives_a_restart_of_both_players(env):
    e = env
    await e.add(T[0], T[1])
    await e.start()
    await e.player.set_volume(25)
    for d in (e.a, e.b):
        d.down, d.volume, d.state_value, d.current = True, 60, "stopped", None
    await ticks(e, 4)
    e.a.down = e.b.down = False
    e.clock.t += DOWN_RETRY_S
    await ticks(e, 8)
    e.clock.t += DOWN_RETRY_S
    await ticks(e, 8)
    assert (e.a.volume, e.b.volume) == (25, 25)


async def test_a_deck_that_answers_but_cannot_load_is_announced_once(env):
    """Idle deck: get_state works, loads fail. Back "up" every 30 s, down again at once."""
    e = env

    async def load(uri):
        raise MopidyError("500")
    e.b.load_and_play = load
    await e.add(T[0], T[1])
    await e.start()
    for n in range(10):
        e.clock.t += DOWN_RETRY_S
        await e.tick(e.a, 1000 + n)
    assert sum("Platine 2" in a for a in e.party.alerts) <= 2


async def test_a_healthy_deck_busy_for_long_while_it_plays_is_not_restarted():
    """Its sound goes on while it adds tracks for later. 80 s without an answer: cut and restarted."""
    async with Sim(0) as sim:
        await sim.add(2)
        for _ in range(12):
            await sim.step()
        live = sim.decks[sim.player.live]
        live.slow_until = sim.clock() + 80
        for _ in range(40):
            await sim.step()
        assert sim.wrong_restarts == 0


async def test_a_track_heard_before_a_freeze_stays_in_the_history_when_the_party_closes(env):
    e = env
    await e.add(T[0])
    await e.start()
    await e.tick(e.a, 90000)
    e.party.set_closed(True)
    e.a.down = True
    await ticks(e, 2)
    rows = e.party.history._read("SELECT why FROM plays")
    assert [r["why"] for r in rows] == [None]


# ---- sound ---------------------------------------------------------------------------
async def test_one_error_in_the_sound_path_does_not_end_the_mixer():
    """mixer.run is one TaskGroup: an error while mixing one chunk ends both decks, for good and unseen."""
    got, failed = [], []

    async def deck(reader, writer):
        try:
            while True:
                writer.write(b"\1\0\1\0" * 480)
                await writer.drain()
                await asyncio.sleep(0.01)
        except (OSError, asyncio.CancelledError):
            pass

    def out(pcm):
        if not failed:
            failed.append(1)
            raise ValueError("one bad chunk")
        got.append(pcm)
    server = await asyncio.start_server(deck, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    task = asyncio.create_task(Mixer(out).run([("127.0.0.1", port)] * 2))
    await asyncio.sleep(1)
    alive, n = not task.done(), len(got)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    server.close()
    assert alive and n > 0


async def test_a_dead_connection_to_a_deck_is_noticed():
    """Container gone without a goodbye (no FIN): the system must ask, as a silent deck sends nothing either."""
    asked = []

    async def deck(reader, writer):
        await reader.read()
    server = await asyncio.start_server(deck, "127.0.0.1", 0)
    mixer = Mixer(lambda pcm: None)
    real = asyncio.open_connection

    async def connect(*args):
        reader, writer = await real(*args)
        asked.append(writer.get_extra_info("socket"))
        return reader, writer
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(asyncio, "open_connection", connect)
        task = asyncio.create_task(mixer._read(0, "127.0.0.1", server.sockets[0].getsockname()[1]))
        await asyncio.sleep(0.2)
        assert asked and asked[0].getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    server.close()


async def test_a_track_that_ended_by_itself_is_not_taken_for_a_restart(env):
    """Mopidy forgets its current track at the end, as it does when it restarts: an unplayable track must not wait for that."""
    e = env
    await prepared(e)
    await e.add(T[2])
    await e.tick(e.a, 94000)
    e.a.state_value, e.a.current = "stopped", None  # the end came before the stop
    e.mixer.fading = False

    async def load(uri):
        raise MopidyLoadError(uri)
    e.a.load_and_play = load
    await e.tick(e.b, 1000)
    assert any("illisible" in a for a in e.party.alerts)
