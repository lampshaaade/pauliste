import httpx
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pauliste.app import create_app
from pauliste.audio import FRAME_BYTES, AudioHub
from pauliste.config import Settings
from pauliste.fairqueue import FairQueue
from pauliste.party import Party
from pauliste.player import Player
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy

BASE = "https://testserver"
ORIGIN = {"Origin": BASE}
STATS = {"type": "stats", "buffer_s": 1.4, "underruns": 1}


def make(tmp_path, hub, **more):
    fake = FakeMopidy()
    resolver = Resolver(fake, httpx.AsyncClient())
    party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
    player = Player(party, fake, resolver, [], listening=hub.listening if hub else None)
    settings = Settings(host_pin="1234", party_code="fete", cookie_secret="secret", data_dir=str(tmp_path), **more)
    return create_app(settings, party, player, start_player=False, hub=hub)


@pytest.fixture
def hub():
    return AudioHub()


@pytest.fixture
def client(tmp_path, hub):
    with TestClient(make(tmp_path, hub), base_url=BASE) as c:
        yield c


def login(client):
    assert client.post("/api/player/login", json={"pin": "1234"}).status_code == 200


def audio(client, cid="a", headers=ORIGIN, **params):
    query = "&".join(f"{k}={v}" for k, v in {"client": cid, **params}.items())
    return client.websocket_connect(f"wss://testserver/api/audio?{query}", headers=headers)


def close_code(ws) -> int:
    with pytest.raises(WebSocketDisconnect) as e:
        while True:
            ws.receive_json()
    return e.value.code


def test_player_cookie_does_not_open_host_api(client):
    login(client)
    assert client.get("/api/host/state").status_code == 401
    assert client.post("/api/host/skip").status_code == 401


def test_player_login_opens_the_screen(client):
    assert client.get("/screen").status_code == 403
    login(client)
    assert client.get("/screen").status_code == 200


def test_player_login_bad_pin(client):
    for pin in ("0", "é", "", "12345", "x"):
        r = client.post("/api/player/login", json={"pin": pin})
        assert (r.status_code, r.json()["error"]) == (401, "bad_pin")
    assert client.post("/api/player/login", json={"pin": "1234"}).status_code == 429
    assert client.post("/api/host/login", json={"pin": "1234"}).status_code == 429  # same limit


@pytest.mark.parametrize("before", ["nothing", "party", "host"])
def test_ws_without_player_cookie_closes_4401(client, before):
    if before == "party":
        client.get("/?code=fete", follow_redirects=False)
    if before == "host":
        assert client.post("/api/host/login", json={"pin": "1234"}).status_code == 200
    with audio(client) as ws:
        assert close_code(ws) == 4401


@pytest.mark.parametrize("headers", [{"Origin": "https://evil.example"}, {}, {"Origin": "null"}])
def test_ws_foreign_origin_refused(client, headers):
    login(client)
    with pytest.raises(WebSocketDisconnect):
        with audio(client, headers=headers):
            pass


def test_ws_streams_pcm_after_hello(client, hub):
    login(client)
    with audio(client) as ws:
        assert ws.receive_json() == {"type": "hello", "buffer_s": 1.5}
        client.portal.call(hub.feed, b"\x01\x02\x03\x04" * 10)
        assert ws.receive_bytes() == b"\x01\x02\x03\x04" * 10
        client.portal.call(hub.flush)
        assert ws.receive_json() == {"type": "flush"}


def test_ws_busy_closes_4409_and_force_replaces(client):
    login(client)
    with audio(client, "a") as a:
        a.receive_json()
        with audio(client, "b") as b:
            assert close_code(b) == 4409
        with audio(client, "b", force=1) as b:
            assert b.receive_json()["type"] == "hello"
            assert close_code(a) == 4410


def test_same_client_replaces_itself(client):
    login(client)
    with audio(client, "a") as a:
        a.receive_json()
        with audio(client, "a") as again:
            assert again.receive_json()["type"] == "hello"
            assert close_code(a) == 4410


def test_stats_make_the_laptop_present_and_leaving_frees_the_place(client, hub):
    login(client)
    with audio(client) as ws:
        ws.receive_json()
        assert not hub.listening()
        ws.send_json(STATS)
        client.portal.call(hub.feed, bytes(FRAME_BYTES))
        ws.receive_bytes()
        wait_until(client, hub.listening)
        assert hub.status() == {"connected": True, "buffer_s": 1.4, "underruns": 1, "delay_s": 1.4}
    wait_until(client, lambda: not hub.listening())
    with audio(client, "other") as ws:
        assert ws.receive_json()["type"] == "hello"


def wait_until(client, condition, tries=100):
    import anyio

    for _ in range(tries):
        if condition():
            return
        client.portal.call(anyio.sleep, 0.01)
    raise AssertionError("jamais arrivé")


BAD = ["pas du json", "[]", "3", '{"type":"stats","buffer_s":"x","underruns":0}', '{"type":"stats"}',
       '{"type":"stats","buffer_s":NaN,"underruns":0}', '{"type":"stats","buffer_s":1,"underruns":true}',
       '{"type":"stats","buffer_s":1' + "0" * 400 + ',"underruns":0}']


def test_malformed_stats_ignored(client, hub):
    import anyio

    login(client)
    with audio(client) as ws:
        ws.receive_json()
        for text in BAD:
            ws.send_text(text)
        ws.send_bytes(b"\x00")
        client.portal.call(anyio.sleep, 0.05)
        assert not hub.listening()
        ws.send_json(STATS)
        wait_until(client, hub.listening)


def test_status(client):
    assert client.get("/api/player/status").json() == {"enabled": True, "authorized": False}
    login(client)
    assert client.get("/api/player/status").json() == {"enabled": True, "authorized": True}


def test_status_disabled_without_hub(tmp_path):
    with TestClient(make(tmp_path, None), base_url=BASE) as c:
        login(c)
        assert c.get("/api/player/status").json()["enabled"] is False
        with pytest.raises(WebSocketDisconnect):
            with audio(c):
                pass
        c.post("/api/host/login", json={"pin": "1234"})
        assert c.get("/api/host/state").json()["player"] is None


def test_host_state_reports_player(client, hub):
    client.post("/api/host/login", json={"pin": "1234"})
    assert client.get("/api/host/state").json()["player"] == {"connected": False, "buffer_s": None, "underruns": 0, "delay_s": 0.0}


def test_party_follows_the_laptop(tmp_path, monkeypatch):
    from pauliste import app as app_module

    monkeypatch.setattr(app_module, "PRESENCE_S", 0.01)
    hub = AudioHub()
    fake = FakeMopidy()
    resolver = Resolver(fake, httpx.AsyncClient())
    party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
    player = Player(party, fake, resolver, [], listening=hub.listening)
    settings = Settings(host_pin="1234", party_code="fete", cookie_secret="secret", data_dir=str(tmp_path))
    with TestClient(create_app(settings, party, player, hub=hub), base_url=BASE) as c:
        login(c)
        wait_until(c, lambda: party.player_connected is False)
        with audio(c) as ws:
            ws.send_json(STATS)
            wait_until(c, lambda: party.player_connected)
        wait_until(c, lambda: not party.player_connected)
        assert party.alerts == ["Aucun lecteur connecté — musique en pause"]
