"""The party: guests, tokens, the fair queue, and what every screen shows."""

from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass
from typing import Callable

from .art import art_url
from .fairqueue import FairQueue
from .history import History
from .links import parse_link
from .match import same_song
from .models import Guest, QueueItem, Track
from .mopidy import MopidyError
from .resolve import ResolveError, Resolver
from .store import Store
from .tokens import TokenBook

MAX_NAME = 24
MAX_ALERTS = 20
PUBLIC_QUEUE_LEN = 20


@dataclass
class AddResult:
    ok: bool
    item: QueueItem | None
    error: str | None
    balance: int
    seconds_to_next: int | None

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "item": self.item.to_dict() if self.item else None,
            "error": self.error,
            "balance": self.balance,
            "seconds_to_next": self.seconds_to_next,
        }


# TV screen themes: id -> name shown to the host. Each has pauliste/static/themes/<id>.js
FADE_DEFAULT_S = 6.0
FADE_MAX_S = 12.0

THEMES = {"neon": "Néon", "retro": "Rétro 2000", "vinyl": "Vinyle", "synthwave": "Synthwave", "minimal": "Minimal",
          "pauliste": "Pauliste"}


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
    ):
        self.tokens = tokens
        self.queue = queue
        self.resolver = resolver
        self.store = store
        self.clock = clock
        self.history = history or History()  # in memory unless given a file
        self.history_version = 0  # tells the pages to read it again
        self.skipping: str | None = None  # item the host is skipping right now
        self.guests: dict[str, Guest] = {}  # guest id -> Guest
        self._devices: dict[str, str] = {}  # device token -> guest id
        self.now_playing: QueueItem | None = None
        self.alerts: list[str] = []
        self.mopidy_ok = True
        self.player_connected: bool | None = None  # laptop playing the sound; None = Mopidy's own sound card
        self.closed = False
        self.theme = "neon"
        self.now_playing_since: float | None = None
        self.paused_at: float | None = None  # paused by the host
        self.fallback: list[dict] = []  # [{"uri", "name", "count", "image"}], chosen by the host
        self.fallback_version = 0
        self.fade_s = FADE_DEFAULT_S  # crossfade between tracks, with two decks
        self._subscribers: set[asyncio.Queue] = set()
        self._lock = asyncio.Lock()

    # ---- guests -------------------------------------------------------
    def join(self, device_id: str, name: str) -> Guest:
        name = (name or "").strip()
        if not 1 <= len(name) <= MAX_NAME:
            raise ValueError(f"Le pseudo doit faire entre 1 et {MAX_NAME} caractères")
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
        ref = parse_link(text, subsonic_url=sub)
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
            pending = [i.track for i in self.queue.ordered()] + ([self.now_playing.track] if self.now_playing else [])
            if any(_duplicate(track, t) for t in pending):
                return self._result(gid, False, None, "duplicate")
            if not self.tokens.spend(gid):
                return self._result(gid, False, None, "no_tokens")
            item = QueueItem(secrets.token_hex(4), track, gid, self.clock())
            self.queue.add(item)
            self._changed()
        return self._result(gid, True, item, None)

    # ---- host ---------------------------------------------------------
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
                self.history.drop(self.skipping)
            self.history_version += 1
        if item is not None:
            guest = self.guests.get(item.guest_id) if item.guest_id else None
            self.history.start(item, self.clock(), guest.name if guest else None)
        self.now_playing = item
        self._changed()

    def end_play(self, heard: bool) -> None:
        """The party closes: the track counts only if it was heard."""
        if self.now_playing is not None and not heard:
            self.history.drop(self.now_playing.id)
        self.set_now_playing(None)

    def drop_play(self, item_id: str) -> None:
        """Skipped or unplayable: it leaves the history."""
        self.history.drop(item_id)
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

    def refund_failed(self, item: QueueItem) -> None:
        if item.guest_id and item.guest_id in self.guests:
            self.tokens.refund(item.guest_id)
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
            self.alert("Aucun lecteur connecté — musique en pause")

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

    # ---- views --------------------------------------------------------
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
            "queue": [self._view(i) for i in self.queue.ordered()[:PUBLIC_QUEUE_LEN]],
            "closed": self.closed,
            "theme": self.theme,
            "now_playing_since": self.now_playing_since,
            "paused_at": self.paused_at,
            "server_time": self.clock(),
            "history": self.history_version,
        }

    def host_state(self) -> dict:
        state = self.public_state()
        state["queue"] = [dict(self._view(i), guest_id=i.guest_id) for i in self.queue.ordered()]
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
        state["alerts"] = list(self.alerts)
        state["fallback"] = [dict(f) for f in self.fallback]
        state["mopidy_ok"] = self.mopidy_ok
        state["themes"] = [{"id": k, "name": v} for k, v in THEMES.items()]
        state["settings"] = {
            "initial": self.tokens.initial,
            "refill_minutes": self.tokens.refill_seconds / 60,
            "cap": self.tokens.cap,
            "fade_s": self.fade_s,
        }
        return state

    # ---- events & persistence ----------------------------------------
    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=50)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)

    def _changed(self) -> None:
        self.store.save(self.snapshot())
        state = self.public_state()
        for q in list(self._subscribers):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            q.put_nowait(state)

    def snapshot(self) -> dict:
        return {
            "guests": [g.to_dict() for g in self.guests.values()],
            "devices": dict(self._devices),
            "tokens": self.tokens.to_dict(),
            "queue": self.queue.to_dict(),
            "now_playing": self.now_playing.to_dict() if self.now_playing else None,
            "closed": self.closed,
            "theme": self.theme,
            "alerts": list(self.alerts),
            "fallback": [dict(f) for f in self.fallback],
            "fade_s": self.fade_s,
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
        party.theme = d.get("theme", "neon") if d.get("theme") in THEMES else "neon"
        party.alerts = list(d.get("alerts", []))
        party.fallback = [{"image": None, **f} for f in d.get("fallback", [])]
        fade = d.get("fade_s", FADE_DEFAULT_S)
        party.fade_s = max(0.0, min(FADE_MAX_S, float(fade))) if isinstance(fade, (int, float)) else FADE_DEFAULT_S
        return party
