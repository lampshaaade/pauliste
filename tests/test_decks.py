import asyncio
import json
import random

import httpx
import pytest

from pauliste.decks import DOWN_RETRY_S, DeckPlayer
from pauliste.fairqueue import FairQueue
from pauliste.models import Track
from pauliste.mopidy import MopidyBusy
from pauliste.party import Party
from pauliste.refusals import Refusals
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


async def test_next_prepared_paused_as_soon_as_the_track_plays(env):
    # Ready from the start, not 45 s before the end: a skip mid-track then fades instead of
    # cutting and waiting for YouTube.
    e = env
    await e.add(T[0], T[1])
    await e.start()
    assert e.b.played == [T[1].uri]
    await e.tick(e.a, 1000)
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
async def test_skip_crossfades_to_the_ready_track(env):
    e = env
    await prepared(e)
    assert await e.player.skip(e.party.now_playing.id) is True
    assert e.fades() == [("fade", 1, 3.0)]  # the 6 s setting, capped at 3
    # A classic crossfade: the laptop keeps what it holds, so the current track fades out from
    # where it is heard instead of stopping dead before the fade.
    assert e.laptop["flushes"] == 0
    assert e.party.now_playing.track == T[1] and e.b.state_value == "playing"
    h = e.party.history
    assert h.tracks(h.current_evening()) == []  # skipped: not part of the evening


async def test_a_skip_whose_next_track_is_late_does_not_replay_the_skipped_one(env):
    e = env
    await e.add(T[0])
    await e.start()

    async def late():
        raise MopidyBusy("search")
    e.player._next_fallback = late
    assert await e.player.skip() is True
    assert e.party.now_playing is None
    h = e.party.history
    assert h.tracks(h.current_evening()) == []


async def test_a_track_that_fades_out_by_itself_is_in_the_history(env):
    e = env
    await e.add(T[0], T[1])
    await prepared_more(e)
    await e.tick(e.a, 94000)
    assert e.party.now_playing.track == T[1]
    h = e.party.history
    assert [r["uri"] for r in h.tracks(h.current_evening())] == [T[0].uri]


@pytest.mark.parametrize(("setting", "fade"), [(2, 2.0), (0, 0.0)])
async def test_skip_fade_follows_a_shorter_setting(env, setting, fade):
    e = env
    e.party.set_fade(setting)
    await prepared(e)
    await e.player.skip()
    assert e.fades() == [("fade", 1, fade)]


async def test_skip_mid_track_fades_too(env):
    e = env
    await e.add(T[0], T[1])
    await e.start()
    await e.tick(e.a, 20000)  # early in the track: the next one is ready all the same
    await e.player.skip()
    assert e.fades() == [("fade", 1, 3.0)] and e.party.now_playing.track == T[1]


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
    await e.tick(e.a, 4000)  # it played a little, then stopped moving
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
    e.clock.t += 30
    await e.tick(e.a, 57000)  # loaded once more, in case Mopidy B had restarted
    e.clock.t += 30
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
    assert e.b.played[-1] == T[0].uri and e.party.now_playing.track == T[0]  # B drops T2, plays T1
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
    e.b.playlists = dict(e.a.playlists)  # a Subsonic playlist: deck B knows it too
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
    await e.start()  # T2 loading on B from the start, not paused yet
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
    e.clock.t += 31
    await e.tick(e.a, 56250)
    await e.tick(e.a, 56500)
    await e.tick(e.a, 56750)
    assert e.b.played == [T[1].uri, T[1].uri] and e.b.state_value == "paused"
    assert e.party.alerts == [] and e.party.tokens.balance(e.party.guest("b").id) == 2


async def test_screen_clock_waits_for_a_slow_youtube_start(env):
    # YouTube can make a start take 10 s: the screen's timer must not run through that silence.
    e = env
    await e.add(T[0])
    await e.tick()
    e.clock.t += 10  # nothing heard yet
    await e.tick(e.a, 500)
    assert e.clock.t - e.party.now_playing_since == pytest.approx(0.5)
    since = e.party.now_playing_since
    await e.tick(e.a, 900)  # in step: left alone, no needless screen update
    assert e.party.now_playing_since == since


