"""Two Mopidy "decks" taking turns, for crossfades between tracks.

The live deck plays the current track. When it has less than PREPARE_S left,
the next track (queue head, else a fallback track) is loaded on the idle deck,
then paused at its start. At `fade` seconds from the end (earlier if the end
goes quiet), the idle deck resumes and the mixer fades from one deck to the
other; the old deck is stopped once the fade is over. The queue, the fallback
playlists and the refunds work as in Player, from which this class inherits.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace

from .i18n import tr
from .models import QueueItem
from .mopidy import MopidyBusy, MopidyError, MopidyLoadError
from .player import END_TOLERANCE_MS, START_TIMEOUT_S, STALL_TIMEOUT_S, Player
from .resolve import ResolveError

log = logging.getLogger(__name__)

QUIET_WINDOW_MS = 20000  # a quiet end is looked for in the last 20 s
PREFETCH = 4  # queued tracks after the prepared one that the decks download ahead (two each)
PREFETCH_EVERY_S = 10
PREFETCH_QUIET_MS = 60000  # Mopidy is slow while it adds tracks: never this close to a fade
SETTLE_MS = 5000  # the waiting track is no longer moved this close to the fade
CUT_MS = 250  # fade 0: switch this close to the end (one tick)
SKIP_FADE_MAX_S = 3.0  # a skip fades like the setting, but never slower than this
DOWN_RETRY_S = 30  # an unreachable deck is tried again after this long
FROZEN_S = 60  # not one answer for this long after a first timeout: longer than any YouTube start
BUSY_GAP_S = 90  # timeouts further apart than this are not the same silence
RESTART_EVERY_S = 600  # a frozen deck is not restarted more often
WARM_S = 60  # a deck just back answers before it can play: a track it refuses then is tried again
WARM_RETRY_S = 10
PROBE_S = 30  # the idle deck is asked for news this often, even with nothing to prepare
SKIP_WAIT_S = 20  # a skip lets the next track finish loading this long, then cuts
LOAD_TRIES = 4  # errors on one track, on either deck, before it is given up
LOAD_RETRY_S = 5
FAILS_PER_TICK = 3
TELL_EVERY_S = 600  # the same deck is announced as unreachable once in this time


class HostActed(Exception):
    """The host changed something while the tick was waiting: what it had read is out of date."""


class _Deck:
    """A deck, and since when it has not answered at all."""

    def __init__(self, client, clock):
        self._client, self._clock = client, clock
        self._since = self._last = None
        self._away_at = float("-inf")
        self.fresh = False  # back from an absence, its volume not set again yet

    def __getattr__(self, name):
        method = getattr(self._client, name)

        async def call(*args, **kw):
            try:
                result = await method(*args, **kw)
            except MopidyBusy:
                now = self._clock()
                if self._since is None or now - self._last > BUSY_GAP_S:
                    self._since = now
                self._last = now
                raise
            except MopidyError:
                self._since = None
                if name == "state":
                    self.was_away()
                raise
            self._since = None
            return result
        return call

    def was_away(self) -> None:
        """It was unreachable, or started again: empty, at Mopidy's own volume, its libraries not ready yet."""
        self._away_at, self.fresh = self._clock(), True

    @property
    def warming(self) -> bool:
        return self._clock() - self._away_at < WARM_S

    @property
    def frozen(self) -> bool:
        return self._since is not None and self._last - self._since >= FROZEN_S


