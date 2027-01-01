import asyncio
import json

import httpx
import pytest
import respx

from pauliste.app import client_ip, create_app, host_events, sse_events
from pauliste.config import Settings
from pauliste.fairqueue import FairQueue
from pauliste.models import QueueItem, Track
from pauliste.party import Party
from pauliste.player import Player
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy

YT = Track("youtube:video:y1", "Song Y1", "Y", "youtube", 200000)
YT2 = Track("youtube:video:y2", "Song Y2", "Y", "youtube", 200000)
LINK = "https://youtu.be/y1"
LINK2 = "https://youtu.be/y2"
BASE = "https://testserver"


def settings(tmp_path, **kw):
    return Settings(host_pin="1234", party_code="fete", cookie_secret="secret", data_dir=str(tmp_path), **kw)


@pytest.fixture
async def env(tmp_path):
    fake = FakeMopidy([YT, YT2])
    async with httpx.AsyncClient() as http:
        resolver = Resolver(fake, http)
        party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
        player = Player(party, fake, resolver, [])
        app = create_app(settings(tmp_path), party, player, start_player=False)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            yield client, party, fake, app


async def enter(client):
    r = await client.get("/?code=fete")
    assert r.status_code == 303
    return r


async def joined(client, name="Alice"):
    await enter(client)
    r = await client.post("/api/join", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()


async def test_settings_require_party_code_and_pin(tmp_path):
    with pytest.raises(ValueError):
        Settings(host_pin="1", party_code="", cookie_secret="s")
    with pytest.raises(ValueError):
        Settings(host_pin="", party_code="x", cookie_secret="s")
    with pytest.raises(ValueError):
        Settings.from_env({"HOST_PIN": "1", "COOKIE_SECRET": "s"})


async def test_party_code_gate(env, tmp_path):
    client, party, fake, app = env
    r = await client.get("/api/state")
    assert r.status_code == 403
    r = await client.get("/")
    assert r.status_code == 403 and "Scanne le QR" in r.text
    assert (await client.get("/healthz")).status_code == 200
    r = await client.get("/api/state?code=fete&x=1")
    assert r.status_code == 303 and r.headers["location"] == "/api/state?x=1"
    assert (await client.get("/api/state")).status_code == 200
    # a cookie from an old code is rejected once the code changes
    cookies = dict(client.cookies)
    app2 = create_app(settings(tmp_path).__class__(host_pin="1234", party_code="autre", cookie_secret="secret"),
                      party, Player(party, fake, party.resolver, []), start_player=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app2), base_url=BASE, cookies=cookies) as c2:
        assert (await c2.get("/api/state")).status_code == 403


async def test_join_sets_cookie_and_returns_balance(env):
    client, *_ = env
    data = await joined(client)
    assert data["guest"]["name"] == "Alice"
    assert data["balance"] == 3
    assert "device" in client.cookies
    me = (await client.get("/api/me")).json()
    assert me["guest"]["name"] == "Alice" and me["balance"] == 3
    assert me["cap"] == 5  # the guest page draws the empty tokens up to the maximum


async def test_join_bad_name(env):
    client, *_ = env
    await enter(client)
    r = await client.post("/api/join", json={"name": "  "})
    assert r.status_code == 400 and r.json()["error"] == "bad_name"


async def test_me_without_guest(env):
    client, *_ = env
    await enter(client)
    assert (await client.get("/api/me")).json()["guest"] is None


async def test_add_ok_and_error_codes(env):
    client, *_ = env
    await joined(client)
    r = await client.post("/api/add", json={"text": f"regarde {LINK}"})
    assert r.status_code == 200 and r.json()["ok"] and r.json()["balance"] == 2
    r = await client.post("/api/add", json={"text": LINK})
    assert r.status_code == 400 and r.json()["error"] == "duplicate"
    r = await client.post("/api/add", json={"text": "https://example.com"})
    assert r.json()["error"] == "unknown_link"
    state = (await client.get("/api/state")).json()
    assert state["queue"][0]["title"] == "Song Y1" and state["queue"][0]["guest_name"] == "Alice"