async def test_library_lookups_go_to_deck_a_even_when_b_is_live(env):
    # Deck B has no Spotify (one Spotify session is enough): its library sees Spotify playlists as
    # empty and Spotify tracks as unknown. When B was playing, the fallback playlist looked empty.
    e = env
    e.party.add_fallback("subidy:playlist:fb", "FB", 1)  # only deck A knows it, like Spotify playlists
    del e.b.library[FB.uri]  # nor its tracks
    e.player.live = 1
    assert await e.player.library.expand("subidy:playlist:fb") == [FB.uri]
    assert await e.player.library.lookup(FB.uri) == FB
    assert e.b.lookups == []
    e.a.down = True  # deck A unreachable: B is better than nothing (Subsonic, YouTube)
    assert await e.player.library.lookup(T[0].uri) == T[0]


async def test_slow_youtube_start_is_waited_for(env):
    # YouTube can take 15 s or more before the first sound (imposed wait before each download):
    # 8 s used to declare the track unplayable and skip it.
    e = env
    await e.add(T[0], T[1])
    await e.tick()
    e.a.state_value = "stopped"  # Mopidy still fetching it
    e.clock.t += 20
    await e.tick()
    assert e.party.now_playing.track == T[0] and e.party.alerts == []
    e.a.state_value = "playing"  # "playing" but still at 0:00: starting, not stalled
    e.clock.t += 20
    await e.tick(e.a, 0)
    assert e.party.now_playing.track == T[0] and e.party.alerts == []
    await e.tick(e.a, 300)  # sound at last
    assert e.party.now_playing.track == T[0] and e.party.alerts == []


async def test_a_track_that_never_starts_is_still_skipped(env):
    e = env
    await e.add(T[0], T[1])
    await e.tick()
    e.a.state_value = "stopped"
    e.clock.t += 31
    await e.tick()
    assert e.party.now_playing.track == T[1] and e.party.alerts


async def test_host_pause_and_resume(env):
    e = env
    await prepared(e)
    since = e.party.now_playing_since
    assert await e.player.pause() is True
    assert e.a.state_value == "paused" and e.party.paused_at is not None
    e.clock.t += 120
    for _ in range(4):
        await e.tick()  # no stall, no skip while paused
    assert e.party.now_playing.track == T[0] and e.party.alerts == [] and e.a.state_value == "paused"
    assert await e.player.resume() is True
    assert e.a.state_value == "playing" and e.party.paused_at is None
    assert e.party.now_playing_since == pytest.approx(since + 120 + 1.0)  # the pause does not count
    await e.tick(e.a, 56500)
    assert e.party.now_playing.track == T[0] and e.party.alerts == []


async def test_skip_while_paused_plays_the_next_track(env):
    e = env
    await prepared(e)
    await e.player.pause()
    await e.player.skip()
    assert e.party.paused_at is None and e.party.now_playing.track == T[1] and e.b.state_value == "playing"


async def test_pause_with_nothing_playing_does_nothing(env):
    assert await env.player.pause() is False and env.party.paused_at is None


async def test_host_seek_moves_the_live_deck_and_the_screen_clock(env):
    e = env
    await prepared(e)
    flushes = e.laptop["flushes"]
    assert await e.player.seek(e.party.now_playing.id, 30000) is True
    assert e.a.position == 30000 and e.laptop["flushes"] == flushes + 1  # heard at once
    assert e.clock.t - e.party.now_playing_since == pytest.approx(30.0)
    await e.tick(e.a, 30000)
    await e.tick(e.a, 30250)
    assert e.party.now_playing.track == T[0] and e.party.alerts == []
    assert e.b.state_value == "paused"  # the next track stays ready


async def test_seek_is_refused_when_the_track_changed_or_during_a_fade(env):
    e = env
    await prepared(e)
    assert await e.player.seek("other", 1000) is False
    await e.tick(e.a, 94000)  # fading
    assert await e.player.seek(e.party.now_playing.id, 1000) is False


