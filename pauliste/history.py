"""What was played, evening after evening, and who liked it. Kept in its own SQLite file.

A track enters when it starts and shows once it is over. Skipped or unplayable tracks are
dropped: they leave the history, but someone who liked one keeps it in their likes.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path

from .models import QueueItem

log = logging.getLogger(__name__)

GAP_S = 6 * 3600  # that long without music: the next track opens a new evening
MAX_TRACKS = 1000
_ERRORS = (sqlite3.Error, UnicodeError, OverflowError)  # the last two: odd ids sent by a page

_SCHEMA = """
CREATE TABLE IF NOT EXISTS evenings (
  id INTEGER PRIMARY KEY AUTOINCREMENT, started_at REAL NOT NULL, playlist_url TEXT, playlist_key TEXT);
CREATE TABLE IF NOT EXISTS plays (
  id TEXT PRIMARY KEY, evening INTEGER NOT NULL, uri TEXT NOT NULL, title TEXT NOT NULL, artist TEXT NOT NULL,
  album TEXT, image TEXT, source TEXT NOT NULL, isrc TEXT, duration_ms INTEGER, youtube_id TEXT,
  played_at REAL NOT NULL, ended_at REAL, dropped INTEGER NOT NULL DEFAULT 0,
  guest_id TEXT, guest_name TEXT, playlist TEXT);
CREATE INDEX IF NOT EXISTS plays_evening ON plays (evening, played_at);
CREATE TABLE IF NOT EXISTS likes (
  guest_id TEXT NOT NULL, play_id TEXT NOT NULL, liked_at REAL NOT NULL, PRIMARY KEY (guest_id, play_id));
CREATE INDEX IF NOT EXISTS likes_play ON likes (play_id);
CREATE TABLE IF NOT EXISTS publications (
  evening INTEGER NOT NULL, what TEXT NOT NULL, playlist TEXT NOT NULL, url TEXT NOT NULL, key TEXT,
  PRIMARY KEY (evening, what));
