import random

import httpx
import pytest

from pauliste.decks import DeckPlayer
from pauliste.fairqueue import FairQueue
from pauliste.models import Track
from pauliste.mopidy import MopidyBusy
from pauliste.party import Party
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMixer, FakeMopidy

T = [Track(f"youtube:video:t{i}", f"Titre {i}", "X", "youtube", 100000) for i in range(1, 6)]
FB = Track("subidy:song:fb", "Secours", "F", "subsonic", 100000)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class Env:
    def __init__(self, party, a, b, mixer, player, clock):
        self.party, self.a, self.b, self.mixer, self.player, self.clock = party, a, b, mixer, player, clock

    async def tick(self, live=None, pos=None):
        if live is not None and pos is not None:
            live.position = pos
        self.clock.t += 0.25
        await self.player.tick()

    async def add(self, *tracks, who="a"):
        if self.party.guest(who) is None:
            self.party.join(who, who.upper())
        for t in tracks:
            res = await self.party.add(who, f"https://youtu.be/{t.uri.rsplit(':', 1)[1]}")
            assert res.ok, res.error

    async def start(self):
        await self.tick()  # loads the first track
        await self.tick()  # sees it playing

    def fades(self):
        return [c for c in self.mixer.calls if c[0] == "fade"]


@pytest.fixture
async def env(tmp_path):
    a, b = FakeMopidy([*T, FB]), FakeMopidy([*T, FB])
    a.playlists = {"subidy:playlist:fb": [FB.uri]}
    clock, mixer = Clock(), FakeMixer()
    async with httpx.AsyncClient() as http:
        resolver = Resolver(a, http)
        party = Party(TokenBook(clock=clock), FairQueue(), resolver, Store(tmp_path / "s.json"), clock=clock)
        laptop = {"on": True, "flushes": 0}

        def flush():
            laptop["flushes"] += 1

        player = DeckPlayer(party, [a, b], mixer, resolver, [], clock=clock, rng=random.Random(1),
                            listening=lambda: laptop["on"], on_skip=flush)
        e = Env(party, a, b, mixer, player, clock)
        e.laptop = laptop
        yield e


async def prepared(e):
    """Two tracks queued, the first playing on deck A, the second ready on deck B."""
    await e.add(T[0], T[1])
    await e.start()
    await e.tick(e.a, 56000)
    await e.tick(e.a, 56250)


async def test_first_track_on_deck_a(env):
    e = env
    await e.add(T[0])
    await e.tick()
    assert e.a.played == [T[0].uri] and e.b.played == []
    assert ("live", 0) in e.mixer.calls
    assert e.party.now_playing.track == T[0]


async def test_next_prepared_paused_45s_before_the_end(env):
    e = env
    await e.add(T[0], T[1])
    await e.start()
    await e.tick(e.a, 50000)
    assert e.b.played == []
    await e.tick(e.a, 56000)
    assert e.b.played == [T[1].uri]
    await e.tick(e.a, 56250)
    assert e.b.state_value == "paused" and e.b.position == 0
    assert [i.track for i in e.party.queue.ordered()] == [T[1]]
    assert e.party.now_playing.track == T[0]
    assert e.fades() == []


async def test_fade_starts_fade_seconds_before_the_end(env):
    e = env
    await prepared(e)
    await e.tick(e.a, 93000)
    assert e.fades() == []
    await e.tick(e.a, 94000)
    assert e.fades() == [("fade", 1, 6.0)]
    assert e.party.now_playing.track == T[1] and e.party.now_playing_since == e.clock.t
    assert len(e.party.queue) == 0 and e.b.state_value == "playing"
    assert e.party.tokens.balance(e.party.guest("a").id) == 1 and e.party.alerts == []


async def test_old_deck_stopped_after_the_fade(env):
    e = env
    await prepared(e)
    await e.tick(e.a, 94000)
    await e.tick(e.b, 1000)
    assert e.a.state_value == "playing"  # still fading out
    e.mixer.fading = False
    await e.tick(e.b, 1250)
    assert e.a.state_value == "stopped" and e.b.state_value == "playing"


