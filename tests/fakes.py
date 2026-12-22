"""In-memory stand-in for MopidyClient, shared by party/player/app tests."""

from __future__ import annotations

from pauliste.models import Track
from pauliste.mopidy import MopidyBusy, MopidyError


class FakeMopidy:
    def __init__(self, library: list[Track] | None = None):
        self.library: dict[str, Track] = {t.uri: t for t in (library or [])}
        # "<uri prefix>|<field>=<value>" -> results
        self.search_results: dict[str, list[Track]] = {}
        self.playlists: dict[str, list[str]] = {}
        self.playlist_names: dict[str, str] = {}
        self.images: dict[str, str] = {}
        self.unplayable: set[str] = set()
        self.down = False
        self.busy = False  # every call times out (Mopidy stuck resolving a YouTube track)
        self.state_value = "stopped"
        self.position = 0
        self.current: str | None = None
        self.tracklist: list[tuple[int, str]] = []
        self.tlid: int | None = None  # current entry of the tracklist
        self._tlids = 0
        self.single = False  # stops at the end of the current track
        self.played: list[str] = []
        self.volume = 50
        self.lookups: list[str] = []
        self.load_errors: list[Exception] = []  # raised (one per call) by load_and_play
        self.on_load = None  # async hook awaited inside load_and_play

    def _check(self) -> None:
        if self.busy:
            raise MopidyBusy("délai dépassé")
        if self.down:
            raise MopidyError("connexion refusée")

    def add(self, *tracks: Track) -> None:
        for t in tracks:
            self.library[t.uri] = t

    async def lookup(self, uri: str) -> Track | None:
        self._check()
        self.lookups.append(uri)
        return self.library.get(uri)

    async def search(self, query: dict[str, list[str]], uris: list[str]) -> list[Track]:
        self._check()
        field, values = next(iter(query.items()))
        return list(self.search_results.get(f"{uris[0]}|{field}={values[0]}", []))

    async def load_and_play(self, uri: str) -> int:
        self._check()
        if self.load_errors:
            raise self.load_errors.pop(0)
        if self.on_load:
            await self.on_load()
        self.tracklist = []
        self.tlid = await self.enqueue(uri, force=True)
        self._begin(uri)
        return self.tlid

    def _begin(self, uri: str) -> None:
        self.current = uri
        self.position = 0
        self.played.append(uri)
        self.state_value = "stopped" if uri in self.unplayable else "playing"

    async def enqueue(self, uri: str, force: bool = False) -> int | None:
        self._check()
        if uri not in self.library and not force:
            return None
        self._tlids += 1
        self.tracklist.append((self._tlids, uri))
        return self._tlids

    async def keep_after_current(self, uris: list[str]) -> None:
        self._check()
        self.single = True
        at = next((n for n, (t, _) in enumerate(self.tracklist) if t == self.tlid), None)
        if at is None:
            return
        self.tracklist = self.tracklist[at:at + 1]
        for uri in uris:
            await self.enqueue(uri, force=True)

    async def dequeue(self, tlids: list[int]) -> None:
        self._check()
        self.tracklist = [e for e in self.tracklist if e[0] not in tlids]

    async def play_tlid(self, tlid: int) -> bool:
        self._check()
        uri = dict(self.tracklist).get(tlid)
        if uri is None:
            return False
        if self.on_load:
            await self.on_load()
        self.tlid = tlid
        self._begin(uri)
        return True

    async def current_tlid(self) -> int | None:
        self._check()
        return self.tlid

    @property
    def ahead(self) -> list[str]:
        """What Mopidy would play after the current track."""
        if self.single:
            return []
        ids = [i for i, _ in self.tracklist]
        return [u for _, u in self.tracklist[ids.index(self.tlid) + 1 if self.tlid in ids else 0:]]

    async def stop(self) -> None:
        self._check()
        self.state_value = "stopped"

    async def seek(self, ms: int) -> None:
        self._check()
        self.position = ms

    async def pause(self) -> None:
        self._check()
        if self.state_value == "playing":
            self.state_value = "paused"

    async def resume(self) -> None:
        self._check()
        if self.state_value == "paused":
            self.state_value = "playing"

    async def state(self) -> str:
        self._check()
        return self.state_value

    async def position_ms(self) -> int:
        self._check()
        return self.position

    async def current_uri(self) -> str | None:
        self._check()
        return self.current

    async def get_volume(self) -> int:
        self._check()
        return self.volume

    async def set_volume(self, level: int) -> None:
        self._check()
        self.volume = level

    async def image(self, uri: str) -> str | None:
        self._check()
        return self.images.get(uri)

    async def get_images(self, uris: list[str]) -> dict[str, str]:
        self._check()
        return {u: self.images[u] for u in uris if u in self.images}

    async def list_playlists(self) -> list[dict]:
        self._check()
        return [{"uri": u, "name": n} for u, n in self.playlist_names.items()]

    async def playlist_name(self, uri: str) -> str | None:
        self._check()
        return self.playlist_names.get(uri)

    async def expand(self, uri: str) -> list[str]:
        self._check()
        return list(self.playlists.get(uri, []))

    # helpers for tests
    def flow(self) -> None:
        """Mopidy moves on by itself, without a gap, skipping what it cannot play."""
        ids = [i for i, _ in self.tracklist]
        for tlid, uri in self.tracklist[ids.index(self.tlid) + 1:]:
            if uri not in self.unplayable:
                self.tlid = tlid
                self._begin(uri)
                return
        self.finish()

    def finish(self) -> None:
        """Current track reaches its end."""
        t = self.library.get(self.current or "")
        self.position = t.duration_ms if t and t.duration_ms else self.position
        self.state_value = "stopped"


class FakeMixer:
    """Records what the player asks of the mixer; quiet and fading are set by the test."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.live = 0
        self.fading = False
        self.quiet_decks: set[int] = set()
        self.passage_s: float | None = None  # where the DJ passage is, moved by the test
        self.found = True  # the deck's sound is found in the passage
        self.ahead: float | None = 0.3
        self.trims = [1.0, 1.0]  # volume levelling, not in calls: most tests do not look at it

    def set_trim(self, deck: int, gain: float) -> None:
        self.trims[deck] = gain

    def set_live(self, deck: int) -> None:
        self.calls.append(("live", deck))
        self.live, self.fading, self.passage_s = deck, False, None

    def crossfade(self, to: int, seconds: float) -> None:
        self.calls.append(("fade", to, seconds))
        self.live, self.fading = to, seconds > 0

    def trim(self, deck: int) -> float:
        return self.trims[deck]

    def enter(self, pcm, expected_s: float) -> bool:
        self.calls.append(("enter", round(expected_s, 2)))
        if self.found:
            self.passage_s = expected_s
        return self.found

    def leave(self, deck: int) -> float | None:
        self.calls.append(("leave", deck))
        if self.ahead is not None and self.ahead >= 0:
            self.passage_s, self.live = None, deck
        return self.ahead

    def leave_fading(self, deck: int, seconds: float) -> None:
        self.calls.append(("leave fading", deck, seconds))
        self.fading = True

    def hold(self, on: bool) -> None:
        if self.passage_s is not None:
            self.calls.append(("hold", on))

    def scale(self, factor: float) -> None:
        self.calls.append(("scale", round(factor, 3)))

    def reset_level(self, deck: int) -> None:
        self.calls.append(("reset", deck))

    def quiet(self, deck: int) -> bool:
        return deck in self.quiet_decks
