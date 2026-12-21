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
    sub_url = os.environ.get("SUBSONIC_URL")
    creds = SubsonicCreds(sub_url, os.environ["SUBSONIC_USER"], os.environ["SUBSONIC_PASSWORD"]) if sub_url else None
    async with httpx.AsyncClient() as http:
        r = Resolver(MopidyClient(os.environ.get("MOPIDY_URL", "http://localhost:6680"), http), http, creds)
        for url in urls:
            ref = parse_link(url, subsonic_url=sub_url)
            try:
                print(url, "->", await r.resolve(ref) if ref else "pas de lien")
            except ResolveError as e:
                print(url, "-> ERREUR", e.code, e)


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