async def test_share_with_name_adds_and_redirects(env):
    client, party, *_ = env
    await joined(client)
    r = await client.get("/share", params={"text": "Écoute ça", "url": LINK})
    assert r.status_code == 303 and r.headers["location"].startswith("/?added=")
    assert len(party.queue) == 1
    r = await client.get("/share", params={"text": "rien"})
    assert r.headers["location"] == "/?error=no_link"


async def test_share_without_name_then_join_adds_pending(env):
    client, party, *_ = env
    await enter(client)
    r = await client.get("/share", params={"text": f"Écoute {LINK}"})
    assert r.status_code == 303 and r.headers["location"] == "/?join=1"
    assert len(party.queue) == 0
    data = (await client.post("/api/join", json={"name": "Bob"})).json()
    assert data["add_result"]["ok"] is True
    assert data["balance"] == 2
    assert len(party.queue) == 1
    assert "pending_share" not in client.cookies


async def test_host_routes_require_pin(env):
    client, *_ = env
    assert (await client.get("/api/host/state")).status_code == 401
    assert (await client.post("/api/host/login", json={"pin": "0000"})).status_code == 401
    assert (await client.post("/api/host/login", json={"pin": "1234"})).status_code == 200
    r = await client.get("/api/host/state")
    assert r.status_code == 200 and "guests" in r.json()


async def host(client):
    assert (await client.post("/api/host/login", json={"pin": "1234"})).status_code == 200


async def test_host_command_brings_the_new_state_when_asked(env):
    client, party, *_ = env
    await host(client)
    first = (await client.get("/api/host/state")).json()
    r = (await client.post("/api/host/fade?state=1", json={"seconds": 9})).json()
    assert r["ok"] and r["state"]["settings"]["fade_s"] == 9 and "volume" in r["state"]
    assert r["state"]["at"][0] == first["at"][0] and r["state"]["at"][1] > first["at"][1]
    assert "state" not in (await client.post("/api/host/fade?state=1", json={"seconds": "x"})).json()
    client.cookies.delete("host")
    assert "state" not in (await client.post("/api/host/fade?state=1", json={"seconds": 9})).json()
    assert (await client.get("/api/host/events")).status_code == 401
    r = await client.post("/api/host/login?state=1", json={"pin": "1234"})
    assert r.json() == {"ok": True} and "host=" in str(r.headers)


async def test_host_state_does_not_wait_for_a_slow_player(env):
    client, _, fake, _ = env
    await host(client)
    fake.get_volume = asyncio.Event().wait
    r = await asyncio.wait_for(client.get("/api/host/state"), 2)
    assert r.json()["volume"] is None


async def test_host_events_follow_the_party_and_the_player(env):
    _, party, _, app = env

    async def here():
        return False
    stream = host_events(app.state.host_view, party, here, every_s=5, gap_s=0)
    read = lambda s: json.loads(s.removeprefix("data: "))  # noqa: E731
    assert read(await anext(stream))["skipping"] is False
    party.set_skip_asked("x")
    assert read(await asyncio.wait_for(anext(stream), 1))["skipping"] is True
    party.join("a", "Alice"), party.join("b", "Bob")
    assert len(read(await asyncio.wait_for(anext(stream), 1))["guests"]) == 2  # one message for both
    await stream.aclose()
    assert not party._watchers


async def test_add_answers_with_the_guest_s_page(env):
    client, *_ = env
    await joined(client)
    r = (await client.post("/api/add", json={"text": LINK})).json()
    assert r["me"]["balance"] == 2 and [t["id"] for t in r["me"]["mine"]] == [r["item"]["id"]]


