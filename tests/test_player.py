import random
from dataclasses import replace

import httpx
import pytest

from pauliste.fairqueue import FairQueue
from pauliste.models import QueueItem, Track
from pauliste.party import Party
from pauliste.player import Player
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy

SP = Track("spotify:track:aaa", "Dancing Queen", "ABBA", "spotify", 230000)
SP2 = Track("spotify:track:bbb", "Waterloo", "ABBA", "spotify", 170000)
YT = Track("youtube:video:y1", "Song Y1", "Y", "youtube", 200000)
YT2 = Track("youtube:video:y2", "Song Y2", "Y", "youtube", 200000)
YT_DQ = Track("youtube:video:dq", "Dancing Queen", "ABBA", "youtube", 231000)
YT_WL = Track("youtube:video:wl", "Waterloo", "ABBA", "youtube", 171000)
FB_SP = Track("spotify:track:fb", "Fallback Sp", "F", "spotify", 100000)
YT_FB = Track("youtube:video:fb", "Fallback Sp", "F", "youtube", 101000)
FB_SUB = Track("subidy:song:9", "Fallback Sub", "F", "subsonic", 100000)


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
async def env(tmp_path):
    fake = FakeMopidy([SP, SP2, YT, YT2, YT_DQ, YT_WL, FB_SP, YT_FB, FB_SUB])
    fake.playlists = {"spotify:playlist:fb": [FB_SP.uri], "subidy:playlist:fb": [FB_SUB.uri]}
    fake.search_results["youtube:|any=ABBA Dancing Queen"] = [YT_DQ]
    fake.search_results["youtube:|any=ABBA Waterloo"] = [YT_WL]
    fake.search_results["youtube:|any=F Fallback Sp"] = [YT_FB]
    clock = Clock()
    async with httpx.AsyncClient() as http:
        resolver = Resolver(fake, http)
        party = Party(TokenBook(clock=clock), FairQueue(), resolver, Store(tmp_path / "s.json"), clock=clock)
        player = Player(
            party, fake, resolver, ["spotify:playlist:fb", "subidy:playlist:fb"], clock=clock, rng=random.Random(1)
        )
        yield party, fake, player, clock


def link(t: Track) -> str:
    kind, _, id_ = t.uri.split(":")
    return f"https://open.spotify.com/track/{id_}" if kind == "spotify" else f"https://youtu.be/{id_}"


async def play_through(fake, player, clock):
    """Current track plays a bit then ends; the player moves on."""
    await player.tick()  # sees it playing
    clock.t += 1
    fake.finish()
    await player.tick()


