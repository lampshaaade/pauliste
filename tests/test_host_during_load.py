"""The host acts while the tick waits for Mopidy: at every call the tick makes, one after the other.

The tick gives its lock back during loads, lookups and readings. Whatever the moment, the host is
served at once and both decks end in a state that makes sense."""

import asyncio
import random

import pytest

from pauliste.models import QueueItem
from pauliste.mopidy import MopidyBusy, MopidyError, MopidyLoadError
from tests.test_decks import T, env, prepared  # noqa: F401  (env: fixture)

SLOW = {"load_and_play", "lookup", "expand", "search", "state", "position_ms"}  # the host never waits for these
SOON_S = 0.3
CALLS = 12  # more than a tick makes


class Gate:
    """Stops the n-th call made to either deck, before or after it takes effect."""

    def __init__(self, e):
        self.n, self.calls, self.name = None, 0, None
        self.reached, self.go = asyncio.Event(), asyncio.Event()
        for deck in (e.a, e.b):
            for name in SLOW | {"pause", "resume", "stop", "seek", "length", "set_volume"}:
                setattr(deck, name, self._gated(getattr(deck, name), name))

    def _gated(self, real, name):
        async def call(*args):
            mine, self.calls = self.calls, self.calls + 1
            stop = self.n is not None and mine == self.n
            if stop and not self.after:
                await self._hold(name)
            result = await real(*args)
            if stop and self.after:
                await self._hold(name)
            return result
        return call

    async def _hold(self, name):
        self.name = name
        self.reached.set()
        await self.go.wait()

    def arm(self, n, after):
        self.n, self.after = self.calls + n, after


async def playing(e):
    """T0 plays, nothing ready yet: the next tick loads T1 on the idle deck."""
    await e.add(T[0], T[1], T[2])
    await e.tick()


async def ready(e):
    await prepared(e)
    await e.add(T[2])


async def starting(e):
    """Nothing plays: the next tick loads T0 on the live deck."""
    await e.add(T[0], T[1], T[2])


async def cutting(e):
    """A skip with nothing ready: the next tick stops everything and loads T1."""
    await e.add(T[0], T[1], T[2])
    await e.tick()
    await e.player.ask_skip()


async def fallback(e):
    """Only a playlist left: the next tick looks it up."""
    e.party.add_fallback("subidy:playlist:fb", "P", 1)
    await e.add(T[0])
    await e.tick()


async def settle(e, n=6):
    for _ in range(n):
        await e.tick()


def check(e, added):
    """One track heard, the one shown; the other deck silent; nobody lost or refunded."""
    p, now = e.player, e.party.now_playing
    live, idle = p.deck_clients[p.live], p.deck_clients[p.idle]
    assert not p._lock.locked() and not p._turn.locked() and p._away is None
    assert now is not None and live.current == now.track.uri and p.current.id == now.id
    assert live.state_value == ("paused" if e.party.paused_at is not None else "playing")
    if p._fading_from is None:
        assert idle.state_value != "playing"
    assert e.mixer.live == p.live and e.party.alerts == [] and e.party.skip_asked is None
    gone = added - {i.track.uri for i in e.party.queue.ordered()}
    assert gone <= set(e.a.played + e.b.played), "a track left the queue unheard"


async def act(e, what):
    p, now = e.player, e.party.now_playing
    if what == "skip":
        return await p.ask_skip(now.id if now else None)
    if what == "seek":
        return await p.seek(now.id if now else "", 30000)
    if what == "volume":
        return await p.set_volume(33)
    return await getattr(p, what)()


