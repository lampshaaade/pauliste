"""The visualizer's scenes: a private folder of films, and one page leading the other screens.

The folder (SCENES_DIR) holds plans.json, the list of the films with their shots, and films/<id>.mp4.
Every screen plays its own files: the server only relays what the leading page orders, and keeps nothing."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

FILM_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
WAITING = 50  # orders kept for a slow screen; older ones are of no use


class Scenes:
    def __init__(self, folder: Path | str | None):
        self.folder = Path(folder) if folder else None
        self._read: tuple[float, list[dict]] = (0.0, [])  # when the list was written, the list

    def plans(self) -> list[dict]:
        """The films whose file is there; read again when the list changes."""
        if self.folder is None:
            return []
        f = self.folder / "plans.json"
        try:
            written = f.stat().st_mtime
            if written != self._read[0]:
                self._read = (written, [p for p in json.loads(f.read_text("utf-8")) if isinstance(p, dict)])
        except (OSError, ValueError, TypeError) as e:
            log.warning("scenes: unreadable list (%s)", type(e).__name__)
            return []
        out = []
        for plan in self._read[1]:
            film = self.file(str(plan.get("id", "")))
            if film:
                out.append({**plan, "size": film.stat().st_size})
        return out

    def file(self, film_id: str) -> Path | None:
        if self.folder is None or not FILM_ID.match(film_id):
            return None
        f = self.folder / "films" / f"{film_id}.mp4"
        return f if f.is_file() else None

    @property
    def there(self) -> bool:
        return self.folder is not None and (self.folder / "plans.json").is_file()


class Screen:
    def __init__(self, lead: bool, sound: bool):
        self.lead, self.sound = lead, sound  # may lead the others; plays the sound
        self.showing = False  # a copy with the visualizer on
        self.out: asyncio.Queue[dict] = asyncio.Queue(WAITING)

    def send(self, message: dict) -> None:
        if self.out.full():
            self.out.get_nowait()
        self.out.put_nowait(message)


class Screens:
    """One screen leads: the one playing the sound, else the first one that may."""

    def __init__(self) -> None:
        self._all: list[Screen] = []
        self.leader: Screen | None = None
        self.last: dict[str, dict] = {}  # by kind, for a screen that arrives in the middle of a shot
        self.watching = 0  # the copies showing the visualizer

    def join(self, lead: bool, sound: bool) -> Screen:
        screen = Screen(lead, sound)
        self._all.append(screen)
        self._choose()
        if screen is not self.leader:
            screen.send({"type": "lead", "you": False})
            for message in self.last.values():
                screen.send(message)
        if self.watching:
            screen.send({"type": "watching", "n": self.watching})
        return screen

    def change(self, screen: Screen, lead: bool, sound: bool, showing: bool = False) -> None:
        screen.lead, screen.sound, screen.showing = lead, sound, showing
        self._choose()
        self._count()

    def leave(self, screen: Screen) -> None:
        if screen in self._all:
            self._all.remove(screen)
        self._choose()
        self._count()

    def _count(self) -> None:
        n = sum(s.showing for s in self._all)
        if n != self.watching:
            self.watching = n
            for s in self._all:
                s.send({"type": "watching", "n": n})

    def _choose(self) -> None:
        able = [s for s in self._all if s.lead]
        with_sound = [s for s in able if s.sound]
        best = next(iter(with_sound or able), None)
        if self.leader in with_sound or (not with_sound and self.leader in able):
            best = self.leader  # no change without a reason
        if best is self.leader:
            return
        before, self.leader = self.leader, best
        self.last = {}
        if before in self._all:
            before.send({"type": "lead", "you": False})
        if best:
            best.send({"type": "lead", "you": True})

    def ask(self, screen: Screen, message: dict) -> None:
        if self.leader and self.leader is not screen:
            self.leader.send({**message, "type": "ask"})

    def cue(self, screen: Screen, order: dict, kind: str = "cue") -> bool:
        if screen is not self.leader:
            return False
        self.last[kind] = {**order, "type": kind}
        for other in self._all:
            if other is not screen:
                other.send(self.last[kind])
        return True
