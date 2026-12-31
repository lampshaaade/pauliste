"""Local demo without Mopidy: fake library and player.

With audio files in data/demo-audio (any .m4a/.mp3/.opus), tracks really play on this
PC's speakers and feed the TV spectrum; otherwise playback is silent and sped up 10x.
With --browser, the sound comes out of the /screen page instead, as in production.
The radio can then be turned on from /host.
With --browser --decks, two players take turns and tracks fade into each other.

uv run python scripts/dev_server.py   ->  http://localhost:8000/?code=demo   (host PIN 1234)
Any real Spotify/YouTube link works (real title/artist/cover from public metadata).
"""

import asyncio
import atexit
import html as htmllib
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import uvicorn

from pauliste.app import build_radio, create_app, someone_listening
from pauliste.audio import RATE as PCM_RATE
from pauliste.audio import AudioHub
from pauliste.config import Settings
from pauliste.fairqueue import FairQueue
from pauliste.models import Track
from pauliste.party import Party
from pauliste.player import Player
from pauliste.resolve import Resolver
from pauliste.spectrum import RATE, Analyzer
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy


AUDIO_DIR = Path(__file__).resolve().parent.parent / "data" / "demo-audio"


def _meta(html: str, prop: str) -> str | None:
    m = re.search(rf'<meta[^>]+property="{prop}"[^>]+content="([^"]*)"', html)
    return htmllib.unescape(m.group(1)) if m else None


async def public_metadata(source: str, ident: str) -> tuple[str, str, str | None]:
    """(title, artist, image) from the public Spotify page / YouTube oEmbed."""
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0 (pauliste-demo)"}) as http:
            if source == "youtube":
                r = await http.get("https://www.youtube.com/oembed",
                                   params={"url": f"https://www.youtube.com/watch?v={ident}", "format": "json"})
                d = r.json()
                artist = re.sub(r"(VEVO| - Topic)$", "", d.get("author_name", "")).strip()
                return d.get("title", ident), artist, d.get("thumbnail_url")
            r = await http.get(f"https://open.spotify.com/track/{ident}")
            title = _meta(r.text, "og:title") or ident
            desc = _meta(r.text, "og:description") or ""  # "Artist · Album · Song · 1987"
            return title, desc.split(" · ")[0], _meta(r.text, "og:image")
    except Exception:
        return f"Titre {source} {ident[:6]}", "(démo)", None


