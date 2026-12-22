import random

import httpx
import pytest
import respx

from pauliste.app import create_app
from pauliste.config import Settings
from pauliste.fairqueue import FairQueue
from pauliste.gerbeur import Gerbeur, GerbeurError
from pauliste.models import Track
from pauliste.party import Party
from pauliste.player import Player
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy

SITE = "https://fm.example.org"
YT = Track("youtube:video:abcdefghijk", "raw video name", "Channel", "youtube", 200000)
BC = Track("bandcamp:track:https://band.bandcamp.com/track/song", "Song", "Label", "bandcamp", 100000)
FOUND = Track("youtube:video:foundfound1", "Tune", "Dj", "youtube", 100000)


def dump(n, url, title, kind, **kw):
    return {"id": f"d{n}", "kind": "url", "url": url, "title": title,
            "richContent": {"type": kind, "thumbnailUrl": f"https://img/{n}.jpg"}, **kw}


DUMPS = [
    dump(1, "https://www.youtube.com/watch?v=abcdefghijk", "The Gladiators - Chatty - Mouth", "youtube"),
    dump(2, "https://band.bandcamp.com/track/song", "Band - Song", "bandcamp"),
    dump(3, "https://soundcloud.com/dj/tune", "Dj - Tune", "soundcloud"),
    dump(4, "https://www.youtube.com/watch?v=secretsecre", "Hidden", "youtube", isPrivate=True),
    {"id": "d5", "kind": "text", "title": "just words"},
]
P1 = {"id": "p-1", "title": "CHILLOUT", "slug": "chillout", "isPublic": True, "ownerUsername": "ann"}
P2 = {"id": "p-2", "title": "Other", "slug": "chillout", "isPublic": True, "ownerUsername": "bob"}
SECRET = {"id": "p-3", "title": "Mine", "slug": "mine", "isPublic": False, "ownerUsername": "bob"}


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


@pytest.fixture
async def env(tmp_path):
    fake, clock = FakeMopidy([YT, BC, FOUND]), Clock()
    with respx.mock(assert_all_called=False) as net:
        def listing(request):
            first = request.url.params["page"] == "1"
            return httpx.Response(200, json={"data": {"items": [P1] if first else [P2, SECRET], "hasMore": first}})
        net.get(f"{SITE}/api/playlists").mock(side_effect=listing)
        net.get(f"{SITE}/api/playlists/p-1", name="p1").mock(return_value=httpx.Response(200, json={"data": {**P1, "dumps": DUMPS}}))
        net.get(f"{SITE}/api/playlists/gone").mock(return_value=httpx.Response(404))
        async with httpx.AsyncClient() as http:
            resolver = Resolver(fake, http)
            party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
            player = Player(party, fake, resolver, [], rng=random.Random(1))
            player.site = Gerbeur(SITE + "/", http, clock)
            yield party, fake, player, clock, net


async def test_lists_public_playlists_of_every_page(env):
    site = env[2].site
    assert await site.list_playlists() == [{"uri": "gerbeur:playlist:p-1", "name": "CHILLOUT"}, {"uri": "gerbeur:playlist:p-2", "name": "Other"}]
    assert await site.find(f"{SITE}/~bob/playlists/chillout") == "gerbeur:playlist:p-2"
    assert await site.find("https://elsewhere.org/~bob/playlists/chillout") is None
    assert await site.find(f"{SITE}/playlists") is None and await site.find("") is None


async def test_tracks_by_source(env):
    site = env[2].site
    assert await site.expand("gerbeur:playlist:p-1") == [YT.uri, BC.uri, "gerbeur:track:d3"]
    dressed = site.dress(YT)
    assert (dressed.artist, dressed.title, dressed.duration_ms, dressed.image) == ("The Gladiators", "Chatty - Mouth", 200000, "https://img/1.jpg")
    with pytest.raises(GerbeurError):
        await site.expand("gerbeur:playlist:../users")