class _AnyDeck:
    """Library lookups on deck A, the one with every source (deck B has no Spotify), whichever
    deck is playing; on deck B only while A does not answer."""

    def __init__(self, player: "DeckPlayer"):
        self._player = player
        self._slow: dict[int, float] = {}  # deck that let a reading time out -> when to ask it first again

    async def _ask(self, method: str, *args):
        p = self._player
        order = [i for i in (0, 1) if await p._usable(i)] or [0, 1]  # a deck back since is seen here, even with nothing playing
        reading = method in ("lookup", "expand")  # a whole playlist goes through these: one slow answer is enough
        if reading:
            order.sort(key=lambda i: p.clock() < self._slow.get(i, 0) or p._deck(i).warming)
        for n, i in enumerate(order):
            try:
                found = await getattr(p._deck(i), method)(*args)
                unsure = p._deck(i).warming or i == 1  # not ready yet, or without this source
                if reading and not found and unsure and n + 1 < len(order) and p.clock() >= self._slow.get(order[n + 1], 0):
                    continue  # the other one may know
                return found
            except MopidyLoadError:
                raise
            except MopidyError as e:
                if reading and isinstance(e, MopidyBusy):
                    self._slow[i] = p.clock() + DOWN_RETRY_S
                if n == len(order) - 1:
                    raise

    def __getattr__(self, method: str):
        if method.startswith("_"):
            raise AttributeError(method)
        return lambda *args: self._ask(method, *args)