async def test_plays_queue_in_fair_order(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    party.join("b", "Bob")
    await party.add("a", link(YT))
    await party.add("a", link(YT2))
    await party.add("b", link(SP))
    await player.tick()
    assert fake.played == [YT.uri]
    assert party.now_playing.track == YT
    await play_through(fake, player, clock)
    assert fake.played == [YT.uri, YT_DQ.uri]
    await play_through(fake, player, clock)
    assert fake.played == [YT.uri, YT_DQ.uri, YT2.uri]


async def test_empty_queue_plays_fallback(env):
    party, fake, player, clock = env
    await player.tick()
    assert fake.played[0] in (YT_FB.uri, FB_SUB.uri)
    assert party.public_state()["now_playing"]["guest_name"] is None
    await play_through(fake, player, clock)
    assert len(fake.played) == 2


async def test_guest_item_waits_for_fallback_track_end(env):
    party, fake, player, clock = env
    await player.tick()
    first = fake.played[0]
    party.join("a", "Alice")
    await party.add("a", link(YT))
    await player.tick()
    clock.t += 30
    fake.position = 30000
    await player.tick()
    assert fake.played == [first]
    fake.finish()
    await player.tick()
    assert fake.played == [first, YT.uri]


async def test_unplayable_track_refunded_and_skipped(env):
    party, fake, player, clock = env
    g = party.join("a", "Alice")
    party.join("b", "Bob")
    await party.add("a", link(YT))
    await party.add("b", link(YT2))
    fake.unplayable = {YT.uri}
    await player.tick()
    assert party.tokens.balance(g.id) == 2
    clock.t += 29
    await player.tick()
    assert fake.played == [YT.uri]
    clock.t += 1
    await player.tick()
    assert fake.played == [YT.uri, YT2.uri]
    assert party.tokens.balance(g.id) == 3
    assert any("Song Y1" in a for a in party.alerts)


async def test_stalled_track_skipped(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    party.join("b", "Bob")
    await party.add("a", link(YT))
    await party.add("b", link(YT2))
    await player.tick()
    await player.tick()
    fake.position = 4000  # it played a little
    await player.tick()
    clock.t += 10
    await player.tick()  # then the position stopped moving while "playing"
    assert fake.played == [YT.uri, YT2.uri]


async def test_tick_survives_mopidy_down(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT))
    fake.down = True
    await player.tick()
    assert party.mopidy_ok is False
    assert len(party.queue) == 1
    fake.down = False
    await player.tick()
    assert party.mopidy_ok is True
    assert fake.played == [YT.uri]


async def test_skip_advances(env):
    party, fake, player, clock = env
    g = party.join("a", "Alice")
    await party.add("a", link(YT))
    await party.add("a", link(YT2))
    await player.tick()
    await player.skip()
    assert fake.played == [YT.uri, YT2.uri]
    assert party.tokens.balance(g.id) == 1  # skip by host is not refunded


async def test_closed_stops_playback(env):
    party, fake, player, clock = env
    await player.tick()
    party.set_closed(True)
    await player.tick()
    assert fake.state_value == "stopped"
    assert party.now_playing is None
    n = len(fake.played)
    await player.tick()
    assert len(fake.played) == n


async def test_restart_replays_now_playing(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT))
    party.set_now_playing(party.pop_next())
    await player.tick()
    assert fake.played == [YT.uri]


async def test_volume(env):
    party, fake, player, clock = env
    await player.set_volume(80)
    assert fake.volume == 80


# ---- final review fixes ------------------------------------------------
import asyncio

from pauliste.mopidy import MopidyError, MopidyLoadError


async def test_mopidy_restart_mid_track_replays_current(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT_DQ))
    await player.tick()
    fake.position = 60000
    clock.t += 1
    await player.tick()
    # Mopidy restarts: empty tracklist, stopped, position 0
    fake.current, fake.state_value, fake.position = None, "stopped", 0
    clock.t += 1
    await player.tick()
    assert fake.played == [YT_DQ.uri, YT_DQ.uri]
    assert party.alerts == []


async def test_mopidy_down_then_up_replays_current(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT))
    await player.tick()
    fake.position = 5000
    clock.t += 1
    await player.tick()
    fake.down = True
    await player.tick()
    fake.down = False
    fake.current, fake.state_value, fake.position = None, "stopped", 0
    await player.tick()
    assert fake.played == [YT.uri, YT.uri]
    assert party.tokens.balance(party.guest("a").id) == 2


async def test_transient_mopidy_error_on_load_keeps_item(env):
    party, fake, player, clock = env
    g = party.join("a", "Alice")
    await party.add("a", link(YT))
    fake.load_errors = [MopidyError("timeout")]
    await player.tick()
    assert fake.played == []
    await player.tick()
    assert fake.played == [YT.uri]
    assert party.tokens.balance(g.id) == 2
    assert party.alerts == []


async def test_unloadable_uri_fails_immediately(env):
    party, fake, player, clock = env
    g = party.join("a", "Alice")
    party.join("b", "Bob")
    await party.add("a", link(YT))
    await party.add("b", link(YT2))
    fake.load_errors = [MopidyLoadError("impossible de charger")]
    await player.tick()
    assert fake.played == [YT2.uri]
    assert party.tokens.balance(g.id) == 3