async def played(player, n):
    out = []
    for _ in range(n):
        item = await player._next_fallback()
        out.append((item.track.uri, item.track.source, item.track.artist, item.playlist) if item else None)
    return sorted(out, key=str)


async def test_backup_playlist_plays_every_source(env):
    party, fake, player, *_ = env
    fake.search_results["youtube:|any=Dj Tune"] = [FOUND]
    party.add_fallback("gerbeur:playlist:p-1", "CHILLOUT", 3)
    assert await played(player, 3) == [
        (BC.uri, "bandcamp", "Band", "CHILLOUT"), (YT.uri, "youtube", "The Gladiators", "CHILLOUT"), (FOUND.uri, "youtube", "Dj", "CHILLOUT")]
    assert not any(u.startswith("gerbeur:") for u in fake.lookups)


async def test_unreadable_bandcamp_track_comes_from_youtube(env):
    party, fake, player, *_ = env
    del fake.library[BC.uri], fake.library[YT.uri]
    fake.search_results["youtube:|any=Band Song"] = [Track("youtube:video:bandbandban", "Song", "Band", "youtube", 100000)]
    party.add_fallback("gerbeur:playlist:p-1", "CHILLOUT", 3)
    item = await player._next_fallback()
    assert item.track.uri == "youtube:video:bandbandban" and item.track.image == "https://img/2.jpg"


async def test_site_down_keeps_the_last_list_and_is_left_alone(env):
    *_, player, clock, net = env
    site, route = player.site, net["p1"]
    good = await site.expand("gerbeur:playlist:p-1")
    route.mock(side_effect=httpx.ConnectError("down"))
    clock.t += 601
    assert await site.expand("gerbeur:playlist:p-1") == good
    calls = route.call_count
    assert await site.expand("gerbeur:playlist:p-1") == good and route.call_count == calls
    site._answers.clear()
    with pytest.raises(GerbeurError):
        await site.expand("gerbeur:playlist:p-1")
    assert route.call_count == calls
    clock.t += 61
    route.mock(side_effect=None, return_value=httpx.Response(200, json={"data": {**P1, "dumps": DUMPS}}))
    assert await site.expand("gerbeur:playlist:p-1") == good


async def test_host_page_adds_a_playlist_of_the_site(env, tmp_path):
    party, fake, player, clock, net = env
    fake.playlist_names = {"subidy:playlist:9": "Maison"}
    app = create_app(Settings(host_pin="1234", party_code="fete", cookie_secret="s", data_dir=str(tmp_path)), party, player, start_player=False)
    net.route(host="testserver").pass_through()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver") as c:
        await c.get("/?code=fete")
        await c.post("/api/host/login", json={"pin": "1234"})
        add = lambda text: c.post("/api/host/fallback", json={"text": text})
        assert [p["name"] for p in (await c.get("/api/host/playlists")).json()] == ["Maison", "CHILLOUT", "Other"]
        r = await add(f"{SITE}/~ann/playlists/chillout")
        assert r.json() == {"ok": True, "name": "CHILLOUT", "count": 3, "image": None}
        assert (await add("gerbeur:playlist:p-1")).status_code == 200 and len(party.fallback) == 1
        r = await add("gerbeur:playlist:gone")
        assert r.status_code == 503 and r.json()["error"] == "site_unavailable"
        player.site = None  # GERBEUR_URL removed: the saved playlist must not stop the music
        assert (await add("gerbeur:playlist:p-1")).json()["error"] == "bad_playlist"
        assert await player._next_fallback() is None


def test_setting():
    base = {"HOST_PIN": "1", "PARTY_CODE": "x", "COOKIE_SECRET": "s"}
    assert Settings.from_env(base).gerbeur_url is None
    assert Settings.from_env({**base, "GERBEUR_URL": SITE + "/ "}).gerbeur_url == SITE
