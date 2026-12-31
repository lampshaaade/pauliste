import importlib.util
import json
import math
import os
from pathlib import Path

import numpy as np
import pytest

from pauliste.loudness import Loudness, gain_db
from pauliste.mixer import Mixer
from pauliste.models import Track

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("loudness_scan", ROOT / "deploy" / "mopidy" / "loudness.py")
scan_mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(scan_mod)

VID = "dQw4w9WgXcQ"
TRACK = Track(f"youtube:video:{VID}", "T", "A", "youtube", 200000)


# ---- the gain ----------------------------------------------------------------------
def test_loud_master_is_turned_down():
    assert gain_db(-8.0, 0.5) == pytest.approx(-6.0)


def test_quiet_track_is_raised_but_its_peaks_stay_under_the_ceiling():
    assert gain_db(-18.0, -10.0) == pytest.approx(4.0)
    assert gain_db(-18.0, -2.5) == pytest.approx(1.5)  # peak at -2.5 dBTP: 1.5 dB of room only
    assert gain_db(-18.0, 0.3) == 0.0  # already clipping: never raised
    assert gain_db(-30.0, None) == pytest.approx(6.0)  # raised 6 dB at most


def test_cut_is_bounded():
    assert gain_db(10.0, 3.0) == pytest.approx(-12.0)


def test_gain_read_from_the_measures(tmp_path):
    (tmp_path / f"{VID}.json").write_text(json.dumps({"lufs": -8.0, "peak_db": 0.5}))
    assert Loudness(tmp_path).gain(TRACK) == pytest.approx(10 ** (-6 / 20))


@pytest.mark.parametrize("content", ["", "{", '{"failed": true}', '{"lufs": "x"}', "[1]"])
def test_unusable_measure_plays_the_track_as_it_is(tmp_path, content):
    (tmp_path / f"{VID}.json").write_text(content)
    assert Loudness(tmp_path).gain(TRACK) == 1.0


def test_unmeasured_or_other_sources_play_as_they_are(tmp_path):
    assert Loudness(tmp_path).gain(TRACK) == 1.0
    assert Loudness(tmp_path).gain(Track("subidy:song:1", "T", "A", "subsonic")) == 1.0
    assert Loudness(None).gain(TRACK) == 1.0
    (tmp_path / "..json").write_text('{"lufs": -8}')
    assert Loudness(tmp_path).gain(Track("youtube:video:../x", "T", "A", "youtube")) == 1.0


# ---- the mixer applies it ------------------------------------------------------------
def test_mixer_applies_each_decks_gain():
    out = []
    m = Mixer(out.append)
    m.set_live(0)
    m.set_trim(0, 0.5)
    a = np.full(960 * 2, 10000, dtype="<i2")
    m.feed(0, a.tobytes())
    assert set(np.frombuffer(out[-1], dtype="<i2")) == {5000}
    m.set_trim(0, 4.0)
    m.feed(0, a.tobytes())
    assert set(np.frombuffer(out[-1], dtype="<i2")) == {32767}  # clipped, never wrapped


# ---- the measure, in the Mopidy container -------------------------------------------------
EBUR128 = """[Parsed_ebur128_0 @ 0x1] Summary:

  Integrated loudness:
    I:          -9.4 LUFS
    Threshold: -19.6 LUFS

  Loudness range:
    LRA:         6.1 LU

  True peak:
    Peak:        0.7 dBFS
"""


def test_parse_ffmpeg_summary():
    assert scan_mod.parse(EBUR128) == {"lufs": -9.4, "peak_db": 0.7}
    assert scan_mod.parse(EBUR128.replace("-9.4", "-inf")) is None
    assert scan_mod.parse("garbage") is None


