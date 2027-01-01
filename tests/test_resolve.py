from dataclasses import replace

import httpx
import pytest
import respx

from pauliste.links import parse_link
from pauliste.models import Track
from pauliste.resolve import ResolveError, Resolver, SubsonicCreds
from tests.fakes import FakeMopidy

SUB = "https://music.example.org"
SP = Track("spotify:track:0GjEhVFGZW8afUYGChu3Rr", "Dancing Queen", "ABBA", "spotify", 230000)
YT = Track("youtube:video:dQw4w9WgXcQ", "Never Gonna Give You Up", "Rick Astley", "youtube", 213000)
YT_DQ = Track("youtube:video:dq", "Dancing Queen", "ABBA", "youtube", 231000)
SONG = Track("subidy:song:42", "Song", "Me", "subsonic", 100000)


@pytest.fixture
async def env():
    fake = FakeMopidy([SP, YT, YT_DQ, SONG])
    async with httpx.AsyncClient() as http:
        yield fake, Resolver(fake, http, SubsonicCreds(SUB, "host", "pw"))


def ref(text):
    return parse_link(text, subsonic_url=SUB)


IMG = "https://img/dq.jpg"
# Shown as on Spotify, played from YouTube
DQ_PLAYED = Track("youtube:video:dq", "Dancing Queen", "ABBA", "youtube", 231000, IMG, origin=SP.uri)


async def test_spotify_link_becomes_youtube(env):
    fake, r = env
    fake.add(replace(SP, image=IMG))
    fake.search_results["youtube:|any=ABBA Dancing Queen"] = [replace(YT_DQ, title="Dancing Queen (Remastered)", image="https://yt/x.jpg")]
    assert await r.resolve(ref("https://open.spotify.com/track/0GjEhVFGZW8afUYGChu3Rr?si=1")) == DQ_PLAYED


async def test_spotify_search_pick_becomes_youtube(env):
    fake, r = env
    fake.add(replace(SP, image=IMG))
    fake.search_results["youtube:|any=ABBA Dancing Queen"] = [YT_DQ]
    assert await r.resolve_uri(SP.uri) == DQ_PLAYED


async def test_to_youtube_uses_matcher(env):
    fake, r = env
    live = Track("youtube:video:live", "Dancing Queen (Live)", "ABBA", "youtube", 230000)
    fake.search_results["youtube:|any=ABBA Dancing Queen"] = [live, YT_DQ]
    assert (await r.to_youtube(SP)).uri == YT_DQ.uri


async def test_to_youtube_keeps_youtube_cover_when_original_has_none(env):
    fake, r = env
    fake.search_results["youtube:|any=ABBA Dancing Queen"] = [replace(YT_DQ, image="https://yt/x.jpg")]
    assert (await r.to_youtube(SP)).image == "https://yt/x.jpg"


@respx.mock
async def test_deezer_goes_straight_to_youtube(env):
    fake, r = env
    respx.get("https://api.deezer.com/track/1").mock(
        return_value=httpx.Response(200, json={"id": 1, "title": "Dancing Queen", "duration": 231, "isrc": "SEAYD7601020",
                                               "artist": {"name": "ABBA"}, "album": {"cover_big": IMG}})
    )
    fake.search_results["spotify:|isrc=SEAYD7601020"] = [SP]
    short = Track("youtube:video:short", "Dancing Queen", "ABBA", "youtube", 90000)
    fake.search_results["youtube:|any=ABBA Dancing Queen"] = [short, YT_DQ]
    assert await r.resolve(ref("https://www.deezer.com/track/1")) == replace(DQ_PLAYED, origin=None)


async def test_resolve_youtube(env):
    fake, r = env
    assert await r.resolve(ref("https://youtu.be/dQw4w9WgXcQ")) == YT


async def test_resolve_missing_is_not_found(env):
    fake, r = env
    with pytest.raises(ResolveError) as e:
        await r.resolve(ref("https://open.spotify.com/track/nope"))
    assert e.value.code == "not_found"


@respx.mock
async def test_resolve_deezer_api_error_not_found(env):
    fake, r = env
    respx.get("https://api.deezer.com/track/9").mock(
        return_value=httpx.Response(200, json={"error": {"type": "DataException", "message": "no data"}})
    )
    with pytest.raises(ResolveError) as e:
        await r.resolve(ref("https://www.deezer.com/track/9"))
    assert e.value.code == "not_found"


@respx.mock
async def test_resolve_deezer_short_follows_redirect(env):
    fake, r = env
    respx.get("https://link.deezer.com/s/abc").mock(
        return_value=httpx.Response(302, headers={"Location": "https://www.deezer.com/fr/track/3135556?host=1"})
    )
    respx.get(url__startswith="https://www.deezer.com/fr/track/3135556").mock(return_value=httpx.Response(200, text="ok"))
    respx.get("https://api.deezer.com/track/3135556").mock(
        return_value=httpx.Response(200, json={"id": 3135556, "title": "Dancing Queen", "isrc": "SEAYD7601020", "artist": {"name": "ABBA"}})
    )
    fake.search_results["youtube:|any=ABBA Dancing Queen"] = [YT_DQ]
    assert await r.resolve(ref("https://link.deezer.com/s/abc")) == YT_DQ


