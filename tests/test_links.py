import pytest

from pauliste.links import parse_link

SUB = "https://music.example.org"


def test_parse_spotify_share_text():
    ref = parse_link(
        "Écoute Dancing Queen sur Spotify https://open.spotify.com/track/0GjEhVFGZW8afUYGChu3Rr?si=abc"
    )
    assert ref.kind == "spotify_track"
    assert ref.id == "0GjEhVFGZW8afUYGChu3Rr"


@pytest.mark.parametrize(
    "text,kind,id_",
    [
        ("https://open.spotify.com/intl-fr/track/0GjEhVFGZW8afUYGChu3Rr", "spotify_track", "0GjEhVFGZW8afUYGChu3Rr"),
        ("https://open.spotify.com/album/1DFixLWuPkv3KT3TnV35m3", "spotify_other", "1DFixLWuPkv3KT3TnV35m3"),
        ("https://open.spotify.com/playlist/37i9dQZF1DX", "spotify_other", "37i9dQZF1DX"),
        ("https://www.deezer.com/fr/track/3135556", "deezer_track", "3135556"),
        ("https://deezer.com/track/3135556?utm=x", "deezer_track", "3135556"),
        ("https://www.deezer.com/fr/album/302127", "deezer_other", "302127"),
        ("https://link.deezer.com/s/abc", "deezer_short", "abc"),
        ("https://deezer.page.link/xyz", "deezer_short", "xyz"),
        ("https://youtu.be/dQw4w9WgXcQ?si=x", "youtube", "dQw4w9WgXcQ"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1", "youtube", "dQw4w9WgXcQ"),
        ("https://m.youtube.com/watch?v=dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ"),
        ("https://music.youtube.com/watch?v=dQw4w9WgXcQ&feature=share", "youtube", "dQw4w9WgXcQ"),
        ("https://youtube.com/shorts/dQw4w9WgXcQ", "youtube", "dQw4w9WgXcQ"),
        ("https://example.com/x", "unknown", ""),
    ],
)
def test_parse_table(text, kind, id_):
    ref = parse_link(text)
    assert (ref.kind, ref.id) == (kind, id_)


def test_subsonic_share():
    ref = parse_link(f"Écoute ça {SUB}/share/AbC123", subsonic_url=SUB)
    assert (ref.kind, ref.id) == ("subsonic_share", "AbC123")


def test_navidrome_share():
    navi = "https://navidrome.example.net/music"
    for sub in (SUB, None):
        ref = parse_link(f"{navi}/share/AbC123", subsonic_url=sub, navidrome_url=navi)
        assert (ref.kind, ref.id) == ("navidrome_share", "AbC123")
    assert parse_link(f"{SUB}/share/AbC123", subsonic_url=SUB, navidrome_url=navi).kind == "subsonic_share"


def test_subsonic_without_config_is_unknown():
    assert parse_link(f"{SUB}/share/AbC123").kind == "unknown"


def test_no_url():
    assert parse_link("bonjour") is None
    assert parse_link("") is None


def test_url_keeps_original():
    ref = parse_link("voilà https://youtu.be/dQw4w9WgXcQ !")
    assert ref.url == "https://youtu.be/dQw4w9WgXcQ"


@pytest.mark.parametrize(
    "text,uri",
    [
        ("https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M?si=x", "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M"),
        ("Écoute https://open.spotify.com/intl-fr/album/1DFixLWuPkv3KT3TnV35m3", "spotify:album:1DFixLWuPkv3KT3TnV35m3"),
        ("https://www.youtube.com/playlist?list=PLx0sYbCqOb8TBPRdmBHs5Iftvv9TPboYG", "youtube:playlist:PLx0sYbCqOb8TBPRdmBHs5Iftvv9TPboYG"),
        ("https://music.youtube.com/playlist?list=PL123&si=z", "youtube:playlist:PL123"),
        ("https://www.youtube.com/watch?v=abc&list=PL999", "youtube:playlist:PL999"),
        ("subidy:playlist:42", "subidy:playlist:42"),
        ("navidrome:playlist:42", "navidrome:playlist:42"),
        ("spotify:playlist:abc", "spotify:playlist:abc"),
        ("https://open.spotify.com/track/abc", None),
        ("https://youtu.be/abc", None),
        ("bonjour", None),
    ],
)
def test_parse_playlist(text, uri):
    from pauliste.links import parse_playlist

    assert parse_playlist(text) == uri
