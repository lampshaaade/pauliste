"""The party: guests, tokens, the fair queue, and what every screen shows."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from dataclasses import dataclass
from typing import Callable

from .art import art_url
from .fairqueue import FairQueue
from .history import History
from .i18n import tr
from .links import parse_link
from .match import same_song
from .models import Guest, QueueItem, Track
from .mopidy import MopidyError
from .refusals import REASONS
from .resolve import ResolveError, Resolver
from .store import Store
from .tokens import TokenBook

MAX_NAME = 24
MAX_ALERTS = 20
MAX_FAILED = 3  # unplayable tracks kept per guest, until they dismiss them
PUBLIC_QUEUE_LEN = 20
AUTO = "Auto"  # shown in place of the guest for a backup playlist track
MAX_MINUTES_DEFAULT = 10  # longer tracks (mixes, a whole album in one video) wait for the host


@dataclass
class AddResult:
    ok: bool
    item: QueueItem | None
    error: str | None
    balance: int
    seconds_to_next: int | None
    approval: bool = False  # too long: waits for the host

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "item": self.item.to_dict() if self.item else None,
            "error": self.error,
            "balance": self.balance,
            "seconds_to_next": self.seconds_to_next,
            "approval": self.approval,
        }


# TV screen themes: id -> name shown to the host. Each has pauliste/static/themes/<id>.js
FADE_DEFAULT_S = 6.0
FADE_MAX_S = 12.0

THEMES = {"neon": "Néon", "retro": "Rétro 2000", "vinyl": "Vinyle", "synthwave": "Synthwave", "minimal": "Minimal",
          "pauliste": "Pauliste"}

VISUAL_STYLES = {"auto": "En alternance", "cuts": "Coupes", "kaleido": "Kaléidoscope", "leds": "Mur de LED"}


def _duplicate(a: Track, b: Track) -> bool:
    return bool({a.uri, a.origin} & {b.uri, b.origin} - {None}) or same_song(a, b)


class Party:
    def __init__(
        self,
        tokens: TokenBook,
        queue: FairQueue,
        resolver: Resolver,
        store: Store,
        clock: Callable[[], float] = time.time,
        history: History | None = None,
        save_delay: float = 0.0,
    ):
        self.tokens = tokens
        self.queue = queue
        self.resolver = resolver
        self.store = store
        self.clock = clock
        self.history = history or History()  # in memory unless given a file
        self.history_version = 0  # tells the pages to read it again
        self.skipping: str | None = None  # item the host is skipping right now
        self.skip_asked: str | None = None  # item to skip as soon as possible ("" = nothing was playing)
        self.guests: dict[str, Guest] = {}  # guest id -> Guest
        self._devices: dict[str, str] = {}  # device token -> guest id
        self.removals = 0  # guests removed: tells their pages to ask who they are again
        self.now_playing: QueueItem | None = None
        self.auto_next: QueueItem | None = None  # backup track the player will play if nobody adds one
        self.alerts: list[str] = []
        self.mopidy_ok = True
        self.player_connected: bool | None = None  # laptop playing the sound; None = Mopidy's own sound card
        self.closed = False
        self.theme = "neon"
        self.visualizer = False  # the TV shows the clips, transformed, instead of its theme
        self.visual_copies = False  # only on the other screens: the main one keeps its theme
        self.copies_watching = 0  # how many of them show it now
        self.visual_style = "auto"
        self.scenes = False  # films of our own for tracks without a clip (see scenes.py)
        self.clips: dict[str, str] = {}  # track URI -> its clip, ready to show (see clips.py)
        self.now_playing_since: float | None = None
        self.paused_at: float | None = None  # paused by the host
        self.fallback: list[dict] = []  # [{"uri", "name", "count", "image"}], chosen by the host
        self.fallback_version = 0
        self.fade_s = FADE_DEFAULT_S  # crossfade between tracks, with two decks
        self.max_minutes = MAX_MINUTES_DEFAULT  # 0 = no limit
        self.approvals: list[QueueItem] = []  # too long: paid for, waiting for the host
        self.failed: list[tuple[QueueItem, str | None]] = []  # could not be played, and why: for their guests
        self.radio = False  # web radio: anyone with its link keeps the music playing
        self.tight = False  # skip silent starts, fade before the end dies away (two decks)
        self.normalize = True  # same loudness from one track to the next (two decks)
        self.save_delay = save_delay  # snapshots grouped: at most one write per save_delay
        self._save_timer: asyncio.TimerHandle | None = None
        self._subscribers: set[asyncio.Queue] = set()
        self._watchers: set[asyncio.Event] = set()  # host pages: they also follow the player
        self._lock = asyncio.Lock()

    # ---- guests -------------------------------------------------------
    def join(self, device_id: str, name: str) -> Guest:
        name = (name or "").encode("utf-8", "ignore").decode().strip()
        if not 1 <= len(name) <= MAX_NAME:
            raise ValueError(tr("Le pseudo doit faire entre 1 et {max} caractères", max=MAX_NAME))
        gid = self._devices.get(device_id)
        if gid:
            self.guests[gid].name = name
        else:
            gid = secrets.token_hex(4)
            self._devices[device_id] = gid
            self.guests[gid] = Guest(gid, name)
            self.tokens.balance(gid)  # open the account now
        self._changed()
        return self.guests[gid]

    def guest(self, device_id: str) -> Guest | None:
        gid = self._devices.get(device_id)
        return self.guests.get(gid) if gid else None

    def _result(self, gid: str | None, ok: bool, item: QueueItem | None, error: str | None) -> AddResult:
        if gid is None:
            return AddResult(ok, item, error, 0, None)
        return AddResult(ok, item, error, self.tokens.balance(gid), self.tokens.seconds_to_next(gid))

    def _precheck(self, device_id: str) -> AddResult | str:
        """Guest id if they may add a track, else the refusal."""
        guest = self.guest(device_id)
        if guest is None:
            return self._result(None, False, None, "no_guest")
        if guest.banned:
            return self._result(guest.id, False, None, "banned")
        if self.tokens.balance(guest.id) <= 0:
            return self._result(guest.id, False, None, "no_tokens")
        return guest.id

    async def add(self, device_id: str, text: str) -> AddResult:
        gid = self._precheck(device_id)
        if isinstance(gid, AddResult):
            return gid
        sub = self.resolver.subsonic.url if self.resolver.subsonic else None
        navi = self.resolver.navidrome.url if self.resolver.navidrome else None
        ref = parse_link(text, subsonic_url=sub, navidrome_url=navi)
        if ref is None:
            return self._result(gid, False, None, "no_link")
        if ref.kind == "unknown":
            return self._result(gid, False, None, "unknown_link")
        return await self._add_resolved(gid, self.resolver.resolve(ref))

    async def add_uri(self, device_id: str, uri: str) -> AddResult:
        """Add a track picked from in-page search."""
        gid = self._precheck(device_id)
        if isinstance(gid, AddResult):
            return gid
        return await self._add_resolved(gid, self.resolver.resolve_uri(uri))

    async def _add_resolved(self, gid: str, resolving) -> AddResult:
        try:
            track = await resolving
        except ResolveError as e:
            return self._result(gid, False, None, e.code)
        except MopidyError:  # player restarting: no token spent, try again
            return self._result(gid, False, None, "unavailable")
        except Exception:  # network…
            return self._result(gid, False, None, "not_found")
        async with self._lock:
            if gid not in self.guests:  # removed by the host meanwhile
                return self._result(None, False, None, "no_guest")
            pending = [i.track for i in self.queue.ordered()] + [i.track for i in self.approvals]
            if self.now_playing:
                pending.append(self.now_playing.track)
            if any(_duplicate(track, t) for t in pending):
                return self._result(gid, False, None, "duplicate")
            if not self.tokens.spend(gid):
                return self._result(gid, False, None, "no_tokens")
            item = QueueItem(secrets.token_hex(4), track, gid, self.clock())
            long = self.too_long(track)
            if long:
                self.approvals.append(item)
            else:
                self.queue.add(item)
            self._changed()
        result = self._result(gid, True, item, None)
        result.approval = long
        return result

    def too_long(self, track: Track) -> bool:
        """Over the host's limit. An unknown length passes: nothing to judge it by."""
        return bool(self.max_minutes) and (track.duration_ms or 0) > self.max_minutes * 60_000

    def cancel(self, device_id: str, item_id: str) -> str | None:
        """A guest takes back one of their tracks, and its token. None if done, else why not."""
        guest = self.guest(device_id)
        if guest is None:
            return "no_guest"
        kept = [f for f in self.failed if f[0].id != item_id or f[0].guest_id != guest.id]
        if len(kept) < len(self.failed):  # already refunded: the guest has read it
            self.failed = kept
            self._changed()
            return None
        item = next((i for i in self.queue.ordered() + self.approvals if i.id == item_id), None)
        if item is None or item.guest_id != guest.id:
            return "not_yours"
        if item.id == self.queue.pinned:
            return "too_late"  # already loaded on the other deck: it plays next
        if item in self.approvals:
            self.approvals.remove(item)
        else:
            self.queue.remove(item.id)
        self.tokens.refund(guest.id)
        self._changed()
        return None

    def mine(self, gid: str) -> list[dict]:
        """A guest's tracks still to come, for their page."""
        order = self.queue.ordered()
        out = [
            dict(self._view(it), position=n + 1, next=it.id == self.queue.pinned, approval=False)
            for n, it in enumerate(order) if it.guest_id == gid
        ]
        out += [dict(self._view(it), position=None, next=False, approval=True) for it in self.approvals if it.guest_id == gid]
        out += [dict(self._view(it), position=None, next=False, approval=False, failed=True, reason=tr(REASONS[why]) if why in REASONS else None)
                for it, why in self.failed if it.guest_id == gid]
        return out

    # ---- host ---------------------------------------------------------
    def approve(self, item_id: str, ok: bool) -> bool:
        """The host lets a long track in, or turns it down (token refunded)."""
        item = next((i for i in self.approvals if i.id == item_id), None)
        if item is None:
            return False
        self.approvals.remove(item)
        if ok:
            self.queue.add(item)  # keeps its time of request: its turn, as if it had been queued then
        elif item.guest_id:
            self.tokens.refund(item.guest_id)
        self._changed()
        return True

    def set_max_minutes(self, minutes: float) -> None:
        self.max_minutes = max(0.0, float(minutes))
        self._changed()

    def set_tight(self, on: bool) -> None:
        self.tight = bool(on)
        self._changed()

    def set_normalize(self, on: bool) -> None:
        self.normalize = bool(on)
        self._changed()

    def remove(self, item_id: str, refund: bool = True) -> bool:
        item = self.queue.remove(item_id)
        if item is None:
            return False
        if refund and item.guest_id:
            self.tokens.refund(item.guest_id)
        self._changed()
        return True

    def grant(self, gid: str, n: int) -> None:
        if gid in self.guests:
            self.tokens.grant(gid, n)
            self._changed()

    def ban(self, gid: str, banned: bool) -> None:
        if gid in self.guests:
            self.guests[gid].banned = banned
            self._changed()

    def remove_guest(self, gid: str) -> bool:
        """Forget a guest, with their tokens and waiting tracks. One that plays goes on. Their phone
        may join again, as somebody new: blocking is what keeps someone out."""
        if not self._forget_guest(gid):
            return False
        self._changed()
        return True

    def clear_guests(self) -> int:
        """Forget every guest except the blocked ones, who would otherwise be let in again."""
        gone = [g.id for g in self.guests.values() if not g.banned]
        for gid in gone:
            self._forget_guest(gid)
        if gone:
            self._changed()
        return len(gone)

    def _forget_guest(self, gid: str) -> bool:
        if self.guests.pop(gid, None) is None:
            return False
        self._devices = {d: g for d, g in self._devices.items() if g != gid}
        self.queue.forget(gid)
        self.tokens.forget(gid)
        self.approvals = [i for i in self.approvals if i.guest_id != gid]
        self.failed = [f for f in self.failed if f[0].guest_id != gid]
        self.removals += 1
        return True

    def configure(self, initial: int, refill_minutes: float, cap: int) -> None:
        self.tokens.configure(int(initial), float(refill_minutes) * 60, int(cap))
        self._changed()

    def set_fade(self, seconds: float) -> None:
        self.fade_s = max(0.0, min(FADE_MAX_S, float(seconds)))
        self._changed()

    def set_theme(self, theme: str) -> bool:
        if theme not in THEMES:
            return False
        self.theme = theme
        self._changed()
        return True

    @property
    def visualizer_shown(self) -> bool:
        return self.visualizer and (not self.visual_copies or self.copies_watching > 0)

    def set_visualizer(self, on: bool | None = None, style: str | None = None, copies: bool = False) -> bool:
        if style is not None and style not in VISUAL_STYLES:
            return False
        if on is not None:
            self.visualizer, self.visual_copies = bool(on), bool(on and copies)
        self.visual_style = style or self.visual_style
        self._changed()
        return True

    def set_clips(self, clips: dict[str, str]) -> None:
        if clips != self.clips:
            self.clips = clips
            self._changed()

    def set_radio(self, on: bool) -> None:
        self.radio = on
        self._changed()

    def set_closed(self, closed: bool) -> None:
        self.closed = closed
        self._changed()

    def add_fallback(self, uri: str, name: str, count: int, image: str | None = None) -> None:
        if any(f["uri"] == uri for f in self.fallback):
            return
        self.fallback.append({"uri": uri, "name": name, "count": count, "image": image})
        self.fallback_version += 1
        self._changed()

    def remove_fallback(self, uri: str) -> bool:
        kept = [f for f in self.fallback if f["uri"] != uri]
        if len(kept) == len(self.fallback):
            return False
        self.fallback = kept
        self.fallback_version += 1
        if self.auto_next and self.auto_next.playlist_uri == uri:
            self.auto_next = None  # no longer announced; the player looks for another
        self._changed()
        return True

    # ---- player hooks -------------------------------------------------
    def pop_next(self) -> QueueItem | None:
        item = self.queue.pop_next()
        if item:
            self._changed()
        return item

    def take(self, item_id: str) -> QueueItem | None:
        item = self.queue.take(item_id)
        if item:
            self._changed()
        return item

    def set_now_playing(self, item: QueueItem | None) -> None:
        if item is None:
            self.now_playing_since = None
        elif self.now_playing is None or self.now_playing.id != item.id:
            self.now_playing_since = self.clock()
        if self.now_playing is not None and (item is None or item.id != self.now_playing.id):
            self.history.finish(self.clock())
            if self.now_playing.id == self.skipping:
                self.history.drop(self.skipping, "skipped")
            self.history_version += 1
        if item is not None:
            guest = self.guests.get(item.guest_id) if item.guest_id else None
            self.history.start(item, self.clock(), guest.name if guest else None)
        self.now_playing = item
        if self.skip_asked is not None and self.skip_asked != (item.id if item else ""):
            self.skip_asked = None  # done, or over by itself
        self._changed()

    def set_skip_asked(self, item_id: str | None) -> None:
        if item_id != self.skip_asked:
            self.skip_asked = item_id
            self.poke()  # the guests' pages do not show it

    def end_play(self, heard: bool) -> None:
        """The party closes: the track counts only if it was heard."""
        if self.now_playing is not None and not heard:
            self.history.drop(self.now_playing.id, "unheard")
        self.set_now_playing(None)

    def drop_play(self, item_id: str) -> None:
        """Unplayable: it leaves the history."""
        self.history.drop(item_id, "unplayable")
        self.history_version += 1
        self._changed()

    def like(self, device_id: str, item_id: str, liked: bool) -> bool:
        """Only the track playing and those already played can be liked."""
        guest = self.guest(device_id)
        if guest is None or guest.banned:
            return False
        return self.history.like(guest.id, item_id, liked, self.clock())

    def replace_track(self, item_id: str, track: Track) -> None:
        self.queue.replace_track(item_id, track)
        self._changed()

    def refund_failed(self, item: QueueItem, why: str | None = None) -> None:
        """The track could not be played: token back, and its guest is told (why: a key of REASONS)."""
        if item.guest_id and item.guest_id in self.guests:
            self.tokens.refund(item.guest_id)
            theirs = [f for f in self.failed if f[0].guest_id == item.guest_id]
            if len(theirs) >= MAX_FAILED:
                self.failed.remove(theirs[0])
            self.failed.append((item, why))
            self._changed()

    def alert(self, message: str) -> None:
        self.alerts = (self.alerts + [message])[-MAX_ALERTS:]
        self._changed()

    def set_mopidy_ok(self, ok: bool) -> None:
        if self.mopidy_ok != ok:
            self.mopidy_ok = ok
            self._changed()

    def set_player_connected(self, ok: bool) -> None:
        lost = self.player_connected and not ok
        self.player_connected = ok
        if lost:
            self.alert(tr("Aucun lecteur connecté — musique en pause"))

    def align_elapsed(self, elapsed_s: float, tolerance_s: float = 1.0) -> None:
        """Where the player really is in the track: a slow start (YouTube can take 10 s) must not
        push the screen's timer ahead of the sound. Small differences are left alone."""
        if self.now_playing_since is None:
            return
        if abs((self.clock() - self.now_playing_since) - elapsed_s) > tolerance_s:
            self.now_playing_since = self.clock() - elapsed_s
            self._changed()

    def set_elapsed(self, seconds: float) -> None:
        """The host moved within the track."""
        if self.now_playing_since is not None:
            self.now_playing_since = (self.paused_at if self.paused_at is not None else self.clock()) - seconds
            self._changed()

    def set_paused(self, paused: bool) -> None:
        """Paused by the host. On resume the pause is taken out of the elapsed time."""
        if paused and self.paused_at is None:
            self.paused_at = self.clock()
        elif not paused and self.paused_at is not None:
            if self.now_playing_since is not None:
                self.now_playing_since += self.clock() - self.paused_at
            self.paused_at = None
        else:
            return
        self._changed()

    def shift_now_playing(self, seconds: float) -> None:
        """The track was paused that long: its elapsed time must not count it."""
        if self.now_playing_since is not None:
            self.now_playing_since += seconds
            self._changed()

    def set_auto_next(self, item: QueueItem | None) -> None:
        if (item and item.id) != (self.auto_next and self.auto_next.id):
            self.auto_next = item
            self._changed()

    # ---- views --------------------------------------------------------
    def _auto_view(self) -> list[dict]:
        """The backup track coming next, shown like a queued one. Only when no guest's track is
        waiting: those always go first."""
        item, now = self.auto_next, self.now_playing
        if item is None or self.closed or len(self.queue) or (now and now.id == item.id):
            return []
        return [dict(self._view(item), guest_name=AUTO, auto=True)]

    def _view(self, item: QueueItem) -> dict:
        g = self.guests.get(item.guest_id) if item.guest_id else None
        t = item.track
        return {
            "id": item.id,
            "title": t.title,
            "artist": t.artist,
            "image": art_url(t),
            "source": t.source,
            "duration_ms": t.duration_ms,
            "guest_name": g.name if g else None,
        }

    def public_state(self) -> dict:
        return {
            "now_playing": self._view(self.now_playing) if self.now_playing else None,
            "queue": [self._view(i) for i in self.queue.ordered()[:PUBLIC_QUEUE_LEN]] + self._auto_view(),
            "closed": self.closed,
            "theme": self.theme,
            "visualizer": {"on": self.visualizer, "copies": self.visual_copies, "style": self.visual_style},
            "clip": self.clips.get(self.now_playing.track.uri) if self.now_playing else None,
            "clips": sorted(self.clips.values()),  # the next one is loaded ahead
            "scenes": self.scenes,
            "now_playing_since": self.now_playing_since,
            "paused_at": self.paused_at,
            "server_time": self.clock(),
            "history": self.history_version,
            "radio": self.radio,
            "max_minutes": self.max_minutes,
            "failed": [i.id for i, _ in self.failed],  # same: one could not be played
            "removals": self.removals,
            "approvals": len(self.approvals),  # tells guests' pages that one was decided
        }

    def host_state(self) -> dict:
        state = self.public_state()
        state["queue"] = [dict(self._view(i), guest_id=i.guest_id) for i in self.queue.ordered()] + self._auto_view()
        state["guests"] = [
            {
                "id": g.id,
                "name": g.name,
                "banned": g.banned,
                "balance": self.tokens.balance(g.id),
                "seconds_to_next": self.tokens.seconds_to_next(g.id),
            }
            for g in self.guests.values()
        ]
        state["approvals"] = [dict(self._view(i), guest_id=i.guest_id) for i in self.approvals]
        state["alerts"] = list(self.alerts)
        state["fallback"] = [dict(f) for f in self.fallback]
        state["mopidy_ok"] = self.mopidy_ok
        state["skipping"] = self.skip_asked is not None
        state["themes"] = [{"id": k, "name": tr(v)} for k, v in THEMES.items()]
        state["visual_styles"] = [{"id": k, "name": tr(v)} for k, v in VISUAL_STYLES.items()]
        state["settings"] = {
            "initial": self.tokens.initial,
            "refill_minutes": self.tokens.refill_seconds / 60,
            "cap": self.tokens.cap,
            "fade_s": self.fade_s,
            "max_minutes": self.max_minutes,
            "normalize": self.normalize,
            "tight": self.tight,
        }
        return state

    # ---- events & persistence ----------------------------------------
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=50)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def watch(self) -> asyncio.Event:
        """Set at each change of the party or of the player."""
        event = asyncio.Event()
        self._watchers.add(event)
        return event

    def unwatch(self, event: asyncio.Event) -> None:
        self._watchers.discard(event)

    def poke(self) -> None:
        for event in self._watchers:
            event.set()

    def _changed(self) -> None:
        self._save_soon()
        self.poke()
        if not self._subscribers:
            return
        data = json.dumps(self.public_state(), ensure_ascii=False)  # once for every page listening
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(data)

    def _save_soon(self) -> None:
        """Changes come in bursts (a tick, a fade): one write for the lot, a moment later."""
        if self.save_delay <= 0:
            self.store.save(self.snapshot())
            return
        if self._save_timer is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.store.save(self.snapshot())
            return
        self._save_timer = loop.call_later(self.save_delay, self.flush)

    def flush(self) -> None:
        """Write the snapshot now (also on shutdown)."""
        if self._save_timer is not None:
            self._save_timer.cancel()
            self._save_timer = None
        self.store.save(self.snapshot())

    def snapshot(self) -> dict:
        return {
            "guests": [g.to_dict() for g in self.guests.values()],
            "devices": dict(self._devices),
            "tokens": self.tokens.to_dict(),
            "queue": self.queue.to_dict(),
            "now_playing": self.now_playing.to_dict() if self.now_playing else None,
            "closed": self.closed,
            "paused": self.paused_at is not None,
            "theme": self.theme,
            "visualizer": self.visualizer,
            "visual_copies": self.visual_copies,
            "visual_style": self.visual_style,
            "alerts": list(self.alerts),
            "fallback": [dict(f) for f in self.fallback],
            "fade_s": self.fade_s,
            "max_minutes": self.max_minutes,
            "approvals": [i.to_dict() for i in self.approvals],
            "normalize": self.normalize,
            "tight": self.tight,
            "radio": self.radio,
            "failed": [[i.to_dict(), why] for i, why in self.failed],
        }

    @classmethod
    def restore(
        cls, d: dict, resolver: Resolver, store: Store, clock: Callable[[], float] = time.time,
        history: History | None = None,
    ) -> "Party":
        party = cls(TokenBook.from_dict(d["tokens"], clock), FairQueue.from_dict(d["queue"]), resolver, store, clock, history)
        party.guests = {g["id"]: Guest.from_dict(g) for g in d["guests"]}
        party._devices = dict(d["devices"])
        party.now_playing = QueueItem.from_dict(d["now_playing"]) if d.get("now_playing") else None
        party.closed = d.get("closed", False)
        party.paused_at = party.clock() if d.get("paused") else None
        party.theme = d.get("theme", "neon") if d.get("theme") in THEMES else "neon"
        party.visualizer = bool(d.get("visualizer", False))
        party.visual_copies = bool(d.get("visual_copies", False))
        party.visual_style = d.get("visual_style") if d.get("visual_style") in VISUAL_STYLES else "auto"
        party.alerts = list(d.get("alerts", []))
        party.fallback = [{"image": None, **f} for f in d.get("fallback", [])]
        fade = d.get("fade_s", FADE_DEFAULT_S)
        party.fade_s = max(0.0, min(FADE_MAX_S, float(fade))) if isinstance(fade, (int, float)) else FADE_DEFAULT_S
        limit = d.get("max_minutes", MAX_MINUTES_DEFAULT)
        party.max_minutes = max(0.0, float(limit)) if isinstance(limit, (int, float)) else MAX_MINUTES_DEFAULT
        party.approvals = [QueueItem.from_dict(x) for x in d.get("approvals", [])]
        party.failed = [(QueueItem.from_dict(x), why) for x, why in d.get("failed", [])]
        party.normalize = bool(d.get("normalize", True))
        party.tight = bool(d.get("tight", False))
        party.radio = bool(d.get("radio", False))
        return party
