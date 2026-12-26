"""Standby: the players and the app give way to tiny servers that wait for the host."""

import asyncio
import http.client
import importlib.util
import json
import threading
from pathlib import Path

import httpx
import pytest
import respx

from pauliste import asleep
from pauliste.app import create_app, wake_players
from pauliste.config import Settings
from pauliste.fairqueue import FairQueue
from pauliste.models import Track
from pauliste.party import Party
from pauliste.player import Player
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy

ROOT = Path(__file__).resolve().parent.parent
MOPIDY = ROOT / "deploy" / "mopidy"
YT = Track("youtube:video:y1", "Song Y1", "Y", "youtube", 200000)
A, B = "http://mopidy:6679", "http://mopidy-b:6679"


def load(name):
    spec = importlib.util.spec_from_file_location(name, MOPIDY / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def settings(tmp_path, **kw):
    return Settings(host_pin="1234", party_code="fete", cookie_secret="secret", data_dir=str(tmp_path), **kw)


def ask(port, method, path, body=None, **headers):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
    r = c.getresponse()
    out = r.status, r.read().decode(), r.headers
    c.close()
    return out


def background(server, wait):
    t = threading.Thread(target=wait, args=(server,), daemon=True)
    t.start()
    return server.server_address[1], t


# ---- players ---------------------------------------------------------

def test_a_sleeping_player_waits_for_the_wake_up(tmp_path):
    flag = tmp_path / "asleep"
    flag.touch()
    mod = load("asleep")
    port, t = background(mod.make(flag, ("127.0.0.1", 0)), mod.wait)
    assert ask(port, "GET", "/asleep")[0] == 200
    assert ask(port, "POST", "/sleep")[0] == 200
    assert ask(port, "POST", "/other")[0] == 404
    assert flag.exists() and t.is_alive()
    assert ask(port, "POST", "/wake")[0] == 200
    t.join(5)
    assert not t.is_alive() and not flag.exists()


def test_the_player_container_checks_the_flag_before_anything_else():
    text = (MOPIDY / "entrypoint.sh").read_text(encoding="utf-8")
    assert text.index("asleep.py") < text.index("envsubst") and text.index("asleep.py") < text.index("cache_trim.py")
    assert "asleep.py" in (MOPIDY / "Dockerfile").read_text(encoding="utf-8")


# ---- app -------------------------------------------------------------

@pytest.fixture
def sleeping(tmp_path):
    asleep.flag_of(str(tmp_path)).write_text("1798250000")
    server = asleep.make(settings(tmp_path, radio_url="https://radio.example.org"), ("127.0.0.1", 0))
    port, t = background(server, asleep.wait)
    yield port, t, asleep.flag_of(str(tmp_path))
    if t.is_alive():
        server.shutdown()


def test_guests_see_that_pauliste_sleeps(sleeping):
    port, _, _ = sleeping
    status, page, _ = ask(port, "GET", "/")
    assert status == 503 and "en veille" in page and '<section id="host" hidden>' in page
    assert ask(port, "GET", "/api/me")[:2] == (503, '{"error": "asleep"}')
    assert ask(port, "GET", "/healthz")[:2] == (200, "asleep")
    status, page, _ = ask(port, "GET", "/host", Host="radio.example.org")
    assert '<section id="host" hidden>' in page


def test_only_the_host_wakes_it(sleeping):
    port, t, flag = sleeping
    status, page, _ = ask(port, "GET", "/host")
    assert status == 503 and '<section id="host">' in page and 'data-since="1798250000"' in page
    assert ask(port, "POST", "/api/host/wake", {})[0] == 401
    assert ask(port, "POST", "/api/host/wake", {"pin": "0000"})[0] == 401
    assert ask(port, "POST", "/api/host/wake", {}, Cookie="host=nope")[0] == 401
    assert flag.exists() and t.is_alive()
    status, _, headers = ask(port, "POST", "/api/host/wake", {"pin": "1234"})
    assert status == 200 and "HttpOnly" in headers["Set-Cookie"] and "Secure" in headers["Set-Cookie"]
    t.join(5)
    assert not t.is_alive() and not flag.exists()


def test_pin_tries_are_limited_and_odd_bodies_refused(sleeping):
    port, _, flag = sleeping
    for body in ({"pin": "é"}, {"pin": None}, [1], "x", {"pin": "1"}):
        assert ask(port, "POST", "/api/host/wake", body)[0] == 401
    assert ask(port, "POST", "/api/host/wake", {"pin": "1234"})[0] == 429
    assert flag.exists()


async def test_the_usual_host_cookie_wakes_it(sleeping, app_env):
    port, t, _ = sleeping
    client = app_env[0]
    await login(client)
    assert ask(port, "POST", "/api/host/wake", {}, Cookie=f"a=b; host={client.cookies['host']}")[0] == 200
    t.join(5)
    assert not t.is_alive()


def test_main_runs_the_app_with_or_without_standby(tmp_path, monkeypatch):
    ran = []
    monkeypatch.setattr(asleep.os, "execv", lambda path, cmd: ran.append((path, cmd)))
    monkeypatch.setattr(asleep, "make", lambda *a: "server")
    monkeypatch.setattr(asleep, "wait", lambda s: ran.append(s))
    for k, v in {"HOST_PIN": "1", "PARTY_CODE": "x", "COOKIE_SECRET": "s", "DATA_DIR": str(tmp_path)}.items():
        monkeypatch.setenv(k, v)
    asleep.main(["/bin/uvicorn", "x"])
    assert ran == [("/bin/uvicorn", ["/bin/uvicorn", "x"])]
    asleep.flag_of(str(tmp_path)).touch()
    asleep.main(["/bin/uvicorn", "x"])
    assert ran[1:] == ["server", ("/bin/uvicorn", ["/bin/uvicorn", "x"])]


def test_the_app_image_starts_through_standby():
    text = (ROOT / "deploy" / "pauliste.Dockerfile").read_text(encoding="utf-8")
    assert '"-m", "pauliste.asleep", "/app/.venv/bin/uvicorn"' in text and "test -f /data/asleep ||" in text


# ---- going to sleep ---------------------------------------------------

async def login(client):
    assert (await client.post("/api/host/login", json={"pin": "1234"})).status_code == 200


@pytest.fixture
async def app_env(tmp_path):
    fake = FakeMopidy([YT])
    async with httpx.AsyncClient() as web:
        resolver = Resolver(fake, web)
        party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
        left = []
        app = create_app(settings(tmp_path, mopidy_url_b="http://mopidy-b:6680"), party, Player(party, fake, resolver, []),
                         start_player=False, leave=lambda: left.append(1))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver") as client:
            yield client, party, left, asleep.flag_of(str(tmp_path)), app


def players(status=200):
    return {(m, u, p): respx.request(m, u + p).mock(return_value=httpx.Response(status))
            for u in (A, B) for m, p in (("GET", "/asleep"), ("POST", "/sleep"), ("POST", "/wake"))}


@respx.mock
async def test_host_puts_everything_to_sleep(app_env, tmp_path):
    client, party, left, flag, _ = app_env
    routes = players()
    assert (await client.post("/api/host/sleep", json={})).status_code == 401
    await login(client)
    assert (await client.post("/api/host/sleep", json={})).json() == {"ok": True}
    assert routes["POST", A, "/sleep"].called and routes["POST", B, "/sleep"].called and float(flag.read_text()) > 0
    assert party.paused_at is not None
    assert Store(tmp_path / "s.json").load()["paused"] is True
    await asyncio.sleep(0.4)
    assert left == [1]


@respx.mock
async def test_an_old_player_image_changes_nothing(app_env):
    client, party, left, flag, _ = app_env
    routes = players()
    routes["GET", B, "/asleep"].mock(return_value=httpx.Response(501))
    await login(client)
    r = await client.post("/api/host/sleep", json={})
    assert r.status_code == 502 and "2" in r.json()["error"]
    assert not routes["POST", A, "/sleep"].called and not flag.exists() and party.paused_at is None
    await asyncio.sleep(0.4)
    assert not left


@respx.mock
async def test_a_player_failing_on_the_way_wakes_the_other(app_env):
    client, party, left, flag, app = app_env
    routes = players()
    routes["POST", B, "/sleep"].mock(side_effect=httpx.ConnectError("x"))
    await login(client)
    assert (await client.post("/api/host/sleep", json={})).status_code == 502
    await app.state.waker
    assert routes["POST", A, "/wake"].called and not flag.exists() and party.paused_at is None
    await asyncio.sleep(0.4)
    assert not left


@respx.mock
async def test_nothing_sleeps_when_the_flag_cannot_be_written(app_env):
    client, _, left, flag, _ = app_env
    routes = players()
    flag.mkdir()
    await login(client)
    assert (await client.post("/api/host/sleep", json={})).status_code == 500
    assert not routes["POST", A, "/sleep"].called and not left


@respx.mock
async def test_the_players_are_woken_until_they_answer(monkeypatch):
    monkeypatch.setattr("pauliste.app.WAKE_RETRY_S", 0)
    a = respx.post(A + "/wake").mock(side_effect=[httpx.ConnectError("x"), httpx.Response(200)])
    b = respx.post(B + "/wake").mock(return_value=httpx.Response(404))  # an older image: never asleep
    async with httpx.AsyncClient() as web:
        await wake_players(web, ["http://mopidy:6680", "http://mopidy-b:6680"])
    assert a.call_count == 2 and b.call_count == 1


def test_a_pause_survives_a_restart(tmp_path):
    fake = FakeMopidy([YT])
    resolver = Resolver(fake, None)
    party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
    assert Party.restore(party.snapshot(), resolver, party.store).paused_at is None
    party.set_paused(True)
    assert Party.restore(party.snapshot(), resolver, party.store).paused_at is not None


def test_an_awake_player_goes_to_sleep_on_request(tmp_path):
    """The real log watch: it leaves the flag and ends, so that Docker starts the container again."""
    import subprocess
    import sys
    code = f"import sys; sys.path.insert(0, {str(MOPIDY)!r}); import logwatch as l; from pathlib import Path; " \
           f"d = Path({str(tmp_path)!r}); " \
           "l.run([sys.executable, '-c', 'import time; time.sleep(60)'], l.Watch(d / 'a.json'), ('127.0.0.1', 0), d / 'asleep')"
    p = subprocess.Popen([sys.executable, "-B", "-c", code], stderr=subprocess.PIPE, text=True)
    try:
        port = int(p.stderr.readline().split()[-1])
        assert ask(port, "GET", "/asleep")[0] == 200 and ask(port, "POST", "/wake")[0] == 200
        assert not (tmp_path / "asleep").exists() and p.poll() is None
        assert ask(port, "POST", "/sleep")[0] == 200
        p.wait(timeout=10)
        assert (tmp_path / "asleep").exists()
    finally:
        p.kill()
        p.stderr.close()


async def test_resuming_after_standby_starts_the_music_even_if_nothing_played(tmp_path):
    fake = FakeMopidy([YT])
    async with httpx.AsyncClient() as web:
        resolver = Resolver(fake, web)
        party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
        party.join("d", "Alice")
        party.set_paused(True)
        party = Party.restore(party.snapshot(), resolver, party.store)
        player = Player(party, fake, resolver, [])
        assert (await party.add_uri("d", YT.uri)).ok
        await player.tick()
        assert party.now_playing is None
        assert await player.resume()
        await player.tick()
        assert party.now_playing.track == YT