async def test_seek_is_kept_inside_the_track(env):
    e = env
    await prepared(e)
    await e.player.seek(e.party.now_playing.id, 10**9)
    assert e.a.position == T[0].duration_ms - 2000


async def test_a_newcomer_never_replaces_the_prepared_track(env):
    # Guest B's first track would normally go before A's second one, but A's is already
    # loaded on deck B: B's track goes right after it instead, and nothing is reloaded.
    e = env
    await e.add(T[0], T[1])
    await e.start()
    assert e.b.played == [T[1].uri]
    await e.add(T[2], who="b")
    assert [i.track for i in e.party.queue.ordered()] == [T[1], T[2]]
    await e.tick(e.a, 1000)
    await e.tick(e.a, 1250)
    assert e.b.played == [T[1].uri]  # not reloaded
    assert [q["title"] for q in e.party.public_state()["queue"]] == [T[1].title, T[2].title]


async def test_host_sees_whether_the_next_track_is_ready(env):
    e = env
    assert e.player.next_status() is None  # nothing playing
    await e.add(T[0], T[1])
    await e.tick()  # first track loading, second loading on B
    await e.tick()
    st = e.player.next_status()
    assert st["title"] == T[1].title
    await e.tick(e.a, 1000)
    assert e.player.next_status() == {"id": st["id"], "title": T[1].title, "artist": T[1].artist, "ready": True, "fading": False}
    data = (e.player.next_status())
    assert data["ready"]


async def test_next_status_while_loading(env):
    e = env
    await e.add(T[0], T[1])
    await e.start()
    e.player._idle_ready = False  # B still loading
    assert e.player.next_status()["ready"] is False


# ---- volume levelling ------------------------------------------------------------
class Gains:
    def __init__(self, gains):
        self.gains = gains

    def gain(self, track):
        return self.gains.get(track.uri, 1.0)


async def test_each_track_gets_its_gain_before_it_is_heard(env):
    e = env
    e.player.loudness = Gains({T[0].uri: 0.5, T[1].uri: 1.5})
    await prepared(e)
    assert e.mixer.trims[0] == 0.5  # first track, cut in on deck A
    assert e.mixer.trims[1] == 1.0  # B waits: its gain is looked up when it fades in
    e.player.loudness.gains[T[1].uri] = 1.8  # measured meanwhile
    await e.tick(e.a, 94000)
    assert e.fades() == [("fade", 1, 6.0)]
    assert e.mixer.trims == [0.5, 1.8]


async def test_levelling_off_plays_tracks_as_they_are(env):
    e = env
    e.player.loudness = Gains({T[0].uri: 0.5, T[1].uri: 1.5})
    e.party.set_normalize(False)
    await prepared(e)
    await e.tick(e.a, 94000)
    assert e.mixer.trims == [1.0, 1.0]


# ---- tracks after the next one, downloaded ahead ------------------------------------
async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def test_queued_tracks_go_ahead_to_the_deck_that_will_play_them(env):
    e = env
    e.party.join("a", "A")
    e.party.tokens.grant(e.party.guest("a").id, 5)
    await e.add(*T)
    await e.start()
    await e.tick(e.a, 1000)  # T2 ready on B
    await settle()
    after = lambda deck: [uri for _, uri in deck.tracklist[1:]]  # noqa: E731
    assert after(e.a) == [T[2].uri, T[4].uri]  # A plays the one after B's, then every other
    assert after(e.b) == [T[3].uri]
    assert e.a.single and e.b.single  # Mopidy stops at the end of its track, never plays them itself
    assert len(e.party.queue) == 4  # nothing taken from the queue


async def test_nothing_is_loaded_ahead_close_to_a_fade(env):
    e = env
    e.party.join("a", "A")
    e.party.tokens.grant(e.party.guest("a").id, 5)
    await e.add(*T)
    await e.start()
    await e.tick(e.a, 50000)  # B ready, but 50 s left: too close to the fade for Mopidy to be slow
    await settle()
    assert e.b.state_value == "paused"
    assert [uri for _, uri in e.a.tracklist[1:]] == [] and [uri for _, uri in e.b.tracklist[1:]] == []