@respx.mock
async def test_resolve_deezer_short_to_album_rejected(env):
    fake, r = env
    respx.get("https://link.deezer.com/s/alb").mock(
        return_value=httpx.Response(302, headers={"Location": "https://www.deezer.com/fr/album/302127"})
    )
    respx.get("https://www.deezer.com/fr/album/302127").mock(return_value=httpx.Response(200, text="ok"))
    with pytest.raises(ResolveError) as e:
        await r.resolve(ref("https://link.deezer.com/s/alb"))
    assert e.value.code == "not_a_track"


def shares(entries):
    return {"subsonic-response": {"status": "ok", "shares": {"share": [
        {"id": "other", "url": f"{SUB}/share/other", "entry": [{"id": "1"}]},
        {"id": "AbC123", "url": f"{SUB}/share/AbC123", "entry": entries},
    ]}}}


@respx.mock
async def test_resolve_subsonic_share(env):
    fake, r = env
    route = respx.get(f"{SUB}/rest/getShares").mock(return_value=httpx.Response(200, json=shares([{"id": "42"}])))
    assert await r.resolve(ref(f"{SUB}/share/AbC123")) == SONG
    params = route.calls.last.request.url.params
    assert params["u"] == "host" and params["f"] == "json" and "t" in params and "s" in params


@respx.mock
async def test_resolve_subsonic_album_share_rejected(env):
    fake, r = env
    respx.get(f"{SUB}/rest/getShares").mock(return_value=httpx.Response(200, json=shares([{"id": "1"}, {"id": "2"}])))
    with pytest.raises(ResolveError) as e:
        await r.resolve(ref(f"{SUB}/share/AbC123"))
    assert e.value.code == "not_a_track"


async def test_album_is_not_a_track(env):
    fake, r = env
    with pytest.raises(ResolveError) as e:
        await r.resolve(ref("https://open.spotify.com/album/1DFix"))
    assert e.value.code == "not_a_track"


async def test_unknown_unsupported(env):
    fake, r = env
    with pytest.raises(ResolveError) as e:
        await r.resolve(ref("https://example.com/x"))
    assert e.value.code == "unsupported"


async def test_to_youtube_not_found(env):
    fake, r = env
    with pytest.raises(ResolveError) as e:
        await r.to_youtube(SP)
    assert e.value.code == "no_youtube"


# ---- search -------------------------------------------------------------
def t(uri, title, artist="Daft Punk"):
    source = {"spotify": "spotify", "subidy": "subsonic", "navidrome": "subsonic", "youtube": "youtube"}[uri.split(":")[0]]
    return Track(uri, title, artist, source, 200000)


async def test_search_priority_spotify_then_subsonic(env):
    fake, r = env
    fake.search_results["spotify:|any=get lucky"] = [t("spotify:track:1", "Get Lucky"), t("spotify:track:2", "Get Lucky - Radio Edit")]
    fake.search_results["subidy:|any=get lucky"] = [t("subidy:song:5", "Get Lucky (Live)"), t("subidy:song:6", "Get lucky")]
    fake.search_results["youtube:|any=get lucky"] = [t("youtube:video:y", "Get Lucky (clip)")]
    fake.images = {"spotify:track:1": "https://img/1.jpg"}
    res = await r.search("get lucky")
    # Spotify first, Subsonic next (its duplicate of a Spotify title removed); YouTube needed (< 5 results)
    assert [x.uri for x in res] == ["spotify:track:1", "spotify:track:2", "subidy:song:5", "youtube:video:y"]
    assert res[0].image == "https://img/1.jpg"


async def test_search_youtube_only_if_needed(env):
    fake, r = env
    fake.search_results["spotify:|any=abba"] = [t(f"spotify:track:{i}", f"Song {i}", "ABBA") for i in range(6)]
    fake.search_results["youtube:|any=abba"] = [t("youtube:video:y", "ABBA clip", "ABBA")]
    res = await r.search("abba")
    assert all(x.source == "spotify" for x in res) and len(res) == 6


async def test_search_limit(env):
    fake, r = env
    fake.search_results["spotify:|any=a"] = [t(f"spotify:track:{i}", f"S{i}") for i in range(20)]
    assert len(await r.search("a")) == 10


async def test_search_source_error_is_skipped(env):
    fake, r = env
    fake.search_results["spotify:|any=x"] = [t("spotify:track:1", "X")]
    orig = fake.search

    async def flaky(query, uris):
        if "subidy:" in uris:
            from pauliste.mopidy import MopidyError
            raise MopidyError("subidy backend error")
        return await orig(query, uris)

    fake.search = flaky
    assert [x.uri for x in await r.search("x")] == ["spotify:track:1"]


