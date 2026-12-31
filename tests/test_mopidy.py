import json

import httpx
import pytest
import respx

from pauliste.mopidy import MopidyBusy, MopidyClient, MopidyError, track_from_mopidy

RPC = "http://mopidy:6680/mopidy/rpc"


def ok(result):
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": result})


@pytest.fixture
async def client():
    async with httpx.AsyncClient() as http:
        yield MopidyClient("http://mopidy:6680", http)


@respx.mock
async def test_call_posts_jsonrpc(client):
    route = respx.post(RPC).mock(return_value=ok("playing"))
    assert await client.call("core.playback.get_state") == "playing"
    body = json.loads(route.calls.last.request.content)
    assert body["jsonrpc"] == "2.0"
    assert body["method"] == "core.playback.get_state"
    assert body["params"] == {}


@respx.mock
async def test_call_raises_on_error(client):
    respx.post(RPC).mock(
        return_value=httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "error": {"message": "boom"}})
    )
    with pytest.raises(MopidyError, match="boom"):
        await client.call("core.x")


@respx.mock
async def test_call_raises_on_connect_error(client):
    respx.post(RPC).mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(MopidyError):
        await client.call("core.x")


def test_track_from_mopidy_spotify():
    t = track_from_mopidy(
        {
            "__model__": "Track",
            "uri": "spotify:track:abc",
            "name": "Dancing Queen",
            "artists": [{"name": "ABBA"}, {"name": "Other"}],
            "length": 230000,
            "isrc": "SEAYD7601020",
        }
    )
    assert (t.uri, t.title, t.artist, t.source, t.duration_ms, t.isrc) == (
        "spotify:track:abc", "Dancing Queen", "ABBA", "spotify", 230000, "SEAYD7601020"
    )


def test_track_from_mopidy_sources():
    assert track_from_mopidy({"uri": "youtube:video:x", "name": "a"}).source == "youtube"
    assert track_from_mopidy({"uri": "subidy:song:1", "name": "a"}).source == "subsonic"
    assert track_from_mopidy({"uri": "navidrome:song:1", "name": "a"}).source == "subsonic"
    t = track_from_mopidy({"uri": "youtube:video:x", "name": "a"})
    assert t.artist == "" and t.duration_ms is None


@respx.mock
async def test_lookup_with_image(client):
    def handler(request):
        body = json.loads(request.content)
        if body["method"] == "core.library.lookup":
            return ok({"spotify:track:abc": [{"uri": "spotify:track:abc", "name": "T", "artists": [{"name": "A"}]}]})
        if body["method"] == "core.library.get_images":
            return ok({"spotify:track:abc": [{"uri": "small.jpg", "width": 64}, {"uri": "big.jpg", "width": 640}]})
        raise AssertionError(body["method"])

    respx.post(RPC).mock(side_effect=handler)
    t = await client.lookup("spotify:track:abc")
    assert t.title == "T" and t.image == "big.jpg"


@respx.mock
async def test_lookup_missing_returns_none(client):
    respx.post(RPC).mock(return_value=ok({"spotify:track:zz": []}))
    assert await client.lookup("spotify:track:zz") is None


@respx.mock
async def test_load_and_play(client):
    calls = []

    def handler(request):
        body = json.loads(request.content)
        calls.append((body["method"], body["params"]))
        if body["method"] == "core.tracklist.add":
            return ok([{"tlid": 7, "track": {"uri": "u"}}])
        return ok(None)

    respx.post(RPC).mock(side_effect=handler)
    await client.load_and_play("u")
    assert [c[0] for c in calls] == ["core.tracklist.clear", "core.tracklist.add", "core.playback.play"]
    assert calls[1][1] == {"uris": ["u"]}
    assert calls[2][1] == {"tlid": 7}


@respx.mock
async def test_load_and_play_unknown_uri_raises(client):
    respx.post(RPC).mock(side_effect=lambda r: ok([] if json.loads(r.content)["method"] == "core.tracklist.add" else None))
    with pytest.raises(MopidyError):
        await client.load_and_play("bad")


@respx.mock
async def test_search_flattens_results(client):
    respx.post(RPC).mock(
        return_value=ok([{"uri": "spotify:search", "tracks": [{"uri": "spotify:track:1", "name": "a"}]},
                         {"uri": "x", "tracks": [{"uri": "spotify:track:2", "name": "b"}]}])
    )
    res = await client.search({"isrc": ["X"]}, ["spotify:"])
    assert [t.uri for t in res] == ["spotify:track:1", "spotify:track:2"]


@respx.mock
async def test_expand_playlist(client):
    respx.post(RPC).mock(return_value=ok([{"uri": "spotify:track:1"}, {"uri": "spotify:track:2"}]))
    assert await client.expand("spotify:playlist:p") == ["spotify:track:1", "spotify:track:2"]


@respx.mock
async def test_list_playlists(client):
    respx.post(RPC).mock(return_value=ok([{"uri": "spotify:playlist:a", "name": "A"}, {"uri": "subidy:playlist:1", "name": "B"}]))
    assert await client.list_playlists() == [{"uri": "spotify:playlist:a", "name": "A"}, {"uri": "subidy:playlist:1", "name": "B"}]


@respx.mock
async def test_playlist_name(client):
    respx.post(RPC).mock(return_value=ok({"uri": "spotify:playlist:a", "name": "Chill", "tracks": []}))
    assert await client.playlist_name("spotify:playlist:a") == "Chill"


@respx.mock
async def test_playlist_name_unknown(client):
    respx.post(RPC).mock(return_value=ok(None))
    assert await client.playlist_name("spotify:album:x") is None


