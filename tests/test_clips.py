"""The visualizer: clips found, downloaded aside, and the switch of the TV screen."""

import importlib.util
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
import respx

from pauliste.app import create_app
from pauliste.clips import Clips
from pauliste.fairqueue import FairQueue
from pauliste.match import official_clips
from pauliste.models import QueueItem, Track
from pauliste.party import Party
from pauliste.player import Player
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy
from tests.test_app import BASE, enter, host, settings

ROOT = Path(__file__).resolve().parent.parent
MOPIDY = ROOT / "deploy" / "mopidy"
spec = importlib.util.spec_from_file_location("clips_service", MOPIDY / "clips.py")
service = importlib.util.module_from_spec(spec)
spec.loader.exec_module(service)

A, B = "aaaaaaaaaaa", "bbbbbbbbbbb"
KDA = Track("youtube:video:sssssssssss", "FIRESTARTER", "K/DA", "youtube", 187000, artists=("K/DA", "Mimi Webb"))


def yt(vid, title, *artists):
    return Track(f"youtube:video:{vid}", title, artists[0], "youtube", artists=artists)


# ---- which video ---------------------------------------------------------
def test_official_clip_is_the_same_version_whatever_its_length():
    clip = yt(A, "FIRESTARTER (feat. MIYEON & Mimi Webb)", "K/DA")
    assert official_clips(KDA, [yt(B, "POP/STARS", "K/DA"), clip]) == [clip]
    assert official_clips(KDA, [yt(B, "FIRESTARTER (Live)", "K/DA"), yt(B, "FIRESTARTER", "SB19")]) == []
    lady = Track("spotify:track:x", "Lady (Hear Me Tonight)", "Modjo", "spotify", 307000)
    assert official_clips(lady, [yt(A, "Lady", "ModjoOfficial")])


def test_official_clip_prefers_the_video_already_playing():
    own = yt(A, "Dancing Queen", "ABBA")
    assert official_clips(own, [yt(B, "Dancing Queen", "ABBA"), own])[0] == own


# ---- the service beside Mopidy ---------------------------------------------
class Yt:
    """yt-dlp: what it says of the video, then its file."""
    def __init__(self, stderr="", size=10):
        self.stderr, self.size, self.calls = stderr, size, []

    def __call__(self, cmd, **_):
        self.calls.append(cmd)
        if "-o" in cmd and not self.stderr:
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"x" * self.size)
        return subprocess.CompletedProcess(cmd, 1 if self.stderr else 0, "{}", self.stderr)


def test_service_keeps_official_videos_only():
    found = service.official([
        {"videoId": A, "title": "T", "artists": [{"name": "X"}], "videoType": "MUSIC_VIDEO_TYPE_OMV"},
        {"videoId": B, "title": "Cover", "artists": [], "videoType": "MUSIC_VIDEO_TYPE_UGC"},
        {"videoId": None, "videoType": "MUSIC_VIDEO_TYPE_OMV"}])
    assert found == [{"id": A, "title": "T", "artists": ["X"]}]


def test_service_downloads_once_and_without_sound(tmp_path):
    run = Yt()
    c = service.Clips(tmp_path, 100, run=run)
    assert c.fetch(A) == "loading" == c.fetch(A)
    c.work_once()
    assert c.fetch(A) == "ready" and (tmp_path / f"{A}.mp4").exists()
    assert len(run.calls) == 2 and all(c[:3] == ["nice", "-n", "15"] for c in run.calls)
    assert "--load-info-json" in run.calls[1] and not any("youtube.com" in a for a in run.calls[1])  # YouTube's page read once
    assert [f.name for f in tmp_path.iterdir()] == [f"{A}.mp4"]
    assert "bv*" not in service.FORMAT and "+" not in service.FORMAT and "--cookies" not in run.calls[0]


def test_service_uses_its_own_copy_of_the_cookies(tmp_path):
    (tmp_path / "youtube-cookies.txt").write_text("c")
    run = Yt()
    c = service.Clips(tmp_path / "clips", 100, cookies=tmp_path / "youtube-cookies.txt", run=run)
    c.fetch(A)
    c.work_once()
    assert all(c[c.index("--cookies") + 1] == str(tmp_path / "clips-cookies.txt") for c in run.calls)


def test_service_stops_for_a_while_when_youtube_refuses(tmp_path):
    now = [1000.0]
    c = service.Clips(tmp_path, 100, run=Yt("ERROR: Sign in to confirm you're not a bot"), clock=lambda: now[0])
    c.fetch(A)
    c.work_once()
    assert c.fetch(B) == "blocked"
    now[0] += service.PAUSE_S + 1
    assert c.fetch(B) == "loading"


