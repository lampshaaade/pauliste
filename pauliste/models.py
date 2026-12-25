"""Plain data types shared by every module."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

Source = Literal["spotify", "youtube", "subsonic", "bandcamp", "web"]  # web: known by its name only


@dataclass(frozen=True)
class Track:
    uri: str
    title: str
    artist: str
    source: Source
    duration_ms: int | None = None
    image: str | None = None
    isrc: str | None = None
    origin: str | None = None  # Spotify URI of a track played through YouTube
    album: str | None = None
    artists: tuple[str, ...] = ()  # every artist, when there are several; artist is the first

    @property
    def credits(self) -> tuple[str, ...]:
        return self.artists or (self.artist,)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Track":
        return cls(**{**d, "artists": tuple(d.get("artists") or ())})


@dataclass
class Guest:
    id: str
    name: str
    banned: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Guest":
        return cls(**d)


@dataclass
class QueueItem:
    id: str
    track: Track
    guest_id: str | None  # None = fallback track
    added_at: float
    playlist: str | None = None  # name of the backup playlist it comes from
    playlist_uri: str | None = None  # its address, not saved: only used before the track is played

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "track": self.track.to_dict(),
            "guest_id": self.guest_id,
            "added_at": self.added_at,
            "playlist": self.playlist,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "QueueItem":
        return cls(d["id"], Track.from_dict(d["track"]), d["guest_id"], d["added_at"], d.get("playlist"))
