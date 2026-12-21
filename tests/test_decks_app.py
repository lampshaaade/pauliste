"""The app with two decks: settings, wiring, host page data."""

import asyncio

import httpx
from starlette.testclient import TestClient

from pauliste.app import build_player, create_app
from pauliste.audio import AudioHub
from pauliste.config import Settings
from pauliste.decks import DeckPlayer
from pauliste.fairqueue import FairQueue
from pauliste.mixer import Mixer
from pauliste.party import Party
from pauliste.player import Player
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMixer, FakeMopidy

ENV = {"HOST_PIN": "1234", "PARTY_CODE": "fete", "COOKIE_SECRET": "secret"}
BASE = "https://testserver"


def test_deck_settings_from_env():
    s = Settings.from_env({**ENV, "MOPIDY_URL_B": "http://mopidy-b:6680", "AUDIO_SOURCE_B": "mopidy-b:5556"})
    assert s.mopidy_url_b == "http://mopidy-b:6680" and s.audio_source_b == ("mopidy-b", 5556)
    s = Settings.from_env(ENV)
    assert s.mopidy_url_b is None and s.audio_source_b is None


def party_for(tmp_path, fake):
    return Party(TokenBook(), FairQueue(), Resolver(fake, httpx.AsyncClient()), Store(tmp_path / "s.json"))


async def test_build_player_picks_decks_only_with_everything_set(tmp_path):
    fake = FakeMopidy()
    party = party_for(tmp_path, fake)
    async with httpx.AsyncClient() as http:
        both = Settings.from_env({**ENV, "AUDIO_SOURCE": "mopidy:5556", "MOPIDY_URL_B": "http://mopidy-b:6680",
                                  "AUDIO_SOURCE_B": "mopidy-b:5556"})
        hub = AudioHub()
        player, mixer = build_player(both, party, fake, party.resolver, http, hub, analyzer=None)
        assert isinstance(player, DeckPlayer) and isinstance(mixer, Mixer)
        assert player.deck_clients[0] is fake and player.mixer is mixer
        one = Settings.from_env({**ENV, "AUDIO_SOURCE": "mopidy:5556"})
        player, mixer = build_player(one, party, fake, party.resolver, http, hub, analyzer=None)
        assert type(player) is Player and mixer is None
        no_sound = Settings.from_env({**ENV, "MOPIDY_URL_B": "http://mopidy-b:6680", "AUDIO_SOURCE_B": "mopidy-b:5556"})
        player, mixer = build_player(no_sound, party, fake, party.resolver, http, None, analyzer=None)
        assert type(player) is Player and mixer is None


class RecordingMixer(FakeMixer):
    def __init__(self):
        super().__init__()
        self.sources = None

    async def run(self, sources):
        self.sources = sources
        await asyncio.Event().wait()


def test_host_page_with_two_decks(tmp_path):
    a, b = FakeMopidy(), FakeMopidy()
    party = party_for(tmp_path, a)
    mixer = RecordingMixer()
    player = DeckPlayer(party, [a, b], mixer, party.resolver, [])
    settings = Settings(host_pin="1234", party_code="fete", cookie_secret="secret", data_dir=str(tmp_path),
                        audio_source=("mopidy", 5556), audio_source_b=("mopidy-b", 5556))
    with TestClient(create_app(settings, party, player, hub=AudioHub(), mixer=mixer), base_url=BASE) as c:
        assert c.post("/api/host/login", json={"pin": "1234"}).status_code == 200
        assert c.post("/api/host/volume", json={"level": 70}).status_code == 200
        assert a.volume == 70 and b.volume == 70
        state = c.get("/api/host/state").json()
        assert state["decks"] is True and state["volume"] == 70
        assert mixer.sources == [("mopidy", 5556), ("mopidy-b", 5556)]


def test_two_decks_keep_padding_the_laptop_stream(tmp_path):
    # The browser drops a socket that sends nothing for 4 s: silence between tracks must still be sent.
    a, b = FakeMopidy(), FakeMopidy()
    party = party_for(tmp_path, a)
    player = DeckPlayer(party, [a, b], RecordingMixer(), party.resolver, [])
    settings = Settings(host_pin="1234", party_code="fete", cookie_secret="secret", data_dir=str(tmp_path),
                        audio_source=("mopidy", 5556), audio_source_b=("mopidy-b", 5556))

    class CountingHub(AudioHub):
        pads = 0

        def pad(self):
            CountingHub.pads += 1

    import time
    with TestClient(create_app(settings, party, player, hub=CountingHub(), mixer=player.mixer), base_url=BASE):
        time.sleep(0.3)
    assert CountingHub.pads >= 2
