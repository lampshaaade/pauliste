"""Seeded random party around DeckPlayer: decks that freeze, crash, go slow; guests; host actions.

The clock advances by the real cost of each call (10 s for a timeout, 45 s for play/add), so a tick
can last a minute. SimDeck is judged by its own truth (what it really plays), not by what it answers.

PARTY_SEEDS=0-39 picks the seeds, PARTY_TRACE=1 prints the events.
"""

import asyncio
import os
import random
from collections import Counter

import httpx
import pytest

from pauliste.decks import DeckPlayer
from pauliste.fairqueue import FairQueue
from pauliste.models import Track
from pauliste.mopidy import MopidyBusy, MopidyError, MopidyLoadError
from pauliste.party import Party
from pauliste.resolve import Resolver
from pauliste.tokens import TokenBook

CALL_S, LOAD_S = 10.0, 45.0  # MopidyClient's timeouts
BOUND_S = 180.0  # music must be back within this, once a deck is healthy and there is something to play
TOKENS = 10000


class SimClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class NoStore:
    def save(self, d):
        pass


class SimMixer:
    def __init__(self, clock):
        self.clock, self.live, self.until = clock, 0, 0.0

    fading = property(lambda self: self.clock() < self.until)

    def set_trim(self, deck, gain):
        pass

    def set_live(self, deck):
        self.live, self.until = deck, 0.0

    def crossfade(self, to, seconds):
        self.live, self.until = to, self.clock() + seconds

    def reset_level(self, deck):
        pass

    decks = ()

    def heard(self, deck):
        return bool(self.decks) and self.decks[deck].sounding() is not None

    def quiet(self, deck):
        return False


class SimDeck:
    """One Mopidy. ready_mode: what a deck whose library is not ready does with a track:
    "refuse" (tracklist.add answers nothing) or "silent" (added, "not playable", stays stopped)."""

    def __init__(self, clock, library, ready_mode="refuse", ready_delay=30.0):
        self.clock, self.library = clock, library
        self.ready_mode, self.ready_delay = ready_mode, ready_delay
        self.frozen = False
        self.slow_until = self.down_until = self.ready_at = 0.0
        self.playlists = {}
        self.volume = 60
        self.loads = []
        self.restarts = 0
        self.late = False  # calls given up by the client are still carried out, as the real Mopidy does
        self.pending = []
        self._empty()

    def _empty(self):
        self.uri, self.playing, self.base, self.at, self.paused = None, False, 0.0, 0.0, False

    # truth
    @property
    def healthy(self):
        t = self.clock()
        return not self.frozen and t >= max(self.slow_until, self.down_until, self.ready_at)

    def pos(self):
        p = self.base + (self.clock() - self.at if self.playing else 0)
        end = self.library[self.uri].duration_ms / 1000 if self.uri in self.library else 0
        if self.playing and p >= end:
            self.playing, self.base = False, end
            return end
        return min(p, end)

    def sounding(self):
        self._catch_up()
        if self.frozen or self.clock() < self.down_until:
            return None
        self.pos()
        return self.uri if self.playing else None

    def crash(self, away=5.0):
        self._empty()
        self.pending = []
        self.frozen, self.volume = False, 60
        self.slow_until = 0.0
        self.down_until = self.clock() + away
        self.ready_at = self.down_until + self.ready_delay

    def _catch_up(self):
        if self.pending and self.clock() >= self.slow_until:
            todo, self.pending = self.pending, []
            for then in todo:
                then()

    # calls
    def _call(self, cost=CALL_S, advance=True, then=None):
        self._catch_up()
        if self.clock() < self.down_until:
            raise MopidyError("connexion refusée")
        if self.frozen or self.clock() < self.slow_until:
            if advance:
                self.clock.t += cost
            if self.late and then and not self.frozen:
                self.pending.append(then)  # the client has given up, Mopidy has not: done once it is free
            raise MopidyBusy("délai dépassé")
        if advance:
            self.clock.t += 0.005

    async def load_and_play(self, uri):
        self._call(then=self._empty)  # tracklist.clear
        self.loads.append((self.clock(), uri))
        self._empty()
        ready = self.clock() >= self.ready_at
        if not ready and self.ready_mode == "refuse":
            raise MopidyLoadError(uri)
        self.clock.t += 2.0  # yt-dlp
        self.uri, self.at = uri, self.clock()
        self.playing = ready
        return 1

    async def keep_after_current(self, uris):
        self._call(advance=False)  # runs beside the ticks: its time is not added to theirs

    async def stop(self):
        self._call(then=self._stop)
        self._stop()

    def _stop(self):
        self.base, self.playing, self.paused = self.pos(), False, False

    async def seek(self, ms):
        self._call()
        self.base, self.at = ms / 1000, self.clock()
        return True

    async def pause(self):
        self._call(then=self._pause)
        self._pause()

    def _pause(self):
        if self.pos() is not None and self.playing:
            self.base, self.playing, self.paused = self.pos(), False, True

    async def resume(self):
        self._call(then=self._resume)
        self._resume()

    def _resume(self):
        if self.paused:
            self.playing, self.paused, self.at = True, False, self.clock()

    async def state(self):
        self._call()
        self.pos()
        return "playing" if self.playing else "paused" if self.paused else "stopped"

    async def position_ms(self):
        self._call()
        return int(self.pos() * 1000)

    async def current_uri(self):
        self._call()
        return self.uri

    async def length(self):
        self._call()
        return 1 if self.uri else 0

    async def get_volume(self):
        self._call()
        return self.volume

    async def set_volume(self, level):
        self._call()
        self.volume = level

    async def lookup(self, uri):
        self._call()
        return self.library.get(uri) if self.clock() >= self.ready_at else None

    async def expand(self, uri):
        self._call()
        return list(self.playlists.get(uri, [])) if self.clock() >= self.ready_at else []

    async def search(self, query, uris):
        self._call()
        return []