async def test_timers_start_after_slow_load(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    party.join("b", "Bob")
    await party.add("a", link(YT))
    await party.add("b", link(YT2))

    async def slow():
        clock.t += 9  # yt-dlp resolving the stream

    fake.on_load = slow
    await player.tick()
    fake.on_load = None
    clock.t += 1
    await player.tick()  # playing, position still 0: not a stall yet
    assert fake.played == [YT.uri]
    assert party.alerts == []


async def test_skip_waits_for_running_tick(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    for l in (link(YT), link(YT2), link(SP)):
        await party.add("a", l)
    gate = asyncio.Event()

    async def blocked():
        await gate.wait()

    fake.on_load = blocked
    tick = asyncio.create_task(player.tick())
    await asyncio.sleep(0.01)
    skip = asyncio.create_task(player.skip())
    await asyncio.sleep(0.01)
    assert len(party.queue) == 2  # skip did not pop while tick was loading
    fake.on_load = None
    gate.set()
    await asyncio.gather(tick, skip)
    assert fake.played == [YT.uri, YT2.uri]


async def test_skip_when_mopidy_down_does_not_raise(env):
    party, fake, player, clock = env
    fake.down = True
    await player.skip()


async def test_skip_when_closed_does_nothing(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT))
    party.set_closed(True)
    await player.skip()
    assert fake.played == []


async def test_fallback_comes_from_party_and_reloads_on_change(env):
    party, fake, player, clock = env
    party.add_fallback("subidy:playlist:fb", "Secours", 1)
    player.fallback_uris = []  # env default must not be used once the party has its own list
    await player.tick()
    assert fake.played == [FB_SUB.uri]
    party.remove_fallback("subidy:playlist:fb")
    party.add_fallback("spotify:playlist:fb", "Spotify", 1)
    await play_through(fake, player, clock)
    assert fake.played == [FB_SUB.uri, YT_FB.uri]


async def test_env_fallback_used_when_party_has_none(env):
    party, fake, player, clock = env
    await player.tick()
    assert fake.played[0] in (YT_FB.uri, FB_SUB.uri)


async def test_fallback_track_without_cover_gets_playlist_image(env):
    party, fake, player, clock = env
    party.add_fallback("subidy:playlist:fb", "Secours", 1, image="https://img/secours.jpg")
    await player.tick()
    assert party.now_playing.track.image == "https://img/secours.jpg"
    assert party.public_state()["now_playing"]["image"] == "https://img/secours.jpg"


async def test_fallback_track_keeps_its_own_cover(env):
    party, fake, player, clock = env
    covered = Track("subidy:song:c", "Covered", "F", "subsonic", 100000, image="https://img/own.jpg")
    fake.add(covered)
    fake.playlists["subidy:playlist:c"] = [covered.uri]
    party.add_fallback("subidy:playlist:c", "C", 1, image="https://img/pl.jpg")
    await player.tick()
    assert party.now_playing.track.image == "https://img/own.jpg"


# ---- Spotify tracks play through YouTube --------------------------------
def only_spotify_fallback(party, fake, *tracks, image=None):
    fake.add(*tracks)
    fake.playlists["spotify:playlist:p"] = [t.uri for t in tracks]
    party.add_fallback("spotify:playlist:p", "P", len(tracks), image=image)


async def test_spotify_fallback_plays_through_youtube(env):
    party, fake, player, clock = env
    only_spotify_fallback(party, fake, FB_SP, image="https://img/pl.jpg")
    fake.search_results["youtube:|any=F Fallback Sp"] = [replace(YT_FB, title="fallback sp", image="https://yt/x.jpg")]
    await player.tick()
    assert fake.played == [YT_FB.uri]
    assert party.now_playing.track.title == "Fallback Sp"
    assert party.now_playing.track.image == "https://img/pl.jpg"


async def test_fallback_track_missing_on_youtube_is_skipped(env):
    party, fake, player, clock = env
    missing = Track("spotify:track:none", "Introuvable", "F", "spotify", 100000)
    player.rng = type("NoShuffle", (), {"shuffle": staticmethod(lambda x: None)})()
    only_spotify_fallback(party, fake, missing, FB_SP)
    await player.tick()
    assert fake.played == [YT_FB.uri]
    assert party.alerts == []


async def test_fallback_conversion_is_bounded(env):
    party, fake, player, clock = env
    player.rng = type("NoShuffle", (), {"shuffle": staticmethod(lambda x: None)})()
    only_spotify_fallback(party, fake, *[Track(f"spotify:track:n{i}", f"Absent {i}", "F", "spotify", 100000) for i in range(20)])
    searches, orig = [], fake.search

    async def counting(query, uris):
        searches.append(query["any"][0])
        return await orig(query, uris)

    fake.search = counting
    await player.tick()
    assert searches == [f"F Absent {i}" for i in range(5)]
    await player.tick()
    assert searches == [f"F Absent {i}" for i in range(10)]
    assert fake.played == []


async def test_old_state_with_spotify_items(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT))
    old = {**party.snapshot(), "spotify_down": True}
    old["queue"]["items"][0]["track"] = {k: v for k, v in SP.to_dict().items() if k != "origin"}
    restored = Party.restore(old, party.resolver, party.store, clock)
    player = Player(restored, fake, party.resolver, [], clock=clock)
    await player.tick()
    assert fake.played == [YT_DQ.uri]
    assert restored.now_playing.track.title == "Dancing Queen"


