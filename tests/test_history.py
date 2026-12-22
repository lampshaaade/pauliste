import asyncio
import csv
import io

import httpx
import pytest
import respx

from pauliste.exports import YouTubeMatcher, playlist_links, to_csv, to_text, youtube_id
from pauliste.fairqueue import FairQueue
from pauliste.history import GAP_S, History
from pauliste.models import QueueItem, Track
from pauliste.mopidy import MopidyError, track_from_mopidy
from pauliste.party import Party
from pauliste.player import Player
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from pauliste.youtube_account import AccountError, YouTubeAccount
from tests.fakes import FakeMopidy

A = Track("youtube:video:aaaaaaaaaaa", "Get Lucky", "Daft Punk", "youtube", 200000, album="Random Access Memories")
B = Track("youtube:video:bbbbbbbbbbb", "Waterloo", "ABBA", "youtube", 200000)
G = Track("subidy:song:12", "Gwerz", "Denez", "subsonic", 200000)


class Clock:
    t = 1_000_000.0

    def __call__(self):
        return self.t


@pytest.fixture
def h(tmp_path):
    return History(tmp_path / "history.db")


def item(i, track=A, guest=None, playlist=None):
    return QueueItem(i, track, guest, 0.0, playlist)


def play(h, i, at, track=A, **kw):
    h.start(item(i, track, **kw), at, "Yann" if kw.get("guest") else None)
    h.finish(at + 200)


def ids(rows):
    return [r["id"] for r in rows]


def test_history_keeps_everything_asked_for(h):
    play(h, "1", 1000, guest="g1")
    play(h, "2", 1300, B, playlist="Bal du samedi")
    two, one = h.tracks(h.current_evening())
    assert (one["title"], one["artist"], one["album"], one["played_at"], one["guest_name"], one["playlist"]) == (
        "Get Lucky", "Daft Punk", "Random Access Memories", 1000, "Yann", None)
    assert (two["guest_name"], two["playlist"]) == (None, "Bal du samedi")


def test_the_track_playing_is_not_in_the_history_yet(h):
    h.start(item("1"), 1000, None)
    assert h.tracks(h.current_evening()) == []
    h.finish(1200)
    assert ids(h.tracks(h.current_evening())) == ["1"]


def test_a_dropped_track_leaves_the_history_but_keeps_its_likes(h):
    h.start(item("1"), 1000, None)
    assert h.like("g1", "1", True, 1010)
    h.finish(1020)
    h.drop("1", "skipped")
    assert h.tracks(h.current_evening()) == []
    assert ids(h.liked_by("g1")) == ["1"]
    assert not h.like("g2", "1", True, 1030)  # no longer offered
    assert h.like("g1", "1", False, 1030) and h.liked_by("g1") == []


def test_likes_only_on_tracks_that_were_played_and_one_each(h):
    assert not h.like("g1", "upcoming", True, 1)
    play(h, "1", 1000)
    for g in ("g1", "g1", "g2"):
        assert h.like(g, "1", True, 1300)
    assert h.tracks(h.current_evening(), "g1")[0]["likes"] == 2
    assert h.tracks(h.current_evening(), "g1")[0]["liked"] is True
    assert h.tracks(h.current_evening(), "g3")[0]["liked"] is False


def test_a_song_liked_twice_is_exported_once(h):
    play(h, "1", 1000)
    play(h, "2", 2000)
    h.like("g1", "1", True, 1), h.like("g1", "2", True, 2)
    assert len(h.liked_by("g1")) == 1


def test_a_replay_after_a_restart_is_the_same_play(h, tmp_path):
    h.start(item("1"), 1000, None)
    again = History(tmp_path / "history.db")
    again.start(item("1"), 1100, None)
    again.finish(1300)
    assert [r["played_at"] for r in again.tracks(again.current_evening())] == [1000]


def test_a_new_evening_starts_after_a_long_silence(h):
    play(h, "1", 1000)
    play(h, "2", 1200 + GAP_S - 1)
    play(h, "3", 1200 + GAP_S - 1 + 200 + GAP_S + 1)
    evenings = h.evenings()
    assert [e["count"] for e in evenings] == [1, 2]
    assert ids(h.tracks(h.current_evening())) == ["3"]
    assert ids(h.tracks(evenings[1]["id"])) == ["2", "1"]


def test_a_broken_database_never_stops_the_music(h):
    h._db.close()
    h.start(item("1"), 1000, None)
    h.finish(1100)
    h.drop("1", "skipped")


def test_a_party_left_in_the_middle_of_a_track_is_not_the_next_one(h):
    h.start(item("1"), 1000, None)  # laptop closed here
    week = 1000 + 7 * 86400
    h.finish(week)  # the track ends a week later
    play(h, "2", week)
    assert [e["count"] for e in h.evenings()] == [1, 1]


def test_guests_keep_the_last_party_until_something_new_was_played(h):
    play(h, "1", 1000)
    h.start(item("2"), 90000, None)  # sound check the next day, skipped
    assert ids(h.tracks(h.current_evening())) == ["1"]
    h.finish(90010)
    h.drop("2", "skipped")
    assert ids(h.tracks(h.current_evening())) == ["1"]


