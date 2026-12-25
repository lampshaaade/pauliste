import asyncio
import json

import httpx
import pytest

from pauliste.fairqueue import FairQueue
from pauliste.models import QueueItem, Track
from pauliste.party import Party
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy

SP = Track("spotify:track:aaa", "Dancing Queen", "ABBA", "spotify", 230000)
SP2 = Track("spotify:track:bbb", "Waterloo", "ABBA", "spotify", 170000)
YT_DQ = Track("youtube:video:dq", "Dancing Queen", "ABBA", "youtube", 231000)
YT_WL = Track("youtube:video:wl", "Waterloo", "ABBA", "youtube", 171000)
LINK = "https://open.spotify.com/track/aaa?si=1"
LINK2 = "https://open.spotify.com/track/bbb"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t



@pytest.fixture
async def env(tmp_path):
    fake = FakeMopidy([SP, SP2, YT_DQ, YT_WL])
    fake.search_results["youtube:|any=ABBA Dancing Queen"] = [YT_DQ]
    fake.search_results["youtube:|any=ABBA Waterloo"] = [YT_WL]
    clock = Clock()
    async with httpx.AsyncClient() as http:
        resolver = Resolver(fake, http)
        party = Party(TokenBook(clock=clock), FairQueue(), resolver, Store(tmp_path / "state.json"), clock=clock)
        yield party, fake, clock, tmp_path


async def test_add_success_debits_and_queues(env):
    party, fake, clock, _ = env
    party.join("dev1", "Alice")
    res = await party.add("dev1", f"Écoute ça {LINK}")
    assert res.ok and res.error is None
    assert res.balance == 2
    assert res.item.track.uri == YT_DQ.uri
    assert [i.id for i in party.queue.ordered()] == [res.item.id]


async def test_add_no_tokens_does_not_resolve(env):
    party, fake, clock, _ = env
    g = party.join("dev1", "Alice")
    party.tokens.grant(g.id, -3)
    fake.lookups.clear()
    res = await party.add("dev1", LINK)
    assert not res.ok and res.error == "no_tokens"
    assert fake.lookups == []
    assert res.seconds_to_next == 1200


async def test_unknown_link_no_debit(env):
    party, *_ = env
    party.join("dev1", "Alice")
    res = await party.add("dev1", "https://example.com/x")
    assert res.error == "unknown_link" and res.balance == 3
    res = await party.add("dev1", "pas de lien")
    assert res.error == "no_link" and res.balance == 3


async def test_album_no_debit(env):
    party, *_ = env
    party.join("dev1", "Alice")
    res = await party.add("dev1", "https://open.spotify.com/album/x")
    assert res.error == "not_a_track" and res.balance == 3


async def test_not_found_no_debit(env):
    party, *_ = env
    party.join("dev1", "Alice")
    res = await party.add("dev1", "https://open.spotify.com/track/missing")
    assert res.error == "not_found" and res.balance == 3


async def test_duplicate_pending_uri_rejected_without_debit(env):
    party, *_ = env
    party.join("dev1", "Alice")
    party.join("dev2", "Bob")
    r1, r2 = await asyncio.gather(party.add("dev1", LINK), party.add("dev1", LINK))
    assert sorted([r1.ok, r2.ok]) == [False, True]
    assert {r1.error, r2.error} == {None, "duplicate"}
    assert party.tokens.balance(party.guest("dev1").id) == 2
    r3 = await party.add("dev2", LINK)
    assert r3.error == "duplicate"
    assert len(party.queue) == 1


async def test_spotify_and_youtube_links_are_duplicates(env):
    party, *_ = env
    party.join("dev1", "Alice")
    assert (await party.add("dev1", LINK)).ok
    assert (await party.add("dev1", "https://youtu.be/dq")).error == "duplicate"