async def test_quiet_end_starts_the_fade_early(env):
    e = env
    await prepared(e)
    e.mixer.quiet_decks = {0}
    await e.tick(e.a, 79000)
    assert e.fades() == []
    await e.tick(e.a, 81000)
    assert e.fades() == [("fade", 1, 6.0)]


async def test_zero_fade_cuts_at_the_end(env):
    e = env
    e.party.set_fade(0)
    await prepared(e)
    await e.tick(e.a, 99700)
    assert e.fades() == []
    await e.tick(e.a, 99800)
    assert e.fades() == [("fade", 1, 0.0)]
    assert e.party.now_playing.track == T[1]


async def test_queue_change_reloads_the_idle_deck(env):
    e = env
    await prepared(e)
    e.party.remove(e.party.queue.ordered()[0].id, refund=True)
    await e.add(T[2], who="b")
    await e.tick(e.a, 60000)
    assert e.b.played == [T[1].uri, T[2].uri]
    await e.tick(e.a, 60250)
    await e.tick(e.a, 94000)
    assert e.party.now_playing.track == T[2]


async def test_fallback_track_prepared_when_queue_empty(env):
    e = env
    e.party.add_fallback("subidy:playlist:fb", "FB", 1)
    await e.add(T[0])
    await e.start()
    await e.tick(e.a, 56000)
    await e.tick(e.a, 56250)
    await e.tick(e.a, 56500)
    assert e.b.played == [FB.uri]
    await e.tick(e.a, 94000)
    assert e.party.now_playing.track == FB and e.party.now_playing.guest_id is None


async def test_nothing_ready_plays_next_directly(env):
    e = env
    await e.add(T[0])
    await e.start()
    await e.tick(e.a, 60000)
    e.a.finish()
    await e.add(T[1])
    await e.tick()
    await e.tick()
    assert e.party.now_playing.track == T[1]
    assert T[1].uri in e.a.played + e.b.played
    assert e.fades() == [] and e.mixer.calls[-1][0] in ("live", "reset")


async def test_new_fade_length_applies_to_the_next_transition(env):
    e = env
    await e.add(T[0], T[1], T[2])
    await e.start()
    await e.tick(e.a, 56000)
    await e.tick(e.a, 56250)
    await e.tick(e.a, 94000)
    e.party.set_fade(10)
    assert e.fades() == [("fade", 1, 6.0)]
    e.mixer.fading = False
    await e.tick(e.b, 2000)
    await e.tick(e.b, 56000)
    await e.tick(e.b, 56250)
    await e.tick(e.b, 89000)
    assert e.fades() == [("fade", 1, 6.0)]
    await e.tick(e.b, 90000)
    assert e.fades() == [("fade", 1, 6.0), ("fade", 0, 10.0)]


async def test_decks_alternate(env):
    e = env
    await e.add(T[0], T[1], T[2])
    await e.start()
    for deck in (e.a, e.b):
        await e.tick(deck, 56000)
        await e.tick(deck, 56250)
        await e.tick(deck, 94000)
        e.mixer.fading = False
        await e.tick()
    assert e.a.played == [T[0].uri, T[2].uri] and e.b.played == [T[1].uri]
    assert e.party.now_playing.track == T[2]
    assert e.b.state_value == "stopped" and e.a.state_value == "playing"


# ---- skip, absence, failures --------------------------------------------
async def test_skip_crossfades_one_second_to_the_ready_track(env):
    e = env
    await prepared(e)
    assert await e.player.skip(e.party.now_playing.id) is True
    assert e.fades() == [("fade", 1, 1.0)] and e.laptop["flushes"] == 1
    assert e.party.now_playing.track == T[1] and e.b.state_value == "playing"


async def test_skip_without_a_ready_track_plays_next_directly(env):
    e = env
    await e.add(T[0], T[1])
    await e.start()
    assert await e.player.skip() is True
    assert e.fades() == [] and e.laptop["flushes"] == 1
    assert e.party.now_playing.track == T[1] and e.mixer.calls[-2][0] == "live"


