import json
import logging

import httpx
import pytest
import respx

from pauliste.app import create_app
from pauliste.fairqueue import FairQueue
from pauliste import genres
from pauliste.genres import ITUNES, MUSICBRAINZ
from pauliste.gerbeur_publish import title_for
from pauliste.models import QueueItem, Track
from pauliste.party import Party
from pauliste.player import Player
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy
from tests.test_app import BASE, joined, settings

MCP = "https://fm.example.org/mcp/s3cret-key"
A = Track("youtube:video:aaaaaaaaaaa", "Get Lucky", "Daft Punk", "youtube", 200000)
B = Track("bandcamp:track:https://band.bandcamp.com/track/song", "Song", "Band", "bandcamp", 200000)
G = Track("subidy:song:12", "Gwerz", "Denez", "subsonic", 200000)
YT_G = Track("youtube:video:ggggggggggg", "Gwerz", "Denez", "youtube", 200000)
LOST = Track("subidy:song:13", "Inconnue", "Personne", "subsonic", 200000)
LINK_A, LINK_B = "https://www.youtube.com/watch?v=aaaaaaaaaaa", "https://band.bandcamp.com/track/song"
LINK_G = "https://www.youtube.com/watch?v=ggggggggggg"


class Site:
    """The few tools used, with the answers of the real site."""

    def __init__(self):
        self.dumps, self.playlists, self.calls = {}, {}, []
        self.status, self.down_after, self.refuse = [], None, set()

    def post(self, link, title, poster="me", private=False, categories=()):
        id_ = f"d{len(self.dumps)}"
        self.dumps[id_] = {"id": id_, "link": link, "title": title, "poster": poster, "private": private,
                           "categories": list(categories)}
        return self.dumps[id_]

    def titles(self, playlist):
        return [self.dumps[d]["title"] for d in self.playlists[playlist]["ids"]]

    def __call__(self, request):
        if self.status:
            return httpx.Response(self.status.pop(0))
        p = json.loads(request.content)["params"]
        name, a = p["name"], p["arguments"]
        self.calls.append(name)
        if self.down_after is not None and len(self.calls) > self.down_after:
            raise httpx.ConnectError("down")
        try:
            data = getattr(self, "t_" + name)(**a)
            result = {"content": [{"type": "text", "text": json.dumps(data)}], "structuredContent": data}
        except LookupError as e:
            result = {"content": [{"type": "text", "text": e.args[0]}], "isError": True}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})

    def t_whoami(self):
        return {"handle": "me"}

    def t_find_link(self, link):
        return {"dumps": [{"id": d["id"], "poster": d["poster"]} for d in self.dumps.values() if d["link"] == link]}

    def t_get_dump(self, dump):
        return self.dumps[dump]

    def t_create_dump(self, link, title, categories=()):
        if link in self.refuse:
            raise LookupError("Link refused")
        assert set(categories) <= {"house", "folk", "rock"}
        return self.post(link, title, categories=list(categories))

    def t_list_categories(self):
        return {"dump": [{"slug": s, "name": s} for s in ("house", "folk", "rock")], "playlist": []}

    def t_search(self, query):
        return {"dumps": [d for d in self.dumps.values() if query.lower() in d["title"].lower()]}

    def t_create_playlist(self, title, description, public):
        id_ = f"p{len(self.playlists)}"
        self.playlists[id_] = {"title": title, "public": public, "ids": []}
        return {"id": id_, "url": f"https://fm.example.org/@me/playlists/{id_}"}

    def t_get_playlist(self, playlist, page):
        if playlist not in self.playlists:
            raise LookupError("Playlist not found")
        ids = self.playlists[playlist]["ids"]
        return {"dumpList": [{"id": i} for i in ids[page * 2 - 2:page * 2]], "hasMore": len(ids) > page * 2}

    def t_set_in_playlist(self, playlist, dump, included):
        self.playlists[playlist]["ids"].insert(0, dump)
        return {}

    def t_reorder_playlist(self, playlist, dumps):
        assert sorted(dumps) == sorted(self.playlists[playlist]["ids"])
        self.playlists[playlist]["ids"] = dumps
        return {}