def songs(n, prefix, source="youtube", scheme="youtube:video:", s=120):
    return [Track(f"{scheme}{prefix}{i}", f"Titre {prefix}{i}", f"Artiste {prefix}{i}", source, s * 1000) for i in range(n)]


class Sim:
    def __init__(self, seed, ready_mode="refuse", ready_delay=30.0, faults=("freeze", "crash", "slow"), host=True,
                 rate=1 / 240, restart_works=True, late=False):
        self.rng = random.Random(seed)
        self.clock = SimClock()
        self.tracks = songs(400, "t")
        self.fallback = songs(40, "fb", "subsonic", "subidy:song:")
        library = {t.uri: t for t in self.tracks + self.fallback}
        self.decks = [SimDeck(self.clock, library, ready_mode, ready_delay) for _ in range(2)]
        for d in self.decks:
            d.late = late
            d.playlists["subidy:playlist:p"] = [t.uri for t in self.fallback]
        self.faults, self.host, self.rate, self.restart_works = faults, host, rate, restart_works
        self.mixer = SimMixer(self.clock)
        self.mixer.decks = self.decks
        self.laptop = True
        self.added, self.heard, self.dismissed = {}, set(), set()
        self.events, self.problems = [], []
        self.longest_tick = self.longest_silence = 0.0
        self.silent_since = None
        self.healthy_since = [0.0, 0.0]
        self.wrong_restarts = 0

    def note(self, what):
        self.events.append((round(self.clock.t, 1), what))

    async def restart(self, i):
        d = self.decks[i]
        if not d.frozen:
            self.wrong_restarts += 1
        self.note(f"restart {i} frozen={d.frozen}")
        if self.restart_works:
            d.crash()
            d.restarts += 1
        return self.restart_works

    async def __aenter__(self):
        self.http = httpx.AsyncClient()
        resolver = Resolver(self.decks[0], self.http)
        self.party = Party(TokenBook(TOKENS, 1e9, TOKENS, clock=self.clock), FairQueue(), resolver, NoStore(), clock=self.clock)
        self.party.join("a", "A"), self.party.join("b", "B")
        self.party.add_fallback("subidy:playlist:p", "P", 40)
        self.player = DeckPlayer(self.party, self.decks, self.mixer, resolver, [], clock=self.clock, wall=self.clock,
                                 rng=random.Random(1), listening=lambda: self.laptop, on_skip=lambda: None, restart=self.restart)
        return self

    async def __aexit__(self, *_):
        if self.player._prefetch_task:
            self.player._prefetch_task.cancel()
        await self.http.aclose()

    async def add(self, n=1):
        for _ in range(n):
            if len(self.added) >= len(self.tracks):
                return
            t = self.tracks[len(self.added)]
            who = self.rng.choice("ab")
            # straight to the party: the resolver has its own tests
            async def found(track=t):
                return track
            res = await self.party._add_resolved(self.party.guest(who).id, found())
            assert res.ok, res.error
            self.added[res.item.id] = res.item

    def look(self):
        now, t = self.party.now_playing, self.clock.t
        for i, d in enumerate(self.decks):
            if not d.healthy:
                self.healthy_since[i] = t
        uri = self.decks[self.mixer.live].sounding()
        audible = now is not None and uri == now.track.uri
        if audible:
            self.heard.add(now.id)
        expected = self.laptop and not self.party.closed and self.party.paused_at is None and any(d.healthy for d in self.decks)
        if audible or not expected:
            self.silent_since = None
            return
        if self.silent_since is None:
            self.silent_since = max(min(self.healthy_since), self.last_look)
        silent = t - self.silent_since
        self.longest_silence = max(self.longest_silence, silent)
        if silent > BOUND_S and not any(p[0] == "silence" for p in self.problems):
            self.problems.append(("silence", round(t, 1), round(silent), list(self.events[-8:])))

    last_look = 0.0

    async def timed(self, name, work):
        t = self.clock.t
        out = await work
        self.longest_tick = max(self.longest_tick, self.clock.t - t) if name == "tick" else self.longest_tick
        return out

    async def step(self):
        await self.timed("tick", self.player.tick())
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.look()
        self.last_look = self.clock.t
        self.clock.t += 0.25

    def fault(self):
        what, i = self.rng.choice(self.faults), self.rng.randrange(2)
        d = self.decks[i]
        self.note(f"{what} deck {i}")
        if what == "freeze":
            d.frozen = True
        elif what == "freeze_a":
            self.decks[0].frozen = True
        elif what == "crash":
            d.crash(self.rng.uniform(1, 8))
        elif what == "crash_both":
            for d in self.decks:
                d.crash(self.rng.uniform(1, 8))
        elif what == "slow":
            d.slow_until = self.clock.t + self.rng.uniform(5, 50)

    async def act(self):
        what = self.rng.choice(("skip", "skip", "pause", "resume", "laptop", "remove", "volume", "close", "seek"))
        p = self.party
        self.note(what)
        if what == "skip":
            now = p.now_playing
            if await self.player.skip() and now:
                self.dismissed.add(now.id)
        elif what == "pause":
            await self.player.pause()
        elif what == "resume":
            await self.player.resume()
        elif what == "laptop":
            self.laptop = not self.laptop
        elif what == "close":
            p.set_closed(not p.closed)
            if p.closed and p.now_playing:
                self.dismissed.add(p.now_playing.id)
        elif what == "remove":
            waiting = [i for i in p.queue.ordered() if i.guest_id]
            if waiting:
                item = self.rng.choice(waiting)
                self.dismissed.add(item.id)
                p.remove(item.id)
        elif what == "volume":
            try:
                await self.player.set_volume(self.rng.randrange(30, 90))
            except MopidyError:
                pass
        elif what == "seek" and p.now_playing:
            await self.player.seek(p.now_playing.id, self.rng.randrange(0, 110000))

    async def normal(self):
        """The host puts things back: nobody leaves a party closed or paused for ever."""
        self.laptop = True
        self.party.closed and self.party.set_closed(False)
        if self.party.paused_at is not None:
            await self.player.resume()

    async def run(self, seconds):
        end = self.clock.t + seconds
        back = None
        while self.clock.t < end:
            dt = 0.25
            if self.rng.random() < self.rate * dt:
                self.fault()
            if self.rng.random() < dt / 90 and len(self.party.queue) < 8:
                await self.add(self.rng.randint(1, 3))
            if self.host and self.rng.random() < dt / 150:
                try:
                    await self.act()
                except Exception as e:
                    self.problems.append(("host action raised", round(self.clock.t, 1), repr(e), self.events[-4:]))
                back = self.clock.t + 40
            if back and self.clock.t > back:
                back = None
                await self.normal()
            await self.step()
        self.account()

    def account(self):
        p = self.party
        there = {i.id for i in p.queue.ordered()} | ({p.now_playing.id} if p.now_playing else set())
        rows = {r["id"]: r for r in p.history._read("SELECT * FROM plays")}
        self.dropped = [i for i in self.added if i in rows and rows[i]["why"] == "unplayable"]
        self.dropped += [i for i in self.refunded if i not in self.dropped]
        for i, item in self.added.items():
            if i not in there and i not in self.heard and i not in self.dismissed and i not in self.dropped:
                self.problems.append(("track vanished", item.track.title, self.events[-6:]))


    refunded = ()


