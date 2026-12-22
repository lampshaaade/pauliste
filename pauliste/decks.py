"""Two Mopidy "decks" taking turns, for crossfades between tracks.

The live deck plays the current track. When it has less than PREPARE_S left,
the next track (queue head, else a fallback track) is loaded on the idle deck,
then paused at its start. At `fade` seconds from the end (earlier if the end
goes quiet), the idle deck resumes and the mixer fades from one deck to the
other; the old deck is stopped once the fade is over. The queue, the fallback
playlists and the refunds work as in Player, from which this class inherits.

In DJ mode the change is a passage made ahead (dj.py) when there is one: the mixer steps from the live deck
into it, the old deck stops, the new track counts as playing from the middle of the mix, and its deck
starts just in time for the mixer to step onto it at the end of the passage.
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
CUT_MS = 250  # fade 0: switch this close to the end (one tick)
SKIP_FADE_MAX_S = 3.0  # a skip fades like the setting, but never slower than this
DJ_LEAD_S = 0.5  # the new deck starts this far ahead of the passage, more if it proves slow
DJ_START_S = 2.0  # this long before the passage's exact end part
DJ_LOST_S = 5.0  # this long after the passage's end, the new deck is on its own
DJ_SETTLE_S = 0.8  # sound needed from the deck before looking for it in the passage
DOWN_RETRY_S = 30  # an unreachable deck is tried again after this long


class _AnyDeck:
    """Library lookups on deck A, the one with every source (deck B has no Spotify), whichever
    deck is playing; on deck B only while A does not answer."""

    def __init__(self, player: "DeckPlayer"):
        self._player = player

    async def _ask(self, method: str, *args):
        p = self._player
        order = [i for i in (0, 1) if i not in p._down] or [0, 1]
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
                "ready": self._idle_ready, "fading": self._fading_from is not None or self._mix is not None,
                "dj": self.dj.state if self.dj is not None and self.party.dj and self._mix is None else None}

    @property
    def dj_available(self) -> bool:
        return self.dj is not None and self.dj.available

    def __init__(self, party, decks: list, mixer, resolver, fallback_uris, loudness=None, dj=None, **kw):
        super().__init__(party, decks[0], resolver, fallback_uris, **kw)
        self.loudness = loudness  # volume levelling, None = off
        self.dj = dj  # makes DJ transitions, None = never
        self._mix = None  # the passage playing
        self._mix_item: QueueItem | None = None  # its second track, until it counts as playing
        self._mix_deck_at: float | None = None  # when its deck was started
        self._mix_lead = DJ_LEAD_S
        self._mix_volume = 0  # Mopidy's when it began
        self._prefetch_at = 0.0
        self._prefetch_task = None
        self.deck_clients = decks
        self.mixer = mixer
        self.live = 0
        self._fading_from: int | None = None  # deck fading out, stopped when the fade ends
        self._idle_item: QueueItem | None = None  # prepared on the idle deck
        self._idle_ready = False  # paused at its start
        self._idle_loaded_at = 0.0
        self._idle_asked_at = 0.0  # same moment, on the refusals' clock
        self._down: dict[int, float] = {}  # unreachable deck -> when to try it again
        self._idle_reloaded = False  # the prepared track was already loaded a second time
        self.library = _AnyDeck(self)

    @property
    def idle(self) -> int:
        return 1 - self.live

    def _deck(self, i: int):
        return self.deck_clients[i]

    async def run(self, interval: float = 0.25) -> None:
        await super().run(interval)

    # ---- main loop ----------------------------------------------------
    async def _tick(self) -> None:
        try:
            state = await self._deck(self.live).state()
        except MopidyBusy:
            return  # busy (a slow YouTube start): looked at again next tick
        except MopidyError:
            if not await self._usable(self.idle):
                self.party.set_mopidy_ok(False)
                return
            self._end_mix()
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
            self.mixer.hold(True)
            for i in self._sounding():
                if await self._deck(i).state() == "playing":
                    await self._deck(i).pause()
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
                await self._deck(i).resume()
            self.mixer.hold(False)
            now = self.clock()
            self.party.shift_now_playing(now - self._absent_since)
            self._absent_since = None
            self._started_at = self._last_change = now
            if state == "paused" and self._mix is None:
                return

        if self._mix is not None:
            await self._during_mix()
            return

        if self._fading_from is not None and not self.mixer.fading:
            await self._deck(self._fading_from).stop()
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
        self._prefetch_soon(remaining)
        if not ended and await self._start_mix(pos / 1000):
            return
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

    # ---- DJ transitions ---------------------------------------------------
    async def _start_mix(self, pos_s: float) -> bool:
        """Has the passage to the next track made, and steps into it when its time comes."""
        if self.dj is None:
            return False
        item = self._idle_item
        if not self.party.dj or item is None or self._fading_from is not None:
            self.dj.cancel()
            return False
        if not self._idle_ready:
            return False
        passage = self.dj.want(self.current.track, item.track, self.mixer.trim(self.live), self._gain(item))
        if passage is None or not 1.0 <= pos_s - passage.a0 <= passage.head - 1.0:
            return False
        volume = await self.get_volume()
        if not self.mixer.enter(passage.pcm, pos_s - passage.a0):
            log.info("DJ transition: place not found at %.1f s", pos_s)
            return False
        self._mix, self._mix_item, self._mix_deck_at, self._mix_lead = passage, item, None, DJ_LEAD_S
        self._mix_volume = volume
        old, self.live = self.live, self.idle
        await self._deck(old).stop()  # what is left of its track is in the passage
        return True

    async def _during_mix(self) -> None:
        passage, x = self._mix, self.mixer.passage_s
        if x is not None and x > passage.length + DJ_LOST_S:  # the deck never came: the usual checks take over
            self.mixer.set_live(self.live)
            x = None
        if x is None:
            self._end_mix()
            return
        if self.mixer.fading:
            return
        if self._mix_item is not None:
            if x < passage.swap:
                return
            item, self._mix_item = self._mix_item, None
            self._now(item)
        self.party.align_elapsed(passage.b_at(x))
        self._last_change = self.clock()
        deck = self._deck(self.live)
        if self._mix_deck_at is None:
            if x < passage.out - DJ_START_S:
                await self._prepare(None)
                return
            self._level_to(self.live, passage.gain_b)
            self.mixer.reset_level(self.live)
            at = passage.b_at((self.mixer.passage_s or x) + self._mix_lead)
            await deck.seek(int(at * 1000))
            await deck.resume()
            self._mix_deck_at = self.clock()
            return
        if x >= passage.length - 1.0:  # its place was never found: a short fade hides the seam
            log.info("DJ transition: ended with a fade")
            self.mixer.leave_fading(self.live, 0.4)
            return
        if x < passage.out + 0.6 or self.clock() - self._mix_deck_at < DJ_SETTLE_S:
            return
        ahead = self.mixer.leave(self.live)
        if ahead is not None and ahead >= 0:
            self._end_mix()
        elif ahead is not None:
            self._mix_lead += 0.2 - ahead
            self._mix_deck_at = None  # late: started again, further

    def _now(self, item: QueueItem) -> None:
        """This track, prepared on a deck, is now the one playing."""
        if not self._consume(item):
            log.warning("prepared track left the queue at the last second: %s", item.track.uri)
        self._forget_idle()
        self.current = item
        self.party.set_now_playing(item)
        self._start_timers()
        self._seen_playing = True

    def _end_mix(self) -> None:
        self._mix = self._mix_item = self._mix_deck_at = None

    async def _skip_in_mix(self, seconds: float) -> bool:
        """The usual skip fade, from the passage. False when there is nothing ready to fade into."""
        if self._mix_item is not None:  # the old track still counts as playing: on to the new one, from its start
            item, deck = self._mix_item, self.live
        elif self._idle_ready and self._idle_item is not None:
            item, deck = self._idle_item, self.idle
            await self._deck(self.live).stop()
        else:
            return False
        self._level(deck, item)
        self.mixer.reset_level(deck)
        self.mixer.leave_fading(deck, max(0.05, seconds))
        await self._deck(deck).resume()
        self.live = deck
        self._mix_item = None  # what is left of the mix: the fade
        self._now(item)
        return True

    def _sounding(self) -> list[int]:
        if self._mix is not None:
            return [self.live] if self._mix_deck_at is not None or self.mixer.fading else []
        return [self.live] if self._fading_from is None else [self.live, self._fading_from]

    def _time_to_fade(self, remaining: int | None, ended: bool) -> bool:
        if ended:
            return True
        if remaining is None:
            return False
        fade_ms = self.party.fade_s * 1000
        if remaining <= max(fade_ms, CUT_MS):
            return True
        return remaining <= QUIET_WINDOW_MS and self.mixer.quiet(self.live)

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
        except MopidyBusy:
            pass  # still loading: looked at again next tick
        except MopidyError:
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
            self._down[deck] = self.clock() + DOWN_RETRY_S
            return False
        del self._down[deck]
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
        self._level_to(deck, self._gain(item))

    def _gain(self, item: QueueItem) -> float:
        on = self.loudness is not None and self.party.normalize
        return self.loudness.gain(item.track) if on else 1.0

    def _level_to(self, deck: int, gain: float) -> None:
        self.mixer.set_trim(deck, gain)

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

    async def _fade(self, seconds: float) -> None:
        item, new, old = self._idle_item, self.idle, self.live
        assert item is not None
        self._level(new, item)
        await self._deck(new).resume()
        self.mixer.reset_level(new)
        self.mixer.crossfade(new, seconds)
        self.live, self._fading_from = new, old
        self._now(item)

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
        self._end_mix()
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
            if self._idle_item is not None and self._idle_item.id == item.id:
                new = self.idle  # already on the idle deck: start it over
                self._level(new, item)
                await self._deck(new).seek(0)
                await self._deck(new).resume()
            else:
                new = self.live
                if self._idle_item is not None:
                    await self._deck(self.idle).stop()
                self._level(new, item)
                await self._deck(new).load_and_play(item.track.uri)
            if self._fading_from is not None and self._fading_from != new:
                await self._deck(self._fading_from).stop()
            if new != self.live:
                await self._deck(self.live).stop()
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
        for i in (0, 1):
            await self._deck(i).stop()
        self._fading_from = None
        self._end_mix()
        self.mixer.set_live(self.live)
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
                self.mixer.hold(False)
                self.party.set_paused(False)
            self.party.skipping = now.id if now else None
            try:
                seconds = min(float(self.party.fade_s), SKIP_FADE_MAX_S)
                if self._mix is not None and not self.mixer.fading and await self._skip_in_mix(seconds):
                    pass
                elif self._mix is None and self._fading_from is None and self._idle_ready and self.current is not None:
                    # the laptop keeps its buffer: the current track fades out from where it is heard
                    await self._fade(seconds)
                else:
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
        return self._fading_from is None and self._mix is None  # two tracks sound during a fade

    async def _seek_live(self, position_ms: int) -> None:
        await self._deck(self.live).seek(position_ms)

    async def _pause_decks(self) -> None:
        self.mixer.hold(True)
        for i in self._sounding():
            await self._deck(i).pause()

    async def _resume_decks(self) -> None:
        for i in self._sounding():
            await self._deck(i).resume()
        self.mixer.hold(False)

    async def set_volume(self, level: int) -> None:
        if self._mix is not None and self._mix_volume:
            self.mixer.scale((max(0, min(100, level)) / self._mix_volume) ** 3)  # Mopidy's own curve
        for deck in self.deck_clients:
            await deck.set_volume(level)
