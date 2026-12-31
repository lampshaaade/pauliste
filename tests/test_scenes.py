"""The visualizer's scenes: a private folder, and one page leading the other screens."""

import json

import httpx
import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from pauliste.app import create_app
from pauliste.config import Settings
from pauliste.fairqueue import FairQueue
from pauliste.party import Party
from pauliste.player import Player
from pauliste.resolve import Resolver
from pauliste.scenes import Scenes, Screens
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy
from tests.test_player_api import BASE, ORIGIN, make

FILM = bytes(range(256)) * 8


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "scenes"
    (d / "films").mkdir(parents=True)
    (d / "films" / "one.mp4").write_bytes(FILM)
    (d / "plans.json").write_text(json.dumps([{"id": "one", "shots": [[0, 2, 0.5]]}, {"id": "gone", "shots": []}]))
    (d / "secret.mp4").write_bytes(b"no")
    return d


@pytest.fixture
def client(tmp_path, folder):
    app = make(tmp_path, None, scenes_dir=str(folder))
    with TestClient(app, base_url=BASE) as c:
        yield c


def settings(**more):
    return Settings(host_pin="1234", party_code="fete", cookie_secret="secret", **more)


def party_of(tmp_path):
    return Party(TokenBook(), FairQueue(), Resolver(FakeMopidy(), httpx.AsyncClient()), Store(tmp_path / "s.json"))


def login(c):
    assert c.post("/api/player/login", json={"pin": "1234"}).status_code == 200


def screens(c):
    return c.websocket_connect("wss://testserver/api/screens", headers=ORIGIN)


# ---- the folder ------------------------------------------------------------
def test_only_films_that_are_there(folder):
    assert [(p["id"], p["size"]) for p in Scenes(folder).plans()] == [("one", len(FILM))]


@pytest.mark.parametrize("name", ["../secret", "..", "", "One", "one.mp4", "a/b", "one\n"])
def test_a_name_never_leaves_the_folder(folder, name):
    assert Scenes(folder).file(name) is None


def test_without_a_folder_or_with_a_broken_list(tmp_path):
    assert Scenes(None).plans() == [] and not Scenes(None).there and Scenes(None).file("one") is None
    (tmp_path / "plans.json").write_text("{")
    assert Scenes(tmp_path).plans() == []


def test_a_new_list_is_read_again(folder):
    s = Scenes(folder)
    s.plans()
    (folder / "films" / "two.mp4").write_bytes(b"x")
    (folder / "plans.json").write_text(json.dumps([{"id": "two"}]))
    import os
    os.utime(folder / "plans.json", (1, 1))
    assert [p["id"] for p in s.plans()] == ["two"]


# ---- access ------------------------------------------------------------------
def test_the_party_code_is_not_enough(client):
    client.get("/?code=fete")
    assert client.get("/api/me").status_code != 403
    assert client.get("/api/scenes").status_code == 401
    assert client.get("/api/scenes/one").status_code == 401
    with screens(client) as ws, pytest.raises(WebSocketDisconnect) as e:
        ws.receive_json()
    assert e.value.code == 4401


def test_nothing_without_the_code_either(client):
    assert client.get("/api/scenes/one").status_code in (401, 403)


@pytest.mark.parametrize("path", ["/api/player/login", "/api/host/login"])
def test_the_pin_opens_the_films(client, path):
    assert client.post(path, json={"pin": "1234"}).status_code == 200
    assert client.get("/api/scenes").json()[0]["id"] == "one"
    assert client.get("/api/scenes/one").content == FILM
    part = client.get("/api/scenes/one", headers={"Range": "bytes=10-19"})
    assert (part.status_code, part.content) == (206, FILM[10:20])
    assert client.head("/api/scenes/one").headers["content-length"] == str(len(FILM))
    assert client.get("/api/scenes/gone").status_code == 404


def test_orders_refuse_another_site(client):
    login(client)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("wss://testserver/api/screens", headers={"Origin": "https://evil.example"}) as ws:
            ws.receive_json()


# ---- who leads ---------------------------------------------------------------
def drain(screen):
    out = []
    while not screen.out.empty():
        out.append(screen.out.get_nowait())
    return out


def test_the_sound_leads_then_the_first_one():
    s = Screens()
    first, copy, laptop = s.join(True, False), s.join(False, False), s.join(True, True)
    assert s.leader is laptop
    assert drain(first)[-1] == {"type": "lead", "you": False}
    s.leave(laptop)
    assert s.leader is first and drain(first) == [{"type": "lead", "you": True}]
    s.leave(first)
    assert s.leader is None  # a copy never leads
    assert drain(copy) == [{"type": "lead", "you": False}]