async def test_queued_spotify_item_not_on_youtube(env):
    party, fake, player, clock = env
    g = party.join("a", "Alice")
    party.tokens.spend(g.id)
    party.queue.add(QueueItem("old", Track("spotify:track:none", "Introuvable", "F", "spotify", 1000), g.id, 1.0))
    await party.add("a", link(YT))
    await player.tick()
    await player.tick()
    assert fake.played == [YT.uri]
    assert party.tokens.balance(g.id) == 2
    assert party.alerts == ["Introuvable sur YouTube, passé : Introuvable — F"]


async def test_failed_track_is_refunded_once_when_fallback_search_fails(env):
    party, fake, player, clock = env
    g = party.join("a", "Alice")
    only_spotify_fallback(party, fake, FB_SP)
    await party.add("a", link(YT))
    fake.unplayable = {YT.uri}
    await player.tick()
    orig = fake.search

    async def broken(query, uris):
        raise MopidyError("timeout")

    fake.search = broken
    clock.t += 30
    for _ in range(4):
        await player.tick()
    assert party.tokens.balance(g.id) == 3
    assert len(party.alerts) == 1
    fake.search = orig
    for _ in range(2):
        await player.tick()
    assert fake.played == [YT.uri, YT_FB.uri]


# ---- sound on the laptop: pause while nobody listens ---------------------
class Laptop:
    def __init__(self):
        self.on = True
        self.flushes = 0

    def flush(self):
        self.flushes += 1


@pytest.fixture
def laptop(env):
    party, fake, _, clock = env
    lap = Laptop()
    lap.player = Player(party, fake, party.resolver, [], clock=clock, listening=lambda: lap.on, on_skip=lap.flush)
    return lap


async def test_pauses_when_laptop_leaves_and_resumes_same_track(env, laptop):
    party, fake, _, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT))
    await laptop.player.tick()
    await laptop.player.tick()
    item, since = party.now_playing, party.now_playing_since
    laptop.on = False
    await laptop.player.tick()
    assert fake.state_value == "paused"
    clock.t += 60
    await laptop.player.tick()
    assert party.now_playing == item
    laptop.on = True
    await laptop.player.tick()
    assert fake.state_value == "playing" and fake.played == [YT.uri]
    assert party.now_playing_since == since + 60


async def test_nothing_starts_without_laptop(env, laptop):
    party, fake, _, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT))
    laptop.on = False
    for _ in range(3):
        await laptop.player.tick()
    await laptop.player.skip()
    assert fake.played == [] and len(party.queue) == 1


async def test_no_false_stall_after_long_pause(env, laptop):
    party, fake, _, clock = env
    g = party.join("a", "Alice")
    await party.add("a", link(YT))
    await laptop.player.tick()
    fake.position = 5000
    await laptop.player.tick()
    laptop.on = False
    await laptop.player.tick()
    clock.t += 60
    laptop.on = True
    for _ in range(5):
        await laptop.player.tick()
        clock.t += 1
    assert fake.played == [YT.uri] and party.alerts == [] and party.tokens.balance(g.id) == 2


