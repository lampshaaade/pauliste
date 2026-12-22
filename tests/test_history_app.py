from pauliste.models import QueueItem, Track
from pauliste.youtube_account import AccountError
from tests.test_app import enter, env, joined  # noqa: F401  (env is a fixture)

A = Track("youtube:video:aaaaaaaaaaa", "Get Lucky", "Daft Punk", "youtube", 200000, "https://i/1.jpg", album="RAM")
G = Track("subidy:song:12", "Gwerz", "Denez", "subsonic", 200000)
YT_G = Track("youtube:video:ggggggggggg", "Gwerz", "Denez", "youtube", 200000)


def play(party, *tracks):
    for n, t in enumerate(tracks):
        party.set_now_playing(QueueItem(f"p{n}", t, None, 0.0, "Bal"))
    party.set_now_playing(None)


async def host(client):
    assert (await client.post("/api/host/login", json={"pin": "1234"})).status_code == 200


async def test_history_and_likes_from_the_guest_page(env):  # noqa: F811
    client, party, fake, app = env
    me = await joined(client)
    assert me["liked"] == []
    play(party, A, G)
    r = await client.post("/api/like", json={"id": "p0", "liked": True})
    assert r.status_code == 200 and (await client.get("/api/me")).json()["liked"] == ["p0"]
    d = (await client.get("/api/history")).json()
    assert [t["title"] for t in d["tracks"]] == ["Gwerz", "Get Lucky"] and [t["title"] for t in d["likes"]] == ["Get Lucky"]
    t = d["tracks"][1]
    assert (t["album"], t["playlist"], t["likes"], t["liked"], t["link"]) == ("RAM", "Bal", 1, True, "https://youtu.be/aaaaaaaaaaa")
    assert "guest_id" not in t and d["tracks"][0]["image"].startswith("/api/art?")
    assert (await client.post("/api/like", json={"id": "nope"})).status_code == 400


async def test_history_is_behind_the_party_code_but_survives_the_closing(env):  # noqa: F811
    client, party, fake, app = env
    assert (await client.get("/api/history")).status_code == 403
    await joined(client)
    play(party, A)
    party.set_closed(True)
    assert "/historique" in (await client.get("/")).text
    for path in ("/historique", "/api/history", "/api/export/soiree.csv"):
        assert (await client.get(path)).status_code == 200, path
    assert (await client.post("/api/like", json={"id": "p0"})).status_code == 200
    assert (await client.post("/api/add", json={"text": "x"})).status_code == 403


async def test_exports_as_files(env):  # noqa: F811
    client, party, fake, app = env
    await enter(client)
    assert (await client.get("/api/export/likes.csv")).status_code == 404  # nobody yet
    await joined(client)
    assert (await client.get("/api/export/likes.txt")).status_code == 200  # empty, not an error
    play(party, A, G)
    r = await client.get("/api/export/soiree.csv?tz=60")
    assert r.headers["content-type"].startswith("text/csv") and "attachment" in r.headers["content-disposition"]
    assert r.text.index("Get Lucky") < r.text.index("Gwerz")  # in the order played
    assert "Get Lucky" in (await client.get("/api/export/soiree.txt?tz=99999999")).text
    for bad in ("/api/export/soiree.exe", "/api/export/autre.csv"):
        assert (await client.get(bad)).status_code == 404


async def test_youtube_links_find_library_songs_and_name_the_missing_ones(env):  # noqa: F811
    client, party, fake, app = env
    await joined(client)
    lost = Track("subidy:song:13", "Inconnue", "Personne", "subsonic", 200000)
    fake.search_results["youtube:|any=Denez Gwerz"] = [YT_G]
    play(party, A, G, lost)
    d = (await client.post("/api/playlist", json={"what": "soiree"})).json()
    assert d["links"] == [{"url": "https://www.youtube.com/watch_videos?video_ids=aaaaaaaaaaa,ggggggggggg", "count": 2}]
    assert d["missing"] == [{"title": "Inconnue", "artist": "Personne"}] and d["pending"] == 0
    fake.down = True  # already known: no search needed any more
    assert (await client.post("/api/playlist", json={"what": "soiree"})).json()["links"] == d["links"]


async def test_a_library_that_does_not_answer_leaves_tracks_pending(env):  # noqa: F811
    client, party, fake, app = env
    await joined(client)
    play(party, A, G)
    fake.down = True
    d = (await client.post("/api/playlist", json={"what": "soiree"})).json()
    assert d["pending"] == 1 and d["missing"] == [] and d["links"][0]["count"] == 1


async def test_host_history_needs_the_pin(env):  # noqa: F811
    client, party, fake, app = env
    await joined(client)
    play(party, A)
    for path in ("/api/host/history", "/api/host/export/1.csv"):
        assert (await client.get(path)).status_code == 401
    assert (await client.post("/api/host/playlist", json={"evening": 1})).status_code == 401
    await host(client)
    d = (await client.get("/api/host/history")).json()
    assert d["evenings"][0]["count"] == 1 and d["tracks"][0]["title"] == "Get Lucky" and d["account"] is False
    assert (await client.get("/api/host/export/1.txt")).status_code == 200
    assert (await client.get("/api/host/export/99.txt")).status_code == 404
    r = await client.post("/api/host/playlist", json={"evening": 1, "save": True})
    assert r.status_code == 400 and r.json()["error"] == "no_account" and r.json()["links"]
    for bad in ({}, {"evening": "x"}, {"evening": 99}):
        assert (await client.post("/api/host/playlist", json=bad)).status_code in (400, 404)


async def test_host_saves_one_playlist_and_guests_get_its_link(env, tmp_path, monkeypatch):  # noqa: F811
    from pauliste import youtube_account
    client, party, fake, app = env
    calls = []

    async def create(self, title, description, ids):
        calls.append((title, ids))
        if len(calls) == 2:
            raise AccountError("signed_out")
        return "https://www.youtube.com/playlist?list=PL1"
    monkeypatch.setattr(youtube_account.YouTubeAccount, "enabled", True)
    monkeypatch.setattr(youtube_account.YouTubeAccount, "create", create)
    await joined(client)
    await host(client)
    play(party, A)
    for _ in range(2):
        r = await client.post("/api/host/playlist", json={"evening": 1, "save": True})
        assert r.json()["saved"] == "https://www.youtube.com/playlist?list=PL1"
    assert len(calls) == 1 and calls[0][1] == ["aaaaaaaaaaa"]
    assert (await client.get("/api/history")).json()["evening"]["playlist_url"].endswith("PL1")
    assert (await client.get("/api/history")).json()["evening"]["playlist_current"] is True
    party.set_now_playing(QueueItem("p9", YT_G, None, 0.0))
    party.set_now_playing(None)
    assert (await client.get("/api/history")).json()["evening"]["playlist_current"] is False  # one track more since
    r = await client.post("/api/host/playlist", json={"evening": 1, "save": True})
    assert r.status_code == 502 and r.json()["error"] == "signed_out" and r.json()["links"]


async def test_pages_and_scripts_are_checked_again_by_the_browser(env):  # noqa: F811
    client, party, fake, app = env
    await joined(client)
    for path in ("/", "/host", "/historique", "/static/guest.js", "/static/history.mjs"):
        r = await client.get(path)
        assert r.headers["cache-control"] == "no-cache" and r.headers["etag"], path
    party.set_closed(True)
    assert (await client.get("/")).headers["cache-control"] == "no-cache"
