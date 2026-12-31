import httpx
import pytest
import respx

from pauliste.art import ArtFinder, art_url
from pauliste.models import Track
from pauliste.resolve import SubsonicCreds

SUB = "https://music.example.org"
CREDS = SubsonicCreds(SUB, "u", "p")
DEEZER = "https://api.deezer.com/search"


def ok(body):
    return httpx.Response(200, json={"subsonic-response": {"status": "ok", **body}})


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as h:
        yield h


@respx.mock
async def test_subsonic_cover_comes_from_the_subsonic_server(http):
    respx.get(f"{SUB}/rest/getSong").mock(return_value=ok({"song": {"id": "42", "coverArt": "al-7"}}))
    cover = respx.get(f"{SUB}/rest/getCoverArt").mock(return_value=httpx.Response(200, content=b"JPG", headers={"content-type": "image/jpeg"}))
    art = await ArtFinder(http, CREDS).find("subidy:song:42", "Daft Punk", "One More Time")
    assert art.data == b"JPG" and art.content_type == "image/jpeg" and art.url is None
    assert cover.calls.last.request.url.params["id"] == "al-7"
    assert cover.calls.last.request.url.params["u"] == "u" and "p" not in cover.calls.last.request.url.params


@respx.mock
async def test_without_a_subsonic_cover_deezer_is_asked(http):
    respx.get(f"{SUB}/rest/getSong").mock(return_value=ok({"song": {"id": "42"}}))
    respx.get(DEEZER).mock(return_value=httpx.Response(200, json={"data": [{"album": {"cover_big": "https://cdn/x.jpg"}}]}))
    art = await ArtFinder(http, CREDS).find("subidy:song:42", "Daft Punk", "One More Time")
    assert art.url == "https://cdn/x.jpg" and art.data is None


@respx.mock
async def test_nothing_found_is_remembered(http):
    respx.get(DEEZER).mock(return_value=httpx.Response(200, json={"data": []}))
    finder = ArtFinder(http, None)
    assert await finder.find("subidy:song:1", "X", "Y") is None
    calls = len(respx.calls)
    assert await finder.find("subidy:song:1", "X", "Y") is None
    assert len(respx.calls) == calls


@respx.mock
async def test_a_failing_source_is_not_an_error(http):
    respx.get(f"{SUB}/rest/getSong").mock(side_effect=httpx.ConnectError("down"))
    respx.get(DEEZER).mock(side_effect=httpx.ConnectError("down"))
    assert await ArtFinder(http, CREDS).find("subidy:song:1", "X", "Y") is None


def test_art_url_only_for_tracks_without_an_image():
    with_image = Track("spotify:track:1", "T", "A", "spotify", 1, image="https://i/1.jpg")
    assert art_url(with_image) == "https://i/1.jpg"
    url = art_url(Track("subidy:song:9", "One More Time", "Daft Punk", "subsonic", 1))
    assert url.startswith("/api/art?") and "subidy%3Asong%3A9" in url and "Daft+Punk" in url


@respx.mock
async def test_a_source_that_was_down_is_asked_again(http):
    # gonic unreachable for a moment must not mean "no cover" until the next restart
    song = respx.get(f"{SUB}/rest/getSong").mock(side_effect=httpx.ConnectError("down"))
    respx.get(DEEZER).mock(return_value=httpx.Response(200, json={"data": []}))
    finder = ArtFinder(http, CREDS)
    assert await finder.find("subidy:song:42", "X", "Y") is None
    song.mock(side_effect=None, return_value=ok({"song": {"id": "42", "coverArt": "al-7"}}))
    respx.get(f"{SUB}/rest/getCoverArt").mock(return_value=httpx.Response(200, content=b"JPG", headers={"content-type": "image/jpeg"}))
    art = await finder.find("subidy:song:42", "X", "Y")
    assert art is not None and art.data == b"JPG"


@respx.mock
@pytest.mark.parametrize("subsonic", [CREDS, None])
async def test_navidrome_cover_comes_from_navidrome(http, subsonic):
    navi = "https://navidrome.example.net"
    respx.get(f"{navi}/rest/getSong").mock(return_value=ok({"song": {"id": "42", "coverArt": "mf-42"}}))
    respx.get(f"{navi}/rest/getCoverArt").mock(return_value=httpx.Response(200, content=b"NAVI", headers={"content-type": "image/webp"}))
    art = await ArtFinder(http, subsonic, SubsonicCreds(navi, "u", "p")).find("navidrome:song:42", "X", "Y")
    assert art.data == b"NAVI"