@respx.mock
async def test_image_of_playlist(client):
    respx.post(RPC).mock(return_value=ok({"spotify:playlist:a": [{"uri": "s.jpg", "width": 60}, {"uri": "l.jpg", "width": 640}]}))
    assert await client.image("spotify:playlist:a") == "l.jpg"


@respx.mock
async def test_images_batch(client):
    respx.post(RPC).mock(return_value=ok({"a": [{"uri": "a.jpg", "width": 300}], "b": []}))
    assert await client.get_images(["a", "b"]) == {"a": "a.jpg"}


@respx.mock
async def test_pause_and_resume(client):
    route = respx.post(RPC).mock(return_value=ok(None))
    await client.pause()
    await client.resume()
    assert [json.loads(c.request.content)["method"] for c in route.calls] == [
        "core.playback.pause", "core.playback.resume"]


@respx.mock
async def test_tracklist_calls(client):
    answers = {"core.tracklist.clear": None, "core.tracklist.add": [{"tlid": 7}], "core.playback.play": None,
               "core.tracklist.remove": [], "core.tracklist.index": 2, "core.playback.get_current_tlid": 7}
    calls = []

    def reply(request):
        body = json.loads(request.content)
        calls.append((body["method"], body["params"]))
        return ok(answers[body["method"]])

    respx.post(RPC).mock(side_effect=reply)
    assert await client.load_and_play("youtube:video:a") == 7
    assert await client.enqueue("youtube:video:b") == 7
    assert await client.current_tlid() == 7
    calls.clear()
    await client.dequeue([3, 4])
    await client.dequeue([])
    assert await client.play_tlid(7) is True
    assert calls == [("core.tracklist.remove", {"criteria": {"tlid": [3, 4]}}),
                     ("core.tracklist.index", {"tlid": 7}), ("core.playback.play", {"tlid": 7})]
    answers.update({"core.tracklist.index": None, "core.tracklist.add": []})
    calls.clear()
    assert await client.play_tlid(7) is False and len(calls) == 1
    assert await client.enqueue("youtube:video:c") is None


@respx.mock
async def test_timeout_is_busy_not_down(client):
    respx.post(RPC).mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(MopidyBusy):
        await client.call("core.playback.play")


@respx.mock
async def test_starting_a_youtube_track_may_take_longer_than_other_calls(client):
    # YouTube makes yt-dlp wait about 6 s before each download, on top of its anti-bot check:
    # starting a track can pass 10 s while Mopidy is fine. Other calls keep the short timeout.
    waits = {}

    def handler(request):
        body = json.loads(request.content)
        waits[body["method"]] = request.extensions["timeout"]["read"]
        return ok([{"tlid": 7, "track": {"uri": "u"}}] if body["method"] == "core.tracklist.add" else None)

    respx.post(RPC).mock(side_effect=handler)
    await client.load_and_play("u")
    await client.state()
    assert waits["core.playback.play"] >= 45
    assert waits["core.tracklist.add"] >= 45
    assert waits["core.tracklist.clear"] == waits["core.playback.get_state"] == 10


@respx.mock
async def test_keep_after_current_only_changes_what_differs(client):
    calls = []
    tracks = [{"tlid": 1, "track": {"uri": "youtube:video:old"}},
              {"tlid": 2, "track": {"uri": "youtube:video:now"}},
              {"tlid": 3, "track": {"uri": "youtube:video:a"}},
              {"tlid": 4, "track": {"uri": "youtube:video:gone"}}]
    results = {"core.playback.get_current_tlid": 2, "core.tracklist.get_tl_tracks": tracks}

    def handler(request):
        body = json.loads(request.content)
        calls.append((body["method"], body["params"]))
        return ok(results.get(body["method"]))

    respx.post(RPC).mock(side_effect=handler)
    await client.keep_after_current(["youtube:video:a", "youtube:video:b"])
    assert calls[0] == ("core.tracklist.set_single", {"value": True})
    assert ("core.tracklist.remove", {"criteria": {"tlid": [1, 4]}}) in calls
    assert calls[-1] == ("core.tracklist.add", {"uris": ["youtube:video:b"]})


@respx.mock
async def test_keep_after_current_without_a_current_track_does_nothing(client):
    methods = []

    def handler(request):
        methods.append(json.loads(request.content)["method"])
        return ok(None)

    respx.post(RPC).mock(side_effect=handler)
    await client.keep_after_current(["youtube:video:a"])
    assert methods == ["core.tracklist.set_single", "core.playback.get_current_tlid"]


def test_track_from_mopidy_keeps_every_artist():
    """Mopidy's artists are a set, in any order: the album's artist comes first, a « feat. » last."""
    names = ["Sophie Powers", "Mimi Webb", "K/DA"]
    for order in (names, names[::-1]):
        t = track_from_mopidy({
            "uri": "spotify:track:1", "name": "FIRESTARTER (feat. Sophie Powers)",
            "artists": [{"name": n} for n in order], "album": {"name": "FIRESTARTER", "artists": [{"name": "K/DA"}]},
        })
        assert t.artist == "K/DA" and t.artists == ("K/DA", "Mimi Webb", "Sophie Powers")


def test_track_with_artists_survives_json():
    t = track_from_mopidy({"uri": "spotify:track:1", "name": "a", "artists": [{"name": "A"}, {"name": "B"}]})
    assert type(t).from_dict(json.loads(json.dumps(t.to_dict()))) == t


@pytest.mark.parametrize("title,artist", [("Asia", "Sia"), ("Kiss", "Kiss")])
def test_title_that_looks_like_an_artist(title, artist):
    t = track_from_mopidy({"uri": "youtube:video:1", "name": title, "artists": [{"name": "Zoe"}, {"name": artist}]})
    assert t.artist == artist