async def test_official_video_of_queued_song_is_duplicate(env):
    party, fake, *_ = env
    party.join("dev1", "Alice")
    g = party.join("dev2", "Bob")
    fake.add(Track("youtube:video:clip", "ABBA - Dancing Queen (Official Video)", "AbbaVEVO", "youtube", 225000))
    assert (await party.add("dev1", LINK)).ok
    assert (await party.add("dev2", "https://youtu.be/clip")).error == "duplicate"
    party.set_now_playing(party.pop_next())
    assert (await party.add("dev2", "https://youtu.be/clip")).error == "duplicate"
    assert party.tokens.balance(g.id) == 3


async def test_same_spotify_link_is_duplicate_when_youtube_answers_differently(env):
    party, fake, *_ = env
    party.join("dev1", "Alice")
    assert (await party.add("dev1", LINK)).ok
    fake.search_results["youtube:|any=ABBA Dancing Queen"] = [Track("youtube:video:other", "Dancing Queen", "ABBA", "youtube", 230000)]
    assert (await party.add("dev1", LINK)).error == "duplicate"


async def test_no_youtube_version_keeps_token(env):
    party, fake, *_ = env
    party.join("dev1", "Alice")
    fake.search_results.clear()
    res = await party.add("dev1", LINK)
    assert res.error == "no_youtube" and res.balance == 3
    assert len(party.queue) == 0


async def test_unknown_device_rejected(env):
    party, *_ = env
    res = await party.add("ghost", LINK)
    assert res.error == "no_guest"


async def test_banned_guest_rejected(env):
    party, *_ = env
    g = party.join("dev1", "Alice")
    party.ban(g.id, True)
    res = await party.add("dev1", LINK)
    assert res.error == "banned"


async def test_remove_refunds(env):
    party, *_ = env
    g = party.join("dev1", "Alice")
    res = await party.add("dev1", LINK)
    assert party.remove(res.item.id) is True
    assert party.tokens.balance(g.id) == 3
    assert len(party.queue) == 0
    assert party.remove("nope") is False


async def test_refund_failed(env):
    party, *_ = env
    g = party.join("dev1", "Alice")
    res = await party.add("dev1", LINK)
    item = party.pop_next()
    party.refund_failed(item)
    assert party.tokens.balance(g.id) == 3
    party.refund_failed(QueueItem("f", SP, None, 0))  # fallback: no-op


async def test_join_rename_and_validation(env):
    party, *_ = env
    g = party.join("dev1", "  Alice ")
    assert g.name == "Alice"
    g2 = party.join("dev1", "Alicia")
    assert g2.id == g.id and g2.name == "Alicia"
    assert party.guest("dev1").name == "Alicia"
    assert party.guest("devX") is None
    for bad in ["", "   ", "x" * 25]:
        with pytest.raises(ValueError):
            party.join("dev2", bad)


async def test_guest_id_is_not_device_token(env):
    party, *_ = env
    g = party.join("dev1", "Alice")
    assert g.id != "dev1"
    assert "dev1" not in str(party.public_state())
    assert "dev1" not in str(party.host_state())


async def test_subscriber_receives_state_on_add(env):
    party, *_ = env
    party.join("dev1", "Alice")
    q = party.subscribe()
    await party.add("dev1", LINK)
    state = await asyncio.wait_for(q.get(), 1)
    while not q.empty():
        state = q.get_nowait()
    state = json.loads(state)  # serialized once, for every page listening
    assert state["queue"][0]["title"] == "Dancing Queen"
    assert state["queue"][0]["guest_name"] == "Alice"
    party.unsubscribe(q)


async def test_public_state_shape(env):
    party, *_ = env
    party.join("dev1", "Alice")
    await party.add("dev1", LINK)
    item = party.pop_next()
    party.set_now_playing(item)
    s = party.public_state()
    assert s["now_playing"]["title"] == "Dancing Queen"
    assert s["queue"] == []
    assert s["closed"] is False


async def test_host_state_lists_guests(env):
    party, *_ = env
    g = party.join("dev1", "Alice")
    h = party.host_state()
    assert h["guests"] == [{"id": g.id, "name": "Alice", "banned": False, "balance": 3, "seconds_to_next": 1200}]
    assert h["settings"] == {"initial": 3, "refill_minutes": 20, "cap": 5, "fade_s": 6.0, "max_minutes": 10, "normalize": True, "tight": False}
    party.configure(4, 10, 6)
    assert party.host_state()["settings"] == {"initial": 4, "refill_minutes": 10, "cap": 6, "fade_s": 6.0, "max_minutes": 10, "normalize": True, "tight": False}