def watch_refunds(sim):
    sim.refunded = []
    real = sim.party.refund_failed

    def refund(item, why=None):
        if item.guest_id:
            sim.refunded.append(item.id)
        sim.note(f"dropped {item.track.title}")
        real(item, why)
    sim.party.refund_failed = refund


async def simulate(seed, seconds=3600, **kw):
    async with Sim(seed, **kw) as sim:
        watch_refunds(sim)
        await sim.add(4)
        await sim.run(seconds)
        twice = [i for i, n in Counter(sim.refunded).items() if n > 1]
        if twice:
            sim.problems.append(("refunded twice", twice))
        if os.environ.get("PARTY_TRACE"):
            print(*sim.events, sep="\n")
        print(f"seed {seed}: silence {sim.longest_silence:.0f} s, tick {sim.longest_tick:.0f} s, added {len(sim.added)}, "
              f"heard {len(sim.heard)}, dropped {len(set(sim.refunded))}, restarts {[d.restarts for d in sim.decks]}, "
              f"wrong {sim.wrong_restarts}, alerts {len(sim.party.alerts)}, problems {sim.problems}")
        return sim


def seeds():
    a, b = os.environ.get("PARTY_SEEDS", "0-2").split("-")
    return range(int(a), int(b) + 1)


@pytest.mark.parametrize("seed", seeds())
async def test_music_comes_back_when_decks_are_ready_at_once_after_a_restart(seed):
    """Freezes, crashes, slowness and host actions; the library is ready as soon as Mopidy answers."""
    sim = await simulate(seed, ready_delay=0)
    assert sim.problems == [] and sim.refunded == []