async def test_skip_during_a_fade(env):
    e = env
    await e.add(T[0], T[1], T[2])
    await prepared_more(e)
    await e.tick(e.a, 94000)
    assert e.party.now_playing.track == T[1]
    assert await e.player.skip(e.party.now_playing.id) is True
    assert e.party.now_playing.track == T[2]
    assert e.a.state_value == "stopped" and e.b.played[-1] == T[2].uri
    assert e.mixer.live == 1 and not e.mixer.fading


async def prepared_more(e):
    await e.start()
    await e.tick(e.a, 56000)
    await e.tick(e.a, 56250)


async def test_skip_of_a_track_already_over_does_nothing(env):
    e = env
    await prepared(e)
    heard = e.party.now_playing.id
    await e.tick(e.a, 94000)
    assert await e.player.skip(heard) is False
    assert e.party.now_playing.track == T[1] and e.laptop["flushes"] == 0


async def test_absent_laptop_pauses_both_decks_during_a_fade(env):
    e = env
    await prepared(e)
    await e.tick(e.a, 94000)
    e.laptop["on"] = False
    await e.tick()
    assert e.a.state_value == "paused" and e.b.state_value == "paused"
    e.clock.t += 30
    e.laptop["on"] = True
    await e.tick()
    assert e.a.state_value == "playing" and e.b.state_value == "playing"
    assert e.party.now_playing.track == T[1] and e.party.alerts == []


async def test_closed_stops_both_decks(env):
    e = env
    await prepared(e)
    e.party.set_closed(True)
    await e.tick()
    assert e.a.state_value == "stopped" and e.b.state_value == "stopped"
    assert e.party.now_playing is None
    await e.tick()
    assert len(e.a.played) == 1 and len(e.b.played) == 1


async def test_live_track_stall_is_refunded(env):
    e = env
    await e.add(T[0])
    await e.add(T[1], who="b")
    await e.start()
    e.clock.t += 10
    await e.tick()
    assert e.party.now_playing.track == T[1]
    assert e.party.tokens.balance(e.party.guest("a").id) == 3 and len(e.party.alerts) == 1


async def test_unplayable_prepared_track_is_refunded_and_replaced(env):
    e = env
    await e.add(T[0])
    await e.add(T[1], who="b")
    await e.add(T[2], who="c")
    e.b.unplayable = {T[1].uri}
    await prepared_more(e)
    e.clock.t += 8
    await e.tick(e.a, 57000)  # loaded once more, in case Mopidy B had restarted
    e.clock.t += 8
    await e.tick(e.a, 57250)
    await e.tick(e.a, 57500)
    await e.tick(e.a, 57750)
    assert e.b.played == [T[1].uri, T[1].uri, T[2].uri] and e.b.state_value == "paused"
    assert e.party.tokens.balance(e.party.guest("b").id) == 3
    assert e.party.alerts == ["Titre illisible, passé : Titre 2 — X"]
    await e.tick(e.a, 94000)
    assert e.party.now_playing.track == T[2]


async def test_deck_b_down_plays_everything_on_a(env):
    e = env
    e.b.down = True
    await e.add(T[0], T[1])
    await e.start()
    await e.tick(e.a, 56000)
    await e.tick(e.a, 60000)
    assert e.party.mopidy_ok and e.party.alerts == ["Platine 2 injoignable : pas de fondu enchaîné"]
    e.a.finish()
    await e.tick()
    assert e.party.now_playing.track == T[1] and e.a.played == [T[0].uri, T[1].uri]
    assert len(e.party.alerts) == 1


async def test_deck_a_down_moves_the_track_to_b(env):
    e = env
    await e.add(T[0], T[1])
    await e.start()
    e.a.down = True
    await e.tick()
    assert e.b.played == [T[0].uri] and e.party.now_playing.track == T[0]
    assert e.party.alerts == ["Platine 1 injoignable : pas de fondu enchaîné ; recherche et playlists passent "
                              "par l'autre platine"] and e.party.mopidy_ok