# ---- the next backup track is shown ----------------------------------------------------
async def test_next_backup_track_is_shown_as_auto_until_a_guest_adds_one(env):
    e = env
    e.party.add_fallback("subidy:playlist:fb", "FB", 1)
    await e.add(T[0])
    await e.start()
    for state in (e.party.public_state(), e.party.host_state()):
        assert [(q["title"], q["guest_name"], q["auto"]) for q in state["queue"]] == [("Secours", "Auto", True)]
    assert len(e.party.queue) == 0  # shown, not queued
    await e.add(T[1])
    assert [q["guest_name"] for q in e.party.public_state()["queue"]] == ["A"]  # the guest goes first


async def test_backup_track_playing_is_not_also_shown_next(env):
    e = env
    e.party.add_fallback("subidy:playlist:fb", "FB", 1)
    await e.start()
    await e.tick(e.a, 1000)
    now, queue = e.party.now_playing, e.party.public_state()["queue"]
    assert now.track == FB and len(queue) == 1 and queue[0]["id"] != now.id
    e.party.set_auto_next(now)  # just started, the next tick has not looked yet
    assert e.party.public_state()["queue"] == []
    e.party.set_closed(True)
    assert e.party.public_state()["queue"] == []


async def test_guest_adding_the_announced_backup_track_does_not_play_it_twice(env):
    e = env
    e.a.playlists["youtube:playlist:p"] = [T[2].uri, T[3].uri]
    e.party.add_fallback("youtube:playlist:p", "P", 2)
    await e.add(T[0])
    await e.start()
    shown = e.party.public_state()["queue"][0]["title"]
    same = next(t for t in T if t.title == shown)
    await e.add(same)
    for pos in (56000, 56250, 56500, 94000):
        await e.tick(e.a, pos)
    assert e.party.now_playing.track == same and e.party.now_playing.guest_id
    await e.tick(e.b, 1000)
    e.mixer.fading = False
    await e.tick(e.b, 2000)
    await e.tick(e.b, 3000)
    assert [q["title"] for q in e.party.public_state()["queue"]] not in ([], [same.title])


async def test_a_one_track_playlist_still_plays_after_a_guest_chose_that_track(env):
    e = env
    e.a.playlists["youtube:playlist:p"] = [T[0].uri]
    e.party.add_fallback("youtube:playlist:p", "P", 1)
    await e.add(T[0])
    await e.start()
    await e.tick(e.a, 50000)
    assert e.party.public_state()["queue"] == []
    e.a.state_value = "stopped"
    await e.tick(e.a, 100000)
    assert e.party.now_playing.track == T[0] and e.party.now_playing.guest_id is None


# ---- refused by YouTube -------------------------------------------------------------------
BAD = Track("youtube:video:HtVdAasjOgU", "Interdit", "X", "youtube", 100000)


def refuse(e, tmp_path, why, at):
    (tmp_path / "b.json").write_text(json.dumps({"problems": {}, "refused": {"HtVdAasjOgU": [why, at]}}))
    e.player.refusals, e.player.wall = Refusals(tmp_path), lambda: e.clock.t


async def with_bad(e, *tracks):
    for deck in (e.a, e.b):
        deck.add(BAD)
        deck.unplayable.add(BAD.uri)
    await e.add(*tracks)


async def test_refused_next_track_is_skipped_at_once_with_the_reason(env, tmp_path):
    e = env
    await with_bad(e, T[0], BAD, T[1])
    refuse(e, tmp_path, "age", e.clock.t + 1000)
    await e.start()
    await e.tick(e.a, 1000)
    await e.tick(e.a, 1250)
    assert e.party.alerts == ["Titre illisible (limite d'âge), passé : Interdit — X"]
    assert e.party.now_playing.track == T[0] and e.b.played[-1] == T[1].uri
    assert e.party.mine(e.party.guest("a").id)[-1]["reason"] == "limite d'âge"


