"""The Mopidy container's entrypoint, run with a stub mopidy."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

MOPIDY = Path(__file__).resolve().parent.parent / "deploy" / "mopidy"
ROOT = MOPIDY.parent.parent
SH = shutil.which("sh")
pytestmark = pytest.mark.skipif(not SH, reason="sh introuvable")


def run(tmp_path, **env):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = {
        "mopidy": '#!/bin/sh\necho "started $*"\n',
        "envsubst": '#!/bin/sh\neval "cat <<END_OF_TEMPLATE\n$(cat)\nEND_OF_TEMPLATE"\n',
    }
    for name, text in stubs.items():
        (bin_dir / name).write_text(text, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    # The real log watch is tested on its own; here it only has to start the (shell) mopidy stub.
    watch = tmp_path / "logwatch.py"
    watch.write_text(f"import subprocess, sys\nsys.exit(subprocess.call([{SH!r}, '-c', 'exec \"$0\" \"$@\"'] + sys.argv[1:]))\n",
                     encoding="utf-8")
    r = subprocess.run(
        [SH, (MOPIDY / "entrypoint.sh").as_posix()],
        env={**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "MOPIDY_DIR": tmp_path.as_posix(),
             "MOPIDY_TEMPLATE": (MOPIDY / "mopidy.conf.template").as_posix(), "YOUTUBE_CACHE_MB": "0",
             "LOGWATCH": (tmp_path / "logwatch.py").as_posix(), "STATUS_DIR": tmp_path.as_posix(), **env},
        capture_output=True, text=True, timeout=30,
    )
    conf = tmp_path / "mopidy.conf"
    text = conf.read_text(encoding="utf-8") if conf.exists() else ""
    output = next((line for line in text.splitlines() if line.startswith("output = ")), "")
    return r, text, output


def test_default_output_is_the_browser(tmp_path):
    r, text, output = run(tmp_path)
    assert r.returncode == 0 and "started --config" in r.stdout, r.stderr
    assert "port=5556 sync=true" in output and "alsasink" not in output
    assert "port=5555 sync=false async=false" in output
    assert "${" not in text


def test_alsa_output_uses_the_sound_card(tmp_path):
    r, _, output = run(tmp_path, AUDIO_OUTPUT="alsa", ALSA_DEVICE="plughw:CARD=X,DEV=0")
    assert r.returncode == 0, r.stderr
    assert "alsasink device=plughw:CARD=X,DEV=0 " in output and "5556" not in output
    assert "port=5555 sync=false async=false" in output


def test_unknown_output_is_refused(tmp_path):
    r, _, _ = run(tmp_path, AUDIO_OUTPUT="x")
    assert r.returncode != 0 and "AUDIO_OUTPUT" in r.stderr and "started" not in r.stdout


def _patch_subidy():
    spec = importlib.util.spec_from_file_location("patch_subidy", MOPIDY / "patch_subidy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.patch


SUBIDY_LINE = '''def raw_song_to_track(song):
    return dict(
        name=song.get("title"),
        date=str(song.get("year")) or "none",
    )


def connect(ping):
    try:
        ping()
    except Exception:
            exit()
'''


@pytest.mark.parametrize(("year", "date"), [(None, None), (1999, "1999"), ("2003", "2003"), (0, None), ("199x", None)])
def test_subidy_patch_keeps_only_real_years(year, date):
    # Unpatched, a song without a year gets the date "None", which Mopidy 4 refuses:
    # one such song made the whole Subsonic search fail.
    ns = {}
    exec(_patch_subidy()(SUBIDY_LINE), ns)
    assert ns["raw_song_to_track"]({"title": "t", "year": year})["date"] == date


def test_subidy_patch_refuses_a_changed_subidy():
    with pytest.raises(SystemExit):
        _patch_subidy()("date=song.get('year'),\n")
    with pytest.raises(SystemExit):
        _patch_subidy()(SUBIDY_LINE.replace("exit()", "sys.exit()"))


def test_a_subsonic_server_away_at_startup_does_not_stop_mopidy():
    ns = {}
    exec(_patch_subidy()(SUBIDY_LINE), ns)

    def ping():
        raise OSError("down")

    ns["connect"](ping)


SUBIDY_FILES = {
    "__init__.py": '__version__ = get_distribution("Mopidy-Subidy").version\n\n\nclass SubidyExtension:\n'
                   '    dist_name = "Mopidy-Subidy"\n    ext_name = "subidy"\n',
    "backend.py": 'import mopidy_subidy\nsubidy_config = config["subidy"]\nself.uri_schemes = ["subidy"]\n',
    "uri.py": 'PREFIX = "subidy"\n',
    "library.py": 'from mopidy_subidy import uri\nroot = dict(id="root", name="Subsonic")\n',
    "ext.conf": "[subidy]\nenabled = true\n",
}


def _fork():
    spec = importlib.util.spec_from_file_location("fork_subidy", MOPIDY / "navidrome" / "fork_subidy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.fork


def _subidy(folder, **changed):
    folder.mkdir()
    for name, text in {**SUBIDY_FILES, **changed}.items():
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def test_navidrome_is_a_renamed_copy_of_subidy(tmp_path):
    _fork()(_subidy(tmp_path / "in"), tmp_path / "out")
    text = {n: (tmp_path / "out" / n).read_text(encoding="utf-8") for n in SUBIDY_FILES}
    assert 'ext_name = "navidrome"' in text["__init__.py"] and 'get_distribution("Mopidy-Subidy")' in text["__init__.py"]
    assert 'config["navidrome"]' in text["backend.py"] and 'uri_schemes = ["navidrome"]' in text["backend.py"]
    assert text["uri.py"] == 'PREFIX = "navidrome"\n' and text["ext.conf"].startswith("[navidrome]")
    assert "from mopidy_navidrome import uri" in text["library.py"]
    assert not any("mopidy_subidy" in t or '"subidy"' in t for t in text.values())


@pytest.mark.parametrize("name", ["__init__.py", "backend.py", "uri.py", "ext.conf"])
def test_navidrome_copy_refuses_a_changed_subidy(tmp_path, name):
    with pytest.raises(SystemExit):
        _fork()(_subidy(tmp_path / "in", **{name: "changed\n"}), tmp_path / "out")


@pytest.mark.parametrize("name", ["subidy", "navidrome"])
def test_each_library_is_on_only_when_configured(tmp_path, name):
    env = {"subidy": "SUBSONIC", "navidrome": "NAVIDROME"}
    r, text, _ = run(tmp_path, **{f"{env[name]}_{k}": v for k, v in {"URL": "https://m.example", "USER": "me", "PASSWORD": "hush"}.items()})
    assert r.returncode == 0, r.stderr
    for section in env:
        block = text.split(f"[{section}]")[1].split("\n\n")[0]
        assert ("enabled = true" in block) == (section == name)
        assert ("url = https://m.example" in block) == (section == name)


def test_mopidy_image_applies_and_checks_the_subidy_patch():
    dockerfile = (MOPIDY / "Dockerfile").read_text(encoding="utf-8")
    assert "patch_subidy.py" in dockerfile
    assert "raw_song_to_track(None, {" in dockerfile  # the build fails if the patched code breaks
    assert dockerfile.index("patch_subidy.py") < dockerfile.index("fork_subidy.py")  # the copy has the fixes too


def _cookie_line(text):
    return next((line.rstrip() for line in text.splitlines() if line.startswith("musicapi_cookiefile")), None)


def test_youtube_account_is_used_when_a_cookie_file_is_given(tmp_path):
    src = tmp_path / "given" / "cookies.txt"
    src.parent.mkdir()
    src.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tx\n", encoding="utf-8")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    r, text, _ = run(run_dir, YOUTUBE_COOKIES=src.as_posix())
    assert r.returncode == 0, r.stderr
    copy = run_dir / "youtube-cookies.txt"
    # Each deck works on its own copy: yt-dlp rewrites the file, two decks on one file would mangle it.
    assert copy.read_text(encoding="utf-8") == src.read_text(encoding="utf-8")
    assert _cookie_line(text) == f"musicapi_cookiefile = {copy.as_posix()}"
    assert "compte YouTube" in r.stderr


def test_without_a_cookie_file_youtube_stays_anonymous(tmp_path):
    r, text, _ = run(tmp_path, YOUTUBE_COOKIES=(tmp_path / "absent.txt").as_posix())
    assert r.returncode == 0, r.stderr
    assert _cookie_line(text) == "musicapi_cookiefile ="
    assert not (tmp_path / "youtube-cookies.txt").exists()
    assert "${" not in text


def test_compose_files_hand_the_cookie_folder_to_both_decks():
    root = MOPIDY.parent.parent
    for path, folder in ((root / "compose.yml", "./youtube"), (MOPIDY.parent / "compose.server.yml", "../../youtube")):
        if path.name != "compose.yml" and not path.exists():
            continue  # a private deployment's file, not in the public repository
        text = path.read_text(encoding="utf-8")
        mount = f"- {folder}:/etc/pauliste/youtube:ro"
        assert text.count(f"      {mount}") == 2, path
        assert text.count(f"      # {mount}") == 1, path  # the web app only gets it if the host opts in


def _trim():
    spec = importlib.util.spec_from_file_location("cache_trim", MOPIDY / "cache_trim.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.trim


def _cached(folder, video_id, mb, age_h, now):
    files = [folder / f"{video_id}.webm", folder / f"{video_id}.jpg"]
    files[0].write_bytes(b"x" * int(mb * 1_000_000))
    files[1].write_bytes(b"j")
    for f in files:
        os.utime(f, (now - age_h * 3600, now - age_h * 3600))
    return files


def test_cache_trim_removes_the_oldest_tracks_first(tmp_path):
    now = 1_800_000_000
    old = _cached(tmp_path, "old", 3, 48, now)
    mid = _cached(tmp_path, "mid", 3, 24, now)
    new = _cached(tmp_path, "new", 3, 12, now)
    removed = _trim()(tmp_path, max_bytes=7_000_000, protect_s=7 * 3600, now=now)
    assert removed == ["old"]
    assert not any(f.exists() for f in old)  # its picture goes with it
    assert all(f.exists() for f in mid + new)


def test_cache_trim_never_touches_recent_downloads(tmp_path):
    # Mopidy-YouTube remembers a cached file for 6 h: deleting it sooner would make the track unplayable.
    now = 1_800_000_000
    _cached(tmp_path, "a", 5, 2, now)
    _cached(tmp_path, "b", 5, 1, now)
    assert _trim()(tmp_path, max_bytes=1_000_000, protect_s=7 * 3600, now=now) == []


def test_cache_trim_leaves_other_files_and_a_missing_folder_alone(tmp_path):
    now = 1_800_000_000
    (tmp_path / "notes.txt").write_text("x")
    os.utime(tmp_path / "notes.txt", (now - 10**6, now - 10**6))
    assert _trim()(tmp_path, max_bytes=0, protect_s=0, now=now) == []
    assert (tmp_path / "notes.txt").exists()
    assert _trim()(tmp_path / "absent", max_bytes=0, protect_s=0, now=now) == []


def test_mopidy_image_runs_the_cache_trim():
    assert "cache_trim.py" in (MOPIDY / "Dockerfile").read_text(encoding="utf-8")
    assert "cache_trim.py" in (MOPIDY / "entrypoint.sh").read_text(encoding="utf-8")


def _watch():
    spec = importlib.util.spec_from_file_location("logwatch", MOPIDY / "logwatch.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_logwatch_notes_expired_youtube_cookies(tmp_path):
    w = _watch().Watch(tmp_path / "a.json", clock=lambda: 1234.0)
    assert json.loads((tmp_path / "a.json").read_text()) == {"problems": {}}  # a fresh start clears old news
    w.line("WARNING: [youtube] The provided YouTube account cookies are no longer valid. They have likely been rotated")
    w.line("anything else")
    assert json.loads((tmp_path / "a.json").read_text()) == {"problems": {"youtube_cookies": 1234.0}}


def test_logwatch_runs_the_command_and_passes_its_output_on(tmp_path, capfd):
    import sys
    mod = _watch()
    code = mod.run([sys.executable, "-c", "import sys; print('cookies are no longer valid', file=sys.stderr); sys.exit(3)"],
                   mod.Watch(tmp_path / "x.json"))
    assert code == 3
    assert "no longer valid" in capfd.readouterr().err
    assert "youtube_cookies" in json.loads((tmp_path / "x.json").read_text())["problems"]


def test_logwatch_survives_an_unwritable_status_folder(tmp_path):
    w = _watch().Watch(tmp_path / "missing" / "a.json")
    w.line("cookies are no longer valid")  # no error


def test_mopidy_runs_under_the_log_watch_and_shares_its_status():
    assert "logwatch.py" in (MOPIDY / "Dockerfile").read_text(encoding="utf-8")
    assert "logwatch.py}\" mopidy" in (MOPIDY / "entrypoint.sh").read_text(encoding="utf-8")
    for compose in (ROOT / "compose.yml", ROOT / "deploy" / "compose.server.yml"):
        if compose.name != "compose.yml" and not compose.exists():
            continue  # a private deployment's file, not in the public repository
        text = compose.read_text(encoding="utf-8")
        assert text.count("status:/var/lib/pauliste-status") == 3, compose  # both decks write, the app reads
        assert "PAULISTE_DECK: b" in text


SPOTIFY_WEB = '''import logging
import threading
import time

logger = logging.getLogger("spotify-test")


class SpotifyOAuthClient:
    def __init__(self, answers):
        self.answers, self.user_id, self._authorization_failed = list(answers), None, False

    def login(self) -> bool:
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if answer == 401:
            self._authorization_failed = True
        self.user_id = answer if isinstance(answer, str) else None
        return self.user_id is not None
'''


def _spotify(answers):
    spec = importlib.util.spec_from_file_location("patch_spotify", MOPIDY / "patch_spotify.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ns = {}
    exec(mod.patch(SPOTIFY_WEB), ns)
    ns["RELOGIN_EVERY_S"] = 0.01
    return ns["SpotifyOAuthClient"](answers)


def _wait(condition):
    import time
    end = time.time() + 3
    while not condition() and time.time() < end:
        time.sleep(0.01)
    return condition()


def test_spotify_logs_in_again_after_a_failed_start(caplog):
    # Mopidy-Spotify only logs in at start: a hiccup there left every search empty until a restart.
    c = _spotify([None, None, OSError("network"), "me"])
    assert c.login() is False
    assert _wait(lambda: c.user_id == "me")
    assert _wait(lambda: "Spotify reconnected" in caplog.text)


def test_spotify_login_that_works_starts_no_retry():
    c = _spotify(["me"])
    assert c.login() is True and c.answers == []


def test_spotify_refused_credentials_are_not_retried():
    import time
    c = _spotify([401, "me"])
    assert c.login() is False
    time.sleep(0.1)
    assert c.answers == ["me"]


def test_spotify_patch_refuses_a_changed_client():
    spec = importlib.util.spec_from_file_location("patch_spotify", MOPIDY / "patch_spotify.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with pytest.raises(SystemExit):
        mod.patch("class Other: pass\n")
    assert "patch_spotify.py" in (MOPIDY / "Dockerfile").read_text(encoding="utf-8")


def test_logwatch_follows_spotify_going_away_and_back(tmp_path):
    w = _watch().Watch(tmp_path / "a.json", clock=lambda: 5.0)
    w.line("                  Failed to load Spotify user profile")
    assert json.loads((tmp_path / "a.json").read_text()) == {"problems": {"spotify_offline": 5.0}}
    w.line("                  Spotify reconnected")
    assert json.loads((tmp_path / "a.json").read_text()) == {"problems": {}}


def test_mopidy_image_measures_loudness():
    dockerfile = (MOPIDY / "Dockerfile").read_text(encoding="utf-8")
    assert "loudness.py" in dockerfile and "ffmpeg" in dockerfile
    assert "loudness.py" in (MOPIDY / "entrypoint.sh").read_text(encoding="utf-8")


@pytest.mark.parametrize("line, found", [  # real yt-dlp messages
    ("ERROR: [youtube] HtVdAasjOgU: Sign in to confirm your age. This video may be inappropriate for some users.", ("HtVdAasjOgU", "age")),
    ("ERROR: [youtube] yZIXLfi8CZQ: Private video. If the owner of this video has granted you access, please sign in.", ("yZIXLfi8CZQ", "private")),
    ("yt_dlp.utils.DownloadError: ERROR: [youtube] aaaaaaaaaaa: This video is unavailable", ("aaaaaaaaaaa", "unavailable")),
    ("ERROR: [youtube] a-_aaaaaaaa: Video unavailable. The uploader has not made this video available in your country", ("a-_aaaaaaaa", "region")),
    ("ERROR: [youtube] aaaaaaaaaaa: Sign in to confirm you\u2019re not a bot.", ("aaaaaaaaaaa", "blocked")),
    ("ERROR: [youtube] aaaaaaaaaaa: Video unavailable. This content isn't available, try again later.", ("aaaaaaaaaaa", "blocked")),
    ("ERROR: [youtube] aaaaaaaaaaa: Unable to download API page: timed out", None),
    ("WARNING: [youtube] HtVdAasjOgU: This video is age-restricted; some formats may be missing", None),
])
def test_logwatch_reads_why_youtube_refuses_a_video(tmp_path, line, found):
    assert _watch().refusal(line) == found
    w = _watch().Watch(tmp_path / "a.json", clock=lambda: 7.0)
    w.line(line)
    assert json.loads((tmp_path / "a.json").read_text()).get("refused") == ({found[0]: [found[1], 7.0]} if found else None)


def test_compose_pulls_the_images_the_workflow_publishes():
    compose = (ROOT / "compose.yml").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "images.yml").read_text(encoding="utf-8")
    for name in ("pauliste-app", "pauliste-mopidy"):
        assert f"image: ghcr.io/lampshaaade/{name}:latest" in compose
        assert f"- image: {name}\n" in workflow


def test_covers_never_hide_the_bars():
    """The blurred cover fills the screen: the theme must give the canvas a place above it."""
    for f in (ROOT / "pauliste/static/themes").glob("*.js"):
        text = f.read_text(encoding="utf-8")
        if 'data-f="bg"' in text:
            assert "data-viz" in text or "overlay: true" in text, f.name


def test_image_has_the_bandcamp_module(tmp_path):
    dockerfile = (MOPIDY / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY bandcamp /tmp/bandcamp" in dockerfile and "pauliste_bandcamp.backend" in dockerfile
    _, text, _ = run(tmp_path)
    assert "[bandcamp]\nenabled = true" in text


@pytest.mark.parametrize("stubborn", [False, True])
def test_logwatch_restarts_on_request(tmp_path, stubborn):
    """The container's first process ends, whatever Mopidy does: Docker starts it again."""
    import http.client
    import sys
    import time
    child = "import signal, sys, time; " + ("signal.signal(signal.SIGTERM, signal.SIG_IGN); " if stubborn else "") + \
            "print('up', file=sys.stderr, flush=True); time.sleep(60)"
    code = f"import sys; sys.path.insert(0, {str(MOPIDY)!r}); import logwatch as l; l.GRACE_S = 0.5; from pathlib import Path; " \
           f"w = l.Watch(Path({str(tmp_path / 'a.json')!r})); " \
           f"l.run([sys.executable, '-c', {child!r}], w, control=('127.0.0.1', 0))"
    p = subprocess.Popen([sys.executable, "-B", "-c", code], stderr=subprocess.PIPE, text=True)
    try:
        lines = [p.stderr.readline(), p.stderr.readline()]
        port = int(next(x for x in lines if "control port" in x).split()[-1])
        for method, path, status in (("GET", "/restart", 404), ("POST", "/other", 404), ("POST", "/restart", 200)):
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            c.request(method, path)
            assert c.getresponse().status == status
            c.close()
        t = time.monotonic()
        p.wait(timeout=5)
        assert time.monotonic() - t < 4
    finally:
        p.kill()
        p.stderr.close()


