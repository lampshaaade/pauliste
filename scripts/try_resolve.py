"""Live check: resolve share links against a real Mopidy.

Usage: MOPIDY_URL=http://localhost:6680 uv run python scripts/try_resolve.py <url> [<url>...]
"""

import asyncio
import os
import sys

import httpx

from pauliste.links import parse_link
from pauliste.mopidy import MopidyClient
from pauliste.resolve import ResolveError, Resolver, SubsonicCreds


async def main(urls: list[str]) -> None:
    subsonic, navidrome = (
        SubsonicCreds(os.environ[f"{n}_URL"], os.environ[f"{n}_USER"], os.environ[f"{n}_PASSWORD"]) if os.environ.get(f"{n}_URL") else None
        for n in ("SUBSONIC", "NAVIDROME"))
    async with httpx.AsyncClient() as http:
        r = Resolver(MopidyClient(os.environ.get("MOPIDY_URL", "http://localhost:6680"), http), http, subsonic, navidrome)
        for url in urls:
            ref = parse_link(url, subsonic_url=subsonic and subsonic.url, navidrome_url=navidrome and navidrome.url)
            try:
                print(url, "->", await r.resolve(ref) if ref else "pas de lien")
            except ResolveError as e:
                print(url, "-> ERREUR", e.code, e)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
