"""DJ mode around the mix: the maker, the mixer's passages, the player, the switch."""

import asyncio
import json
import os
import wave

import httpx
import numpy as np
import pytest

from pauliste.config import Settings
from pauliste.dj import Passage, PassageMaker
from pauliste.fairqueue import FairQueue
from pauliste.mixer import Mixer
from pauliste.models import Track
from pauliste.party import Party
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy
from tests.test_decks import T, env  # noqa: F401  (fixture)
from tests.test_mixer import Clock, samples

RATE = 48000
A, B = (Track(f"youtube:video:{c * 11}", c, "x", "youtube", 200000) for c in "ab")


def passage(**kw) -> Passage:
    d = {"pcm": np.zeros((60 * RATE, 2), "<i2"), "a0": 60.0, "head": 10.0, "swap": 20.0, "b_swap": 12.0, "out": 45.0, "b_out": 38.0,
         "length": 60.0, "gain_b": 0.5}
    return Passage(**{**d, **kw})


# ---- the maker ---------------------------------------------------------------------
def cached(folder, track, age=60):
    folder.mkdir(exist_ok=True)
    f = folder / f"{track.uri.rsplit(':', 1)[1]}.webm"
    f.write_bytes(b"x")
    t = f.stat().st_mtime - age
    os.utime(f, (t, t))
    return f


def maker(tmp_path, clock=None):
    return PassageMaker([tmp_path / "a", tmp_path / "b"], tmp_path / "work", exe="rubberband", clock=clock or (lambda: 0.0))


def test_finds_finished_downloads_on_either_deck(tmp_path):
    m = maker(tmp_path)
    assert not m.available and m.find(A) is None
    f = cached(tmp_path / "b", A)
    (tmp_path / "b" / f"{'b' * 11}.webm.part").write_bytes(b"x")
    assert m.available and m.find(A) == f and m.find(B) is None
    cached(tmp_path / "b", A, age=0)  # just arrived: maybe not whole yet
    assert m.find(A) is None
    assert m.find(Track("subidy:song:1", "s", "x", "subsonic", 1)) is None


def test_no_rubberband_program_no_dj_mode(tmp_path, monkeypatch):
    monkeypatch.setattr("pauliste.dj.shutil.which", lambda name: None)
    cached(tmp_path / "a", A)
    assert not PassageMaker([tmp_path / "a"], tmp_path / "work").available


async def test_makes_the_passage_once_and_starts_over_when_the_pair_changes(tmp_path):
    clock = Clock()
    m = maker(tmp_path, clock)
    jobs, meta = [], {"a0": 1, "head": 10, "swap": 20, "b_swap": 9, "out": 40, "b_out": 30, "length": 54, "gain_b": 0.5, "kind": "steady", "speed": 1, "seconds": 20}

    async def run(path):
        job = json.loads(path.read_text(encoding="utf-8"))
        jobs.append(job)
        np.zeros(8, "<i2").tofile(job["out"])
        return meta

    m._run = run
    assert m.want(A, B, 0.7, 0.5) is None and m.state is None  # no files yet
    cached(tmp_path / "a", A)
    cached(tmp_path / "b", B)
    assert m.want(A, B, 0.7, 0.5) is None and not jobs  # not looked at every tick
    clock.t += 5
    m.want(A, B, 0.7, 0.5)
    assert m.state == "preparing"
    await m._task
    p = m.want(A, B, 0.7, 0.5)
    assert p.a0 == 1 and p.pcm.shape == (4, 2) and m.state == "ready" and len(jobs) == 1
    assert (jobs[0]["a"]["gain"], jobs[0]["b"]["gain"]) == (0.7, 0.5)
    clock.t += 5
    assert m.want(B, A, 0.5, 0.7) is None and m.state == "preparing"
    m.cancel()
    assert m.state is None


