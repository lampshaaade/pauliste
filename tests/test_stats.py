import sqlite3

from pauliste.app import LISTENERS_S, watch_listeners
from pauliste.history import History
from pauliste.models import QueueItem, Track
from pauliste.stats import MAX_SLOTS, compute
from tests.test_app import env, joined  # noqa: F401  (env is a fixture)

T0 = 1_800_000_000  # on a half hour
DAY = 86400


def track(title, artist="Band", uri=None):
    return Track(uri or f"youtube:video:{title}", title, artist, "youtube", 200_000)


def play(h, id_, at, t, guest=None, lasted=200):
    h.start(QueueItem(id_, t, guest, at - 60), at, guest and guest.upper())
    h.finish(at + lasted)


def figures(h, evening=None, names=None):
    return compute(h.played(evening), h.likes(evening), names or {}, evening is None)


def test_one_evening():
    h = History()
    play(h, "1", T0, track("One", "ABBA"), "ann")
    play(h, "2", T0 + 300, track("Two", "Abba"), "ann", lasted=900)  # paused meanwhile
    play(h, "3", T0 + 1900, track("Three"), "bob")
    play(h, "4", T0 + 3700, track("Four"))  # backup playlist
    play(h, "5", T0 + 3950, track("Skipped"), "bob")
    h.drop("5", "skipped")
    for guest, plays in {"ann": "12", "bob": "14", "cat": "123"}.items():
        for p in plays:
            assert h.like(guest, p, True, T0)
    d = figures(h, 1, {"ann": "Anna"})
    assert (d["tracks"], d["seconds"], d["guests"], d["likes"], d["chosen"], d["evenings"]) == (4, 800, 3, 7, 3, 1)
    assert d["timeline"] == {"size_s": 1800, "slots": [{"at": T0, "tracks": 2, "likes": 5}, {"at": T0 + 1800, "tracks": 1, "likes": 1},
                                                      {"at": T0 + 3600, "tracks": 1, "likes": 1}]}
    assert d["liked"][0] == {"title": "One", "artist": "ABBA", "count": 3}
    assert d["artists"][0] == {"name": "Abba", "count": 2}
    assert d["people"] == [{"name": "Anna", "tracks": 2, "likes": 3}, {"name": "BOB", "tracks": 1, "likes": 1}]  # not one's own likes
    assert d["favourite"] == "Anna" and d["generous"] == "?" and d["returning"] == []


def test_all_evenings_and_songs_that_come_back():
    h = History()
    play(h, "1", T0, track("Hey Jude", "The Beatles"), "ann")
    play(h, "2", T0 + DAY, track("Hey Jude", "The Beatles", "bandcamp:track:x"), "bob")
    play(h, "3", T0 + DAY + 300, track("Other"), "bob")
    d = figures(h)
    assert d["evenings"] == 2 and d["returning"] == [{"title": "Hey Jude", "artist": "The Beatles", "count": 2}]
    assert [s["tracks"] for s in d["timeline"]["slots"]] == [1, 2] and d["favourite"] is None and d["generous"] is None
    assert figures(h, 2)["tracks"] == 2 and figures(h, 9) is None and compute([], [], {}) is None


def test_a_long_evening_keeps_few_slots():
    h = History()
    for n in range(40):
        play(h, str(n), T0 + n * 3600, track(str(n)))
    t = figures(h, 1)["timeline"]
    assert len(t["slots"]) <= MAX_SLOTS and sum(s["tracks"] for s in t["slots"]) == 40


def test_recorded_for_later_and_older_files_still_open(tmp_path):
    path = tmp_path / "h.db"
    h = History(path)
    play(h, "1", T0, track("One"), "ann")
    h._db.executescript("ALTER TABLE plays DROP COLUMN added_at; ALTER TABLE plays DROP COLUMN why; DROP TABLE listeners;")
    h._db.close()
    h = History.open(path)
    play(h, "2", T0 + 300, track("Two"), "ann")
    h.drop("2", "unplayable")
    for n, count in enumerate((0, 2, 2, 1, 0)):
        h.listeners(count, T0 + n)
    db = sqlite3.connect(path)
    assert db.execute("SELECT id, added_at, why FROM plays ORDER BY id").fetchall() == [("1", None, None), ("2", T0 + 240, "unplayable")]
    assert db.execute("SELECT * FROM listeners").fetchall() == [(T0 + 1, 2), (T0 + 3, 1), (T0 + 4, 0)]
    assert figures(h)["tracks"] == 1 and LISTENERS_S >= 10 and watch_listeners


async def test_behind_the_pin(env):  # noqa: F811
    client, party, fake, app = env
    page = await client.get("/stats")
    assert page.status_code == 200 and "Statistiques" in page.text  # the page asks for the PIN
    await joined(client)
    for path in ("/api/host/stats", "/api/host/stats/all"):
        assert (await client.get(path)).status_code == 401
    await client.post("/api/host/login", json={"pin": "1234"})
    assert (await client.get("/api/host/stats")).json() == {"evenings": []}
    assert (await client.get("/api/host/stats/all")).status_code == 404
    play(party.history, "1", T0, track("One"), next(iter(party.guests)))
    assert [e["id"] for e in (await client.get("/api/host/stats")).json()["evenings"]] == [1]
    assert (await client.get("/api/host/stats/1")).json()["people"][0]["name"] == "Alice"
    assert (await client.get("/api/host/stats/all")).json()["tracks"] == 1
    for bad in ("9", "x", "-1", "9" * 30):
        assert (await client.get(f"/api/host/stats/{bad}")).status_code == 404