async def playlist_meta(uri: str) -> tuple[str, str | None]:
    """(title, image) of a public Spotify/YouTube playlist page."""
    _, kind, ident = uri.split(":")
    try:
        async with httpx.AsyncClient(timeout=8, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0 (pauliste-demo)"}) as http:
            url = (f"https://open.spotify.com/{kind}/{ident}" if uri.startswith("spotify:")
                   else f"https://www.youtube.com/playlist?list={ident}")
            page = (await http.get(url)).text
            return _meta(page, "og:title") or ident, _meta(page, "og:image")
    except Exception:
        return ident, None


class DemoMopidy(FakeMopidy):
    async def lookup(self, uri):
        """Any real Spotify/YouTube link works in the demo: real title, artist and
        cover from public metadata (in production Mopidy provides them). 3-minute track."""
        if uri not in self.library and uri.split(":")[0] in ("spotify", "youtube"):
            source, _, ident = uri.split(":")
            title, artist, image = await public_metadata(source, ident)
            self.add(Track(uri, title, artist, source, 180000, image))
        return await super().lookup(uri)

    async def expand(self, uri):
        """A pasted real playlist link: 5 placeholder tracks named after the playlist."""
        if uri not in self.playlists and uri.split(":")[0] in ("spotify", "youtube"):
            name, image = await playlist_meta(uri)
            self.playlist_names[uri] = name
            if image:
                self.images[uri] = image
            tracks = [Track(f"{uri}:t{i}", f"Morceau {i}", name, uri.split(":")[0], 150000) for i in range(1, 6)]
            self.add(*tracks)
            self.playlists[uri] = [t.uri for t in tracks]
        return await super().expand(uri)

    async def search(self, query, uris):
        """Demo search: words of the query found in title or artist, per source prefix."""
        field, values = next(iter(query.items()))
        if field != "any":
            return await super().search(query, uris)
        if uris[0] == "youtube:":  # YouTube version of a Spotify track (in production: YouTube Music)
            for t in list(self.library.values()):
                if t.source == "spotify" and values[0] == f"{t.artist} {t.title}".strip():
                    yt = Track("youtube:video:" + t.uri.replace(":", "_"), t.title, t.artist, "youtube", t.duration_ms, t.image)
                    self.add(yt)
                    return [yt]
        words = values[0].casefold().split()
        return [t for t in self.library.values()
                if t.uri.startswith(uris[0]) and t.uri.count(":") == 2
                and all(w in f"{t.title} {t.artist}".casefold() for w in words)]

    # ---- real audio (files in data/demo-audio) -------------------------
    def __init__(self, *a, analyzer=None, hub=None, sink=None, **kw):
        super().__init__(*a, **kw)
        self.hub = hub
        self.sink = sink or (hub.feed if hub else None)  # where the PCM goes: the hub, or one input of the mixer
        self.analyzer = analyzer
        self.files = sorted(p for p in AUDIO_DIR.glob("*") if p.suffix in (".m4a", ".mp3", ".opus", ".webm", ".ogg"))
        self._procs: list[subprocess.Popen] = []
        self._ended = False
        self._n = 0

    def _kill(self):
        for p in self._procs:
            p.kill()
        self._procs = []

    def _begin(self, uri):
        self._kill()
        super()._begin(uri)
        self._t0 = time.monotonic()
        if not self.files:
            return
        self._file = str(self.files[self._n % len(self.files)])
        self._n += 1
        self._start_audio(0)

    def _start_audio(self, start: float):
        track, f = self.library.get(self.current), self._file
        secs = str(((track.duration_ms if track else None) or 180000) / 1000 - start)
        self._ended = False
        if self.sink:  # stereo PCM to the browser, as Mopidy does in production
            dec = subprocess.Popen(
                ["ffmpeg", "-loglevel", "quiet", "-re", "-ss", str(start), "-t", secs, "-i", f,
                 "-f", "s16le", "-ac", "2", "-ar", str(PCM_RATE), "pipe:1"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self._procs.append(dec)
            threading.Thread(target=self._pump_hub, args=(dec, asyncio.get_running_loop()), daemon=True).start()
            return
        # Speakers of this PC
        self._procs.append(subprocess.Popen(
            ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", "-volume", str(self.volume), "-t", secs, f],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        # Same audio as raw PCM for the spectrum (what Mopidy's tee sends in production)
        dec = subprocess.Popen(
            ["ffmpeg", "-loglevel", "quiet", "-re", "-t", secs, "-i", f, "-f", "s16le", "-ac", "1", "-ar", str(RATE), "pipe:1"],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self._procs.append(dec)
        threading.Thread(target=self._pump, args=(dec,), daemon=True).start()

    def _pump(self, proc):
        while chunk := proc.stdout.read(4096):
            if self.analyzer:
                self.analyzer.feed(chunk)
        if proc in self._procs:
            self._ended = True

    def _pump_hub(self, proc, loop):
        while chunk := proc.stdout.read(3840):
            loop.call_soon_threadsafe(self._feed_hub, proc, chunk)
        if proc in self._procs:
            self._ended = True

    def _feed_hub(self, proc, chunk):
        if proc in self._procs:  # not the track just skipped
            self.sink(chunk)

    async def seek(self, ms):
        await super().seek(ms)
        if self.state_value == "playing":
            self._kill()
            self._t0 = time.monotonic() - ms / 1000
            if self.files:
                self._start_audio(ms / 1000)

    async def pause(self):
        await self.position_ms()
        await super().pause()
        if self.state_value == "paused":
            self._kill()

    async def resume(self):
        if self.state_value == "paused":
            self._t0 = time.monotonic() - self.position / 1000
            if self.files:
                self._start_audio(self.position / 1000)
        await super().resume()

    async def stop(self):
        self._kill()
        await super().stop()

    async def position_ms(self):
        if self.state_value == "playing":
            speed = 1000 if self.files else 10000  # real time with audio, 10x without
            self.position = int((time.monotonic() - self._t0) * speed)
            t = self.library.get(self.current)
            if t and t.duration_ms and (self.position >= t.duration_ms or self._ended):
                if self.ahead:
                    self.flow()  # as Mopidy does with the tracks loaded ahead
                else:
                    self.position = t.duration_ms
                    self.state_value = "stopped"
        return self.position

    async def state(self):
        await self.position_ms()
        return self.state_value


tracks = [Track(f"youtube:video:demo{i}", f"Titre YouTube {i}", "Artiste Y", "youtube", 180000) for i in range(1, 6)]
tracks += [Track(f"spotify:track:sp{i}", f"Titre Spotify {i}", "Artiste S", "spotify", 200000) for i in range(1, 4)]
tracks.append(Track("youtube:video:demomix", "Mix YouTube d'une heure", "DJ Y", "youtube", 3600000))  # waits for the host
fallback = [Track(f"subidy:song:f{i}", f"Secours {i}", "Playlist", "subsonic", 150000) for i in range(1, 4)]
analyzer = Analyzer()
hub = AudioHub() if "--browser" in sys.argv else None
fake = DemoMopidy(tracks + fallback, analyzer=analyzer, hub=hub)
atexit.register(fake._kill)
apero = [Track(f"spotify:track:apero{i}", f"Apéro {i}", "Playlist Spotify", "spotify", 150000) for i in range(1, 4)]
fake.add(*apero)
fake.playlists = {"subidy:playlist:fb": [t.uri for t in fallback], "spotify:playlist:apero": [t.uri for t in apero]}
fake.playlist_names = {"subidy:playlist:fb": "Secours maison (Subsonic)", "spotify:playlist:apero": "Apéro (Spotify)"}

settings = Settings(host_pin="1234", party_code="demo", cookie_secret="dev", public_url="http://localhost:8000",
                    data_dir="data", secure_cookies=False, ui_lang=os.environ.get("UI_LANG", "fr"), scenes_dir=os.environ.get("SCENES_DIR"))
resolver = Resolver(fake, httpx.AsyncClient())
party = Party(TokenBook(), FairQueue(), resolver, Store("data/demo-state.json"))
mixer = None
radio = build_radio(party, hub) if hub else None
if hub and "--decks" in sys.argv:
    from pauliste.decks import DeckPlayer
    from pauliste.mixer import Mixer

    mixer = Mixer(hub.feed, analyzer=analyzer)
    fake.sink = lambda pcm: mixer.feed(0, pcm)
    deck_b = DemoMopidy(list(fake.library.values()), analyzer=analyzer, sink=lambda pcm: mixer.feed(1, pcm))
    atexit.register(deck_b._kill)
    player = DeckPlayer(party, [fake, deck_b], mixer, resolver, [], listening=someone_listening(hub, radio),
                        on_skip=hub.flush)
else:
    player = Player(party, fake, resolver, [], listening=someone_listening(hub, radio) if hub else None,
                    on_skip=hub.flush if hub else None)
party.add_fallback("subidy:playlist:fb", "Secours maison (Subsonic)", len(fallback))
app = create_app(settings, party, player, analyzer=analyzer, hub=hub, mixer=mixer, radio=radio)

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000)