@pytest.mark.parametrize("n", range(CALLS))
@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("what", ["skip", "pause", "resume", "seek", "volume"])
@pytest.mark.parametrize("scene", [playing, ready, starting, cutting, fallback])
async def test_a_host_action_at_every_call_of_a_tick(env, scene, what, after, n):
    e = env
    await scene(e)
    added = {i.track.uri for i in e.party.queue.ordered()}
    gate = Gate(e)
    gate.arm(n, after)
    e.clock.t += 0.25
    tick = asyncio.create_task(e.player.tick())
    waiting = asyncio.create_task(gate.reached.wait())
    await asyncio.wait({tick, waiting}, return_when=asyncio.FIRST_COMPLETED)
    waiting.cancel()
    if tick.done():
        return  # fewer calls than that in this tick
    assert n < CALLS - 1, "more calls than tested"
    was, acting = e.party.now_playing, asyncio.create_task(act(e, what))
    done, _ = await asyncio.wait({acting}, timeout=SOON_S)
    assert done or gate.name not in SLOW, f"{what} waits for {gate.name}"
    gate.go.set()
    answer = await acting
    await tick
    await settle(e)
    if what == "skip" and answer and was:
        assert e.party.now_playing.id != was.id
    if what == "volume":
        assert e.a.volume == e.b.volume == 33
    check(e, added)
    if e.party.paused_at is not None:
        assert what == "pause" and await e.player.resume()
        await settle(e)
        check(e, added)


async def test_pause_stops_the_music_while_the_next_track_loads(env):
    e = env
    await playing(e)
    gate, e.b.on_load = asyncio.Event(), None
    e.b.on_load = gate.wait
    tick = asyncio.create_task(e.player.tick())
    await asyncio.sleep(0.01)
    assert await asyncio.wait_for(e.player.pause(), SOON_S)
    assert e.a.state_value == "paused"
    gate.set()
    await tick
    await settle(e, 2)
    assert e.b.state_value == "paused"  # not playing on, unheard, behind the pause


async def test_a_skip_asked_during_the_load_fades_once_it_is_ready(env):
    e = env
    await playing(e)
    gate = asyncio.Event()
    e.b.on_load = gate.wait
    tick = asyncio.create_task(e.player.tick())
    await asyncio.sleep(0.01)
    assert await asyncio.wait_for(e.player.ask_skip(), SOON_S) == "asked"
    assert e.party.host_state()["skipping"] and e.a.state_value == "playing"  # no silence meanwhile
    gate.set()
    await tick
    await settle(e, 2)
    assert e.party.now_playing.track == T[1] and e.fades() == [("fade", 1, 3.0)]
    assert e.b.played == [T[1].uri] and not e.party.host_state()["skipping"]  # loaded once


@pytest.mark.parametrize("error", [MopidyBusy("45 s"), MopidyError("500"), MopidyLoadError("x")])
async def test_a_skip_asked_during_a_load_that_fails_is_still_done(env, error):
    e = env
    await playing(e)
    gate = asyncio.Event()

    async def fails():
        await gate.wait()
        e.b.on_load = None
        raise error
    e.b.on_load = fails
    skipped = e.party.now_playing.id
    tick = asyncio.create_task(e.player.tick())
    await asyncio.sleep(0.01)
    await e.player.ask_skip()
    gate.set()
    await tick
    for _ in range(4 * 25):
        await e.tick()
    assert e.party.now_playing.id != skipped and e.player.deck_clients[e.player.live].state_value == "playing"


async def test_a_pause_after_the_skip_holds_it_until_the_music_goes_on(env):
    e = env
    await playing(e)
    gate = asyncio.Event()
    e.b.on_load = gate.wait
    tick = asyncio.create_task(e.player.tick())
    await asyncio.sleep(0.01)
    await e.player.ask_skip()
    assert await e.player.pause()
    gate.set()
    await tick
    await settle(e, 3)
    assert e.party.now_playing.track == T[0] and "playing" not in (e.a.state_value, e.b.state_value)
    assert await e.player.resume()
    await settle(e, 3)
    assert e.party.now_playing.track == T[1] and e.b.state_value == "playing"