async def test_grant(env):
    party, *_ = env
    g = party.join("dev1", "Alice")
    party.grant(g.id, 2)
    assert party.tokens.balance(g.id) == 5


async def test_snapshot_roundtrip_restores_party(env):
    party, fake, clock, tmp = env
    a = party.join("dev1", "Alice")
    b = party.join("dev2", "Bob")
    await party.add("dev1", LINK)
    await party.add("dev2", LINK2)
    party.set_now_playing(party.pop_next())
    party.ban(b.id, True)
    clock.t += 100
    restored = Party.restore(Store(tmp / "state.json").load(), party.resolver, Store(tmp / "state.json"), clock=clock)
    assert restored.guest("dev1").id == a.id
    assert restored.guest("dev2").banned
    assert restored.tokens.balance(a.id) == 2
    assert restored.tokens.seconds_to_next(a.id) == 1100
    assert [i.id for i in restored.queue.ordered()] == [i.id for i in party.queue.ordered()]
    assert restored.queue.played_count(a.id) == 1
    assert restored.now_playing.id == party.now_playing.id


async def test_add_when_mopidy_down_returns_unavailable(env):
    party, fake, clock, _ = env
    g = party.join("dev1", "Alice")
    fake.down = True
    res = await party.add("dev1", LINK)
    assert res.error == "unavailable"
    assert party.tokens.balance(g.id) == 3


async def test_fallback_playlists_add_remove_and_persist(env):
    party, fake, clock, tmp = env
    assert party.fallback == []
    party.add_fallback("spotify:playlist:p", "Ma playlist", 12)
    party.add_fallback("subidy:playlist:9", "Secours", 30)
    party.add_fallback("spotify:playlist:p", "Ma playlist", 12)  # no duplicate
    assert [f["uri"] for f in party.fallback] == ["spotify:playlist:p", "subidy:playlist:9"]
    assert party.host_state()["fallback"][1] == {"uri": "subidy:playlist:9", "name": "Secours", "count": 30, "image": None}
    v = party.fallback_version
    assert party.remove_fallback("spotify:playlist:p") is True
    assert party.fallback_version > v
    assert party.remove_fallback("nope") is False
    restored = Party.restore(Store(tmp / "state.json").load(), party.resolver, Store(tmp / "state.json"), clock=clock)
    assert [f["uri"] for f in restored.fallback] == ["subidy:playlist:9"]


async def test_fallback_not_in_public_state(env):
    party, *_ = env
    party.add_fallback("spotify:playlist:p", "Ma playlist", 12)
    assert "fallback" not in party.public_state()


async def test_spotify_down_is_gone(env):
    party, *_ = env
    assert "spotify_down" not in party.public_state() and "spotify_down" not in party.snapshot()


async def test_fallback_keeps_image(env):
    party, *_ = env
    party.add_fallback("spotify:playlist:p", "Ma playlist", 12, image="https://img/p.jpg")
    assert party.host_state()["fallback"][0]["image"] == "https://img/p.jpg"
    party.add_fallback("subidy:playlist:9", "Secours", 3)
    assert party.host_state()["fallback"][1]["image"] is None


async def test_add_by_uri(env):
    party, fake, *_ = env
    g = party.join("dev1", "Alice")
    res = await party.add_uri("dev1", SP.uri)
    assert res.ok and res.item.track.uri == YT_DQ.uri and res.balance == 2
    assert (await party.add_uri("dev1", SP.uri)).error == "duplicate"
    assert (await party.add_uri("dev1", "file:///etc/passwd")).error == "unsupported"
    assert (await party.add_uri("dev1", "spotify:track:missing")).error == "not_found"
    assert party.tokens.balance(g.id) == 2


