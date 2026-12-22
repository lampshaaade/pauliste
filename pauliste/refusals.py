"""Why YouTube refused a track, as read by the Mopidy log watch (deploy/mopidy/logwatch.py).

Each deck's status file holds {"refused": {video id: [reason, when]}}. For the reasons of
FINAL, waiting or trying again is useless: the player skips the track at once.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .models import Track

FINAL = frozenset({"age", "private", "region", "members", "removed", "unavailable", "live"})
REASONS = {  # translated when shown
    "age": "limite d'âge",
    "private": "vidéo privée",
    "region": "vidéo bloquée dans ce pays",
    "members": "vidéo réservée aux membres de la chaîne",
    "removed": "vidéo supprimée",
    "unavailable": "vidéo indisponible",
    "live": "vidéo en direct",
    "blocked": "YouTube bloque le serveur pour l'instant",
}
_VIDEO = re.compile(r"^(?:youtube|yt):video:([A-Za-z0-9_-]{11})$")


class Refusals:
    def __init__(self, folder: Path | str | None):
        self.folder = Path(folder) if folder else None

    def reason(self, track: Track, since: float) -> str | None:
        """The latest reason given for this track since then (epoch seconds)."""
        m = _VIDEO.match(track.uri)
        if self.folder is None or not m:
            return None
        found = []
        for f in self.folder.glob("*.json"):
            try:
                why, at = json.loads(f.read_text(encoding="utf-8"))["refused"][m.group(1)]
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if why in REASONS and isinstance(at, (int, float)) and at >= since:
                found.append((at, why))
        return max(found)[1] if found else None