class DeckPlayer(Player):
    decks = True

    def next_status(self) -> dict | None:
        """For /host: the track waiting on the idle deck, and whether a skip would fade into it."""
        item = self._idle_item
        if item is None or self.current is None:
            return None
        return {"id": item.id, "title": item.track.title, "artist": item.track.artist,
                "ready": self._idle_ready, "fading": self._fading_from is not None}

    def __init__(self, party, decks: list, mixer, resolver, fallback_uris, loudness=None, restart=None, **kw):
        super().__init__(party, decks[0], resolver, fallback_uris, **kw)
        self.loudness = loudness  # volume levelling, None = off
        self._prefetch_at = 0.0
        self._prefetch_task = None
        self.deck_clients = decks
        self._decks = [_Deck(d, self.clock) for d in decks]
        self.restart = restart  # async: starts a frozen deck again, by its number
        self._restarted: dict[int, float] = {}
        self.mixer = mixer
        self.live = 0
        self._fading_from: int | None = None  # deck fading out, stopped when the fade ends
        self._idle_item: QueueItem | None = None  # prepared on the idle deck
        self._idle_ready = False  # paused at its start
        self._idle_start = 0  # where it waits (ms): after a silent start, when the host wants it
        self._idle_loaded_at = 0.0
        self._idle_asked_at = 0.0  # same moment, on the refusals' clock
        self._down: dict[int, float] = {}  # unreachable deck -> when to try it again
        self._idle_reloaded = False  # the prepared track was already loaded a second time
        self._idle_retry_at = 0.0
        self._probe_at = 0.0
        self._retry_at = 0.0  # the current track is not loaded again before this
        self._tries: tuple[str, int] = ("", 0)  # errors while loading this item
        self._late: str | None = None  # item whose load timed out: Mopidy may still start it
        self._heard: str | None = None  # last item seen playing
        self._fails = 0  # tracks given up in this tick
        self._told: dict[int, float] = {}
        self._loaded: set[int] = set()  # decks that hold a track
        self._away: str | None = None  # the tick waits without the lock, for the "live" or the "next" track
        self._acts = 0  # host actions carried out
        self._skip_late = 0.0  # a skip waits for the next track until then
        self._skip_held = False  # paused since the skip was asked
        self._shown = None  # what the host pages were last told of the next track
        self._volume: int | None = None  # the host's, given again to a deck that restarted
        self.library = _AnyDeck(self)
        if resolver is not None and getattr(resolver, "mopidy", None) is decks[0]:
            resolver.mopidy = self.library  # guests can add while the first deck is away

    @property
    def idle(self) -> int:
        return 1 - self.live

    def _deck(self, i: int):
        return self._decks[i]

    async def run(self, interval: float = 0.25) -> None:
        await super().run(interval)

    # ---- the lock, given back while Mopidy takes its time --------------
    # Only the tick does this, and there is one tick at a time. Meanwhile the host may pause,
    # resume, seek, or fade into a track that is ready. Loads and lookups are never done for a
    # host action: a skip that needs one is left to the next tick.
    async def _wait(self, work, what: str | None = None):
        """Result of work, the lock given back meanwhile. what: see _away."""
        before, self._away = self._away, what
        self._lock.release()
        try:
            return await work
        finally:
            await self._lock.acquire()
            self._away = before

    async def _read(self, work, what: str | None = None):
        """Same, for what is only worth something if the host did nothing meanwhile."""
        acts, error = self._acts, None
        try:
            result = await self._wait(work, what)
        except MopidyError as e:
            error = e
        if acts != self._acts:
            raise HostActed
        if error:
            raise error
        return result

    def _acted(self) -> None:
        self._acts += 1

    @property
    def loading(self) -> bool:
        return self._away == "live"

    async def _turn_once(self) -> None:
        try:
            if not await self._skip_if_asked():
                await self._tick()
                if self._idle_ready and self.party.skip_asked and self.party.paused_at is None:
                    await self._skip_if_asked()  # it was only waiting for that
        except HostActed:
            self._wake.set()  # looked at again at once
        self._tell_hosts()

    def _tell_hosts(self) -> None:
        shown = self.next_status()
        if shown != self._shown:
            self._shown = shown
            self.party.poke()

    # ---- main loop ----------------------------------------------------
    async def _tick(self) -> None:
        self._fails = 0
        try:
            state = await self._read(self._deck(self.live).state())
        except MopidyError as e:
            if isinstance(e, MopidyBusy) and not self._deck(self.live).frozen:
                return  # busy (a slow YouTube start): looked at again next tick
            if isinstance(e, MopidyBusy) and self.mixer.heard(self.live):
                return  # silent to us, but the music goes on
            await self._read(self._revive(self.live))
            if not await self._read(self._usable(self.idle)):
                self.party.set_mopidy_ok(False)
                return
            self._mark_down(self.live)  # the other deck takes over, without fades
            self.live, self._fading_from = self.idle, None
            self._forget_idle()
            self.current = None  # replayed from now_playing on the other deck
            state = "stopped"
        self.party.set_mopidy_ok(True)
        await self._read(self._restore_volume(self.live))
        await self._watch_idle()
        try:
            await self._decide(state)
        except MopidyBusy:
            log.info("mopidy busy during tick")
        except MopidyError:
            log.warning("mopidy error during tick", exc_info=True)
            self.party.set_mopidy_ok(False)

    async def _decide(self, state: str) -> None:
        live = self._deck(self.live)
        if self.party.closed:
            if self.current or self.party.now_playing:
                await self._stop_all()
                playing = self.party.now_playing
                heard = playing is not None and playing.id == self._heard
                self.current = None
                self.party.end_play(heard)
            return
        if self.party.paused_at is not None:  # by the host: nothing moves, nothing is a stall
            if state == "playing":
                await live.pause()  # started late
            await self._hold_idle()
            return
        if self.listening and not self.listening():
            if self.current and self._absent_since is None:
                self._absent_since = self.clock()
            for i in self._sounding():
                await self._sound(i, "pause")
            await self._hold_idle()
            return
        if self.current is None:
            if self.party.now_playing:  # restarted mid-track
                await self._play_again(self.party.now_playing, state)
            else:
                await self._advance()
            return

        if self._absent_since is not None:
            for i in self._sounding():
                await self._sound(i, "resume")
            now = self.clock()
            self.party.shift_now_playing(now - self._absent_since)
            self._absent_since = None
            self._started_at = self._last_change = now
            if state == "paused":
                return

        if self._fading_from is not None and not self.mixer.fading:
            await self._let_go(self._fading_from)
            self._fading_from = None

        if state == "paused":  # by nobody: a pause that timed out, done late
            await live.resume()
            state = "playing"
        pos = await self._read(live.position_ms())
        now = self.clock()
        duration = self.current.track.duration_ms
        if state == "playing":
            if not self._seen_playing:
                self._last_change = now  # the start wait counts from here, not from the load
            self._seen_playing = True
            self._heard = self.current.id
            self._tries = ("", 0)
            self.party.align_elapsed(pos / 1000)
            if pos != self._last_pos:
                self._last_pos = pos
                self._last_change = now
            elif now - self._last_change >= (STALL_TIMEOUT_S if self._last_pos else START_TIMEOUT_S):  # still at 0: starting
                if duration is not None and pos >= duration - END_TOLERANCE_MS:
                    await self._advance()
                else:
                    await self._failed("stalled")
                return
        elif not self._seen_playing:
            waited = now - self._started_at
            if self._refused(self.current, self._asked_at):
                await self._failed("no_start")
            elif live.warming and waited >= WARM_RETRY_S:
                await self._later(self.current)
            elif waited >= START_TIMEOUT_S:
                if self._count_try(self.current) < LOAD_TRIES and await live.current_uri() != self.current.track.uri:
                    await self._play(self.current)  # Mopidy restarted before it could start it
                else:
                    await self._failed("no_start")
            return

        ended = state == "stopped"
        remaining = None if duration is None else duration - max(pos, self._last_pos)
        await self._prepare(remaining)
        remaining = self._before_end(pos, remaining)
        if not ended:
            await self._skip_silent_start(remaining)
        self._prefetch_soon(remaining)
        if self._fading_from is None and self._idle_ready and self._time_to_fade(remaining, ended):
            await self._fade(self.party.fade_s)
            return
        if not ended:
            return
        if remaining is None or remaining <= END_TOLERANCE_MS:
            await self._advance()
        elif await live.current_uri() != self.current.track.uri:
            live.was_away()
            await self._play(self.current)  # Mopidy restarted and lost the track
        else:
            await self._failed("interrupted")

    async def _hold_idle(self) -> None:
        """The next track was still starting: it would play to its end, unheard."""
        if self._idle_item is None or self._idle_ready or not await self._read(self._usable(self.idle)):
            return
        idle = self._deck(self.idle)
        try:
            if await self._read(idle.state()) == "playing":
                await idle.pause()
                await idle.seek(0)
                self._idle_start, self._idle_ready = 0, True
        except MopidyError:
            pass

    async def _play_again(self, item: QueueItem, state: str) -> None:
        """The track was asked for, without success so far."""
        live = self._deck(self.live)
        if self._late == item.id and state != "stopped" and await live.current_uri() == item.track.uri:
            self._late = None
            self.current = item  # started after all
            self._forget_idle()
            self.mixer.set_live(self.live)
            self.mixer.reset_level(self.live)
            self._start_timers()
        elif self.clock() >= self._retry_at:
            await self._play(item)

    async def _load(self, i: int, uri: str) -> None:
        """A restart nobody saw shows here: the deck was given a track, and its list is empty."""
        deck = self._deck(i)
        if i in self._loaded and not await deck.length():
            deck.was_away()
            await self._restore_volume(i)
        self._loaded.discard(i)
        await deck.load_and_play(uri)
        self._loaded.add(i)
        await self._restore_volume(i)  # changed during the load

    def _count_try(self, item: QueueItem) -> int:
        self._tries = (item.id, self._tries[1] + 1 if self._tries[0] == item.id else 1)
        return self._tries[1]

    async def _later(self, item: QueueItem) -> None:
        """The deck is just back and cannot play yet: nothing wrong with the track."""
        self.current = None
        self.party.set_now_playing(item)
        self._retry_at = self.clock() + LOAD_RETRY_S
        if await self._wait(self._usable(self.idle), "live") and not self._deck(self.idle).warming:
            self._hand_over()

    def _hand_over(self) -> None:
        """The other deck becomes the live one, for the load that follows."""
        self.live, self._fading_from = self.idle, None
        self._forget_idle()
        self._retry_at = 0.0

    async def _watch_idle(self) -> None:
        """A deck nobody needs for now may freeze or restart too: seen before it is needed."""
        if self.clock() < self._probe_at:
            return
        self._probe_at = self.clock() + PROBE_S
        i = self.idle
        if not await self._read(self._usable(i)):
            return
        try:
            await self._read(self._deck(i).state())
        except MopidyError as e:
            if isinstance(e, MopidyBusy) and not self._deck(i).frozen:
                return
            await self._read(self._revive(i))
            self._mark_down(i)
            self._forget_idle()

    async def _restore_volume(self, i: int) -> None:
        deck = self._deck(i)
        if not deck.fresh:
            return
        try:
            level = self._volume
            if level is not None:
                await deck.set_volume(level)
            if level == self._volume:  # else changed meanwhile
                deck.fresh = False
        except MopidyError:
            log.info("deck %d: volume not set", i + 1)

    async def _failed(self, reason: str) -> None:
        self._fails += 1
        if self._fails < FAILS_PER_TICK:
            await super()._failed(reason)
            return
        item = self.current  # enough for one tick: the next one goes on
        log.warning("track failed (%s): %s", reason, item.track.uri)
        self._report_failure(item)
        self.current = None
        self.party.set_now_playing(None)

    def _sounding(self) -> list[int]:
        return [self.live] if self._fading_from is None else [self.live, self._fading_from]

    async def _sound(self, i: int, what: str) -> None:
        """Pause or resume a deck that sounds. The one fading out never holds the other."""
        try:
            await getattr(self._deck(i), what)()
        except MopidyError:
            if i == self.live:
                raise
            self._mark_down(i)
            self._fading_from = None

    async def _let_go(self, i: int) -> None:
        """Stop a deck whose sound is over. Without an answer, the music goes on without it."""
        if i in self._down:
            return
        try:
            await self._deck(i).stop()
        except MopidyError:
            self._mark_down(i)

    async def _revive(self, i: int) -> None:
        """Start a frozen deck again: it never comes back by itself."""
        now = self.clock()
        if self.restart is None or not self._deck(i).frozen or self.mixer.heard(i) or now - self._restarted.get(i, float("-inf")) < RESTART_EVERY_S:
            return
        self._restarted[i] = now
        log.warning("deck %d frozen: restarting it", i + 1)
        if await self.restart(i):
            self._deck(i).was_away()
            self.party.alert(tr("Platine {n} bloquée : redémarrée toute seule", n=i + 1))

    def _time_to_fade(self, remaining: int | None, ended: bool) -> bool:
        if ended:
            return True
        if remaining is None:
            return False
        fade_ms = self.party.fade_s * 1000
        if remaining <= max(fade_ms, CUT_MS):
            return True
        return remaining <= QUIET_WINDOW_MS and self.mixer.quiet(self.live)

    def _ends(self, item: QueueItem) -> tuple[float, float | None]:
        return self.loudness.ends(item.track) if self.party.tight and self.loudness is not None else (0.0, None)

    def _before_end(self, pos: int, remaining: int | None) -> int | None:
        """Time left (ms) before the track ends, or dies away if the host wants no silence."""
        end = self._ends(self.current)[1]
        if end is None or remaining is None:
            return remaining
        return min(remaining, max(0, int(end * 1000) - max(pos, self._last_pos)))

    async def _skip_silent_start(self, remaining: int | None) -> None:
        """The waiting track is placed where its sound starts: known a little after it is loaded."""
        if not self._idle_ready or self._idle_item is None or (remaining is not None and remaining < self.party.fade_s * 1000 + SETTLE_MS):
            return
        start = int(self._ends(self._idle_item)[0] * 1000)
        if start != self._idle_start:
            self._idle_start = start  # tried once: some streams cannot be moved in
            await self._read(self._deck(self.idle).seek(start))

    # ---- next track, on the idle deck -----------------------------------
    async def _prepare(self, remaining: int | None) -> None:
        if self._fading_from is not None:
            return  # one fade at a time: nothing moves until it is over
        if not await self._read(self._usable(self.idle)):
            return
        try:
            wanted = await self._read(self._wanted_next(), "next")  # lookups: not the idle deck's fault if they fail
        except MopidyError:
            log.warning("next track unknown for now", exc_info=True)
            return
        try:
            await self._prepare_on_idle(wanted)
        except MopidyError as e:
            if isinstance(e, MopidyBusy) and not self._deck(self.idle).frozen:
                return  # still loading: looked at again next tick
            await self._read(self._revive(self.idle))
            self._mark_down(self.idle)
            self._forget_idle()

    async def _prepare_on_idle(self, wanted: QueueItem | None) -> None:
        idle = self._deck(self.idle)
        if self.clock() < self._idle_retry_at:
            return
        if wanted is None:
            if self._idle_item is not None:
                await idle.stop()
                self._forget_idle()
            return
        if self._idle_item is not None and self._idle_item.id == wanted.id:
            state = await self._read(idle.state())
            if self._idle_ready:
                if state == "paused":
                    return
                idle.was_away()
                await self._restore_volume(self.idle)
                self._forget_idle()  # the deck restarted and lost it: load it again
            elif state in ("playing", "paused"):  # paused: by the laptop-absent branch
                if state == "playing":
                    await idle.pause()
                await idle.seek(0)
                self._idle_start = 0
                self._idle_ready = True
                return
            elif self._refused(wanted, self._idle_asked_at):
                self._unplayable_next()
                return
            elif self.clock() - self._idle_loaded_at < (WARM_RETRY_S if idle.warming else START_TIMEOUT_S):
                return
            elif idle.warming:
                pass  # not ready to play yet: loaded again
            elif self._idle_reloaded:
                self._unplayable_next()
                return
            else:
                self._idle_reloaded = True  # stopped before it was ready (restart?): one more try
        else:
            self._idle_reloaded = False
        self._idle_item = wanted  # set first: a slow (busy) load is still this track
        self.party.queue.pin(wanted.id)  # guests added from now on go after it (fallback tracks: not queued)
        self._idle_ready = False
        self._idle_loaded_at = self.clock()
        self._idle_asked_at = self.wall()
        self._tell_hosts()
        acts = self._acts
        try:
            await self._wait(self._load(self.idle, wanted.track.uri), "next")
        except MopidyLoadError:
            if idle.warming:
                self._forget_idle()
                self._idle_retry_at = self.clock() + WARM_RETRY_S
            else:
                self._unplayable_next()
        if acts != self._acts:
            raise HostActed

    def _unplayable_next(self) -> None:
        item = self._idle_item
        assert item is not None
        log.warning("prepared track unplayable: %s", item.track.uri)
        if self._consume(item):
            self._report_failure(item)
        self._forget_idle()

    async def _usable(self, deck: int) -> bool:
        """False while the deck is known to be unreachable (tried again now and then)."""
        if deck not in self._down:
            return True
        if self.clock() < self._down[deck]:
            return False
        try:
            await self._deck(deck).state()
        except MopidyError:
            await self._revive(deck)
            self._down[deck] = self.clock() + DOWN_RETRY_S
            return False
        del self._down[deck]
        self._deck(deck).fresh = True
        await self._restore_volume(deck)
        return True

    def _mark_down(self, deck: int) -> None:
        if deck not in self._down and self.clock() - self._told.get(deck, float("-inf")) >= TELL_EVERY_S:
            self._told[deck] = self.clock()
            self.party.alert(tr("Platine 1 injoignable : pas de fondu enchaîné ; recherche et playlists passent par l'autre platine")
                             if deck == 0 else tr("Platine {n} injoignable : pas de fondu enchaîné", n=deck + 1))
        self._down[deck] = self.clock() + DOWN_RETRY_S

    async def _wanted_next(self) -> QueueItem | None:
        wanted = await self._wanted()
        return wanted[0] if wanted else None

    def _forget_idle(self) -> None:
        self._idle_item = None
        self._idle_ready = False

    def _level(self, deck: int, item: QueueItem) -> None:
        """Volume levelling: the gain of this track, set before it is heard. Looked up at the last
        moment, so a track measured while it waited on the idle deck is levelled too."""
        on = self.loudness is not None and self.party.normalize
        self.mixer.set_trim(deck, self.loudness.gain(item.track) if on else 1.0)

    # ---- tracks after the next one: downloaded ahead --------------------
    def _prefetch_soon(self, remaining: int | None) -> None:
        """The decks alternate: the track after the prepared one will play on the live deck, the
        one after on the idle deck, and so on. Each deck gets its share in its Mopidy tracklist,
        behind the track it holds: Mopidy-YouTube downloads them ahead, and the levelling
        measures them before their turn. Mopidy is slow while it adds tracks, so this runs on
        its own, and never near a fade."""
        if self._prefetch_task is not None and not self._prefetch_task.done():
            return
        if self.clock() < self._prefetch_at or self._fading_from is not None:
            return
        if remaining is None or remaining < PREFETCH_QUIET_MS or not self._idle_ready or self.party.skip_asked:
            return
        self._prefetch_at = self.clock() + PREFETCH_EVERY_S
        skip = self._idle_item.id if self._idle_item else None
        uris = [i.track.uri for i in self.party.queue.ordered()
                if i.id != skip and i.track.source == "youtube"][:PREFETCH]
        plan = {self.live: uris[0::2], self.idle: uris[1::2]}
        self._prefetch_task = asyncio.get_running_loop().create_task(self._prefetch(plan))

    async def _prefetch(self, plan: dict[int, list[str]]) -> None:
        for deck, uris in plan.items():
            if deck in self._down:
                continue
            try:
                await self._deck(deck).keep_after_current(uris)
            except MopidyError:
                log.info("deck %d: tracks after the current one not loaded ahead", deck + 1, exc_info=True)

    async def _fade(self, seconds: float) -> bool:
        """False when the waiting deck does not answer: its track is played without it."""
        item, new, old = self._idle_item, self.idle, self.live
        assert item is not None
        self._level(new, item)
        try:
            await self._deck(new).resume()
        except MopidyError:
            self._mark_down(new)
            self._forget_idle()
            return False
        self.mixer.reset_level(new)
        self.mixer.crossfade(new, seconds)
        if not self._consume(item):
            log.warning("prepared track left the queue at the last second: %s", item.track.uri)
        self.live, self._fading_from = new, old
        self._forget_idle()
        self.current = item
        self.party.set_now_playing(item)
        self._start_timers()
        self._seen_playing = True
        self._heard = item.id
        return True

    # ---- transitions without a fade ------------------------------------
    async def _advance(self) -> None:
        self._check_fallback_version()
        item = self.party.pop_next()
        if item is None and self._reserve:
            item = self._reserve.pop(0)
        if item is None:
            item = await self._wait(self._next_fallback(), "live")
        if item is None:
            self.current = None
            self.party.set_now_playing(None)
            return
        await self._play(item)

    async def _play(self, item: QueueItem, loaded: int | None = None) -> None:
        """Play item now, with a cut (start, restart, failure, nothing prepared)."""
        try:
            if item.track.source == "spotify":  # saved by an older version
                try:
                    item = replace(item, track=await self.resolver.to_youtube(item.track))
                except ResolveError:
                    self.party.refund_failed(item)
                    self.party.alert(tr("Introuvable sur YouTube, passé : {track}", track=f"{item.track.title} — {item.track.artist}"))
                    self.current = None
                    self.party.set_now_playing(None)
                    return
            self.current = item
            idle = self._idle_item is not None and self._idle_item.id == item.id
            self._asked_at = self._idle_asked_at if idle else self.wall()
            self.party.set_now_playing(item)
            new = self.live
            if idle:  # already on the idle deck: start it over
                self._level(self.idle, item)
                try:
                    await self._deck(self.idle).seek(0)
                    await self._deck(self.idle).resume()
                    new = self.idle
                except MopidyError:
                    self._mark_down(self.idle)
            if new == self.live:
                if self._idle_item is not None:
                    await self._let_go(self.idle)
                    self._forget_idle()
                self._level(new, item)
                await self._wait(self._load(new, item.track.uri), "live")
            if self._fading_from is not None and self._fading_from != new:
                await self._let_go(self._fading_from)
            if new != self.live:
                await self._let_go(self.live)
            self.live, self._fading_from = new, None
            self._forget_idle()
            self.mixer.set_live(new)
            self.mixer.reset_level(new)
            if self.party.paused_at is not None:
                await self._deck(new).pause()  # asked during the load
        except MopidyLoadError:
            if self._deck(self.live).warming:
                await self._later(item)
                return
            log.warning("unplayable %s", item.track.uri)
            self.current = item
            await self._failed("no_start")
            return
        except MopidyError as e:
            log.warning("mopidy unavailable while loading %s", item.track.uri, exc_info=True)
            self.party.set_mopidy_ok(False)
            self._late = item.id if isinstance(e, MopidyBusy) else None
            tries = self._count_try(item)
            if tries >= LOAD_TRIES:
                self.current = item
                await self._failed("no_start")
                return
            self.current = None
            self.party.set_now_playing(item)
            if tries == 2 and await self._wait(self._usable(self.idle), "live"):
                self._hand_over()
            elif tries > 2:
                self._retry_at = self.clock() + LOAD_RETRY_S
            return
        self._start_timers()

    async def _stop_all(self) -> None:
        await self._deck(self.live).stop()
        await self._let_go(self.idle)
        self._fading_from = None
        self._forget_idle()

    # ---- host controls ------------------------------------------------
    async def ask_skip(self, item_id: str | None = None) -> str | None:
        """A fade at once into the track that is ready. Otherwise the tick does it: when the next
        track has finished loading, if it is, with a cut if not."""
        async with self._lock:
            if not self._may_skip(item_id):
                return None
            if self._idle_ready and self._fading_from is None and self.current is not None and self._away != "live":
                now = self.party.now_playing
                if await self._skip_fade(now):
                    self._acted()
                    return "done"
            if self._away == "next":
                self._skip_late = self.clock() + SKIP_WAIT_S
            elif self.party.skip_asked is None:
                self._skip_late = 0.0
            self._skip_held = False
            return self._ask()

    async def _skip_fade(self, now: QueueItem) -> bool:
        """The laptop keeps its buffer: the current track fades out from where it is heard."""
        self.party.skipping = now.id
        try:
            if self.party.paused_at is not None:  # the fade needs the old track running
                for i in self._sounding():
                    await self._sound(i, "resume")
            if not await self._fade(min(float(self.party.fade_s), SKIP_FADE_MAX_S)):
                return False
            self.party.set_paused(False)
            return True
        except MopidyError:
            return False
        finally:
            self.party.skipping = None

    def _skip_waits(self) -> bool:
        if self.party.paused_at is not None and self._skip_held:
            return True  # paused after the skip: it goes on with the music
        return not self._idle_ready and self._idle_item is not None and self.clock() < self._skip_late

    async def _skip_now(self, now: QueueItem | None) -> None:
        self._fails = 0
        if now and self._idle_ready and self._fading_from is None and self.current is not None and await self._skip_fade(now):
            return
        self.party.set_paused(False)
        self.party.skipping = now.id if now else None
        try:
            if self.on_skip:
                self.on_skip()  # a cut: the laptop drops what it has not played yet
            self.current = None  # first: a deck that does not answer must not bring the track back
            self._retry_at = 0.0
            await self._stop_all()
            await self._advance()
        except MopidyError as e:
            if not isinstance(e, MopidyBusy):
                self.party.set_mopidy_ok(False)
            if self.current is None and now is not None and self.party.now_playing is now:
                self.party.set_now_playing(None)  # the next tick picks a track, not the skipped one again
        finally:
            self.party.skipping = None

    def _can_seek(self) -> bool:
        return self._fading_from is None and self._away != "live"  # two tracks sound during a fade

    async def _seek_live(self, position_ms: int) -> None:
        await self._deck(self.live).seek(position_ms)

    def _answering(self) -> list[int]:
        """A deck that loads a track answers nothing else: _play pauses it afterwards if need be."""
        return [i for i in self._sounding() if i != self.live or self._away != "live"]

    async def _pause_decks(self) -> None:
        for i in self._answering():
            await self._sound(i, "pause")
        self._skip_held = True

    async def _resume_decks(self) -> None:
        for i in self._answering():
            await self._sound(i, "resume")

    async def get_volume(self) -> int:
        if self._volume is None:  # then only changed from here: the host page never waits for a deck
            self._volume = await self._deck(self.live).get_volume()
        return self._volume

    async def set_volume(self, level: int) -> bool:
        """A deck busy loading gets it afterwards (see _restore_volume). False when that is the live one."""
        self._volume = level
        busy = {"live": self.live, "next": self.idle}.get(self._away)
        decks = [i for i in (self.live, self.idle) if i not in self._down]
        for i in (self.live, self.idle):
            self._deck(i).fresh = True
        await asyncio.gather(*(self._restore_volume(i) for i in decks if i != busy))
        return not self._deck(self.live).fresh
