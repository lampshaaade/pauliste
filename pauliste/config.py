"""Settings read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _list(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


def _host_port(value: str | None) -> tuple[str, int] | None:
    if not value:
        return None
    host, _, port = value.rpartition(":")
    return host, int(port)


@dataclass
class Settings:
    host_pin: str
    party_code: str
    cookie_secret: str
    mopidy_url: str = "http://mopidy:6680"
    public_url: str = "http://localhost:8000"
    data_dir: str = "/data"
    tokens_initial: int = 3
    tokens_refill_minutes: float = 20
    tokens_cap: int = 5
    fallback_uris: list[str] = field(default_factory=list)
    subsonic_url: str | None = None
    subsonic_user: str | None = None
    subsonic_password: str | None = None
    navidrome_url: str | None = None  # a second library, beside the Subsonic one
    navidrome_user: str | None = None
    navidrome_password: str | None = field(default=None, repr=False)
    ios_shortcut_url: str | None = None
    status_dir: str = "/var/lib/pauliste-status"  # written by the Mopidy log watch (expired YouTube cookies)
    youtube_cookies: str = "/etc/pauliste/youtube/cookies.txt"  # given to the app only to save playlists
    secure_cookies: bool = True
    spectrum_source: tuple[str, int] | None = None  # Mopidy's PCM tee, "host:port"
    audio_source: tuple[str, int] | None = None  # sound for the laptop; empty = Mopidy plays on its sound card
    audio_buffer_s: float = 1.5
    radio_url: str | None = None  # the radio page at its own address; empty = PUBLIC_URL/radio
    gerbeur_url: str | None = None  # a Gerbeur site: its public playlists can be backup playlists
    gerbeur_mcp_url: str | None = field(default=None, repr=False)  # the host's account there, to publish: a secret
    radio_open: bool = False  # True: its address is enough to listen, without the invitation's key
    mopidy_url_b: str | None = None  # second Mopidy: crossfades between tracks
    audio_source_b: tuple[str, int] | None = None
    scenes_dir: str | None = None  # the visualizer's own films, see scenes.py
    ui_lang: str = "fr"  # interface language, see i18n.py
    track_max_minutes: float = 10  # longer tracks wait for the host's approval (0 = no limit)

    def __post_init__(self) -> None:
        if not self.party_code:
            raise ValueError("PARTY_CODE est obligatoire (la page est publique)")
        if not self.host_pin:
            raise ValueError("HOST_PIN est obligatoire")
        if not self.cookie_secret:
            raise ValueError("COOKIE_SECRET est obligatoire")

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Settings":
        e = os.environ if env is None else env
        return cls(
            host_pin=e.get("HOST_PIN", ""),
            party_code=e.get("PARTY_CODE", ""),
            cookie_secret=e.get("COOKIE_SECRET", ""),
            mopidy_url=e.get("MOPIDY_URL", "http://mopidy:6680"),
            public_url=e.get("PUBLIC_URL", "http://localhost:8000").rstrip("/"),
            data_dir=e.get("DATA_DIR", "/data"),
            tokens_initial=int(e.get("TOKENS_INITIAL", "3")),
            tokens_refill_minutes=float(e.get("TOKENS_REFILL_MINUTES", "20")),
            tokens_cap=int(e.get("TOKENS_CAP", "5")),
            fallback_uris=_list(e.get("FALLBACK_URIS")),
            subsonic_url=(e.get("SUBSONIC_URL") or None),
            subsonic_user=(e.get("SUBSONIC_USER") or None),
            subsonic_password=(e.get("SUBSONIC_PASSWORD") or None),
            navidrome_url=(e.get("NAVIDROME_URL") or None),
            navidrome_user=(e.get("NAVIDROME_USER") or None),
            navidrome_password=(e.get("NAVIDROME_PASSWORD") or None),
            ios_shortcut_url=(e.get("IOS_SHORTCUT_URL") or None),
            secure_cookies=e.get("SECURE_COOKIES", "1") != "0",
            spectrum_source=_host_port(e.get("SPECTRUM_SOURCE")),
            status_dir=e.get("STATUS_DIR") or "/var/lib/pauliste-status",
            youtube_cookies=e.get("YOUTUBE_COOKIES") or "/etc/pauliste/youtube/cookies.txt",
            audio_source=_host_port(e.get("AUDIO_SOURCE")),
            audio_buffer_s=float(e.get("AUDIO_BUFFER_S") or 1.5),
            radio_url=(e.get("RADIO_URL") or "").rstrip("/") or None,
            gerbeur_url=(e.get("GERBEUR_URL") or "").strip().rstrip("/") or None,
            gerbeur_mcp_url=(e.get("GERBEUR_MCP_URL") or "").strip() or None,
            radio_open=e.get("RADIO_OPEN", "0") == "1",
            mopidy_url_b=(e.get("MOPIDY_URL_B") or None),
            audio_source_b=_host_port(e.get("AUDIO_SOURCE_B")),
            scenes_dir=e.get("SCENES_DIR") or None,
            ui_lang=(e.get("UI_LANG") or "fr").strip().lower(),
            track_max_minutes=float(e.get("TRACK_MAX_MINUTES") or 10),
        )