async def test_refused_first_track_is_skipped_at_once(env, tmp_path):
    e = env
    await with_bad(e, BAD, T[0])
    refuse(e, tmp_path, "private", e.clock.t + 1000)
    await e.start()
    assert e.party.now_playing.track == T[0]


@pytest.mark.parametrize("why, late", [("age", False), ("blocked", True)])
async def test_an_old_or_passing_refusal_does_not_skip_at_once(env, tmp_path, why, late):
    e = env
    await with_bad(e, BAD, T[0])
    refuse(e, tmp_path, why, e.clock.t + (1000 if late else -5))
    await e.start()
    await e.tick()
    assert e.party.now_playing.track == BAD


# ---- silence between tracks ----------------------------------------------------------
class Ends(Gains):
    def __init__(self, ends):
        super().__init__({})
        self.known = ends

    def ends(self, track):
        return self.known.get(track.uri, (0.0, None))


async def test_silent_start_skipped_and_fade_before_the_end_dies_away(env):
    e = env
    e.player.loudness = Ends({T[0].uri: (0.0, 90.0)})
    e.party.set_tight(True)
    await prepared(e)
    assert e.b.position == 0
    e.player.loudness.known[T[1].uri] = (4.5, 99.0)  # measured while it waits
    await e.tick(e.a, 60000)
    assert e.b.position == 4500 and e.b.state_value == "paused"
    await e.tick(e.a, 83000)
    assert e.fades() == []
    await e.tick(e.a, 84100)  # 6 s before 90, not before 100
    assert len(e.fades()) == 1 and e.party.now_playing.track == T[1]


async def test_silences_switched_off_on_the_fly(env):
    e = env
    e.player.loudness = Ends({T[0].uri: (0.0, 90.0), T[1].uri: (4.5, 99.0)})
    e.party.set_tight(True)
    await prepared(e)
    await e.tick(e.a, 60000)
    e.party.set_tight(False)
    await e.tick(e.a, 61000)
    assert e.b.position == 0
    await e.tick(e.a, 88000)
    assert e.fades() == []
    await e.tick(e.a, 94100)
    assert len(e.fades()) == 1


async def test_waiting_track_not_moved_just_before_the_fade_nor_tried_twice(env):
    e = env
    e.player.loudness = Ends({})
    e.party.set_tight(True)
    await prepared(e)
    await e.tick(e.a, 92000)
    e.player.loudness.known[T[1].uri] = (4.5, None)
    await e.tick(e.a, 92250)
    assert e.b.position == 0
    e.b.seekable = False
    await e.tick(e.a, 60000)
    assert e.b.position == 0 and e.player._idle_ready
    await e.tick(e.a, 94100)
    assert len(e.fades()) == 1


async def test_removed_playlist_leaves_the_idle_deck_at_once(env):
    e = env
    e.a.playlists["youtube:playlist:p"], e.a.playlists["youtube:playlist:q"] = [T[1].uri], [T[2].uri]
    for name in ("p", "q"):
        e.party.add_fallback(f"youtube:playlist:{name}", name.upper(), 1)
    await e.add(T[0])
    await e.start()
    await e.tick(e.a, 5000)
    gone = e.player._idle_item
    e.party.remove_fallback(gone.playlist_uri)
    await e.tick(e.a, 5250)
    await e.tick(e.a, 5500)
    assert e.player._idle_item.playlist != gone.playlist and e.player._idle_ready
    assert e.party.now_playing.track == T[0]


async def test_deck_a_late_at_startup_still_gives_its_playlists(env):
    """Everything restarted at once, deck A last: only it knows the playlist (Spotify)."""
    e = env
    e.party.add_fallback("subidy:playlist:fb", "FB", 1)  # deck B sees it empty, like Spotify playlists
    e.a.down = True
    for _ in range(4):
        await e.tick()
    assert e.party.now_playing is None
    e.a.down = False
    e.clock.t += DOWN_RETRY_S
    for _ in range(4):
        await e.tick()
    assert e.party.now_playing is not None and e.party.now_playing.track == FB
