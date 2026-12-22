"""The Mopidy image's Bandcamp module: the part that does not need Mopidy."""

import html
import importlib.util
import json
from pathlib import Path

import httpx
import pytest
import respx

from pauliste import loudness

FILE = Path(__file__).resolve().parent.parent / "deploy/mopidy/bandcamp/pauliste_bandcamp/page.py"
spec = importlib.util.spec_from_file_location("bandcamp_page", FILE)
page = importlib.util.module_from_spec(spec)
spec.loader.exec_module(page)

URL = "https://band.bandcamp.com/track/song"
URI = "bandcamp:track:" + URL
MP3 = "https://t4.bcbits.com/stream/x/mp3-128/1?token=t"


def html_page(**kw):
    data = {"artist": "Band", "art_id": 42, "trackinfo": [{"title": "Song \"A\" & B", "duration": 61.5, "file": {"mp3-128": MP3}}], **kw}
    return f'<script data-tralbum="{html.escape(json.dumps(data))}"></script>'


def test_reads_a_track_page():
    assert page.parse(html_page()) == {"title": 'Song "A" & B', "artist": "Band", "duration_ms": 61500, "stream": MP3,
                                       "image": "https://f4.bcbits.com/img/a0000000042_10.jpg"}


@pytest.mark.parametrize("text", ["<html></html>", '<a data-tralbum="{oops">', html_page(trackinfo=[]), html_page(trackinfo=None),
                                  html_page(trackinfo=[{"title": "x", "file": None}])])
def test_page_without_sound_is_refused(text):
    with pytest.raises(page.PageError):
        page.parse(text)


@respx.mock
def test_download_is_kept_and_leaves_no_partial_file(tmp_path):
    read = respx.get(URL).mock(return_value=httpx.Response(200, text=html_page()))
    sound = respx.get(MP3).mock(side_effect=[httpx.Response(410), httpx.Response(200, content=b""), httpx.Response(200, content=b"mp3")])
    with httpx.Client() as http:
        with pytest.raises(httpx.HTTPError):
            page.download(http, URI, tmp_path)
        with pytest.raises(page.PageError):
            page.download(http, URI, tmp_path)
        assert list(tmp_path.iterdir()) == []
        f = page.download(http, URI, tmp_path)
        assert page.download(http, URI, tmp_path) == f and f.read_bytes() == b"mp3"
    assert sound.call_count == 3 and read.call_count == 3
    assert [p.name for p in tmp_path.iterdir()] == [f.name]


def test_only_https_pages():
    for uri in ("bandcamp:track:http://x/track/y", "bandcamp:track:file:///etc/passwd", URL):
        assert page.page_url(uri) is None


def test_app_and_module_name_the_file_alike(tmp_path):
    assert loudness.file_key(URI) == page.file_key(URI)
    assert loudness.file_key("youtube:video:abcdefghijk") == "abcdefghijk"
    assert loudness.file_key("subidy:album:1") is None