def test_service_does_not_insist_on_one_bad_video(tmp_path):
    c = service.Clips(tmp_path, 100, run=Yt("ERROR: Video unavailable"))
    c.fetch(A)
    c.work_once()
    assert c.fetch(A) == "failed" and c.fetch(B) == "loading"
    assert not list(tmp_path.iterdir())


def test_service_refuses_a_still_picture(tmp_path):
    c = service.Clips(tmp_path, 100, run=Yt(), still=lambda file: True)
    c.fetch(A)
    c.work_once()
    assert c.fetch(A) == "still" and not list(tmp_path.iterdir())


def test_still_picture_seen_on_its_thumbnails_is_not_downloaded(tmp_path):
    run = Yt()
    c = service.Clips(tmp_path, 100, run=run, preview=lambda about: True)
    c.fetch(A)
    c.work_once()
    assert c.fetch(A) == "still" and len(run.calls) == 1 and not list(tmp_path.iterdir())


def sheets(cells, monkeypatch, sizes=(48, 80, 160)):
    monkeypatch.setattr(service, "_sheet", lambda picture, w, h: cells)
    return {"formats": [{"format_id": "134", "width": 80, "height": 45}] + [
        {"format_id": f"sb{n}", "width": w, "height": w * 9 // 16, "fragments": [{"url": f"https://i/{w}"}]} for n, w in enumerate(sizes)]}


def test_thumbnails_tell_a_still_picture(monkeypatch):
    n, asked = 32 * 18, []
    get = lambda url: asked.append(url) or b""
    assert service.preview_is_still(sheets([bytes(n)] * 50, monkeypatch), get) and asked == ["https://i/80"]
    assert not service.preview_is_still(sheets([bytes([v]) * n for v in range(0, 250, 5)], monkeypatch), get)
    assert not service.preview_is_still({}, get)  # none: the file will tell

    def refused(url):
        raise OSError
    assert not service.preview_is_still(sheets([bytes(n)] * 50, monkeypatch), refused)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg")
def test_last_sheet_is_shorter():
    made = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=white:s=800x315", "-frames:v", "1", "-f", "mjpeg", "-"],
                          capture_output=True).stdout
    cells = service._sheet(made, 80, 45)
    assert len(cells) == 70 and all(len(c) == 32 * 18 and min(c) > 200 for c in cells)


def test_still_picture_or_real_clip():
    cover, other = bytes(range(0, 240, 2)) * 5, bytes(range(240, 0, -2)) * 5
    n = len(cover)
    noisy = bytes(b + 1 for b in cover)
    assert service.same_picture([cover, noisy] * 10, n)
    assert service.same_picture([bytes(n)] + [cover] * 20 + [bytes(n)], n)  # fades in and out
    assert not service.same_picture([cover, other] * 10, n)
    assert not service.same_picture([], n) and not service.same_picture([cover], n)  # unknown: shown


def test_service_folder_stays_small(tmp_path):
    import os
    for n, vid in enumerate(("old________", "recent_____")):
        (tmp_path / f"{vid}.mp4").write_bytes(b"x" * 40)
        os.utime(tmp_path / f"{vid}.mp4", (n + 1, n + 1))
    (tmp_path / f"{B}.part.mp4").write_bytes(b"x")  # cut short by a restart
    c = service.Clips(tmp_path, 100, run=Yt(size=40))
    c.fetch(A)
    c.work_once()
    assert sorted(f.stem for f in tmp_path.iterdir()) == [A, "recent_____"]


def test_service_answers_over_http(tmp_path):
    import threading
    c = service.Clips(tmp_path, 100, search=lambda q: [{"videoId": A, "title": q, "videoType": service.OFFICIAL}], run=Yt())
    server = service.serve(c, ("127.0.0.1", 0))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        assert httpx.get(base + "/search", params={"q": "é"}).json() == [{"id": A, "title": "é", "artists": []}]
        assert httpx.post(base + "/fetch", params={"id": A}).json() == {"state": "loading"}
        for bad in ("../../etc/pw", "", "-x"):
            assert httpx.post(base + "/fetch", params={"id": bad}).status_code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_service_is_in_the_image_and_on_one_deck():
    assert "clips.py" in (MOPIDY / "Dockerfile").read_text(encoding="utf-8")
    start = (MOPIDY / "entrypoint.sh").read_text(encoding="utf-8")
    assert '"${PAULISTE_DECK:-a}" = a' in start and "clips.py" in start


# ---- Pauliste -------------------------------------------------------------
@pytest.fixture
async def env(tmp_path):
    async with httpx.AsyncClient() as http:
        resolver = Resolver(FakeMopidy([KDA]), http)
        party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
        folder = tmp_path / "status" / "clips"
        folder.mkdir(parents=True)
        now = [0.0]
        clips = Clips(party, http, "http://mopidy:6680", folder, clock=lambda: now[0])
        yield party, clips, folder, now, resolver


@respx.mock
async def test_clip_of_the_track_and_of_the_next(env):
    party, clips, folder, now, _ = env
    search = respx.get("http://mopidy:6678/search").mock(side_effect=lambda r: httpx.Response(200, json=(
        [{"id": A, "title": "FIRESTARTER", "artists": ["K/DA"]}] if "K/DA" in r.url.params["q"] else [])))
    fetch = respx.post("http://mopidy:6678/fetch").mock(return_value=httpx.Response(200, json={"state": "loading"}))
    party.set_now_playing(QueueItem("1", KDA, None, 0))
    party.queue.add(QueueItem("2", yt(B, "Other", "Someone"), None, 0))
    await clips.tick()
    assert not search.called  # the visualizer is off
    party.set_visualizer(True)
    await clips.tick()
    assert search.call_count == 2 and fetch.call_count == 1 and party.public_state()["clip"] is None
    (folder / f"{A}.mp4").write_bytes(b"x")
    fetch.mock(return_value=httpx.Response(200, json={"state": "ready"}))
    await clips.tick()
    assert party.public_state()["clip"] == A
    await clips.tick()
    assert search.call_count == 2 and fetch.call_count == 1  # nothing asked again


@respx.mock
async def test_next_video_when_the_first_is_a_still_picture(env):
    party, clips, folder, _, _ = env
    respx.get("http://mopidy:6678/search").mock(return_value=httpx.Response(200, json=[
        {"id": i, "title": "FIRESTARTER", "artists": ["K/DA"]} for i in (A, B)]))
    fetch = respx.post("http://mopidy:6678/fetch").mock(
        side_effect=lambda r: httpx.Response(200, json={"state": "still" if r.url.params["id"] == A else "ready"}))
    (folder / f"{B}.mp4").write_bytes(b"x")
    party.set_now_playing(QueueItem("1", KDA, None, 0))
    party.set_visualizer(True)
    await clips.tick()
    await clips.tick()
    assert party.public_state()["clip"] == B and fetch.call_count == 1  # the second was already there


@respx.mock
async def test_only_still_pictures_means_the_cover(env):
    party, clips, _, _, _ = env
    respx.get("http://mopidy:6678/search").mock(return_value=httpx.Response(200, json=[{"id": A, "title": "FIRESTARTER", "artists": ["K/DA"]}]))
    fetch = respx.post("http://mopidy:6678/fetch").mock(return_value=httpx.Response(200, json={"state": "still"}))
    party.set_now_playing(QueueItem("1", KDA, None, 0))
    party.set_visualizer(True)
    for _ in range(4):
        await clips.tick()
    assert party.public_state()["clip"] is None and fetch.call_count == 1


@respx.mock
async def test_no_service_no_clip_and_no_insisting(env):
    party, clips, _, now, _ = env
    search = respx.get("http://mopidy:6678/search").mock(side_effect=httpx.ConnectError("x"))
    party.set_now_playing(QueueItem("1", KDA, None, 0))
    party.set_visualizer(True)
    await clips.tick()
    await clips.tick()
    assert search.call_count == 1 and party.public_state()["clip"] is None
    now[0] += 61
    await clips.tick()
    assert search.call_count == 2


async def test_switch_and_file_over_http(env, tmp_path):
    party, _, folder, _, resolver = env
    (folder / f"{A}.mp4").write_bytes(b"0123456789")
    app = create_app(settings(tmp_path, status_dir=str(tmp_path / "status")), party, Player(party, resolver.mopidy, resolver, []), start_player=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
        assert (await client.get(f"/api/clip/{A}")).status_code == 403  # the party's code first
        await enter(client)
        r = await client.get(f"/api/clip/{A}", headers={"Range": "bytes=2-4"})
        assert r.status_code == 206 and r.content == b"234" and r.headers["content-type"] == "video/mp4"
        assert (await client.get(f"/api/clip/{B}")).status_code == 404
        assert (await client.get("/api/clip/..%2f..%2fs.json")).status_code == 404
        for who in ("player", "host"):
            assert (await client.post(f"/api/{who}/visualizer", json={"on": True})).status_code == 401
        await client.post("/api/player/login", json={"pin": "1234"})
        assert (await client.post("/api/player/visualizer", json={"on": True})).status_code == 200
        await host(client)
        assert (await client.post("/api/host/visualizer", json={"style": "leds"})).status_code == 200
        assert (await client.get("/api/state")).json()["visualizer"] == {"on": True, "copies": False, "style": "leds"}
        for bad in ({"style": "x"}, {"on": "yes"}):
            assert (await client.post("/api/host/visualizer", json=bad)).status_code == 400
        again = Party.restore(party.snapshot(), resolver, party.store)
        assert again.visualizer and again.visual_style == "leds"