@pytest.mark.parametrize("seed", seeds())
async def test_music_comes_back_when_late_calls_are_still_carried_out(seed):
    """Mopidy does what it was asked even after Pauliste has stopped waiting (pause, resume, stop)."""
    sim = await simulate(seed, ready_delay=0, late=True, faults=("freeze", "slow", "slow"), rate=1 / 90)
    assert sim.problems == [] and sim.refunded == []


@pytest.mark.parametrize("seed", seeds())
async def test_both_containers_recreated_in_the_middle_of_tracks(seed):
    """As on the night. The library answers nothing useful for 30 s."""
    sim = await simulate(seed, ready_mode="silent", faults=("crash_both",), rate=1 / 600, host=False)
    assert sim.problems == [] and sim.refunded == []


@pytest.mark.parametrize("seed", seeds())
async def test_music_goes_on_when_a_frozen_deck_cannot_be_restarted(seed):
    """Its control port does not answer either: one deck must be enough."""
    sim = await simulate(seed, ready_delay=0, restart_works=False, faults=("freeze_a",), rate=1 / 600, host=False)
    assert sim.problems == [] and sim.refunded == []


@pytest.mark.parametrize("seed", seeds())
@pytest.mark.parametrize("mode", ["refuse", "silent"])
async def test_no_track_is_dropped_when_the_library_needs_30_s(seed, mode):
    """Same, with 30 s after each restart during which Mopidy answers but cannot play."""
    sim = await simulate(seed, ready_mode=mode)
    assert sim.problems == [] and sim.refunded == []