async def test_add_by_uri_checks_tokens_and_ban(env):
    party, *_ = env
    g = party.join("dev1", "Alice")
    party.tokens.grant(g.id, -3)
    assert (await party.add_uri("dev1", SP.uri)).error == "no_tokens"
    party.ban(g.id, True)
    assert (await party.add_uri("dev1", SP.uri)).error == "banned"


async def test_theme_default_set_and_persist(env):
    party, fake, clock, tmp = env
    assert party.public_state()["theme"] == "neon"
    assert party.set_theme("retro") is True
    assert party.public_state()["theme"] == "retro"
    assert party.set_theme("../evil") is False
    assert party.public_state()["theme"] == "retro"
    restored = Party.restore(party.snapshot(), party.resolver, party.store, clock)
    assert restored.public_state()["theme"] == "retro"


async def test_now_playing_since_for_the_screen_timer(env):
    party, fake, clock, _ = env
    from pauliste.models import QueueItem

    item = QueueItem("i1", SP, None, clock())
    party.set_now_playing(item)
    started = party.public_state()["now_playing_since"]
    assert started == clock()
    clock.t += 30
    party.set_now_playing(item)  # same item replayed after a Mopidy restart: timer kept
    assert party.public_state()["now_playing_since"] == started
    assert party.public_state()["server_time"] == clock()
    party.set_now_playing(QueueItem("i2", SP2, None, clock()))
    assert party.public_state()["now_playing_since"] == clock()
    party.set_now_playing(None)
    assert party.public_state()["now_playing_since"] is None


async def test_player_connected_alerts_once(env):
    party, *_ = env
    assert party.player_connected is None
    party.set_player_connected(False)
    assert party.alerts == []
    party.set_player_connected(True)
    party.set_player_connected(False)
    party.set_player_connected(False)
    assert party.alerts == ["Aucun lecteur connecté — musique en pause"]
    assert "player_connected" not in party.snapshot()


async def test_fade_defaults_to_6_and_is_saved(env):
    party, fake, clock, tmp = env
    assert party.fade_s == 6 and party.host_state()["settings"]["fade_s"] == 6
    party.set_fade(8)
    restored = Party.restore(Store(tmp / "state.json").load(), party.resolver, Store(tmp / "state.json"), clock=clock)
    assert restored.fade_s == 8
    old = Store(tmp / "state.json").load()
    del old["fade_s"]
    assert Party.restore(old, party.resolver, Store(tmp / "state.json"), clock=clock).fade_s == 6


async def test_fade_is_clamped(env):
    party, *_ = env
    party.set_fade(-3)
    assert party.fade_s == 0
    party.set_fade(40)
    assert party.fade_s == 12


# ---- a guest takes a track back ------------------------------------------------
async def test_guest_cancels_own_track_and_gets_token_back(env):
    party, *_ = env
    party.join("dev1", "Alice")
    item = (await party.add("dev1", LINK)).item
    g = party.guest("dev1")
    assert party.tokens.balance(g.id) == 2
    assert party.cancel("dev1", item.id) is None
    assert len(party.queue) == 0
    assert party.tokens.balance(g.id) == 3


async def test_guest_cannot_cancel_someone_elses_track(env):
    party, *_ = env
    party.join("dev1", "Alice")
    party.join("dev2", "Bob")
    item = (await party.add("dev1", LINK)).item
    assert party.cancel("dev2", item.id) == "not_yours"
    assert party.cancel("nobody", item.id) == "no_guest"
    assert party.cancel("dev2", "missing") == "not_yours"
    assert len(party.queue) == 1


async def test_guest_cannot_cancel_the_track_already_loaded_next(env):
    party, *_ = env
    party.join("dev1", "Alice")
    item = (await party.add("dev1", LINK)).item
    party.queue.pin(item.id)
    assert party.cancel("dev1", item.id) == "too_late"
    assert len(party.queue) == 1