async def test_host_skip_remove_grant_ban(env):
    client, party, fake, app = env
    await joined(client)
    await client.post("/api/add", json={"text": LINK})
    await client.post("/api/add", json={"text": LINK2})
    await host(client)
    gid = party.guest(client.cookies["device"]).id
    item_id = party.queue.ordered()[1].id
    assert (await client.post("/api/host/remove", json={"item_id": item_id})).status_code == 200
    assert party.tokens.balance(gid) == 2
    r = await client.post("/api/host/skip")
    assert r.json() == {"ok": True, "skipped": True, "pending": True} and fake.played == []  # the answer does not wait for the load
    await app.state.player.tick()
    assert fake.played == [YT.uri]
    r = await client.post("/api/host/skip", json={"item_id": "already-over"})
    assert r.status_code == 200 and r.json() == {"ok": True, "skipped": False} and fake.played == [YT.uri]
    await client.post("/api/host/grant", json={"guest_id": gid, "n": 2})
    assert party.tokens.balance(gid) == 4
    await client.post("/api/host/ban", json={"guest_id": gid, "banned": True})
    r = await client.post("/api/add", json={"text": LINK2})
    assert r.json()["error"] == "banned"
    await client.post("/api/host/volume", json={"level": 70})
    assert fake.volume == 70
    r = await client.post("/api/host/settings", json={"initial": 2, "refill_minutes": 5, "cap": 4})
    assert r.status_code == 200 and party.host_state()["settings"] == {"initial": 2, "refill_minutes": 5, "cap": 4, "fade_s": 6.0, "max_minutes": 10, "normalize": True, "tight": False}
    r = await client.post("/api/host/settings", json={"initial": 2, "refill_minutes": 0, "cap": 4})
    assert r.status_code == 400
    assert (await client.post("/api/host/fade", json={"seconds": 9})).json() == {"ok": True}
    state = (await client.get("/api/host/state")).json()
    assert state["settings"]["fade_s"] == 9 and state["decks"] is False
    assert (await client.post("/api/host/fade", json={"seconds": "x"})).status_code == 400


async def test_party_closed_blocks_guests_not_host(env):
    client, party, *_ = env
    await joined(client)
    await host(client)
    assert (await client.post("/api/host/closed", json={"closed": True})).status_code == 200
    r = await client.get("/")
    assert r.status_code == 403 and "terminée" in r.text
    assert (await client.post("/api/add", json={"text": LINK})).status_code == 403
    assert (await client.get("/api/host/state")).status_code == 200
    await client.post("/api/host/closed", json={"closed": False})
    assert (await client.get("/api/state")).status_code == 200


async def test_host_login_rate_limited(env):
    client, *_ = env
    for _ in range(5):
        assert (await client.post("/api/host/login", json={"pin": "0000"})).status_code == 401
    assert (await client.post("/api/host/login", json={"pin": "1234"})).status_code == 429


async def test_many_wrong_pins_slow_everyone_down_but_lock_nobody_out(env):
    client, *_ = env
    async def login(n, pin):
        return (await client.post("/api/host/login", json={"pin": pin}, headers={"X-Forwarded-For": f"203.0.113.{n}"})).status_code
    assert [await login(n, "0000") for n in range(1, 21)] == [401] * 20
    assert [await login(50, "0000"), await login(50, "0000")] == [401, 429]  # one try a minute now
    assert await login(99, "1234") == 200  # the host still gets in


async def test_half_characters_do_not_break_the_party(env):
    client, party, *_ = env
    await joined(client)
    half = lambda path, text: client.post(path, content=text.encode(), headers={"Content-Type": "application/json"})
    assert (await half("/api/join", '{"name": "\\ud800"}')).status_code == 400  # nothing left of it
    assert (await half("/api/join", '{"name": "Zo\\ud800\\u00e9"}')).status_code == 200
    assert (await half("/api/add", '{"text": "\\ud800"}')).status_code < 500
    assert (await half("/api/host/login", '{"pin": "\\ud800"}')).status_code == 401
    await client.post("/api/host/login", json={"pin": "1234"})
    state = await client.get("/api/host/state")
    assert state.status_code == 200 and "Zoé" in state.text
    json.dumps(party.public_state(), ensure_ascii=False).encode()