def test_logwatch_runs_without_its_control_port(tmp_path):
    import socket
    import sys
    mod = _watch()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        assert mod.run([sys.executable, "-c", "raise SystemExit(3)"], mod.Watch(tmp_path / "x.json"), control=s.getsockname()) == 3


def _patch_mopidy():
    spec = importlib.util.spec_from_file_location("patch_mopidy", MOPIDY / "patch_mopidy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.patch


MOPIDY_CALLBACK = '''import logging
logger = logging.getLogger(__name__)


class ProxyCall:
    def __init__(self, **kw):
        pass


class PlaybackController:
    def _on_about_to_finish_callback(self) -> None:
        self.core.actor_ref.ask(
            ProxyCall(
                attr_path=("playback", "_on_about_to_finish"),
                args=(),
                kwargs={},
            ),
        )

    def _on_about_to_finish(self) -> None:
        pass
'''


def test_the_end_of_a_track_never_waits_for_ever_on_mopidy(monkeypatch):
    # Stopped right at its end, a track waited for Mopidy, which waited for the track: the deck froze for good.
    class Timeout(Exception):
        pass

    monkeypatch.setitem(sys.modules, "pykka", types.SimpleNamespace(Timeout=Timeout))
    asked = []

    def ask(message, timeout=None):
        asked.append(timeout)
        raise Timeout

    ns = {"__name__": "playback"}
    exec(_patch_mopidy()(MOPIDY_CALLBACK), ns)
    controller = ns["PlaybackController"]()
    controller.core = types.SimpleNamespace(actor_ref=types.SimpleNamespace(ask=ask))
    controller._on_about_to_finish_callback()
    assert len(asked) == 1 and 0 < asked[0] < 10  # Pauliste gives a call 10 s


def test_mopidy_patch_refuses_a_changed_mopidy():
    with pytest.raises(SystemExit):
        _patch_mopidy()(MOPIDY_CALLBACK.replace("actor_ref.ask", "actor_ref.tell"))


def test_mopidy_image_applies_the_mopidy_patch():
    assert "patch_mopidy.py" in (MOPIDY / "Dockerfile").read_text(encoding="utf-8")