async def test_mine_lists_positions_and_what_waits_for_the_host(env):
    party, fake, *_ = env
    long = Track("youtube:video:mix", "Mix d'une heure", "DJ", "youtube", 3_600_000)
    fake.add(long)
    party.join("dev1", "Alice")
    party.join("dev2", "Bob")
    await party.add("dev2", LINK2)
    a = (await party.add("dev1", LINK)).item
    m = (await party.add_uri("dev1", long.uri)).item
    mine = party.mine(party.guest("dev1").id)
    assert [(x["id"], x["position"], x["approval"]) for x in mine] == [(a.id, 2, False), (m.id, None, True)]


# ---- long tracks wait for the host ----------------------------------------------
@pytest.fixture
def long_track(env):
    party, fake, *_ = env
    t = Track("youtube:video:mix", "Mix d'une heure", "DJ", "youtube", 11 * 60_000)
    fake.add(t)
    return t


async def test_long_track_waits_for_approval_and_costs_a_token(env, long_track):
    party, *_ = env
    party.join("dev1", "Alice")
    res = await party.add_uri("dev1", long_track.uri)
    assert res.ok and res.approval and res.balance == 2
    assert len(party.queue) == 0
    assert [i.id for i in party.approvals] == [res.item.id]
    assert party.host_state()["approvals"][0]["title"] == "Mix d'une heure"
    assert party.public_state()["approvals"] == 1


async def test_host_approves_long_track(env, long_track):
    party, *_ = env
    party.join("dev1", "Alice")
    item = (await party.add_uri("dev1", long_track.uri)).item
    assert party.approve(item.id, True)
    assert [i.id for i in party.queue.ordered()] == [item.id]
    assert party.approvals == []
    assert not party.approve(item.id, True)  # already decided


async def test_host_refuses_long_track_and_refunds(env, long_track):
    party, *_ = env
    g = party.join("dev1", "Alice")
    item = (await party.add_uri("dev1", long_track.uri)).item
    assert party.approve(item.id, False)
    assert len(party.queue) == 0 and party.approvals == []
    assert party.tokens.balance(g.id) == 3


async def test_no_limit_and_unknown_length_go_straight_in(env, long_track):
    party, fake, *_ = env
    party.join("dev1", "Alice")
    party.set_max_minutes(0)
    assert not (await party.add_uri("dev1", long_track.uri)).approval
    party.set_max_minutes(10)
    unknown = Track("youtube:video:unk", "Sans durée", "X", "youtube", None)
    fake.add(unknown)
    assert not (await party.add_uri("dev1", unknown.uri)).approval
    assert len(party.queue) == 2


async def test_track_waiting_for_approval_counts_as_duplicate(env, long_track):
    party, *_ = env
    party.join("dev1", "Alice")
    party.join("dev2", "Bob")
    await party.add_uri("dev1", long_track.uri)
    assert (await party.add_uri("dev2", long_track.uri)).error == "duplicate"


async def test_guest_cancels_track_waiting_for_approval(env, long_track):
    party, *_ = env
    g = party.join("dev1", "Alice")
    item = (await party.add_uri("dev1", long_track.uri)).item
    assert party.cancel("dev1", item.id) is None
    assert party.approvals == [] and party.tokens.balance(g.id) == 3


async def test_approvals_limit_and_normalize_survive_a_restart(env, long_track):
    party, _, clock, tmp = env
    party.join("dev1", "Alice")
    item = (await party.add_uri("dev1", long_track.uri)).item
    party.set_max_minutes(8)
    party.set_normalize(False)
    restored = Party.restore(Store(tmp / "state.json").load(), party.resolver, Store(tmp / "state.json"), clock=clock)
    assert [i.id for i in restored.approvals] == [item.id]
    assert restored.max_minutes == 8 and restored.normalize is False
    old = Store(tmp / "state.json").load()
    for key in ("approvals", "max_minutes", "normalize"):
        del old[key]
    older = Party.restore(old, party.resolver, Store(tmp / "state.json"), clock=clock)
    assert older.approvals == [] and older.max_minutes == 10 and older.normalize is True


# ---- grouped writes ----------------------------------------------------------------
class CountingStore(Store):
    def __init__(self, path):
        super().__init__(path)
        self.writes = 0

    def save(self, d):
        self.writes += 1
        super().save(d)


