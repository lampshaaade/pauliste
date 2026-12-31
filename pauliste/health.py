"""What the host should know about the sources: a library (Subsonic, Navidrome) down or refusing the login, YouTube
cookies expired. Checked once a minute; shown on /host while it lasts."""

import asyncio
import json
import logging
import time
from pathlib import Path

import httpx

from .i18n import tr
from .resolve import SubsonicCreds, subsonic_params

log = logging.getLogger(__name__)

CHECK_EVERY_S = 60
TEXTS = {  # translated when shown
    "subsonic_down": "La bibliothèque (gonic) ne répond pas : recherches et playlists de secours gonic indisponibles",
    "subsonic_login": "La bibliothèque (gonic) refuse l'identifiant : vérifie SUBSONIC_USER et SUBSONIC_PASSWORD",
    "navidrome_down": "Navidrome ne répond pas : ses recherches et ses playlists de secours sont indisponibles",
    "navidrome_login": "Navidrome refuse l'identifiant : vérifie NAVIDROME_USER et NAVIDROME_PASSWORD",
    "spotify_offline": "Spotify est déconnecté : ses recherches et playlists sont vides. Nouvel essai chaque minute ; si ça dure, vérifie les identifiants Spotify",
    "youtube_cookies": "Les cookies YouTube ont expiré : exporte-les à nouveau, ou retire le fichier pour lire sans compte",
}


class Health:
    def __init__(self, http: httpx.AsyncClient, subsonic: SubsonicCreds | None, status_dir: Path | str | None,
                 clock=time.time, navidrome: SubsonicCreds | None = None):
        self.http, self.clock = http, clock
        self.servers = {k: v for k, v in (("subsonic", subsonic), ("navidrome", navidrome)) if v}
        self.status_dir = Path(status_dir) if status_dir else None
        self._problems: dict[str, float] = {}  # id -> since

    def warnings(self) -> list[dict]:
        return [{"id": k, "text": tr(TEXTS[k]), "since": since} for k, since in sorted(self._problems.items(), key=lambda kv: kv[1])]

    async def check(self) -> None:
        found: dict[str, float] = {}
        for problem in await asyncio.gather(*(self._library(k, v) for k, v in self.servers.items())):
            if problem:
                found[problem] = self._problems.get(problem, self.clock())
        for key, since in self._deck_problems().items():
            found[key] = min(since, found.get(key, since))
        for key in found.keys() - self._problems.keys():
            log.warning("health: %s", TEXTS[key])
        self._problems = found

    async def _library(self, name: str, server: SubsonicCreds) -> str | None:
        try:
            r = await self.http.get(server.url.rstrip("/") + "/rest/ping", params=subsonic_params(server), timeout=10)
            body = r.json()["subsonic-response"]
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return f"{name}_down"
        if body.get("status") == "ok":
            return None
        code = (body.get("error") or {}).get("code")
        return f"{name}_login" if code in (40, 41, 44) else f"{name}_down"

    def _deck_problems(self) -> dict[str, float]:
        found: dict[str, float] = {}
        if not self.status_dir or not self.status_dir.is_dir():
            return found
        for f in self.status_dir.glob("*.json"):
            try:
                problems = json.loads(f.read_text()).get("problems") or {}
            except (OSError, ValueError, AttributeError):
                continue
            for key, since in problems.items():
                if key in TEXTS and isinstance(since, (int, float)):
                    found[key] = min(since, found.get(key, since))
        return found

    async def run(self) -> None:
        while True:
            try:
                await self.check()
            except Exception:  # a check must never stop the party
                log.warning("health check failed", exc_info=True)
            await asyncio.sleep(CHECK_EVERY_S)