def test_scan_measures_finished_downloads_once(tmp_path):
    cache, out = tmp_path / "cache", tmp_path / "out"
    cache.mkdir()
    for name in ("aaaaaaaaaaa.webm", "bbbbbbbbbbb.m4a", "ccccccccccc.webm.part", "aaaaaaaaaaa.jpg", "ddddddddddd.json"):
        (cache / name).write_bytes(b"x")
    old = 1_000_000
    for f in cache.iterdir():
        os.utime(f, (old, old))
    measured = []

    def measure(path):
        measured.append(path.name)
        return None if path.name.startswith("b") else {"lufs": -10.0, "peak_db": -1.0, "end": 9.0}

    assert scan_mod.scan(cache, out, measure, now=old + 60) == 2
    assert sorted(measured) == ["aaaaaaaaaaa.webm", "bbbbbbbbbbb.m4a"]
    assert json.loads((out / "aaaaaaaaaaa.json").read_text()) == {"lufs": -10.0, "peak_db": -1.0, "end": 9.0}
    assert json.loads((out / "bbbbbbbbbbb.json").read_text()) == {"failed": True}  # not tried again
    assert scan_mod.scan(cache, out, measure, now=old + 60) == 0
    assert not list(out.glob(".*"))  # no temporary file left


def test_scan_leaves_a_file_still_moving_into_place(tmp_path):
    cache, out = tmp_path / "cache", tmp_path / "out"
    cache.mkdir()
    (cache / "aaaaaaaaaaa.webm").write_bytes(b"x")
    now = (cache / "aaaaaaaaaaa.webm").stat().st_mtime
    assert scan_mod.scan(cache, out, lambda p: {"lufs": -9.0}, now=now + 0.5) == 0
    assert scan_mod.scan(cache, out, lambda p: {"lufs": -9.0}, now=now + 5) == 1


SONG = "subidy:song:tr-12"


def test_subsonic_tracks_are_measured_from_the_stream(tmp_path, monkeypatch):
    for k, v in {"SUBSONIC_URL": "https://music.example/", "SUBSONIC_USER": "me", "SUBSONIC_PASSWORD": "hush"}.items():
        monkeypatch.setenv(k, v)
    asked = []

    def measure(url):
        asked.append(url)
        return {"lufs": -20.0, "peak_db": -8.0, "end": 9.0}

    tracks = [("youtube:video:aaaaaaaaaaa", 1000), (SONG, 200000), ("subidy:song:mix", 3_600_000)]
    assert scan_mod.scan_library(tmp_path / "out", tracks, {}, measure) == 1
    assert scan_mod.scan_library(tmp_path / "out", tracks, {}, measure) == 0  # known from now on
    assert len(asked) == 1 and asked[0].startswith("https://music.example/rest/stream?") and "id=tr-12" in asked[0]
    assert "hush" not in asked[0]
    # the app finds it under the same name
    assert Loudness(tmp_path / "out").gain(Track(SONG, "T", "A", "subsonic")) == pytest.approx(10 ** (6 / 20))


def test_subsonic_server_away_is_tried_again_later(tmp_path, monkeypatch):
    monkeypatch.setenv("SUBSONIC_URL", "https://music.example")
    asked, failed = [], {}

    def measure(url):
        asked.append(url)

    for now in (1000, 1015, 1000 + scan_mod.RETRY_S):
        assert scan_mod.scan_library(tmp_path, [(SONG, None)], failed, measure, now=now) == 0
    assert len(asked) == 2 and not list(tmp_path.iterdir())


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg absent")
def test_soft_intro_does_not_change_the_measure(tmp_path):
    """The reason for EBU R128: 40 s near silence, then the song, measures like the song alone."""
    import subprocess

    song = "anoisesrc=d=30:c=pink:a=0.3"
    intro, plain = tmp_path / "intro.wav", tmp_path / "plain.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=f=440:d=40,volume=-40dB",
                    "-f", "lavfi", "-i", song, "-filter_complex", "[0][1]concat=n=2:v=0:a=1", str(intro)], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", song, str(plain)], check=True)
    a, b = scan_mod.measure(intro), scan_mod.measure(plain)
    assert a and b and math.isclose(a["lufs"], b["lufs"], abs_tol=0.5)