async def test_changes_in_a_burst_make_one_write(env, tmp_path):
    party, *_ = env
    party.store = store = CountingStore(tmp_path / "grouped.json")
    party.save_delay = 0.05
    for n in range(20):
        party.join(f"dev{n}", f"Invité {n}")
    assert store.writes == 0
    await asyncio.sleep(0.1)
    assert store.writes == 1
    assert len(store.load()["guests"]) == 20


async def test_flush_writes_at_once(env, tmp_path):
    party, *_ = env
    party.store = store = CountingStore(tmp_path / "grouped.json")
    party.save_delay = 10
    party.join("dev1", "Alice")
    party.flush()
    assert store.writes == 1 and store.load()["guests"][0]["name"] == "Alice"
    await asyncio.sleep(0)
    party.join("dev2", "Bob")  # a new timer after the flush
    party.flush()
    assert store.writes == 2


async def test_guest_is_told_that_a_track_could_not_be_played(env):
    party, _, clock, tmp = env
    g, other = party.join("dev1", "Alice"), party.join("dev2", "Bob")
    await party.add("dev1", LINK)
    item = party.pop_next()
    party.refund_failed(item, "age")
    (told,) = party.mine(g.id)
    assert told["failed"] and told["reason"] == "limite d'âge" and party.mine(other.id) == []
    assert party.public_state()["failed"] == [item.id]
    restored = Party.restore(Store(tmp / "state.json").load(), party.resolver, party.store, clock=clock)
    assert restored.mine(g.id) == party.mine(g.id)
    assert party.cancel("dev2", item.id) == "not_yours"
    assert party.cancel("dev1", item.id) is None  # read: hidden, not refunded again
    assert party.mine(g.id) == [] and party.tokens.balance(g.id) == 3
    for n in range(5):
        party.refund_failed(QueueItem(f"x{n}", SP, g.id, 0))
    assert [m["id"] for m in party.mine(g.id)] == ["x2", "x3", "x4"]


async def test_remove_guest_forgets_them_and_their_waiting_tracks(env):
    party, *_ = env
    a, b = party.join("dev1", "Alice"), party.join("dev2", "Bob")
    await party.add("dev1", LINK)
    await party.add("dev2", LINK2)
    assert party.remove_guest(a.id) and not party.remove_guest(a.id)
    assert party.guest("dev1") is None and [g.id for g in party.guests.values()] == [b.id]
    assert [i.guest_id for i in party.queue.ordered()] == [b.id]
    saved = party.snapshot()
    assert a.id not in saved["tokens"]["accounts"] and "dev1" not in saved["devices"]
    assert (await party.add("dev1", LINK)).error == "no_guest"
    assert party.join("dev1", "Alice").id != a.id  # may come back, as somebody new


async def test_remove_guest_while_their_track_plays(env):
    party, *_ = env
    a = party.join("dev1", "Alice")
    await party.add("dev1", LINK)
    item = party.pop_next()
    party.set_now_playing(item)
    party.remove_guest(a.id)
    assert party.public_state()["now_playing"]["id"] == item.id  # goes on
    party.refund_failed(item)  # no account opened again
    assert a.id not in party.snapshot()["tokens"]["accounts"]


async def test_guest_removed_while_their_track_is_looked_up(env):
    party, *_ = env
    a = party.join("dev1", "Alice")

    async def slow():
        party.remove_guest(a.id)
        return YT_DQ

    assert (await party._add_resolved(a.id, slow())).error == "no_guest"
    assert not len(party.queue) and a.id not in party.snapshot()["tokens"]["accounts"]


async def test_clear_guests_keeps_the_blocked_ones(env):
    party, *_ = env
    party.join("dev1", "Alice")
    b = party.join("dev2", "Bob")
    party.join("dev3", "Chloe")
    party.ban(b.id, True)
    before = party.public_state()["removals"]
    assert party.clear_guests() == 2
    assert list(party.guests) == [b.id] and party.guest("dev2").banned
    assert party.public_state()["removals"] > before  # guests' pages ask who they are again
