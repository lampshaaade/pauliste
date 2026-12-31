import json

import httpx
import pytest
import respx

from pauliste.health import Health
from pauliste.resolve import SubsonicCreds

SUB = "https://music.example.org"
CREDS = SubsonicCreds(SUB, "u", "p")


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as h:
        yield h


def ping(status="ok", **extra):
    return httpx.Response(200, json={"subsonic-response": {"status": status, **extra}})


@respx.mock
async def test_subsonic_up_means_no_warning(http, tmp_path):
    respx.get(f"{SUB}/rest/ping").mock(return_value=ping())
    h = Health(http, CREDS, tmp_path, clock=lambda: 1000.0)
    await h.check()
    assert h.warnings() == []


@respx.mock
async def test_subsonic_unreachable_is_reported(http, tmp_path):
    respx.get(f"{SUB}/rest/ping").mock(side_effect=httpx.ConnectError("down"))
    h = Health(http, CREDS, tmp_path, clock=lambda: 1000.0)
    await h.check()
    [w] = h.warnings()
    assert w["id"] == "subsonic_down" and "ne répond pas" in w["text"]


@respx.mock
async def test_subsonic_refusing_the_login_is_reported(http, tmp_path):
    respx.get(f"{SUB}/rest/ping").mock(return_value=ping("failed", error={"code": 40, "message": "Wrong username or password"}))
    h = Health(http, CREDS, tmp_path, clock=lambda: 1000.0)
    await h.check()
    assert [w["id"] for w in h.warnings()] == ["subsonic_login"]


@respx.mock
async def test_subsonic_back_up_clears_the_warning(http, tmp_path):
    route = respx.get(f"{SUB}/rest/ping")
    route.mock(side_effect=httpx.ConnectError("down"))
    h = Health(http, CREDS, tmp_path, clock=lambda: 1000.0)
    await h.check()
    route.mock(return_value=ping())
    await h.check()
    assert h.warnings() == []


async def test_expired_youtube_cookies_written_by_a_deck_are_reported(http, tmp_path):
    (tmp_path / "a.json").write_text(json.dumps({"problems": {"youtube_cookies": 990.0}}))
    (tmp_path / "b.json").write_text(json.dumps({"problems": {}}))
    h = Health(http, None, tmp_path, clock=lambda: 1000.0)
    await h.check()
    [w] = h.warnings()
    assert w["id"] == "youtube_cookies" and "cookies YouTube" in w["text"]


async def test_no_status_folder_and_no_subsonic_means_nothing_to_say(http, tmp_path):
    h = Health(http, None, tmp_path / "absent", clock=lambda: 1000.0)
    (tmp_path / "junk.json").write_text("{")
    await h.check()
    assert h.warnings() == []


async def test_spotify_offline_is_reported(http, tmp_path):
    (tmp_path / "a.json").write_text(json.dumps({"problems": {"spotify_offline": 990.0}}))
    h = Health(http, None, tmp_path, clock=lambda: 1000.0)
    await h.check()
    [w] = h.warnings()
    assert w["id"] == "spotify_offline" and "Spotify" in w["text"]


@respx.mock
async def test_each_library_has_its_own_warning(http, tmp_path):
    navi = "https://navidrome.example.net"
    respx.get(f"{SUB}/rest/ping").mock(side_effect=httpx.ConnectError("down"))
    route = respx.get(f"{navi}/rest/ping").mock(side_effect=httpx.ConnectError("down"))
    h = Health(http, CREDS, tmp_path, clock=lambda: 1000.0, navidrome=SubsonicCreds(navi, "u", "p"))
    await h.check()
    assert {w["id"] for w in h.warnings()} == {"subsonic_down", "navidrome_down"}
    route.mock(side_effect=None, return_value=ping("failed", error={"code": 40}))
    await h.check()
    texts = {w["id"]: w["text"] for w in h.warnings()}
    assert set(texts) == {"subsonic_down", "navidrome_login"} and "NAVIDROME_USER" in texts["navidrome_login"]