async def test_the_host_unblocks_codes_typed_wrong(env):
    client, *_ = env
    async with httpx.AsyncClient(transport=client._transport, base_url=BASE) as guest:
        assert (await guest.post("/api/host/unblock", json={})).status_code == 401
        await client.post("/api/host/login", json={"pin": "1234"})
        assert (await client.get("/api/host/state")).json()["blocked"] == {"code": False, "pin": False}
        for _ in range(10):
            await guest.get("/?code=faux")
        for _ in range(5):
            await guest.post("/api/host/login", json={"pin": "0000"})
        assert (await guest.get("/?code=fete")).status_code == 429
        assert (await client.get("/api/host/state")).json()["blocked"] == {"code": True, "pin": True}
        assert (await client.post("/api/host/unblock", json={})).status_code == 200
        assert (await client.get("/api/host/state")).json()["blocked"] == {"code": False, "pin": False}
        assert (await guest.get("/?code=fete")).status_code == 303
        assert (await guest.post("/api/host/login", json={"pin": "1234"})).status_code == 200


async def test_add_rate_limited_per_device(env):
    client, *_ = env
    await joined(client)
    codes = [(await client.post("/api/add", json={"text": "rien"})).status_code for _ in range(11)]
    assert codes[:10] == [400] * 10
    assert codes[10] == 429


def test_client_ip_from_forwarded_header():
    class Req:
        def __init__(self, headers, host="10.0.0.2"):
            self.headers = headers
            self.client = type("C", (), {"host": host})()

    assert client_ip(Req({"x-forwarded-for": "1.2.3.4, 5.6.7.8"})) == "5.6.7.8"
    assert client_ip(Req({})) == "10.0.0.2"


async def test_events_stream_sends_state_after_add(env):
    client, party, *_ = env
    party.join("dev", "Alice")

    disconnected = False

    async def is_disconnected():
        return disconnected

    gen = sse_events(party, is_disconnected, ping_s=0.05)
    first = await asyncio.wait_for(gen.__anext__(), 1)
    assert first.startswith("data: ") and first.endswith("\n\n")
    await party.add("dev", LINK)
    nxt = await asyncio.wait_for(gen.__anext__(), 1)
    while "Song Y1" not in nxt:
        nxt = await asyncio.wait_for(gen.__anext__(), 1)
    assert '"guest_name": "Alice"' in nxt
    ping = None
    for _ in range(5):
        ping = await asyncio.wait_for(gen.__anext__(), 1)
        if ping.startswith(":"):
            break
    assert ping.startswith(":")
    disconnected = True
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(gen.__anext__(), 1)