@pytest.fixture
async def env(tmp_path, monkeypatch):
    fake, site = FakeMopidy([A, B, YT_G]), Site()
    fake.search_results["youtube:|any=Denez Gwerz"] = [YT_G]
    with respx.mock(assert_all_called=False) as net:
        net.post(MCP).mock(side_effect=site)
        net.get(MUSICBRAINZ).mock(side_effect=lambda r: httpx.Response(200, json={"artists": [
            {"name": "Denez", "tags": [{"name": "breton folk", "count": 3}, {"name": "rock", "count": 1}]}]}))
        net.get(ITUNES).mock(return_value=httpx.Response(200, json={"results": []}))
        monkeypatch.setattr(genres, "PAUSE_S", dict.fromkeys(genres.PAUSE_S, 0))
        async with httpx.AsyncClient() as http:
            resolver = Resolver(fake, http)
            party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
            app = create_app(settings(tmp_path, gerbeur_mcp_url=MCP), party, Player(party, fake, resolver, []), start_player=False)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
                await joined(client)
                await client.post("/api/host/login", json={"pin": "1234"})
                yield client, party, site


def play(party, *tracks, start=0):
    """(track, added by a guest)"""
    guest = next(iter(party.guests))
    for n, (t, by_guest) in enumerate(tracks, start):
        party.set_now_playing(QueueItem(f"p{n}", t, guest if by_guest else None, 0.0, None if by_guest else "Bal"))
    party.set_now_playing(None)


async def publish(client, what, **kw):
    import asyncio
    r = await client.post("/api/host/publish", json={"evening": 1, "what": what, **kw})
    assert r.status_code == 200, r.text
    for _ in range(500):
        d = (await client.get("/api/host/publish?evening=1")).json()
        if not d["busy"]:
            return d
        await asyncio.sleep(0.01)
    raise AssertionError("still running")


def choice(d, what):
    return next(c for c in d["choices"] if c["what"] == what)


async def test_three_choices_three_playlists(env):
    client, party, site = env
    play(party, (A, True), (B, False), (G, True))
    await client.post("/api/like", json={"id": "p1"})
    party.set_closed(True)
    d = (await client.get("/api/host/history")).json()["publish"]
    assert [(c["what"], c["count"], c["url"]) for c in d["choices"]] == [("guests", 2, None), ("all", 3, None), ("likes", 1, None)]
    for what in ("guests", "all", "likes"):
        d = await publish(client, what)
        assert d["job"]["error"] is None and choice(d, what)["current"] and choice(d, what)["url"].startswith("https://fm.example.org/")
    assert site.titles("p0") == ["Daft Punk - Get Lucky", "Denez - Gwerz"]  # in the order played
    assert site.titles("p1") == ["Daft Punk - Get Lucky", "Band - Song", "Denez - Gwerz"]
    assert site.titles("p2") == ["Band - Song"]
    assert [x["link"] for x in site.dumps.values()].count(LINK_A) == 1 and len(site.dumps) == 3  # posted once
    assert all(p["public"] for p in site.playlists.values()) and "invités" in site.playlists["p0"]["title"]


async def test_only_once_the_party_is_over(env):
    client, party, site = env
    play(party, (A, True))
    r = await client.post("/api/host/publish", json={"evening": 1, "what": "all"})
    assert r.status_code == 409 and r.json()["error"] == "party_open" and not site.calls
    party.set_closed(True)
    for bad in ({}, {"evening": 1, "what": "x"}, {"evening": 1, "what": ["all"]}, {"evening": 9, "what": "all"}, {"evening": 1, "what": "likes"}):
        assert (await client.post("/api/host/publish", json=bad)).status_code in (400, 404), bad
    client.cookies.clear()
    assert (await client.post("/api/host/publish", json={"evening": 1, "what": "all"})).status_code == 401
    assert (await client.get("/api/host/publish?evening=1")).status_code == 401


async def test_posts_already_there_are_used_but_not_private_ones(env):
    client, party, site = env
    site.post(LINK_A, "theirs", poster="ann")
    site.post(LINK_B, "my secret", private=True)
    play(party, (A, True), (B, True))
    party.set_closed(True)
    await publish(client, "all")
    assert site.titles("p0") == ["theirs", "Band - Song"]


