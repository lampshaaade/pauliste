"""Feeds Mopidy one track at a time and keeps the music going.

Mopidy holds the current track and the next ones, so that it downloads them
ahead and moves on without a gap. They stay in our queue until they are really
heard: the plan follows the queue, and the player notices when Mopidy has moved
on. Each tick reads Mopidy's state and decides: keep going, move on,
or treat the track as failed (refund, skip). When a laptop plays the sound,
nothing starts and the track is paused while no laptop is listening.
"""

from __future__ import annotations

import asyncio
import logging
import random
import secrets
import time
from dataclasses import replace
from typing import Callable

from .gerbeur import TRACK_PREFIX
from .i18n import tr
from .models import QueueItem, Track
from .mopidy import MopidyError, MopidyLoadError
from .party import Party, _duplicate
from .refusals import FINAL, REASONS, Refusals
from .resolve import ResolveError, Resolver

log = logging.getLogger(__name__)

# A YouTube start: page, anti-bot check, a wait YouTube imposes before each download (~6 s),
# first bytes. 15 s is common, so 8 s skipped good tracks.
START_TIMEOUT_S = 30
SEEK_END_MARGIN_MS = 2000  # a seek lands at least this far from the end
STALL_TIMEOUT_S = 10
END_TOLERANCE_MS = 5000
AHEAD = 2  # tracks given to Mopidy after the current one
LOCK_MS = 15000  # near the end Mopidy may already be loading the next track: leave it alone
PLAN_RETRY_S = 30
REASON_MAX_AGE_S = 600  # an older refusal does not explain a failure now
FALLBACK_TRIES = 5  # Spotify tracks looked up on YouTube per tick before giving the lock back