async def test_qr_svg(env):
    client, *_ = env
    await enter(client)
    r = await client.get("/qr.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
    assert "<svg" in r.text


async def test_config(env):
    client, *_ = env
    await enter(client)
    assert (await client.get("/api/config")).json() == {"ios_shortcut_url": None}


async def test_manifest_start_url_carries_device_token(env):
    client, *_ = env
    m = (await client.get("/manifest.webmanifest")).json()
    assert m["start_url"] == "/"
    assert m["share_target"] == {"action": "/share", "method": "GET",
                                 "params": {"title": "title", "text": "text", "url": "url"}}
    assert m["display"] == "standalone" and m["name"] == "Pauliste"
    await joined(client)
    device = client.cookies["device"]
    r = await client.get("/manifest.webmanifest")
    assert r.headers["content-type"].startswith("application/manifest+json")
    assert r.json()["start_url"] == f"/?k={device}"


async def test_the_host_page_is_an_app_of_its_own(env):
    client, *_ = env
    m = (await client.get("/host.webmanifest")).json()  # before any code or PIN: the page itself asks
    guest = (await client.get("/manifest.webmanifest")).json()
    assert m["start_url"] == m["scope"] == m["id"] == "/host" and m["display"] == "standalone"
    assert m["id"] != guest["id"] and m["name"] != guest["name"]
    for icon in m["icons"]:
        assert (await client.get(icon["src"])).status_code == 200 and icon["src"] not in [i["src"] for i in guest["icons"]]
    assert '<link rel="manifest" href="/host.webmanifest">' in (await client.get("/host")).text


async def test_k_param_restores_guest_cookies(env, tmp_path):
    client, party, fake, app = env
    await joined(client, "Alice")
    device = client.cookies["device"]
    # the iPhone home-screen app: no cookies at all
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as fresh:
        r = await fresh.get(f"/?k={device}&x=1")
        assert r.status_code == 303 and r.headers["location"] == "/?x=1"
        me = (await fresh.get("/api/me")).json()
        assert me["guest"]["name"] == "Alice"
        assert len(party.guests) == 1


async def test_unknown_k_is_ignored(env):
    client, party, fake, app = env
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as fresh:
        r = await fresh.get("/?k=nope")
        assert r.status_code == 403
        assert "device" not in fresh.cookies


async def test_me_returns_own_device_key_for_home_screen(env):
    client, *_ = env
    await joined(client)
    me = (await client.get("/api/me")).json()
    assert me["k"] == client.cookies["device"]


async def test_share_without_name_non_latin1_title(env):
    client, party, *_ = env
    await enter(client)
    r = await client.get("/share", params={"title": "Song – Live ’23 🎉", "text": f"Écoute {LINK} …"})
    assert r.status_code == 303 and r.headers["location"] == "/?join=1"
    data = (await client.post("/api/join", json={"name": "Bob"})).json()
    assert data["add_result"]["ok"] is True
    assert len(party.queue) == 1


def test_paste_field_accepts_text_with_words():
    """iOS/Android copy 'Écoute … https://…': a type=url field would reject it client-side."""
    from pauliste.app import STATIC

    html = (STATIC / "index.html").read_text(encoding="utf-8")
    tag = html[html.index('id="link"') - 10: html.index('id="link"') + 120]
    assert 'type="url"' not in tag and 'type="search"' in tag and 'required' not in tag


async def test_host_fallback_add_list_remove(env):
    client, party, fake, _ = env
    fake.playlists = {"spotify:playlist:abc": [YT.uri, YT2.uri], "subidy:playlist:9": [YT.uri]}
    fake.playlist_names = {"spotify:playlist:abc": "Apéro", "subidy:playlist:9": "Secours maison"}
    assert (await client.post("/api/host/fallback", json={"text": "x"})).status_code == 401
    await host(client)
    r = await client.get("/api/host/playlists")
    assert r.json() == [{"uri": "spotify:playlist:abc", "name": "Apéro"}, {"uri": "subidy:playlist:9", "name": "Secours maison"}]
    r = await client.post("/api/host/fallback", json={"text": "https://open.spotify.com/playlist/abc?si=1"})
    assert r.status_code == 200 and r.json() == {"ok": True, "name": "Apéro", "count": 2, "image": None}
    r = await client.post("/api/host/fallback", json={"text": "subidy:playlist:9"})
    assert r.status_code == 200
    assert [f["uri"] for f in (await client.get("/api/host/state")).json()["fallback"]] == ["spotify:playlist:abc", "subidy:playlist:9"]
    r = await client.post("/api/host/fallback", json={"text": "https://youtu.be/abc"})
    assert r.status_code == 400 and r.json()["error"] == "bad_playlist"
    r = await client.post("/api/host/fallback", json={"text": "spotify:playlist:empty"})
    assert r.status_code == 400 and r.json()["error"] == "empty_playlist"
    fake.down = True
    r = await client.post("/api/host/fallback", json={"text": "spotify:playlist:zz"})
    assert r.status_code == 503 and r.json()["error"] == "unavailable"
    assert (await client.get("/api/host/playlists")).json() == []
    fake.down = False
    r = await client.post("/api/host/fallback/remove", json={"uri": "spotify:playlist:abc"})
    assert r.status_code == 200 and [f["uri"] for f in party.fallback] == ["subidy:playlist:9"]


async def test_spectrum_route_gated_and_streams(tmp_path):
    from pauliste.spectrum import Analyzer

    fake = FakeMopidy([YT])
    async with httpx.AsyncClient() as http:
        resolver = Resolver(fake, http)
        party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
        app = create_app(settings(tmp_path), party, Player(party, fake, resolver, []),
                         start_player=False, analyzer=Analyzer())
        routes = {r.path for r in app.routes}
        assert "/api/spectrum" in routes
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
            assert (await client.get("/api/spectrum")).status_code == 403


def test_settings_spectrum_source():
    s = Settings.from_env({"HOST_PIN": "1", "PARTY_CODE": "x", "COOKIE_SECRET": "s", "SPECTRUM_SOURCE": "mopidy:5555"})
    assert s.spectrum_source == ("mopidy", 5555)
    s = Settings.from_env({"HOST_PIN": "1", "PARTY_CODE": "x", "COOKIE_SECRET": "s"})
    assert s.spectrum_source is None


async def test_host_fallback_stores_playlist_image(env):
    client, party, fake, _ = env
    fake.playlists = {"spotify:playlist:abc": [YT.uri]}
    fake.playlist_names = {"spotify:playlist:abc": "Apéro"}
    fake.images = {"spotify:playlist:abc": "https://img/apero.jpg"}
    await host(client)
    r = await client.post("/api/host/fallback", json={"text": "spotify:playlist:abc"})
    assert r.json()["image"] == "https://img/apero.jpg"
    assert party.fallback[0]["image"] == "https://img/apero.jpg"


async def test_search_route(env):
    client, party, fake, _ = env
    fake.search_results["spotify:|any=song"] = [YT, YT2]  # any source works for the fake
    await joined(client)
    r = await client.get("/api/search", params={"q": "song"})
    assert r.status_code == 200
    data = r.json()
    assert [x["uri"] for x in data] == [YT.uri, YT2.uri]
    assert data[0]["title"] == "Song Y1" and data[0]["queued"] is False
    await client.post("/api/add", json={"uri": YT.uri})
    data = (await client.get("/api/search", params={"q": "song"})).json()
    assert data[0]["queued"] is True
    assert (await client.get("/api/search", params={"q": "s"})).json() == []
    fake.down = True
    assert (await client.get("/api/search", params={"q": "song"})).status_code == 503


async def test_search_marks_converted_spotify_track_as_queued(env):
    client, party, fake, _ = env
    sp = Track("spotify:track:y1", "Song Y1", "Y", "spotify", 200000)
    fake.add(sp)
    fake.search_results["spotify:|any=song"] = [sp]
    fake.search_results["youtube:|any=Y Song Y1"] = [YT]
    await joined(client)
    assert (await client.post("/api/add", json={"uri": sp.uri})).json()["ok"]
    assert (await client.get("/api/search", params={"q": "song"})).json()[0]["queued"] is True


async def test_add_by_uri_route(env):
    client, party, *_ = env
    await joined(client)
    r = await client.post("/api/add", json={"uri": YT2.uri})
    assert r.status_code == 200 and r.json()["ok"]
    r = await client.post("/api/add", json={"uri": "local:track:x"})
    assert r.status_code == 400 and r.json()["error"] == "unsupported"


async def test_search_rate_limited(env):
    client, *_ = env
    await joined(client)
    codes = [(await client.get("/api/search", params={"q": "zz"})).status_code for _ in range(31)]
    assert codes[-1] == 429 and codes[0] == 200


async def test_host_sets_screen_theme(env):
    client, party, *_ = env
    await enter(client)
    assert (await client.post("/api/host/theme", json={"theme": "vinyl"})).status_code == 401
    await host(client)
    r = await client.post("/api/host/theme", json={"theme": "vinyl"})
    assert r.status_code == 200 and party.public_state()["theme"] == "vinyl"
    assert (await client.post("/api/host/theme", json={"theme": "nope"})).status_code == 400
    assert (await client.get("/api/state")).json()["theme"] == "vinyl"
    assert (await client.get("/api/host/state")).json()["themes"][0] == {"id": "neon", "name": "Néon"}


async def test_screen_theme_scripts_served(env):
    client, *_ = env
    await enter(client)
    from pauliste.party import THEMES

    for theme in THEMES:
        r = await client.get(f"/static/themes/{theme}.js")
        assert r.status_code == 200 and f'registerTheme("{theme}"' in r.text


async def test_pauliste_theme_is_offered_and_loaded_by_the_screen(env):
    client, party, *_ = env
    await enter(client)
    await host(client)
    assert {"id": "pauliste", "name": "Pauliste"} in (await client.get("/api/host/state")).json()["themes"]
    assert (await client.post("/api/host/theme", json={"theme": "pauliste"})).status_code == 200
    screen = (await client.get("/screen")).text
    assert '<script src="/static/themes/pauliste.js"></script>' in screen
    assert (await client.get("/static/themes/pauliste.js")).status_code == 200


def test_public_url_defaults_to_localhost():
    # No one's domain baked in: a fresh install works on the machine itself until PUBLIC_URL is set.
    s = Settings.from_env({"HOST_PIN": "1", "PARTY_CODE": "x", "COOKIE_SECRET": "s"})
    assert s.public_url == "http://localhost:8000"
    assert Settings(host_pin="1", party_code="x", cookie_secret="s").public_url == "http://localhost:8000"


async def test_search_route_can_ask_one_source(env):
    client, party, fake, _ = env
    asked = []
    orig = fake.search

    async def spy(query, uris):
        asked.append(uris)
        return await orig(query, uris)

    fake.search = spy
    await joined(client)
    assert (await client.get("/api/search", params={"q": "song", "source": "youtube"})).status_code == 200
    assert asked == [["youtube:"]]
    assert (await client.get("/api/search", params={"q": "song", "source": "deezer"})).status_code == 400
    fake.down = True
    r = await client.get("/api/search", params={"q": "song", "source": "spotify"})
    assert r.status_code == 503 and r.json()["error"] == "source_down"


async def test_host_pause_route(env):
    client, *_ = env
    await host(client)
    r = await client.post("/api/host/pause", json={"paused": True})
    assert r.status_code == 200 and "ok" in r.json()
    assert "paused_at" in (await client.get("/api/host/state")).json()


async def test_host_seek_route(env):
    client, *_ = env
    await host(client)
    r = await client.post("/api/host/seek", json={"item_id": "x", "position_ms": 1000})
    assert r.status_code == 200 and r.json() == {"ok": False}
    assert (await client.post("/api/host/seek", json={"item_id": "x", "position_ms": "a"})).status_code == 400


@respx.mock
async def test_art_route_finds_a_cover_for_a_track_without_one(env):
    client, party, fake, _ = env
    await enter(client)
    respx.get("https://api.deezer.com/search").mock(
        return_value=httpx.Response(200, json={"data": [{"album": {"cover_big": "https://cdn/x.jpg"}}]}))
    r = await client.get("/api/art", params={"uri": "subidy:song:1", "artist": "A", "title": "T"})
    assert r.status_code == 302 and r.headers["location"] == "https://cdn/x.jpg"
    respx.get("https://api.deezer.com/search").mock(return_value=httpx.Response(200, json={"data": []}))
    r = await client.get("/api/art", params={"uri": "subidy:song:2", "artist": "B", "title": "U"})
    assert r.status_code == 404


async def test_tracks_without_an_image_point_to_the_art_route(env):
    client, party, fake, _ = env
    item = QueueItem("x", Track("subidy:song:9", "One More Time", "Daft Punk", "subsonic", 1000), None, 0)
    party.set_now_playing(item)
    await enter(client)
    img = (await client.get("/api/state")).json()["now_playing"]["image"]
    assert img.startswith("/api/art?") and "subidy%3Asong%3A9" in img


async def test_host_state_lists_source_warnings(env):
    client, party, fake, app = env
    await host(client)
    assert (await client.get("/api/host/state")).json()["health"] == []
    app.state.health._problems = {"youtube_cookies": 1.0}
    [w] = (await client.get("/api/host/state")).json()["health"]
    assert w["id"] == "youtube_cookies"


def test_status_dir_setting():
    assert Settings.from_env({"HOST_PIN": "1", "COOKIE_SECRET": "s", "PARTY_CODE": "p"}).status_dir == "/var/lib/pauliste-status"
    assert Settings.from_env({"HOST_PIN": "1", "COOKIE_SECRET": "s", "PARTY_CODE": "p", "STATUS_DIR": "/x"}).status_dir == "/x"


async def test_guest_cancels_own_track_over_http(env):
    client, party, *_ = env
    await joined(client)
    item = (await client.post("/api/add", json={"text": LINK})).json()["item"]
    me = (await client.get("/api/me")).json()
    assert [(m["id"], m["position"]) for m in me["mine"]] == [(item["id"], 1)]
    r = await client.post("/api/cancel", json={"id": item["id"]})
    assert r.status_code == 200 and r.json()["ok"] and r.json()["balance"] == 3 and r.json()["mine"] == []
    r = await client.post("/api/cancel", json={"id": item["id"]})
    assert r.status_code == 400 and r.json()["error"] == "not_yours"


async def test_long_track_needs_host_approval_over_http(env):
    client, party, fake, _ = env
    mix = Track("youtube:video:mix", "Mix", "DJ", "youtube", 3_600_000)
    fake.add(mix)
    fake.search_results["youtube:|any=mix"] = [mix, YT]
    await joined(client)
    found = (await client.get("/api/search", params={"q": "mix", "source": "youtube"})).json()
    assert [t["long"] for t in found] == [True, False]
    r = (await client.post("/api/add", json={"uri": mix.uri})).json()
    assert r["ok"] and r["approval"]
    assert (await client.get("/api/me")).json()["mine"][0]["approval"] is True
    assert (await client.post("/api/host/approve", json={"item_id": r["item"]["id"]})).status_code == 401
    await host(client)
    state = (await client.get("/api/host/state")).json()
    assert [a["title"] for a in state["approvals"]] == ["Mix"]
    assert (await client.post("/api/host/approve", json={"item_id": r["item"]["id"], "ok": True})).json() == {"ok": True}
    assert [i.track.uri for i in party.queue.ordered()] == [mix.uri]


async def test_host_sets_length_limit_and_normalization(env):
    client, party, *_ = env
    await enter(client)
    await host(client)
    assert (await client.post("/api/host/max-minutes", json={"minutes": 15})).json() == {"ok": True}
    assert party.max_minutes == 15
    for bad in (-1, "10", True, 1000):
        assert (await client.post("/api/host/max-minutes", json={"minutes": bad})).status_code == 400
    assert (await client.post("/api/host/normalize", json={"on": False})).json() == {"ok": True}
    assert party.normalize is False
    assert (await client.post("/api/host/tight", json={"on": True})).json() == {"ok": True}
    assert party.tight is True


async def test_sharing_a_long_track_says_it_waits_for_the_host(env):
    client, _, fake, _ = env
    fake.add(Track("youtube:video:mix", "Mix", "DJ", "youtube", 3_600_000))
    await joined(client)
    r = await client.get("/share", params={"text": "https://youtu.be/mix"})
    assert r.headers["location"] == "/?added=approval"


async def test_host_removes_and_clears_guests(env):
    client, party, _, _ = env
    await joined(client)
    party.join("other", "Bob")
    gid = party.guest(client.cookies["device"]).id
    for path in ("guests/remove", "guests/clear", "restart"):
        assert (await client.post("/api/host/" + path, json={})).status_code == 401
    await host(client)
    assert (await client.post("/api/host/guests/remove", json={"guest_id": gid})).json() == {"ok": True}
    assert (await client.get("/api/me")).json().get("guest") is None
    assert (await client.post("/api/host/guests/clear", json={})).json() == {"ok": True, "removed": 1}
    assert not party.guests


@respx.mock
async def test_host_restarts_the_players(tmp_path):
    fake = FakeMopidy([YT])
    a = respx.post("http://mopidy:6679/restart").mock(return_value=httpx.Response(200))
    b = respx.post("http://mopidy-b:6679/restart").mock(return_value=httpx.Response(200))
    async with httpx.AsyncClient() as http:
        resolver = Resolver(fake, http)
        party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
        left = []
        app = create_app(settings(tmp_path, mopidy_url_b="http://mopidy-b:6680"), party, Player(party, fake, resolver, []),
                         start_player=False, leave=lambda: left.append(1))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
            await host(client)
            assert (await client.post("/api/host/restart", json={"what": "players"})).json() == {"ok": True}
            assert a.called and b.called and not left
            b.mock(side_effect=httpx.ConnectError("x"))
            r = await client.post("/api/host/restart", json={"what": "players"})
            assert r.status_code == 502 and "2" in r.json()["error"]
            assert (await client.post("/api/host/restart", json={"what": "x"})).status_code == 400
            party.join("d", "Alice")
            assert (await client.post("/api/host/restart", json={"what": "app"})).json() == {"ok": True}
            await asyncio.sleep(0.4)
            assert left == [1]