async def test_no_mix_or_a_crash_leaves_the_usual_crossfade(tmp_path):
    clock = Clock()
    clock.t = 10
    m = maker(tmp_path, clock)
    cached(tmp_path / "a", A)
    cached(tmp_path / "a", B)

    async def none(path):
        return {"none": "too long"}

    async def crash(path):
        raise RuntimeError("no")

    for run in (none, crash):
        m.cancel()
        clock.t += 5
        m._run = run
        m.want(A, B, 1, 1)
        await m._task
        assert m.want(A, B, 1, 1) is None and m.state is None


async def test_the_real_program_answers(tmp_path):
    """Two files too short to be mixed, through the separate process."""
    (tmp_path / "a").mkdir()
    for t in (A, B):
        with wave.open(str(tmp_path / "a" / f"{t.title}.wav"), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(44100)
            w.writeframes(bytes(4 * 44100))
        f = (tmp_path / "a" / f"{t.title}.wav").rename(tmp_path / "a" / f"{t.uri.rsplit(':', 1)[1]}.ogg")
        os.utime(f, (1, 1))
    m = PassageMaker([tmp_path / "a"], tmp_path / "work", exe="rubberband", clock=lambda: 10.0)
    m.want(A, B, 1, 1)
    await asyncio.wait_for(m._task, 30)
    assert json.loads((tmp_path / "work" / "mix1.json").read_text()) == {"none": "too short"}


# ---- the mixer -----------------------------------------------------------------------
class Rig:
    """Two decks playing known sound in real time, 20 ms at a time."""

    def __init__(self, trim=0.5, volume=0.4):
        self.out: list[bytes] = []
        self.clock = Clock()
        self.mix = Mixer(self.out.append, clock=self.clock)
        self.mix.set_live(0)
        self.volume = volume
        rng = np.random.default_rng(5)
        self.a, self.b = (rng.normal(0, 6000, (40 * RATE, 2)).round().clip(-32768, 32767).astype("<i2") for _ in "ab")
        self.pos = {0: None, 1: None}
        self.trim = trim
        self.mix.set_trim(0, trim)
        # 10 s of a from 5 s on, then b from 3 s on
        self.pcm = np.concatenate((self.a[5 * RATE:15 * RATE] * trim, self.b[3 * RATE:23 * RATE] * trim)).round().astype("<i2")

    def run(self, seconds):
        for _ in range(round(seconds / 0.02)):
            self.clock.t += 0.02
            for deck, x in ((0, self.a), (1, self.b)):
                if self.pos[deck] is not None:
                    p = self.pos[deck]
                    self.mix.feed(deck, (x[p:p + 960] * self.volume).round().astype("<i2").tobytes())
                    self.pos[deck] += 960
            self.mix.pump()

    def heard(self):
        return samples(self.out).reshape(-1, 2).astype(float)


def test_passage_entered_and_left_without_a_seam():
    r = Rig()
    r.pos[0] = 4 * RATE
    r.run(3)
    assert r.mix.enter(r.pcm, 2.3)  # really at 2.0
    r.pos[0] = None
    r.run(12)
    r.mix.set_trim(1, r.trim)
    r.pos[1] = 3 * RATE + round((r.mix.passage_s - 10 + 0.5) * RATE)  # half a second ahead
    r.run(1)
    ahead = r.mix.leave(1)
    assert ahead == pytest.approx(0.5, abs=0.04) and r.mix.passage_s is None and r.mix.live == 1
    r.run(3)
    y = r.heard()
    want = np.concatenate((r.a[4 * RATE:15 * RATE], r.b[3 * RATE:]))[: len(y)] * r.trim * r.volume
    assert np.abs(y - want).max() < 4  # one continuous sound, at the deck's level
    assert len(y) / RATE == pytest.approx(19, abs=0.3)  # and as much of it as time went by


def test_passage_not_found_or_deck_late():
    r = Rig()
    assert not r.mix.enter(r.pcm, 2.0)  # nothing heard yet
    r.pos[0] = 20 * RATE
    r.run(2)
    assert not r.mix.enter(r.pcm, 2.0)  # not the same sound
    r.pos[0] = 4 * RATE
    r.run(3)
    assert r.mix.enter(r.pcm, 2.0) and not r.mix.enter(r.pcm, 2.0)
    r.pos[0] = None
    r.run(12)
    r.pos[1] = 3 * RATE + round((r.mix.passage_s - 10 - 0.4) * RATE)
    r.run(1)
    assert r.mix.leave(1) == pytest.approx(-0.4, abs=0.05) and r.mix.passage_s is not None


def test_passage_waits_follows_the_volume_and_fades_out():
    r = Rig()
    r.pos[0] = 4 * RATE
    r.run(3)
    r.mix.enter(r.pcm, 2.0)
    r.pos[0] = None
    r.run(2)
    r.mix.hold(True)
    at, n = r.mix.passage_s, len(r.out)
    r.run(5)
    assert r.mix.passage_s == at and len(r.out) == n
    r.mix.hold(False)
    r.out.clear()
    r.mix.scale(0.5)
    r.mix.scale(0.25)  # compared with the start, not with the last one
    r.run(2)
    assert np.std(r.heard()) == pytest.approx(6000 * r.trim * r.volume * 0.25, rel=0.03)
    r.mix.leave_fading(1, 1.0)
    r.run(0.5)
    assert r.mix.fading  # goes on until the deck is heard
    r.pos[1] = 0
    r.run(1.2)
    assert not r.mix.fading and r.mix.live == 1 and r.mix.passage_s is None


def test_silence_is_never_a_place():
    r = Rig(volume=0.0)
    r.pos[0] = 4 * RATE
    r.run(3)
    assert not r.mix.enter(r.pcm, 2.0)


# ---- the player ------------------------------------------------------------------------
class FakeMaker:
    available = True

    def __init__(self, p):
        self.passage, self.asked, self.cancels = p, [], 0
        self.state = "ready"

    def want(self, a, b, ga, gb):
        self.asked.append((a.uri, b.uri, ga, gb))
        return self.passage

    def cancel(self):
        self.cancels += 1


async def mixing(e):
    """In the passage from T1 to T2."""
    e.player.dj = FakeMaker(passage())
    e.party.set_dj(True)
    await e.add(T[0], T[1], T[2])
    await e.start()
    await e.tick(e.a, 50000)
    await e.tick(e.a, 60500)
    assert e.mixer.passage_s is None  # too close to the passage's start
    await e.tick(e.a, 62000)
    assert ("enter", 2.0) in e.mixer.calls


async def test_whole_dj_transition(env):  # noqa: F811
    e = env
    await mixing(e)
    assert e.a.state_value == "stopped" and e.b.state_value == "paused"
    assert e.party.now_playing.track == T[0] and e.player.next_status()["fading"]
    assert not e.player._can_seek()
    e.mixer.passage_s = 20.1
    await e.tick()
    assert e.party.now_playing.track == T[1]  # from the middle of the mix
    await e.tick()
    await e.tick()
    assert e.a.played[-1] == T[2].uri  # the next one is prepared meanwhile
    e.mixer.passage_s = 43.2
    await e.tick()
    assert e.b.state_value == "playing" and e.b.position == pytest.approx(1000 * passage().b_at(43.7), abs=2)
    assert e.mixer.trims[1] == 0.5
    e.mixer.passage_s = 46.0
    for _ in range(4):
        await e.tick()
    assert ("leave", 1) in e.mixer.calls and e.player._mix is None
    await e.tick(e.b, 40000)
    assert e.party.now_playing.track == T[1] and e.fades() == []


async def test_late_deck_is_started_again_further(env):  # noqa: F811
    e = env
    await mixing(e)
    e.mixer.passage_s = 43.2
    await e.tick()
    await e.tick()
    e.mixer.passage_s, e.mixer.ahead = 46.0, -0.7
    for _ in range(4):
        await e.tick()
    assert e.player._mix_lead == pytest.approx(1.4)
    e.mixer.ahead = 0.1
    for _ in range(6):
        await e.tick()
    assert e.player._mix is None


async def test_place_never_found_fades_and_a_dead_deck_is_let_go(env):  # noqa: F811
    e = env
    await mixing(e)
    e.mixer.passage_s, e.mixer.ahead = 43.2, None
    await e.tick()
    await e.tick()
    e.mixer.passage_s = 59.2
    await e.tick()
    assert ("leave fading", 1, 0.4) in e.mixer.calls
    e.mixer.passage_s = 65.5
    await e.tick()
    assert e.player._mix is None and e.mixer.calls[-1] == ("live", 1)


async def test_dj_off_or_not_ready_is_the_usual_fade(env):  # noqa: F811
    e = env
    e.player.dj = FakeMaker(passage())
    await e.add(T[0], T[1])
    await e.start()
    await e.tick(e.a, 50000)
    await e.tick(e.a, 62000)
    assert e.player.dj.asked == [] and e.player.dj.cancels
    e.party.set_dj(True)
    e.player.dj.passage = None
    await e.tick(e.a, 63000)
    assert e.player.dj.asked
    await e.tick(e.a, 94500)
    assert e.fades() and e.party.now_playing.track == T[1]


async def test_place_not_found_is_the_usual_fade(env):  # noqa: F811
    e = env
    e.player.dj, e.mixer.found = FakeMaker(passage()), False
    e.party.set_dj(True)
    await e.add(T[0], T[1])
    await e.start()
    await e.tick(e.a, 50000)
    await e.tick(e.a, 62000)
    assert e.player._mix is None and e.a.state_value == "playing"
    await e.tick(e.a, 94500)
    assert e.fades()


async def test_switching_off_lets_the_running_mix_finish(env):  # noqa: F811
    e = env
    await mixing(e)
    e.party.set_dj(False)
    await e.tick()
    assert e.player._mix is not None and e.mixer.passage_s is not None


async def test_skip_during_the_mix(env):  # noqa: F811
    e = env
    await mixing(e)
    assert await e.player.skip()  # still T1 for everyone: on to T2 from its start
    assert e.party.now_playing.track == T[1] and e.b.state_value == "playing"
    assert e.mixer.calls[-1][:2] == ("leave fading", 1)


async def test_skip_after_the_middle_goes_to_the_third(env):  # noqa: F811
    e = env
    await mixing(e)
    e.mixer.passage_s = 21.0
    for _ in range(3):
        await e.tick()
    assert await e.player.skip()
    assert e.party.now_playing.track == T[2] and e.player.live == 0 and e.a.state_value == "playing"


async def test_pause_close_and_volume_during_the_mix(env):  # noqa: F811
    e = env
    e.a.volume = 50
    await mixing(e)
    before = await e.player.get_volume()
    await e.player.set_volume(before // 2)
    assert e.mixer.calls[-1] == ("scale", 0.125)
    assert await e.player.pause()
    assert ("hold", True) in e.mixer.calls and e.b.state_value == "paused"
    assert await e.player.resume()
    assert ("hold", False) in e.mixer.calls and e.b.state_value == "paused"  # its time has not come
    e.party.set_closed(True)
    await e.tick()
    assert e.player._mix is None and e.mixer.passage_s is None


async def test_absent_laptop_holds_the_mix(env):  # noqa: F811
    e = env
    await mixing(e)
    e.laptop["on"] = False
    await e.tick()
    assert e.mixer.calls[-1] == ("hold", True)
    e.laptop["on"] = True
    await e.tick()
    assert ("hold", False) in e.mixer.calls and e.player._mix is not None


# ---- the switch --------------------------------------------------------------------------
def test_music_folders_setting():
    env = {"HOST_PIN": "1234", "PARTY_CODE": "fete", "COOKIE_SECRET": "secret"}
    assert Settings.from_env(env).music_caches == ["/music/a", "/music/b"]
    assert Settings.from_env({**env, "MUSIC_CACHES": "/x, /y"}).music_caches == ["/x", "/y"]


async def test_dj_setting_is_kept(tmp_path):
    store = Store(tmp_path / "s.json")
    async with httpx.AsyncClient() as http:
        party = Party(TokenBook(), FairQueue(), Resolver(FakeMopidy(), http), store)
        assert party.dj is False
        party.set_dj(True)
        again = Party.restore(party.snapshot(), party.resolver, store)
        assert again.dj is True and again.host_state()["settings"]["dj"] is True