def lines(levels):
    return "".join(f"[Parsed_ebur128_0 @ 0x1] t: {t:<10} TARGET:-23 LUFS    M: {m} S: -20.0     I: -10.0 LUFS\n" for t, m in levels)


def test_ends_of_the_sound():
    body = [(t / 10, -10.0) for t in range(30, 2000)]
    assert scan_mod.ends(lines([(t / 10, -120.7) for t in range(30)] + body + [(200 + t / 10, -30.0) for t in range(50)]), -10.0) == {"start": 2.5, "end": 199.9}
    assert scan_mod.ends(lines(body), -10.0)["end"] == 199.9
    long = lines([(t / 10, -60.0) for t in range(300)] + [(30 + t / 10, -10.0) for t in range(300)] + [(60 + t / 10, -40.0) for t in range(300)])
    assert scan_mod.ends(long, -10.0) == {"start": 10.0, "end": 74.9}  # never more than 10 s and 15 s
    assert scan_mod.ends("garbage", -10.0) == {"start": None, "end": None}


def test_older_measures_are_completed_once(tmp_path):
    cache, out = tmp_path / "cache", tmp_path / "out"
    cache.mkdir()
    out.mkdir()
    (cache / "aaaaaaaaaaa.webm").write_bytes(b"x")
    (out / "aaaaaaaaaaa.json").write_text('{"lufs": -9.0}')
    now = (cache / "aaaaaaaaaaa.webm").stat().st_mtime + 60
    full = {"lufs": -9.0, "start": 1.0, "end": 200.0}
    assert scan_mod.scan(cache, out, lambda p: full, now=now) == 1
    assert scan_mod.scan(cache, out, lambda p: full, now=now) == 0


def test_app_reads_the_ends(tmp_path):
    def ends(**data):
        (tmp_path / f"{VID}.json").write_text(json.dumps({"lufs": -9.0, **data}))
        return Loudness(tmp_path).ends(TRACK)

    assert ends(start=2.5, end=180.0) == (2.5, 180.0)
    assert ends(start=99, end=180.0) == (10.0, 180.0)
    assert ends() == (0.0, None) == ends(start=1, end=12.0) == ends(start=None, end=None)


def test_each_library_is_measured_on_its_own_server(tmp_path, monkeypatch):
    for k in ("SUBSONIC_URL", "SUBSONIC_USER", "SUBSONIC_PASSWORD"):
        monkeypatch.delenv(k, raising=False)
    for k, v in {"NAVIDROME_URL": "https://navi.example", "NAVIDROME_USER": "me", "NAVIDROME_PASSWORD": "hush"}.items():
        monkeypatch.setenv(k, v)
    navi = "navidrome:song:tr-12"
    asked = []

    def measure(url):
        asked.append(url)
        return {"lufs": -20.0, "peak_db": -8.0, "end": 9.0}

    # no Subsonic server here: its track is left alone, the other one is measured
    assert scan_mod.scan_library(tmp_path, [(SONG, 1000), (navi, 1000)], {}, measure) == 1
    assert len(asked) == 1 and asked[0].startswith("https://navi.example/rest/stream?") and "id=tr-12" in asked[0]
    assert Loudness(tmp_path).gain(Track(navi, "T", "A", "subsonic")) == pytest.approx(10 ** (6 / 20))
    assert Loudness(tmp_path).gain(Track(SONG, "T", "A", "subsonic")) == 1.0  # same id, another server
    monkeypatch.setenv("SUBSONIC_URL", "https://music.example")
    assert scan_mod.scan_library(tmp_path, [(SONG, 1000), (navi, 1000)], {}, measure) == 1
    assert asked[1].startswith("https://music.example/")