@pytest.mark.parametrize("uri,ok", [
    ("spotify:track:0GjEhVFGZW8afUYGChu3Rr", True),
    ("youtube:video:dQw4w9WgXcQ", True),
    ("subidy:song:42", True),
    ("navidrome:song:4uLU6hMCjMI75M1A2tKUQC", True),
    ("navidrome:playlist:x", False),
    ("spotify:playlist:x", False),
    ("file:///etc/passwd", False),
    ("local:track:x", False),
    ("spotify:track:../x", False),
])
async def test_resolve_uri_only_accepts_track_uris(env, uri, ok):
    fake, r = env
    fake.add(Track(uri, "T", "A", "spotify" if uri.startswith("spotify:") else "youtube"))
    fake.search_results["youtube:|any=A T"] = [Track("youtube:video:t", "T", "A", "youtube")]
    if ok:
        assert (await r.resolve_uri(uri)).uri == ("youtube:video:t" if uri.startswith("spotify:") else uri)
    else:
        with pytest.raises(ResolveError) as e:
            await r.resolve_uri(uri)
        assert e.value.code == "unsupported"


@pytest.mark.parametrize(("source", "uri"), [("spotify", "spotify:"), ("youtube", "youtube:")])
async def test_search_one_source_only(env, source, uri):
    fake, r = env
    asked = []
    orig = fake.search

    async def spy(query, uris):
        asked.append(uris)
        return await orig(query, uris)

    fake.search = spy
    fake.search_results[f"{uri}|any=abba"] = [t(f"{uri}x{i}", f"Song {i}", "ABBA") for i in range(12)]
    res = await r.search("abba", source)
    assert asked == [[uri]]
    assert len(res) == 10  # the full list from that source, not the 5 that stop the mixed search


async def test_search_unknown_source_is_refused(env):
    _, r = env
    with pytest.raises(ValueError):
        await r.search("abba", "deezer")


@respx.mock
async def test_deezer_track_with_several_artists(env):
    fake, r = env
    respx.get("https://api.deezer.com/track/7").mock(return_value=httpx.Response(200, json={
        "id": 7, "title": "FIRESTARTER", "duration": 187, "artist": {"name": "K/DA"},
        "contributors": [{"name": "K/DA"}, {"name": "League of Legends"}]}))
    found = Track("youtube:video:fs", "FIRESTARTER", "League of Legends", "youtube", 188000)
    fake.search_results["youtube:|any=K/DA FIRESTARTER"] = [found]
    track = await r.resolve(ref("https://www.deezer.com/track/7"))
    assert (track.uri, track.artist) == (found.uri, "K/DA")


# ---- Navidrome, beside the Subsonic server --------------------------------
NAVI = "https://navidrome.example.net"
NAVI_SONG = Track("navidrome:song:42", "Other Song", "You", "subsonic", 100000)


async def test_library_search_asks_both_servers_at_once_and_alternates(env):
    fake, r = env
    asked = []
    orig = fake.search

    async def spy(query, uris):
        asked.append(uris)
        return await orig(query, uris)

    fake.search = spy
    for scheme in ("subidy", "navidrome"):
        fake.search_results[f"{scheme}:|any=x"] = [t(f"{scheme}:song:{i}", f"{scheme} {i}") for i in range(12)]
    res = await r.search("x", "subsonic")
    assert len(asked) == 1 and sorted(asked[0]) == ["navidrome:", "subidy:"]
    assert [x.uri for x in res[:4]] == ["navidrome:song:0", "subidy:song:0", "navidrome:song:1", "subidy:song:1"]
    assert len(res) == 10 and sum(x.uri.startswith("subidy:") for x in res) == 5


async def test_song_on_both_servers_shows_once_from_navidrome(env):
    fake, r = env
    fake.search_results["subidy:|any=x"] = [t("subidy:song:1", "Same"), t("subidy:song:2", "Only here")]
    fake.search_results["navidrome:|any=x"] = [t("navidrome:song:8", "First"), t("navidrome:song:9", "same")]
    res = await r.search("x", "subsonic")
    assert [x.uri for x in res] == ["navidrome:song:8", "subidy:song:2", "navidrome:song:9"]


@respx.mock
@pytest.mark.parametrize("subsonic", [SubsonicCreds(SUB, "host", "pw"), None])
async def test_navidrome_share_is_asked_to_navidrome(subsonic):
    respx.get(f"{NAVI}/rest/getShares").mock(return_value=httpx.Response(200, json={"subsonic-response": {
        "status": "ok", "shares": {"share": [{"id": "Zz9", "entry": [{"id": "42"}]}]}}}))
    async with httpx.AsyncClient() as http:
        r = Resolver(FakeMopidy([SONG, NAVI_SONG]), http, subsonic, SubsonicCreds(NAVI, "host", "pw"))
        link = parse_link(f"{NAVI}/share/Zz9", subsonic_url=subsonic and SUB, navidrome_url=NAVI)
        assert await r.resolve(link) == NAVI_SONG


async def test_search_stops_when_the_guest_has_typed_on():
    """Mopidy does one thing at a time: a search nobody reads any more would hold the host's pause."""
    asked = []

    class Library:
        async def search(self, query, uris):
            asked.append(uris)
            return []

    async def gone():
        return True
    assert await Resolver(Library(), None).search("abc", gone=gone) == [] and len(asked) == 1