async def test_goes_on_after_a_cut_and_adds_later_tracks_in_order(env):
    client, party, site = env
    play(party, (A, True), (B, True), (G, True))
    party.set_closed(True)
    site.down_after = 9
    d = await publish(client, "all")
    assert d["job"]["error"] == "network" and choice(d, "all")["url"] and not choice(d, "all")["current"]
    site.down_after = None
    d = await publish(client, "all")
    assert choice(d, "all")["current"] and len(site.playlists) == 1 and len(site.dumps) == 3
    assert site.titles("p0") == ["Daft Punk - Get Lucky", "Band - Song", "Denez - Gwerz"]
    later = Track("youtube:video:lllllllllll", "Last", "Song", "youtube", 1000)
    play(party, (later, True), start=5)
    d = (await client.get("/api/host/publish?evening=1")).json()
    assert not choice(d, "all")["current"]
    await publish(client, "all")
    assert site.titles("p0")[-1] == "Song - Last" and len(site.dumps) == 4
    del site.playlists["p0"]  # deleted on the site: published anew
    site.playlists["other"] = {"ids": []}
    play(party, (LOST, True), start=6)
    d = await publish(client, "all")
    assert d["job"]["missing"] == [{"title": "Inconnue", "artist": "Personne"}] and len(site.titles("p1")) == 4


async def test_a_refused_track_does_not_stop_the_others(env):
    client, party, site = env
    site.refuse = {LINK_B}
    play(party, (A, True), (B, True), (G, True))
    party.set_closed(True)
    d = await publish(client, "all")
    assert d["job"]["error"] is None and d["job"]["missing"] == [{"title": "Song", "artist": "Band"}]
    assert not choice(d, "all")["current"] and len(site.titles("p0")) == 2  # may be tried again


async def test_revoked_address_and_secret_never_shown(env, caplog):
    client, party, site = env
    caplog.set_level(logging.INFO)
    play(party, (A, True))
    party.set_closed(True)
    site.status = [401]
    d = await publish(client, "all")
    assert d["job"]["error"] == "signed_out" and not site.playlists
    await publish(client, "all")
    page = (await client.get("/api/host/history")).text + (await client.get("/api/host/state")).text
    assert "s3cret" not in caplog.text + page and "s3cret" not in repr(settings("x", gerbeur_mcp_url=MCP))


async def test_waits_when_asked_to_slow_down():
    from pauliste.gerbeur_publish import GerbeurAccount
    waits = []

    async def sleep(s):
        waits.append(s)
    site = Site()
    with respx.mock as net:
        net.post(MCP).mock(side_effect=[httpx.Response(429, headers={"retry-after": "7"}), site(httpx.Request("POST", MCP, json={"params": {"name": "whoami", "arguments": {}}}))])
        async with httpx.AsyncClient() as http:
            assert await GerbeurAccount(MCP, http, sleep).call("whoami") == {"handle": "me"}
    assert waits == [7]


async def test_absent_without_the_address(tmp_path):
    fake = FakeMopidy()
    async with httpx.AsyncClient() as http:
        resolver = Resolver(fake, http)
        party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
        app = create_app(settings(tmp_path), party, Player(party, fake, resolver, []), start_player=False)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
            await joined(client)
            await client.post("/api/host/login", json={"pin": "1234"})
            play(party, (A, True))
            assert (await client.get("/api/host/history")).json()["publish"] is None
            assert (await client.post("/api/host/publish", json={"evening": 1, "what": "all"})).status_code == 400


@pytest.mark.parametrize("title, artist, source, expected", [
    ("Get Lucky", "Daft Punk", "youtube", "Daft Punk - Get Lucky"),
    ("Daft Punk - Get Lucky (Video)", "DaftPunkVEVO", "youtube", "Daft Punk - Get Lucky (Video)"),
    ("Tune", "Dj - Topic", "youtube", "Dj - Tune"),
    ("One - Two", "Band", "spotify", "Band - One - Two"),
    ("Alone", "", "subsonic", "Alone"),
    ("F it Up - Live 2019", "Louis Cole", "youtube", "Louis Cole - F it Up - Live 2019"),
    ("Song - 2011 Remaster", "Band", "youtube", "Band - Song - 2011 Remaster"),
])
def test_titles(title, artist, source, expected):
    assert title_for({"title": title, "artist": artist, "source": source}) == expected


async def test_categories_from_the_members_then_the_databases(env):
    client, party, site = env
    site.post("https://x/1", "Daft Punk - Around the World", poster="ann", categories=["house"])
    site.post("https://x/2", "Daft Punk Tribute - One More Time", poster="ann", categories=["rock"])
    play(party, (A, True), (B, True), (G, True))
    party.set_closed(True)
    d = await publish(client, "all")
    assert choice(d, "all")["current"]
    assert {x["title"]: x["categories"] for x in site.dumps.values() if x["poster"] == "me"} == {
        "Daft Punk - Get Lucky": ["house"], "Band - Song": [], "Denez - Gwerz": ["folk"]}
