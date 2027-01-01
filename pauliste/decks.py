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
RESTART_EVERY_S = 300  # a frozen deck is not restarted more often


class _Deck:
    """A deck, and since when it has not answered at all."""

    def __init__(self, client, clock):
        self._client, self._clock = client, clock
        self._since = self._last = None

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
                raise
            self._since = None
            return result
        return call

    @property
    def frozen(self) -> bool:
        return self._since is not None and self._last - self._since >= FROZEN_S


class _AnyDeck:
    """Library lookups on deck A, the one with every source (deck B has no Spotify), whichever
    deck is playing; on deck B only while A does not answer."""

    def __init__(self, player: "DeckPlayer"):
        self._player = player

    async def _ask(self, method: str, *args):
        p = self._player
        order = [i for i in (0, 1) if await p._usable(i)] or [0, 1]  # a deck back since is seen here, even with nothing playing
        for n, i in enumerate(order):
            try:
                return await getattr(p._deck(i), method)(*args)
            except MopidyLoadError:
                raise
            except MopidyError:
                if n == len(order) - 1:
                    raise

    async def lookup(self, uri: str):
        return await self._ask("lookup", uri)

    async def expand(self, uri: str):
        return await self._ask("expand", uri)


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
        self.library = _AnyDeck(self)

    @property
    def idle(self) -> int:
        return 1 - self.live

    def _deck(self, i: int):
        return self._decks[i]

    async def run(self, interval: float = 0.25) -> None:
        await super().run(interval)

    # ---- main loop ----------------------------------------------------
    async def _tick(self) -> None:
        try:
            state = await self._deck(self.live).state()
        except MopidyError as e:
            if isinstance(e, MopidyBusy) and not self._deck(self.live).frozen:
                return  # busy (a slow YouTube start): looked at again next tick
            await self._revive(self.live)
            if not await self._usable(self.idle):
                self.party.set_mopidy_ok(False)
                return
            self._mark_down(self.live)  # the other deck takes over, without fades
            self.live, self._fading_from = self.idle, None
            self._forget_idle()
            self.current = None  # replayed from now_playing on the other deck
            state = "stopped"
        self.party.set_mopidy_ok(True)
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
                heard = self.current is not None and self._seen_playing
                self.current = None
                self.party.end_play(heard)
            return
        if self.party.paused_at is not None:
            return  # paused by the host: nothing moves, nothing is a stall
        if self.listening and not self.listening():
            if self.current and self._absent_since is None:
                self._absent_since = self.clock()
            for i in self._sounding():
                await self._sound(i, "pause")
            if self._idle_item is not None and not self._idle_ready and await self._usable(self.idle):
                try:  # still starting: would play to its end, unheard
                    if await self._deck(self.idle).state() == "playing":
                        await self._deck(self.idle).pause()
                except MopidyError:
                    pass
            return
        if self.current is None:
            if self.party.now_playing:  # restarted mid-track
                await self._play(self.party.now_playing)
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

        pos = await live.position_ms()
        now = self.clock()
        duration = self.current.track.duration_ms
        if state == "playing":
            if not self._seen_playing:
                self._last_change = now  # the start wait counts from here, not from the load
            self._seen_playing = True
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
            if now - self._started_at >= START_TIMEOUT_S or (state == "stopped" and self._refused(self.current, self._asked_at)):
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
            await self._play(self.current)  # Mopidy restarted and lost the track
        else:
            await self._failed("interrupted")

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
        if self.restart is None or not self._deck(i).frozen or now - self._restarted.get(i, float("-inf")) < RESTART_EVERY_S:
            return
        self._restarted[i] = now
        log.warning("deck %d frozen: restarting it", i + 1)
        if await self.restart(i):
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
            await self._deck(self.idle).seek(start)

    # ---- next track, on the idle deck -----------------------------------
    async def _prepare(self, remaining: int | None) -> None:
        if self._fading_from is not None:
            return  # one fade at a time: nothing moves until it is over
        if not await self._usable(self.idle):
            return
        try:
            wanted = await self._wanted_next()  # lookups: not the idle deck's fault if they fail
        except MopidyError:
            log.warning("next track unknown for now", exc_info=True)
            return
        try:
            await self._prepare_on_idle(wanted)
        except MopidyError as e:
            if isinstance(e, MopidyBusy) and not self._deck(self.idle).frozen:
                return  # still loading: looked at again next tick
            await self._revive(self.idle)
            self._mark_down(self.idle)
            self._forget_idle()

    async def _prepare_on_idle(self, wanted: QueueItem | None) -> None:
        idle = self._deck(self.idle)
        if wanted is None:
            if self._idle_item is not None:
                await idle.stop()
                self._forget_idle()
            return
        if self._idle_item is not None and self._idle_item.id == wanted.id:
            state = await idle.state()
            if self._idle_ready:
                if state == "paused":
                    return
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
            elif self.clock() - self._idle_loaded_at < START_TIMEOUT_S:
                return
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
        try:
            await idle.load_and_play(wanted.track.uri)
        except MopidyLoadError:
            self._unplayable_next()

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
        if deck != self.live:
            try:  # started again, it has Mopidy's own volume
                await self._deck(deck).set_volume(await self._deck(self.live).get_volume())
            except MopidyError:
                log.info("deck %d: volume not set", deck + 1)
        return True

    def _mark_down(self, deck: int) -> None:
        if deck not in self._down:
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
        if remaining is None or remaining < PREFETCH_QUIET_MS or not self._idle_ready:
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
        return True

    # ---- transitions without a fade ------------------------------------
    async def _advance(self) -> None:
        self._check_fallback_version()
        item = self.party.pop_next()
        if item is None and self._reserve:
            item = self._reserve.pop(0)
        if item is None:
            item = await self._next_fallback()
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
                self._level(new, item)
                await self._deck(new).load_and_play(item.track.uri)
            if self._fading_from is not None and self._fading_from != new:
                await self._let_go(self._fading_from)
            if new != self.live:
                await self._let_go(self.live)
            self.live, self._fading_from = new, None
            self._forget_idle()
            self.mixer.set_live(new)
            self.mixer.reset_level(new)
        except MopidyLoadError:
            log.warning("unplayable %s", item.track.uri)
            self.current = item
            await self._failed("no_start")
            return
        except MopidyError:
            log.warning("mopidy unavailable while loading %s", item.track.uri, exc_info=True)
            self.current = None
            self.party.set_now_playing(item)
            self.party.set_mopidy_ok(False)
            return
        self._start_timers()

    async def _stop_all(self) -> None:
        await self._deck(self.live).stop()
        await self._let_go(self.idle)
        self._fading_from = None
        self._forget_idle()

    # ---- host controls ------------------------------------------------
    async def skip(self, item_id: str | None = None) -> bool:
        async with self._lock:
            if self.party.closed:
                return False
            now = self.party.now_playing
            if item_id is not None and (now is None or now.id != item_id):
                return False  # already over
            if now is None and self.listening and not self.listening():
                return False
            if self.party.paused_at is not None:
                for i in self._sounding():  # a skip plays the next track: the fade needs the old one running
                    await self._deck(i).resume()
                self.party.set_paused(False)
            self.party.skipping = now.id if now else None
            try:
                # the laptop keeps its buffer: the current track fades out from where it is heard
                if not (self._fading_from is None and self._idle_ready and self.current is not None
                        and await self._fade(min(float(self.party.fade_s), SKIP_FADE_MAX_S))):
                    if self.on_skip:
                        self.on_skip()  # a cut: the laptop drops what it has not played yet
                    await self._stop_all()
                    self.current = None
                    await self._advance()
            except MopidyError as e:
                if not isinstance(e, MopidyBusy):
                    self.party.set_mopidy_ok(False)
                if self.current is None and now is not None and self.party.now_playing is now:
                    self.party.set_now_playing(None)  # the next tick picks a track, not the skipped one again
            finally:
                self.party.skipping = None
            return True

    def _can_seek(self) -> bool:
        return self._fading_from is None  # two tracks sound during a fade

    async def _seek_live(self, position_ms: int) -> None:
        await self._deck(self.live).seek(position_ms)

    async def _pause_decks(self) -> None:
        for i in self._sounding():
            await self._sound(i, "pause")

    async def _resume_decks(self) -> None:
        for i in self._sounding():
            await self._sound(i, "resume")

    async def get_volume(self) -> int:
        return await self._deck(self.live).get_volume()

    async def set_volume(self, level: int) -> None:
        await self._deck(self.live).set_volume(level)
        if self.idle not in self._down:
            try:
                await self._deck(self.idle).set_volume(level)
            except MopidyError:
                self._mark_down(self.idle)