@pytest.mark.parametrize("seen", [True, False])
async def test_mopidy_restart_while_paused_replays_track(env, laptop, seen):
    party, fake, _, clock = env
    g = party.join("a", "Alice")
    await party.add("a", link(YT))
    await laptop.player.tick()
    if seen:
        await laptop.player.tick()
    laptop.on = False
    await laptop.player.tick()
    fake.current, fake.state_value = None, "stopped"
    clock.t += 60
    await laptop.player.tick()
    laptop.on = True
    await laptop.player.tick()
    assert fake.played == [YT.uri, YT.uri]
    assert party.tokens.balance(g.id) == 2 and party.alerts == []


async def test_skip_while_absent_consumes_one_track(env, laptop):
    party, fake, _, clock = env
    party.join("a", "Alice")
    for t in (YT, YT2, YT_DQ):
        await party.add("a", link(t))
    await laptop.player.tick()
    laptop.on = False
    await laptop.player.tick()
    await laptop.player.skip()
    await laptop.player.tick()
    await laptop.player.tick()
    assert fake.played == [YT.uri, YT2.uri]
    assert fake.state_value == "paused" and len(party.queue) == 1


async def test_skip_flushes_browser_buffer(env, laptop):
    party, fake, _, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT))
    await laptop.player.tick()
    assert laptop.flushes == 0
    await party.add("a", link(YT2))
    seen = []

    async def loading():  # YouTube can take seconds: silence must come before
        seen.append((laptop.flushes, fake.state_value))

    fake.on_load = loading
    await laptop.player.skip()
    assert laptop.flushes == 1 and seen == [(1, "stopped")]


async def test_skip_without_next_track_stops_the_sound(env, laptop):
    party, fake, _, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT))
    await laptop.player.tick()
    await laptop.player.skip()
    assert fake.state_value == "stopped" and party.now_playing is None


async def test_resume_is_retried_when_mopidy_fails(env, laptop):
    party, fake, _, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT))
    await laptop.player.tick()
    laptop.on = False
    await laptop.player.tick()
    laptop.on, orig = True, fake.resume

    async def broken():
        raise MopidyError("timeout")

    fake.resume = broken
    await laptop.player.tick()
    fake.resume = orig
    await laptop.player.tick()
    assert fake.state_value == "playing" and fake.played == [YT.uri] and party.alerts == []