def test_unliking_a_song_forgets_it_whichever_time_it_was_played(h):
    play(h, "1", 1000)
    play(h, "2", 2000)
    h.like("g1", "1", True, 1), h.like("g1", "2", True, 2)
    assert h.like("g1", "2", False, 3) and h.liked_by("g1") == []


def test_a_broken_database_only_empties_the_history(h, tmp_path):
    h._db.close()
    assert h.liked_ids("g") == [] and h.tracks(1) == [] and h.liked_by("g") == [] and h.evenings() == []
    assert h.current_evening() is None and h.like("g", "1", True, 1) is False
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"not a database" * 100)
    fresh = History.open(bad)
    play(fresh, "1", 1000)
    assert fresh.evenings() and [p.read_bytes()[:5] for p in tmp_path.glob("bad.db.broken-*")] == [b"not a"]


def test_odd_ids_are_refused_quietly(h):
    assert h.like("g", "\ud800", True, 1) is False and h.tracks(10 ** 30) == []


# ---- wiring in the party and the player ---------------------------------------

@pytest.fixture
async def env(tmp_path):
    fake = FakeMopidy([A, B, G])
    clock = Clock()
    async with httpx.AsyncClient() as http:
        resolver = Resolver(fake, http)
        party = Party(TokenBook(clock=clock), FairQueue(), resolver, Store(tmp_path / "s.json"), clock=clock)
        yield party, Player(party, fake, resolver, [], clock=clock), fake, clock


def played(party):
    return [r["title"] for r in party.history.tracks(party.history.current_evening())]


async def test_a_track_played_to_its_end_is_kept_and_a_skipped_one_is_not(env):
    party, player, fake, clock = env
    g = party.join("d", "Yann")
    party.queue.add(QueueItem("1", A, g.id, 1.0))
    party.queue.add(QueueItem("2", B, g.id, 2.0))
    await player.tick()
    await player.tick()
    fake.position, fake.state_value = 200000, "stopped"
    await player.tick()
    assert party.now_playing.id == "2" and played(party) == ["Get Lucky"]
    await player.skip("2")
    assert party.now_playing is None and played(party) == ["Get Lucky"]


async def test_a_skipped_track_is_gone_while_the_next_one_still_loads(env):
    party, player, fake, clock = env
    party.queue.add(QueueItem("1", A, None, 1.0))
    party.queue.add(QueueItem("2", B, None, 2.0))
    await player.tick()
    seen = []

    async def loading():
        seen.append(played(party))
    fake.on_load = loading
    await player.skip("1")
    assert seen == [[]] and party.skipping is None


async def test_an_unplayable_track_is_not_in_the_history(env):
    party, player, fake, clock = env
    party.queue.add(QueueItem("1", A, None, 1.0))
    await player.tick()
    fake.state_value = "stopped"  # never started
    clock.t += 60
    await player.tick()
    assert party.now_playing is None and played(party) == []


async def test_a_backup_track_carries_the_name_of_its_playlist(env):
    party, player, fake, clock = env
    fake.playlists["youtube:playlist:p"] = [A.uri]
    party.add_fallback("youtube:playlist:p", "Bal du samedi", 1)
    await player.tick()
    assert party.now_playing.playlist == "Bal du samedi"
    assert QueueItem.from_dict(party.now_playing.to_dict()).playlist == "Bal du samedi"


async def test_like_rules(env):
    party, player, fake, clock = env
    g = party.join("d", "Yann")
    party.set_now_playing(QueueItem("1", A, None, 1.0))
    party.queue.add(QueueItem("2", B, g.id, 2.0))
    assert party.like("d", "1", True) and not party.like("d", "2", True)
    assert not party.like("stranger", "1", True)
    party.ban(g.id, True)
    assert not party.like("d", "1", True)


async def test_closing_drops_a_track_nobody_heard(env):
    party, player, fake, clock = env
    party.queue.add(QueueItem("1", A, None, 1.0))
    fake.unplayable.add(A.uri)
    await player.tick()
    party.set_closed(True)
    await player.tick()
    assert party.now_playing is None and played(party) == []


async def test_one_song_that_cannot_be_searched_does_not_block_the_others():
    songs = [{"uri": f"subidy:song:{n}", "title": f"S{n}", "artist": "A", "source": "subsonic", "duration_ms": 200000,
              "youtube_id": None} for n in range(4)]

    class Resolver:
        async def to_youtube(self, track):
            if track.title == "S0":
                raise MopidyError("timeout")
            if track.title == "S1":
                await asyncio.sleep(9)
            return Track(f"youtube:video:{track.title * 5}x", track.title, "A", "youtube")
    m = YouTubeMatcher(History(), Resolver(), budget_s=0.1)
    ids_, missing, pending = await m.match(songs)
    assert (ids_, missing, pending) == ([], [], 4)  # S1 used up the time
    ids_, missing, pending = await m.match(songs)  # those never tried go first
    assert len(ids_) == 2 and [x["title"] for x in missing] == ["S0", "S1"]
    assert pending == 0  # the host can save now