def test_two_sounds_do_not_take_turns():
    s = Screens()
    a, b = s.join(True, True), s.join(True, True)
    s.change(b, True, True)
    assert s.leader is a


def test_only_the_leader_is_followed():
    s = Screens()
    a, b = s.join(True, False), s.join(True, False)
    drain(a), drain(b)
    assert not s.cue(b, {"film": "one"}) and drain(a) == []
    assert s.cue(a, {"film": "one"}) and drain(a) == [] and drain(b) == [{"type": "cue", "film": "one"}]
    assert drain(s.join(False, False))[-1] == {"type": "cue", "film": "one"}  # arriving in the middle


def test_the_sound_and_the_test_card_are_told_apart_from_the_orders():
    s = Screens()
    a, b = s.join(True, True), s.join(False, False)
    s.cue(a, {"film": "one"})
    s.cue(a, {"delay": 1.5, "test": True}, "sound")
    assert drain(s.join(False, False))[1:] == [{"type": "cue", "film": "one"}, {"type": "sound", "delay": 1.5, "test": True}]
    drain(a), drain(b)
    s.ask(b, {"test": False})
    assert drain(a) == [{"type": "ask", "test": False}] and drain(b) == []


def test_the_copies_showing_the_visualizer_are_counted():
    s = Screens()
    a, b = s.join(True, True), s.join(False, False)
    drain(a)
    s.change(b, False, False, showing=True)
    assert s.watching == 1 and drain(a) == [{"type": "watching", "n": 1}]
    s.leave(b)
    assert s.watching == 0 and drain(a) == [{"type": "watching", "n": 0}]


def test_clips_wait_for_a_screen_that_shows_them(tmp_path):
    party = Party(TokenBook(), FairQueue(), Resolver(FakeMopidy([]), None), Store(tmp_path / "s.json"))
    party.set_visualizer(True, copies=True)
    assert not party.visualizer_shown
    party.copies_watching = 1
    assert party.visualizer_shown
    party.set_visualizer(True)
    assert party.public_state()["visualizer"]["copies"] is False
    party.set_visualizer(False, copies=True)
    assert not party.visual_copies and not party.visualizer_shown


def test_a_slow_screen_keeps_the_latest_orders():
    s = Screens()
    a, b = s.join(True, False), s.join(False, False)
    for n in range(200):
        s.cue(a, {"n": n})
    got = drain(b)
    assert len(got) == 50 and got[-1]["n"] == 199


def test_orders_through_the_server(client):
    login(client)
    with screens(client) as a, screens(client) as b:
        assert a.receive_json() == b.receive_json() == {"type": "lead", "you": False}
        a.send_json({"type": "ping", "t": 5})
        pong = a.receive_json()
        assert pong["type"] == "pong" and pong["t"] == 5 and pong["server"] > 1e9
        a.send_text("not json")
        a.send_text("[1]")
        a.send_text(json.dumps({"type": "cue", "x": "y" * 5000}))
        a.send_json({"type": "hello", "lead": True, "sound": False})
        assert a.receive_json() == {"type": "lead", "you": True}
        a.send_json({"type": "cue", "film": "one", "at": 12.5})
        assert b.receive_json() == {"type": "cue", "film": "one", "at": 12.5}


def test_what_cannot_be_written_never_reaches_the_others(client):
    login(client)
    with screens(client) as a, screens(client) as b:
        a.receive_json(), b.receive_json()
        a.send_json({"type": "hello", "lead": True, "sound": False})
        a.receive_json()
        a.send_text('{"type": "cue", "film": "x\\ud800"}')
        assert b.receive_json() == {"type": "cue", "film": "x"}
        b.send_bytes(b"bytes")  # only its sender is let go
        a.send_json({"type": "ping", "t": 1})
        assert a.receive_json()["type"] == "pong"


def test_the_screen_knows_there_are_scenes(tmp_path, folder):
    for more, there in (({"scenes_dir": str(folder)}, True), ({}, False)):
        party = party_of(tmp_path)
        create_app(settings(**more), party, Player(party, FakeMopidy(), party.resolver, []), start_player=False)
        assert party.public_state()["scenes"] is there


def test_folder_from_the_environment():
    base = {"HOST_PIN": "1", "PARTY_CODE": "a", "COOKIE_SECRET": "b"}
    assert Settings.from_env(base).scenes_dir is None
    assert Settings.from_env({**base, "SCENES_DIR": "/scenes"}).scenes_dir == "/scenes"