async def test_without_listening_callback_never_pauses(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    await party.add("a", link(YT))
    for _ in range(3):
        await player.tick()
    assert fake.state_value == "playing"


# ---- next tracks loaded ahead, played without a gap -----------------------
async def start_playing(player, clock):
    await player.tick()  # loads
    clock.t += 1
    await player.tick()  # sees it playing, plans the next ones
    await player.tick()  # one fallback track per tick


async def test_next_tracks_are_loaded_ahead(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    for t in (YT, YT2):
        await party.add("a", link(t))
    await start_playing(player, clock)
    assert fake.ahead[0] == YT2.uri
    assert len(fake.ahead) == 2 and fake.ahead[1] in (YT_FB.uri, FB_SUB.uri)  # then the fallback playlist
    assert len(party.queue) == 1 and party.now_playing.track == YT  # nothing consumed yet


async def test_moves_on_without_loading_again(env):
    party, fake, player, clock = env
    g = party.join("a", "Alice")
    for t in (YT, YT2):
        await party.add("a", link(t))
    await start_playing(player, clock)
    fallback = fake.ahead[1]
    fake.flow()
    fake.position = 700
    clock.t += 1
    await player.tick()
    assert party.now_playing.track == YT2 and len(party.queue) == 0
    assert party.now_playing_since == pytest.approx(clock.t - 0.7)
    assert fake.played == [YT.uri, YT2.uri]
    await player.tick()
    assert fake.ahead[0] == fallback and len(fake.tracklist) == 3  # the finished one is gone
    fake.flow()
    await player.tick()
    assert party.now_playing.track.uri == fallback and party.now_playing.guest_id is None
    assert party.alerts == [] and party.tokens.balance(g.id) == 1


async def test_new_track_goes_before_the_fallback_already_loaded(env):
    party, fake, player, clock = env
    await start_playing(player, clock)
    first, second = fake.ahead
    party.join("a", "Alice")
    await party.add("a", link(YT))
    await player.tick()
    assert fake.ahead == [YT.uri, first]


async def test_removed_track_is_unloaded(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    for t in (YT, YT2, YT_DQ):
        await party.add("a", link(t))
    await start_playing(player, clock)
    assert fake.ahead == [YT2.uri, YT_DQ.uri]
    party.remove(party.queue.ordered()[0].id, refund=True)
    await player.tick()
    assert fake.ahead[0] == YT_DQ.uri


async def test_plan_is_stable_near_the_end(env):
    party, fake, player, clock = env
    await start_playing(player, clock)
    ahead = fake.ahead
    party.join("a", "Alice")
    fake.position = 95000  # of 100 s: Mopidy may already have started loading the next one
    await party.add("a", link(YT))
    await player.tick()
    assert fake.ahead == ahead
    fake.flow()
    await player.tick()
    await player.tick()
    assert party.now_playing.track.uri == ahead[0] and fake.ahead[0] == YT.uri


async def test_track_removed_at_the_last_second_is_not_played(env):
    party, fake, player, clock = env
    g = party.join("a", "Alice")
    for t in (YT, YT2, YT_DQ):
        await party.add("a", link(t))
    await start_playing(player, clock)
    fake.position = 199000
    party.remove(party.queue.ordered()[0].id, refund=True)
    await player.tick()
    fake.flow()
    await player.tick()
    assert party.now_playing.track.uri == YT_DQ.uri == fake.current
    assert party.tokens.balance(g.id) == 1


async def test_unplayable_next_track_is_refunded(env):
    party, fake, player, clock = env
    g = party.join("a", "Alice")
    for t in (YT, YT2, YT_DQ):
        await party.add("a", link(t))
    await start_playing(player, clock)
    fake.unplayable = {YT2.uri}
    fake.flow()
    await player.tick()
    assert party.now_playing.track.uri == YT_DQ.uri and len(party.queue) == 0
    assert party.tokens.balance(g.id) == 1 and party.alerts == ["Titre illisible, passé : Song Y2 — Y"]


async def test_mopidy_jumps_over_the_track_it_was_asked_to_play(env):
    party, fake, player, clock = env
    g = party.join("a", "Alice")
    for t in (YT, YT2, YT_DQ):
        await party.add("a", link(t))
    await start_playing(player, clock)
    fake.unplayable = {YT2.uri}
    await player.skip()  # Mopidy cannot play YT2 and goes on by itself
    fake.flow()
    await player.tick()
    assert party.now_playing.track.uri == YT_DQ.uri
    assert party.tokens.balance(g.id) == 1 and len(party.alerts) == 1


async def test_skip_uses_the_loaded_track(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    for t in (YT, YT2, YT_DQ):
        await party.add("a", link(t))
    await start_playing(player, clock)
    tlid = fake.tracklist[1][0]
    await player.skip()
    assert fake.tlid == tlid and party.now_playing.track == YT2
    await player.tick()
    assert fake.ahead[0] == YT_DQ.uri and fake.played == [YT.uri, YT2.uri]


async def test_mopidy_restart_forgets_the_plan(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    for t in (YT, YT2):
        await party.add("a", link(t))
    await start_playing(player, clock)
    fake.tracklist, fake.tlid, fake.current, fake.state_value = [], None, None, "stopped"
    await player.tick()
    assert fake.played == [YT.uri, YT.uri]
    await player.tick()
    assert fake.ahead[0] == YT2.uri
    fake.tracklist, fake.state_value = [], "stopped"  # lost again, right at the end
    fake.position = 199000
    await player.tick()
    assert fake.played == [YT.uri, YT.uri, YT2.uri]


async def test_unloadable_next_track_is_left_to_the_normal_path(env):
    party, fake, player, clock = env
    party.join("a", "Alice")
    for t in (YT, YT2):
        await party.add("a", link(t))
    del fake.library[YT2.uri]
    await start_playing(player, clock)
    await player.tick()
    assert fake.ahead == [] and len(party.queue) == 1


async def test_changed_fallback_playlist_replaces_the_loaded_track(env):
    party, fake, player, clock = env
    await start_playing(player, clock)
    fake.playlists["youtube:playlist:n"] = [YT2.uri]
    party.add_fallback("youtube:playlist:n", "N", 1)
    await player.tick()
    await player.tick()
    assert set(fake.ahead) == {YT2.uri}


async def test_missing_fallback_is_not_searched_at_every_tick(env):
    party, fake, player, clock = env
    only_spotify_fallback(party, fake, *[Track(f"spotify:track:n{i}", f"Absent {i}", "F", "spotify", 100000) for i in range(20)])
    party.join("a", "Alice")
    await party.add("a", link(YT))
    await start_playing(player, clock)
    n = len(fake.lookups)
    for _ in range(10):
        fake.position += 1000
        clock.t += 1
        await player.tick()
    assert len(fake.lookups) == n


async def test_transition_while_the_laptop_leaves_is_not_lost(env, laptop):
    party, fake, _, clock = env
    party.join("a", "Alice")
    for t in (YT, YT2, YT_DQ):
        await party.add("a", link(t))
    await start_playing(laptop.player, clock)
    laptop.on = False
    fake.flow()
    await laptop.player.tick()
    assert fake.state_value == "paused"
    clock.t += 60
    laptop.on = True
    for _ in range(3):
        await laptop.player.tick()
    assert party.now_playing.track == YT2 and len(party.queue) == 1 and party.alerts == []


async def test_missing_fallback_does_not_delay_the_queue(env):
    party, fake, player, clock = env
    only_spotify_fallback(party, fake, *[Track(f"spotify:track:n{i}", f"Absent {i}", "F", "spotify", 100000) for i in range(20)])
    party.join("a", "Alice")
    await party.add("a", link(YT))
    await party.add("a", link(YT2))
    await start_playing(player, clock)
    n = len(fake.lookups)
    for _ in range(5):
        fake.position += 1000
        clock.t += 1
        await player.tick()
    assert len(fake.lookups) == n and fake.ahead == [YT2.uri]
    await party.add("a", link(YT_DQ))
    await player.tick()
    assert fake.ahead == [YT2.uri, YT_DQ.uri]


async def test_next_track_slow_to_arrive_does_not_blame_the_finished_one(env):
    party, fake, player, clock = env
    g = party.join("a", "Alice")
    for t in (YT, YT2):
        await party.add("a", link(t))
    await start_playing(player, clock)
    fake.position = 199800  # of 200 s, and Mopidy waits for the next one's audio
    await player.tick()
    clock.t += 10
    await player.tick()
    assert party.now_playing.track == YT2 and party.alerts == []
    assert party.tokens.balance(g.id) == 1


async def test_skip_of_a_track_already_over_does_nothing(env):
    """The laptop is a few seconds behind: the host may still hear the previous track."""
    party, fake, player, clock = env
    party.join("a", "Alice")
    for t in (YT, YT2, YT_DQ):
        await party.add("a", link(t))
    await start_playing(player, clock)
    heard = party.now_playing.id
    fake.flow()
    await player.tick()
    assert party.now_playing.track == YT2
    assert await player.skip(heard) is False
    assert party.now_playing.track == YT2 and fake.played == [YT.uri, YT2.uri]
    assert await player.skip(party.now_playing.id) is True
    assert party.now_playing.track == YT_DQ


async def test_refused_by_youtube_is_skipped_at_once(env, tmp_path):
    import json as j
    from pauliste.refusals import Refusals
    party, fake, player, clock = env[:4]
    bad = Track("youtube:video:HtVdAasjOgU", "Interdit", "X", "youtube", 100000)
    fake.add(bad)
    fake.unplayable.add(bad.uri)
    (tmp_path / "a.json").write_text(j.dumps({"refused": {"HtVdAasjOgU": ["region", 50.0]}}))
    player.refusals, player.wall = Refusals(tmp_path), lambda: 40.0
    party.join("d", "D")
    assert (await party.add_uri("d", bad.uri)).ok
    await player.tick()
    await player.tick()
    assert party.alerts == ["Titre illisible (vidéo bloquée dans ce pays), passé : Interdit — X"]
    assert party.now_playing is None or party.now_playing.track != bad


# ---- a backup playlist removed or added: only what changed is read again -------------------
def two_playlists(party, fake):
    """Two playlists of three tracks each; returns the list of the playlists read."""
    for name in ("p", "q"):
        tracks = [Track(f"youtube:video:{name}{i}", f"{name} {i}", name, "youtube", 100000) for i in range(3)]
        fake.library.update({t.uri: t for t in tracks})
        fake.playlists[f"youtube:playlist:{name}"] = [t.uri for t in tracks]
        party.add_fallback(f"youtube:playlist:{name}", name.upper(), 3)
    read, expand = [], fake.expand

    async def spy(uri):
        read.append(uri)
        return await expand(uri)
    fake.expand = spy
    return read


async def test_removing_a_playlist_does_not_read_the_others_again(env):
    party, fake, player, clock = env
    read = two_playlists(party, fake)
    await start_playing(player, clock)
    await player.tick()
    await player.tick()
    read.clear()
    party.remove_fallback("youtube:playlist:p")
    for _ in range(3):
        await player.tick()
    assert read == []
    assert fake.ahead and all(uri.startswith("youtube:video:q") for uri in fake.ahead)


async def test_next_track_of_a_kept_playlist_stays(env):
    party, fake, player, clock = env
    two_playlists(party, fake)
    await start_playing(player, clock)
    await player.tick()
    await player.tick()
    kept = party.auto_next
    party.remove_fallback("youtube:playlist:p" if kept.playlist == "Q" else "youtube:playlist:q")
    assert party.auto_next == kept
    await player.tick()
    assert party.auto_next == kept


async def test_next_track_of_a_removed_playlist_is_no_longer_announced(env):
    party, fake, player, clock = env
    two_playlists(party, fake)
    await start_playing(player, clock)
    await player.tick()
    gone = party.auto_next.playlist
    party.remove_fallback(f"youtube:playlist:{gone.lower()}")
    assert party.auto_next is None  # at once, before the player has looked for another
    await player.tick()
    assert party.auto_next.playlist != gone


async def test_adding_a_playlist_reads_only_that_one(env):
    party, fake, player, clock = env
    read = two_playlists(party, fake)
    await start_playing(player, clock)
    await player.tick()
    fake.playlists["youtube:playlist:n"] = [YT2.uri]
    read.clear()
    party.add_fallback("youtube:playlist:n", "N", 1)
    for _ in range(3):
        await player.tick()
    assert set(read) <= {"youtube:playlist:n"}
    seen = {i.playlist for i in player._reserve}
    while "N" not in seen and len(read) <= 1:  # it comes before the others are read again
        seen.add((await player._next_fallback()).playlist)
    assert "N" in seen and read == ["youtube:playlist:n"]


async def test_playlist_removed_during_a_slow_search_is_not_played(env):
    party, fake, player, _ = env
    two_playlists(party, fake)
    lookup = fake.lookup

    async def slow(uri):
        party.remove_fallback("youtube:playlist:p")
        return await lookup(uri)
    fake.lookup = slow
    assert (await player._next_fallback()).playlist == "Q"


async def test_volume_asked_while_mopidy_is_busy_is_set_afterwards(env):
    party, fake, player, clock = env
    fake.busy = True
    assert await player.set_volume(80) is False
    fake.busy = False
    await player.tick()
    assert fake.volume == 80