CREATE TABLE IF NOT EXISTS listeners (at REAL NOT NULL, count INTEGER NOT NULL);
"""
_ADDED = {"added_at": "REAL", "why": "TEXT"}  # columns of plays that older files do not have

_ROW = """SELECT p.*, (SELECT COUNT(*) FROM likes l WHERE l.play_id = p.id) AS likes,
  EXISTS (SELECT 1 FROM likes l WHERE l.play_id = p.id AND l.guest_id = ?) AS liked FROM plays p """


class History:
    def __init__(self, path: str | Path = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), isolation_level=None)
        self._db.row_factory = sqlite3.Row
        try:
            self._db.executescript(_SCHEMA)
            there = {r["name"] for r in self._db.execute("PRAGMA table_info(plays)")}
            for name, kind in _ADDED.items():
                if name not in there:
                    self._db.execute(f"ALTER TABLE plays ADD COLUMN {name} {kind}")
        except sqlite3.Error:
            self._db.close()
            raise

    @classmethod
    def open(cls, path: str | Path) -> "History":
        """A damaged file is set aside, an unusable one replaced by memory: the party goes on."""
        try:
            return cls(path)
        except (sqlite3.OperationalError, OSError):
            log.exception("history not available, kept in memory only")
            return cls()
        except sqlite3.DatabaseError:
            aside = Path(f"{path}.broken-{int(time.time())}")
            log.exception("history damaged, set aside as %s", aside.name)
            try:
                Path(path).rename(aside)
            except OSError:
                return cls()
            return cls(path)

    def _read(self, sql: str, *args) -> list[sqlite3.Row]:
        try:
            return self._db.execute(sql, args).fetchall()
        except _ERRORS:
            log.exception("history not read")
            return []

    # ---- written while the music plays: a failure is logged, never raised --------
    def _write(self, sql: str, *args) -> None:
        try:
            self._db.execute(sql, args)
        except _ERRORS:
            log.exception("history not saved")

    def start(self, item: QueueItem, at: float, guest_name: str | None) -> None:
        t = item.track
        try:
            if self._db.execute("SELECT 1 FROM plays WHERE id = ?", (item.id,)).fetchone():
                return  # the same track again after a restart
            self._db.execute(
                "INSERT INTO plays (id, evening, uri, title, artist, album, image, source, isrc, duration_ms,"
                " played_at, guest_id, guest_name, playlist, added_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (item.id, self._evening_for(at), t.uri, t.title, t.artist, t.album, t.image, t.source, t.isrc,
                 t.duration_ms, at, item.guest_id, guest_name, item.playlist, item.added_at))
        except _ERRORS:
            log.exception("history not saved")

    def _evening_for(self, at: float) -> int:
        last = self._db.execute(
            # A party left mid-track ends its last track days later: count the track's own length instead.
            "SELECT evening, MIN(COALESCE(ended_at, played_at), played_at + COALESCE(duration_ms, 0) / 1000.0) AS t"
            " FROM plays ORDER BY played_at DESC LIMIT 1").fetchone()
        if last and at - last["t"] <= GAP_S:
            return last["evening"]
        return self._db.execute("INSERT INTO evenings (started_at) VALUES (?)", (at,)).lastrowid

    def finish(self, at: float) -> None:
        """Whatever was playing is over."""
        self._write("UPDATE plays SET ended_at = ? WHERE ended_at IS NULL", at)

    def drop(self, play_id: str, why: str) -> None:
        """why: skipped, unplayable or unheard."""
        self._write("UPDATE plays SET dropped = 1, why = ? WHERE id = ?", why, play_id)

    def listeners(self, count: int, at: float) -> None:
        """How many listen to the radio: a line each time it changes."""
        last = self._read("SELECT count FROM listeners ORDER BY rowid DESC LIMIT 1")
        if count != (last[0]["count"] if last else 0):
            self._write("INSERT INTO listeners VALUES (?, ?)", at, count)

    # ---- likes --------------------------------------------------------------------
    def like(self, guest_id: str, play_id: str, liked: bool, at: float) -> bool:
        """False when the track cannot be liked: never played, or skipped."""
        try:
            play = self._db.execute("SELECT uri, dropped FROM plays WHERE id = ?", (play_id,)).fetchone()
            if play is None or (liked and play["dropped"]):
                return False
            if liked:
                self._db.execute("INSERT OR IGNORE INTO likes VALUES (?, ?, ?)", (guest_id, play_id, at))
            else:  # the song, whichever time it was played
                self._db.execute("DELETE FROM likes WHERE guest_id = ? AND play_id IN"
                                 " (SELECT id FROM plays WHERE uri = ?)", (guest_id, play["uri"]))
            return True
        except _ERRORS:
            log.exception("like not saved")
            return False

    def liked_ids(self, guest_id: str) -> list[str]:
        return [r[0] for r in self._read("SELECT play_id FROM likes WHERE guest_id = ?", guest_id)]

    # ---- views, latest first --------------------------------------------------------
    def current_evening(self) -> int | None:
        """The latest one with something played: a sound check must not hide the last party."""
        rows = self._read("SELECT MAX(evening) FROM plays WHERE dropped = 0 AND ended_at IS NOT NULL")
        return rows[0][0] if rows else None

    def evening(self, evening: int | None) -> dict | None:
        rows = self._read("SELECT * FROM evenings WHERE id = ?", evening)
        return dict(rows[0]) if rows else None

    def evenings(self) -> list[dict]:
        return [dict(r) for r in self._read(
            "SELECT e.id, e.started_at, e.playlist_url, COUNT(p.id) AS count FROM evenings e JOIN plays p"
            " ON p.evening = e.id AND p.dropped = 0 AND p.ended_at IS NOT NULL GROUP BY e.id ORDER BY e.id DESC")]

    def tracks(self, evening: int | None, guest_id: str = "") -> list[dict]:
        rows = self._read(
            _ROW + "WHERE p.evening = ? AND p.dropped = 0 AND p.ended_at IS NOT NULL"
            " ORDER BY p.played_at DESC LIMIT ?", guest_id, evening, MAX_TRACKS)
        return [_row(r) for r in rows]

    def liked_by(self, guest_id: str) -> list[dict]:
        """Every song this guest liked, once each."""
        rows = self._read(
            _ROW + "JOIN likes mine ON mine.play_id = p.id AND mine.guest_id = ?"
            " ORDER BY p.played_at DESC LIMIT ?", guest_id, guest_id, MAX_TRACKS)
        out: dict[str, dict] = {}
        for r in rows:
            out.setdefault(r["uri"], _row(r))
        return list(out.values())

    # ---- statistics: oldest first ----------------------------------------------------
    def played(self, evening: int | None = None) -> list[dict]:
        """Every track of that evening, or of all of them."""
        return [dict(r) for r in self._read(
            "SELECT * FROM plays WHERE dropped = 0 AND ended_at IS NOT NULL AND (? IS NULL OR evening = ?)"
            " ORDER BY played_at", evening, evening)]

    def likes(self, evening: int | None = None) -> list[dict]:
        return [dict(r) for r in self._read(
            "SELECT l.guest_id, l.play_id FROM likes l JOIN plays p ON p.id = l.play_id"
            " WHERE p.dropped = 0 AND (? IS NULL OR p.evening = ?) ORDER BY l.liked_at", evening, evening)]

    # ---- YouTube --------------------------------------------------------------------
    def set_youtube_id(self, uri: str, youtube_id: str) -> None:
        self._write("UPDATE plays SET youtube_id = ? WHERE uri = ?", youtube_id, uri)

    def set_playlist(self, evening: int, url: str, key: str) -> None:
        self._write("UPDATE evenings SET playlist_url = ?, playlist_key = ? WHERE id = ?", url, key, evening)

    # ---- published on a Gerbeur site: one playlist per evening and choice of tracks ----
    def publication(self, evening: int, what: str) -> dict | None:
        rows = self._read("SELECT * FROM publications WHERE evening = ? AND what = ?", evening, what)
        return dict(rows[0]) if rows else None

    def set_publication(self, evening: int, what: str, playlist: str, url: str) -> None:
        self._write("INSERT OR REPLACE INTO publications (evening, what, playlist, url) VALUES (?, ?, ?, ?)",
                    evening, what, playlist, url)

    def set_publication_key(self, evening: int, what: str, key: str) -> None:
        self._write("UPDATE publications SET key = ? WHERE evening = ? AND what = ?", key, evening, what)


def _row(r: sqlite3.Row) -> dict:
    return {**dict(r), "liked": bool(r["liked"])}