def test_older_saves_still_load():
    old = {"id": "1", "guest_id": None, "added_at": 1.0,
           "track": {"uri": "u", "title": "t", "artist": "a", "source": "youtube"}}
    i = QueueItem.from_dict(old)
    assert i.playlist is None and i.track.album is None


def test_album_from_mopidy_without_youtubes_placeholder():
    d = {"uri": "youtube:video:x", "name": "T", "album": {"name": "Discovery"}}
    assert track_from_mopidy(d).album == "Discovery"
    assert track_from_mopidy({**d, "album": {"name": "YouTube Playlist"}}).album is None
    assert track_from_mopidy({"uri": "youtube:video:x"}).album is None


# ---- exports --------------------------------------------------------------------

def row(**kw):
    return {"uri": A.uri, "title": "Get Lucky", "artist": "Daft Punk", "album": None, "isrc": None, "youtube_id": None,
            "played_at": 1_766_440_800.0, "guest_name": "Yann", "playlist": None, "likes": 2, **kw}


def test_csv_opens_in_a_spreadsheet_without_running_formulas():
    text = to_csv([row(title="=HYPERLINK(1)", artist='A;"B"', guest_name=None, playlist="Bal")], 60)
    assert text.startswith("\ufeff")
    head, line = csv.reader(io.StringIO(text[1:]), delimiter=";")
    d = dict(zip(head, line))
    assert d["title"] == "'=HYPERLINK(1)" and d["artist"] == 'A;"B"' and d["added_by"] == "Playlist : Bal"
    assert d["played_at"] == "2025-12-22 23:00" and d["link"] == "https://youtu.be/aaaaaaaaaaa"


def test_text_lists_titles_and_links():
    text = to_text("Soirée", [row(), row(uri=G.uri, title="Gwerz", artist="Denez")], 0)
    assert "1. Daft Punk – Get Lucky" in text and "https://youtu.be/aaaaaaaaaaa" in text
    assert "2. Denez – Gwerz" in text and "subidy" not in text


def test_links_hold_fifty_tracks_each():
    links = playlist_links([f"{i:011d}" for i in range(51)])
    assert [n for _, n in links] == [50, 1]
    assert links[1][0] == "https://www.youtube.com/watch_videos?video_ids=00000000050"


def test_youtube_id():
    assert youtube_id(row()) == "aaaaaaaaaaa"
    assert youtube_id(row(uri=G.uri)) is None and youtube_id(row(uri=G.uri, youtube_id="ccccccccccc")) == "ccccccccccc"
    assert youtube_id(row(uri="youtube:video:short")) is None


# ---- a saved playlist on the host's YouTube account -------------------------------

def cookies(tmp_path, name="__Secure-3PAPISID"):
    p = tmp_path / "cookies.txt"
    p.write_text("# Netscape HTTP Cookie File\n"
                 f"#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tsid\n"
                 f".youtube.com\tTRUE\t/\tTRUE\t0\t{name}\tsecret/x\n"
                 ".example.org\tTRUE\t/\tTRUE\t0\tother\tno\n", encoding="utf-8")
    return p


@respx.mock
async def test_the_account_creates_an_unlisted_playlist(tmp_path):
    route = respx.post("https://music.youtube.com/youtubei/v1/playlist/create").respond(json={"playlistId": "PLabc"})
    if True:
        account = YouTubeAccount(cookies(tmp_path))
        assert account.enabled
        assert await account.create("Soirée <1>", "x", ["aaaaaaaaaaa"]) == "https://www.youtube.com/playlist?list=PLabc"
    req = route.calls[0].request
    import json
    body = json.loads(req.content)
    assert body["privacyStatus"] == "UNLISTED" and body["videoIds"] == ["aaaaaaaaaaa"] and body["title"] == "Soirée 1"
    assert req.headers["cookie"] == "SID=sid; __Secure-3PAPISID=secret/x"
    assert req.headers["authorization"].startswith("SAPISIDHASH ")


@respx.mock
async def test_account_problems_are_told_apart_and_never_leak(tmp_path):
    if True:
        assert not YouTubeAccount(tmp_path / "none.txt").enabled
        with pytest.raises(AccountError, match="signed_out"):
            await YouTubeAccount(cookies(tmp_path, "nope")).create("t", "", ["a"])
        account = YouTubeAccount(cookies(tmp_path))
        for answer, code in ((httpx.Response(401), "signed_out"), (httpx.Response(500), "refused"),
                             (httpx.Response(200, json={}), "refused"), (httpx.ConnectError("secret/x"), "network")):
            respx.post("https://music.youtube.com/youtubei/v1/playlist/create").mock(
                **({"side_effect": answer} if isinstance(answer, Exception) else {"return_value": answer}))
            with pytest.raises(AccountError) as e:
                await account.create("t", "", ["a"])
            assert str(e.value) == code
        (tmp_path / "cookies.txt").write_text(".youtube.com\tTRUE\t/\tTRUE\t0\tSAPISID\té\n", encoding="utf-8")
        with pytest.raises(AccountError, match="signed_out"):
            await YouTubeAccount(tmp_path / "cookies.txt").create("t", "", ["a"])