async def test_the_volume_of_a_deck_that_loads_is_set_afterwards(env):
    """It used to wait behind the load, time out and count the deck as unreachable: no more fades."""
    e = env
    await playing(e)
    gate = asyncio.Event()
    e.b.on_load = gate.wait
    tick = asyncio.create_task(e.player.tick())
    await asyncio.sleep(0.01)
    assert await asyncio.wait_for(e.player.set_volume(20), SOON_S) is True
    assert (e.a.volume, e.b.volume) == (20, 50)
    gate.set()
    await tick
    assert e.b.volume == 20 and e.party.alerts == []


async def test_cancelling_the_loop_during_a_load_leaves_the_lock_free(env):
    """Standby cancels the player."""
    e = env
    await playing(e)
    e.b.on_load = asyncio.Event().wait
    tick = asyncio.create_task(e.player.tick())
    await asyncio.sleep(0.01)
    assert await e.player.pause()  # the host acted: the cancellation must not be taken for that
    tick.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tick
    assert not e.player._lock.locked()


@pytest.mark.parametrize("what", ["seek", "skip"])
async def test_a_position_read_before_the_host_moved_is_not_used(env, what):
    """Read at 94.5 s, where the fade is due; the answer arrives after the host went back to 30 s, or skipped."""
    e = env
    await ready(e)
    e.a.position = 94500
    gate = asyncio.Event()
    real = e.a.position_ms

    async def position_ms():
        pos = await real()
        await gate.wait()
        return pos
    e.a.position_ms = position_ms
    tick = asyncio.create_task(e.player.tick())
    await asyncio.sleep(0.01)
    assert await asyncio.wait_for(act(e, what), SOON_S)
    gate.set()
    await tick
    assert e.fades() == ([] if what == "seek" else [("fade", 1, 3.0)])
    assert e.clock.t - e.party.now_playing_since == pytest.approx(30 if what == "seek" else 0)


@pytest.mark.parametrize("seed", range(40))
async def test_host_taps_at_random_moments(env, seed):
    """Each call takes a random time, and sometimes fails; the host taps without waiting for the ticks."""
    e, rng = env, random.Random(seed)
    e.party.add_fallback("subidy:playlist:fb", "P", 1)
    faults = seed % 2

    def slow(real, name):
        async def call(*args):
            for _ in range(rng.randrange(40 if name in SLOW else 6)):
                await asyncio.sleep(0)
            if faults and rng.random() < 0.02:
                raise rng.choice([MopidyBusy, MopidyError])("x")
            return await real(*args)
        return call
    for deck in (e.a, e.b):
        for name in SLOW | {"pause", "resume", "stop", "seek", "length", "set_volume"}:
            setattr(deck, name, slow(getattr(deck, name), name))

    async def ticks():
        for _ in range(150):
            e.clock.t += 0.25
            for deck in (e.a, e.b):
                if deck.state_value == "playing":
                    deck.position += 250
            await e.player.tick()
            e.mixer.fading = e.mixer.fading and rng.random() < 0.8

    async def host():
        while not ticking.done():
            for _ in range(rng.randrange(120)):
                await asyncio.sleep(0)
            await act(e, rng.choice(["skip", "skip", "pause", "resume", "seek", "volume"]))
            if len(e.party.queue) < 2:
                e.party.queue.add(QueueItem(f"q{rng.random()}", rng.choice(T), None, e.clock.t))
    ticking = asyncio.create_task(ticks())
    await asyncio.wait_for(asyncio.gather(ticking, host()), 20)
    faults = 0
    await e.player.resume()
    for _ in range(4 * 45):  # a deck marked unreachable is tried again after 30 s
        e.mixer.fading = False
        await e.tick()
    p, now = e.player, e.party.now_playing
    live, idle = p.deck_clients[p.live], p.deck_clients[p.idle]
    assert not p._lock.locked() and p._away is None and e.party.skip_asked is None and e.party.paused_at is None
    assert p.current is now and live.current == now.track.uri and live.state_value == "playing"
    assert idle.state_value != "playing" and e.mixer.live == p.live
    assert p._idle_ready and idle.state_value == "paused" and idle.current == p._idle_item.track.uri
    assert e.party.mopidy_ok and not p._down
    assert e.a.volume == e.b.volume