class Player:
    decks = False  # one Mopidy: no crossfade
    loading = False  # the track playing is still being loaded (two decks only)

    def next_status(self) -> dict | None:
        """The next track and whether it is loaded (two decks only)."""
        return None
    def __init__(
        self,
        party: Party,
        mopidy,
        resolver: Resolver,
        fallback_uris: list[str],
        clock: Callable[[], float] = time.monotonic,
        rng: random.Random | None = None,
        listening: Callable[[], bool] | None = None,
        on_skip: Callable[[], None] | None = None,
        refusals: Refusals | None = None,
        wall: Callable[[], float] = time.time,
    ):
        self.party = party
        self.mopidy = mopidy
        self.library = mopidy  # where fallback tracks are looked up (any reachable deck with two)
        self.resolver = resolver
        self.site = None  # a Gerbeur site, when one is configured
        self.fallback_uris = list(fallback_uris)
        self.clock = clock
        self.rng = rng or random.Random()
        self.listening = listening  # None: Mopidy plays on its own sound card
        self.on_skip = on_skip
        self.refusals = refusals or Refusals(None)
        self.wall = wall  # the clock of the refusals, written by another container
        self._asked_at = 0.0  # when Mopidy was asked to play the current track
        self._absent_since: float | None = None  # laptop gone during the current track
        self.current: QueueItem | None = None
        self._started_at = 0.0
        self._last_pos = 0
        self._last_change = 0.0
        self._seen_playing = False
        self._fallback: list[tuple[str, str]] = []  # (track uri, playlist uri)
        self._fallback_version = -1
        self._fallback_read: set[str] = set()  # playlists whose tracks are, or were, in _fallback
        self._reserve: list[QueueItem] = []  # fallback tracks chosen for the plan, not heard yet
        self._tlid: int | None = None  # current track in Mopidy's tracklist
        self._plan: list[tuple[int, QueueItem]] = []  # next ones, in Mopidy's tracklist
        self._planned: dict[int, QueueItem] = {}  # every track planned since the current one started
        self._unloadable: set[str] = set()  # item ids Mopidy refused to load ahead
        self._plan_retry_at = 0.0
        self._reserve_retry_at = 0.0
        self._turn = asyncio.Lock()  # one tick at a time
        self._lock = asyncio.Lock()  # held to change anything: tick and host actions never interleave
        self._volume_due: int | None = None  # asked while Mopidy did not answer
        self._wake = asyncio.Event()  # something to do before the next tick is due

    # ---- main loop ----------------------------------------------------
    async def run(self, interval: float = 1.0) -> None:
        while True:
            try:
                await self.tick()
            except Exception:  # never let the loop die
                log.exception("player tick failed")
            try:
                await asyncio.wait_for(self._wake.wait(), interval)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def tick(self) -> None:
        async with self._turn, self._lock:
            await self._turn_once()
            self.party.set_auto_next(self._reserve[0] if self._reserve else None)

    async def _turn_once(self) -> None:
        if not await self._skip_if_asked():
            await self._tick()

    async def _tick(self) -> None:
        try:
            state = await self.mopidy.state()
        except MopidyError:
            self.party.set_mopidy_ok(False)
            return
        self.party.set_mopidy_ok(True)
        await self._set_volume_due()
        try:
            await self._decide(state)
        except MopidyError:
            log.warning("mopidy error during tick", exc_info=True)
            self.party.set_mopidy_ok(False)

    async def _decide(self, state: str) -> None:
        if self.party.closed:
            if self.current or self.party.now_playing:
                await self.mopidy.stop()
                heard = self.current is not None and self._seen_playing
                self.current = None
                self.party.end_play(heard)
            return
        if self.party.paused_at is not None:
            return  # paused by the host: nothing moves, nothing is a stall
        if self.listening and not self.listening():
            if self.current and self._absent_since is None:
                self._absent_since = self.clock()
            if state == "playing":
                await self.mopidy.pause()
            return
        if self.current is None:
            if self.party.now_playing:  # restarted mid-track
                await self._play(self.party.now_playing)
            else:
                await self._advance()
            return

        if self._absent_since is not None and await self._laptop_back(state):
            return

        if state == "playing":
            tlid = await self.mopidy.current_tlid()
            if tlid != self._tlid and tlid in self._planned:
                await self._moved_on(tlid)
                return

        pos = await self.mopidy.position_ms()
        now = self.clock()
        if state == "playing":
            if not self._seen_playing:
                self._last_change = now  # the start wait counts from here, not from the load
            self._seen_playing = True
            self.party.align_elapsed(pos / 1000)
            if pos != self._last_pos:
                self._last_pos = pos
                self._last_change = now
            elif now - self._last_change >= (STALL_TIMEOUT_S if self._last_pos else START_TIMEOUT_S):  # still at 0: starting
                duration = self.current.track.duration_ms
                if duration is not None and pos >= duration - END_TOLERANCE_MS:
                    await self._advance()  # finished: it is the next one that does not come
                else:
                    await self._failed("stalled")
                return
            await self._plan_ahead(pos)
            return

        if not self._seen_playing:
            if now - self._started_at >= START_TIMEOUT_S or (state == "stopped" and self._refused(self.current, self._asked_at)):
                await self._failed("no_start")
            return

        duration = self.current.track.duration_ms
        reached = max(self._last_pos, pos)
        if duration is None or reached >= duration - END_TOLERANCE_MS:
            await self._advance()
        elif await self.mopidy.current_uri() != self.current.track.uri:
            # Mopidy restarted and lost its tracklist: play the track again.
            await self._play(self.current)
        else:
            await self._failed("interrupted")

    async def _laptop_back(self, state: str) -> bool:
        """True when this tick is done."""
        if state == "paused":
            await self.mopidy.resume()
        now = self.clock()
        self.party.shift_now_playing(now - self._absent_since)
        self._absent_since = None
        self._started_at = self._last_change = now
        if state == "stopped" and not self._seen_playing:
            await self._play(self.current)  # lost before it was heard
            return True
        return state == "paused"

    # ---- next tracks, loaded ahead --------------------------------------
    async def _plan_ahead(self, pos: int) -> None:
        duration = self.current.track.duration_ms
        if self._plan and (duration is None or pos > duration - LOCK_MS):
            return
        if self.clock() < self._plan_retry_at:
            return
        try:
            await self._sync(await self._wanted())
        except MopidyError:
            log.warning("could not load the next tracks ahead", exc_info=True)
            self._plan_retry_at = self.clock() + PLAN_RETRY_S

    async def _wanted(self) -> list[QueueItem]:
        wanted = []
        for item in self.party.queue.ordered()[:AHEAD]:
            if item.track.source == "spotify" or item.id in self._unloadable:
                return wanted  # _play handles it when its turn comes
            wanted.append(item)
        self._check_fallback_version()
        self._reserve = [i for i in self._reserve if not self._asked_by_guest(i)]
        if len(wanted) + len(self._reserve) < AHEAD and self.clock() >= self._reserve_retry_at:
            item = await self._next_fallback()  # one per tick at most, unless a guest asked for the same
            for _ in range(FALLBACK_TRIES):
                if item is None or not self._asked_by_guest(item):
                    break
                item = await self._next_fallback()
            if item and not self._asked_by_guest(item):
                self._reserve.append(item)
            else:
                self._reserve_retry_at = self.clock() + PLAN_RETRY_S
        return (wanted + self._reserve)[:AHEAD]

    def _asked_by_guest(self, item: QueueItem) -> bool:
        """The same song is playing or waiting for a guest: the playlist must not play it right after."""
        tracks = [i.track for i in self.party.queue.ordered()]
        now = self.party.now_playing
        if now is not None and now.guest_id is not None:
            tracks.append(now.track)
        return any(_duplicate(item.track, t) for t in tracks)

    async def _sync(self, wanted: list[QueueItem]) -> None:
        """Make Mopidy's list match, touching only what changed."""
        same = 0
        while same < min(len(wanted), len(self._plan)) and wanted[same].id == self._plan[same][1].id:
            same += 1
        stale, self._plan = [tlid for tlid, _ in self._plan[same:]], self._plan[:same]
        await self.mopidy.dequeue(stale)
        for item in wanted[same:]:
            tlid = await self.mopidy.enqueue(item.track.uri)
            if tlid is None:
                if item in self._reserve:
                    self._reserve.remove(item)
                self._unloadable.add(item.id)
                return
            self._plan.append((tlid, item))
            self._planned[tlid] = item

    async def _moved_on(self, tlid: int) -> None:
        """Mopidy has started this track by itself, right after the previous one."""
        if not self._seen_playing:  # it could not play the one we asked for
            self._report_failure(self.current)
        item, old = self._planned[tlid], [self._tlid]
        while self._plan and any(t == tlid for t, _ in self._plan):
            t, planned = self._plan.pop(0)
            if t == tlid:
                break
            old.append(t)  # Mopidy jumped over it
            if self._consume(planned):
                self._report_failure(planned)
        self._tlid = tlid
        self._planned = dict(self._plan)
        if not self._consume(item):  # removed by the host at the last second
            self.current = None
            self.party.set_now_playing(None)
            await self._advance()
            return
        pos = await self._position_or_zero()
        self.current = item
        self.party.set_now_playing(item)
        self.party.shift_now_playing(-pos / 1000)
        self._start_timers()
        self._last_pos = pos
        self._seen_playing = True
        await self.mopidy.dequeue([t for t in old if t is not None])

    async def _position_or_zero(self) -> int:
        try:
            return await self.mopidy.position_ms()
        except MopidyError:
            return 0

    def _consume(self, item: QueueItem) -> bool:
        """The track is being played. False if it is no longer in the queue."""
        if item in self._reserve:
            self._reserve.remove(item)
        return item.guest_id is None or self.party.take(item.id) is not None

    # ---- transitions --------------------------------------------------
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
        await self._play(item, loaded=next((t for t, planned in self._plan if planned.id == item.id), None))

    async def _play(self, item: QueueItem, loaded: int | None = None) -> None:
        """Play item. On a Mopidy outage the item stays as now_playing and the
        next tick replays it (nothing is lost, nothing is refunded)."""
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
            self._asked_at = self.wall()
            self.party.set_now_playing(item)
            plan, self._plan, self._planned, self._tlid = self._plan, [], {}, None
            if loaded is not None and await self.mopidy.play_tlid(loaded):
                self._tlid = loaded
                before = [t for t, _ in plan].index(loaded)
                self._plan = plan[before + 1:]
                self._planned = dict(self._plan)
            else:
                self._tlid = await self.mopidy.load_and_play(item.track.uri)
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
        self._start_timers()  # once Mopidy has the stream (yt-dlp can take seconds)

    def _start_timers(self) -> None:
        now = self.clock()
        self._started_at = now
        self._last_change = now
        self._last_pos = 0
        self._seen_playing = False
        self._absent_since = None

    async def _failed(self, reason: str) -> None:
        item = self.current
        assert item is not None
        log.warning("track failed (%s): %s", reason, item.track.uri)
        self._report_failure(item)
        # Forget it first: if _advance fails, the next tick must not refund it again.
        self.current = None
        self.party.set_now_playing(None)
        await self._advance()

    def _refused(self, item: QueueItem, since: float) -> bool:
        """YouTube refused it for good since then: no use waiting. Only asked once Mopidy says it
        does not play; a refusal of an earlier attempt does not count."""
        return self.refusals.reason(item.track, since) in FINAL

    def _report_failure(self, item: QueueItem) -> None:
        why = self.refusals.reason(item.track, self.wall() - REASON_MAX_AGE_S)
        self.party.refund_failed(item, why)
        self.party.drop_play(item.id)
        self.party.alert(
            tr("Titre illisible ({why}), passé : {track}", why=tr(REASONS[why]), track=f"{item.track.title} — {item.track.artist}")
            if why else tr("Titre illisible, passé : {track}", track=f"{item.track.title} — {item.track.artist}"))

    def _fallback_sources(self) -> list[str]:
        """The host's playlists (host page) win over the FALLBACK_URIS setting."""
        return [f["uri"] for f in self.party.fallback] or self.fallback_uris

    def source_of(self, playlist: str):
        """Who knows this playlist: the Gerbeur site, or Mopidy."""
        return self.site if self.site is not None and self.site.owns(playlist) else self.library

    def _check_fallback_version(self) -> None:
        if self._fallback_version != self.party.fallback_version:
            self._fallback_version = self.party.fallback_version
            # Reading a playlist can take many seconds: keep what comes from those still chosen.
            sources = set(self._fallback_sources())
            self._fallback = [(u, p) for u, p in self._fallback if p in sources]
            self._fallback_read &= sources
            self._reserve = [i for i in self._reserve if i.playlist_uri in sources]
            self._reserve_retry_at = 0.0

    async def _next_fallback(self) -> QueueItem | None:
        self._check_fallback_version()
        misses = 0
        new = [s for s in self._fallback_sources() if s not in self._fallback_read]
        if self._fallback and new:
            await self._load_fallback(new)
        for _ in range(2):  # refill once if exhausted
            images = {f["uri"]: f.get("image") for f in self.party.fallback}
            names = {f["uri"]: f.get("name") for f in self.party.fallback}
            while self._fallback:
                uri, playlist = self._fallback.pop(0)
                track = await self._lookup_fallback(uri)
                if track:
                    if not track.image and images.get(playlist):
                        track = replace(track, image=images[playlist])  # the playlist's cover
                    if track.source in ("spotify", "web"):
                        try:
                            track = await self.resolver.to_youtube(track)
                        except ResolveError:
                            misses += 1
                            if misses >= FALLBACK_TRIES:
                                return None  # the rest of the list waits for the next tick
                            continue
                    if playlist not in self._fallback_sources():
                        continue  # removed by the host during the search
                    return QueueItem(secrets.token_hex(4), track, None, self.party.clock(), names.get(playlist), playlist)
            await self._load_fallback(self._fallback_sources())
            if not self._fallback:
                return None
        return None

    async def _lookup_fallback(self, uri: str) -> Track | None:
        track = None if uri.startswith(TRACK_PREFIX) else await self.library.lookup(uri)
        if self.site is None:
            return track
        return self.site.dress(track) if track else self.site.named(uri)

    async def _load_fallback(self, sources: list[str]) -> None:
        """Adds the tracks of these playlists to those not played yet."""
        uris = list(self._fallback)
        for source in sources:
            self._fallback_read.add(source)
            try:
                uris.extend((u, source) for u in await self.source_of(source).expand(source))
            except MopidyError:
                log.warning("fallback %s unavailable", source)
        self.rng.shuffle(uris)
        self._fallback = uris

    # ---- host controls ------------------------------------------------
    def _may_skip(self, item_id: str | None) -> bool:
        now = self.party.now_playing
        if self.party.closed:
            return False
        if item_id is not None and (now is None or now.id != item_id):
            return False  # already over
        return now is not None or not self.listening or self.listening()  # else nothing to skip, and nobody to hear the next one

    async def ask_skip(self, item_id: str | None = None) -> str | None:
        """Move on. With item_id, only if that track is still the one playing: the
        laptop plays a few seconds late, so the host may be hearing the previous one.
        Never waits for a track to load: "done", "asked" (the next tick does it) or None (refused)."""
        if not self._may_skip(item_id):
            return None
        return self._ask()

    def _ask(self) -> str:
        now = self.party.now_playing
        self.party.set_skip_asked(now.id if now else "")
        self._wake.set()
        return "asked"

    async def skip(self, item_id: str | None = None) -> bool:
        """Same, and waits until it is done."""
        how = await self.ask_skip(item_id)
        if how == "asked":
            await self.tick()
        return how is not None

    async def _skip_if_asked(self) -> bool:
        """True when this tick was spent on a skip."""
        asked, now = self.party.skip_asked, self.party.now_playing
        if asked is None:
            return False
        if self.party.closed or asked != (now.id if now else ""):
            self.party.set_skip_asked(None)  # over by itself meanwhile
            return False
        if self._skip_waits():
            return False
        try:
            await self._skip_now(now)
        finally:
            if self.party.skip_asked == asked:
                self.party.set_skip_asked(None)
        return True

    def _skip_waits(self) -> bool:
        return False

    async def _skip_now(self, now: QueueItem | None) -> None:
        self.party.set_paused(False)  # a skip plays the next track
        self.party.skipping = now.id if now else None
        try:
            if self.on_skip:  # silence now: loading the next track can take seconds
                await self.mopidy.stop()
                self.on_skip()
            await self._advance()
        except MopidyError:
            self.party.set_mopidy_ok(False)
        finally:
            self.party.skipping = None

    async def seek(self, item_id: str, position_ms: int) -> bool:
        """Host moves within the track playing. False if it is no longer the one playing."""
        async with self._lock:
            now = self.party.now_playing
            if now is None or now.id != item_id or self.current is None or not self._can_seek():
                return False
            end = now.track.duration_ms
            position_ms = max(0, min(int(position_ms), end - SEEK_END_MARGIN_MS if end else int(position_ms)))
            try:
                await self._seek_live(position_ms)
            except MopidyError:
                self.party.set_mopidy_ok(False)
                return False
            if self.on_skip:
                self.on_skip()  # the laptop drops what it holds: the new place is heard at once
            self._acted()
            self.party.set_elapsed(position_ms / 1000)
            self._last_pos, self._last_change = position_ms, self.clock()
            return True

    def _acted(self) -> None:
        """The host has just changed something, perhaps while a tick was waiting for Mopidy."""

    def _can_seek(self) -> bool:
        return True

    async def _seek_live(self, position_ms: int) -> None:
        await self.mopidy.seek(position_ms)

    async def pause(self) -> bool:
        """Host pause. False when nothing is playing."""
        async with self._lock:
            if self.party.closed or self.party.now_playing is None or self.party.paused_at is not None:
                return False
            try:
                await self._pause_decks()
            except MopidyError:
                self.party.set_mopidy_ok(False)
                return False
            self._acted()
            self.party.set_paused(True)
            return True

    async def resume(self) -> bool:
        async with self._lock:
            if self.party.paused_at is None:
                return False
            try:
                await self._resume_decks()
            except MopidyError:
                self.party.set_mopidy_ok(False)
                return False
            self._acted()
            self.party.set_paused(False)
            self._last_change = self.clock()  # the stall check starts again from now
            if not self._seen_playing:
                self._started_at = self._last_change  # and so does the wait for its start
            return True

    async def _pause_decks(self) -> None:
        await self.mopidy.pause()

    async def _resume_decks(self) -> None:
        await self.mopidy.resume()

    async def set_volume(self, level: int) -> bool:
        """False when it will only be done later: the deck is busy."""
        self._volume_due = level
        await self._set_volume_due()
        return self._volume_due is None

    async def _set_volume_due(self) -> None:
        level = self._volume_due
        if level is None:
            return
        try:
            await self.mopidy.set_volume(level)
        except MopidyError:
            return
        if level == self._volume_due:  # else changed meanwhile
            self._volume_due = None

    async def get_volume(self) -> int:
        return await self.mopidy.get_volume()