async def test_idle_deck_restart_prepares_again(env):
    e = env
    await prepared(e)
    e.b.state_value, e.b.current = "stopped", None  # Mopidy B restarted
    await e.tick(e.a, 60000)
    await e.tick(e.a, 60250)
    assert e.b.played == [T[1].uri, T[1].uri] and e.b.state_value == "paused"
    await e.tick(e.a, 94000)
    assert e.party.now_playing.track == T[1] and e.b.state_value == "playing"


async def test_restart_replays_now_playing_on_deck_a(env):
    e = env
    await e.add(T[0], T[1])
    e.party.set_now_playing(e.party.pop_next())
    await e.tick()
    assert e.a.played == [T[0].uri] and e.party.now_playing.track == T[0]


async def test_busy_live_deck_is_not_taken_over(env):
    # A slow YouTube resolution blocks Mopidy's calls: that is not a dead deck.
    e = env
    await prepared(e)
    e.a.busy = True
    await e.tick()
    await e.tick()
    assert e.player.live == 0 and e.b.played == [T[1].uri] and e.party.alerts == []
    e.a.busy = False
    await e.tick(e.a, 94000)
    assert e.party.now_playing.track == T[1] and e.fades()


async def test_slow_load_on_idle_deck_is_waited_for(env):
    e = env
    await e.add(T[0], T[1])
    await e.start()
    e.b.load_errors = [MopidyBusy("délai dépassé")]
    await e.tick(e.a, 56000)
    assert e.party.alerts == []
    e.b._begin(T[1].uri)  # Mopidy B finally starts it
    await e.tick(e.a, 56250)
    await e.tick(e.a, 56500)
    assert e.b.state_value == "paused" and e.party.alerts == []
    await e.tick(e.a, 94000)
    assert e.party.now_playing.track == T[1] and e.fades()


async def test_lookup_error_on_deck_a_does_not_blame_deck_b(env):
    e = env
    e.party.add_fallback("subidy:playlist:fb", "FB", 1)
    await e.add(T[0])
    await e.start()
    orig = e.a.lookup

    async def failing(uri):
        from pauliste.mopidy import MopidyError
        raise MopidyError("boom")
    e.a.lookup = failing
    await e.tick(e.a, 56000)
    await e.tick(e.a, 56250)
    assert 1 not in e.player._down and e.party.alerts == []
    e.a.lookup = orig


async def test_deck_a_down_fallback_still_plays_from_b(env):
    e = env
    e.party.add_fallback("subidy:playlist:fb", "FB", 1)
    e.b.playlists = dict(e.a.playlists)  # both decks share one configuration
    await e.add(T[0])
    await e.start()
    e.a.down = True
    for _ in range(3):
        await e.tick()
    e.b.finish()
    for _ in range(8):
        await e.tick()
    assert e.party.now_playing is not None and e.party.now_playing.track == FB
    assert e.party.mopidy_ok
    assert e.party.alerts[0].startswith("Platine 1 injoignable")


async def test_absence_pauses_a_track_still_loading_on_the_idle_deck(env):
    e = env
    await e.add(T[0])
    await e.add(T[1], who="b")
    await e.start()
    await e.tick(e.a, 56000)  # T2 loading on B, not paused yet
    assert e.b.state_value == "playing"
    e.laptop["on"] = False
    await e.tick()
    assert e.b.state_value == "paused"
    e.clock.t += 600
    e.laptop["on"] = True
    await e.tick()
    await e.tick(e.a, 56500)
    assert e.party.alerts == [] and e.party.tokens.balance(e.party.guest("b").id) == 2
    await e.tick(e.a, 94000)
    assert e.party.now_playing.track == T[1]


async def test_idle_deck_stopped_before_ready_is_loaded_again(env):
    e = env
    await e.add(T[0])
    await e.add(T[1], who="b")
    await e.start()
    await e.tick(e.a, 56000)
    e.b.state_value, e.b.current = "stopped", None  # Mopidy B restarted while loading
    e.clock.t += 9
    await e.tick(e.a, 56250)
    await e.tick(e.a, 56500)
    await e.tick(e.a, 56750)
    assert e.b.played == [T[1].uri, T[1].uri] and e.b.state_value == "paused"
    assert e.party.alerts == [] and e.party.tokens.balance(e.party.guest("b").id) == 2
