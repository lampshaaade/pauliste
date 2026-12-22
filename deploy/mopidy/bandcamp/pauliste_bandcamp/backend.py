from __future__ import annotations

import logging
from collections import OrderedDict
from pathlib import Path

import httpx
import pykka
from mopidy import backend
from mopidy.models import Artist, Image, Track

from . import page

log = logging.getLogger(__name__)
KEPT = 200


class BandcampBackend(pykka.ThreadingActor, backend.Backend):
    uri_schemes = ["bandcamp"]

    def __init__(self, config, audio):
        super().__init__()
        self.http = httpx.Client(follow_redirects=True, timeout=8, headers={"User-Agent": "Mozilla/5.0 (pauliste)"})
        # YouTube's cache folder: same size limit (cache_trim.py), same loudness measure (loudness.py).
        self.folder = Path(config["core"]["cache_dir"]) / "youtube"
        self.library = BandcampLibrary(backend=self)
        self.playback = BandcampPlayback(audio=audio, backend=self)

    def on_stop(self):
        self.http.close()


class BandcampLibrary(backend.LibraryProvider):
    def __init__(self, backend):
        super().__init__(backend)
        self._known: OrderedDict[str, dict] = OrderedDict()

    def _info(self, uri: str) -> dict | None:
        if uri not in self._known:
            try:
                self._known[uri] = page.read(self.backend.http, uri)
            except (page.PageError, httpx.HTTPError, httpx.InvalidURL) as e:
                log.warning("Bandcamp: %s: %s", uri, e)
                return None
            while len(self._known) > KEPT:
                self._known.popitem(last=False)
        return self._known[uri]

    def lookup_many(self, uris):
        return {uri: self.lookup(uri) for uri in uris}

    def lookup(self, uri):
        info = self._info(uri)
        if info is None:
            return []
        artists = frozenset({Artist(name=info["artist"])}) if info["artist"] else frozenset()
        return [Track(uri=uri, name=info["title"], artists=artists, length=info["duration_ms"], bitrate=128)]

    def get_images(self, uris):
        found = {uri: self._info(uri) for uri in uris}
        return {uri: [Image(uri=i["image"])] for uri, i in found.items() if i and i["image"]}


class BandcampPlayback(backend.PlaybackProvider):
    def translate_uri(self, uri):
        try:
            return page.download(self.backend.http, uri, self.backend.folder).as_uri()
        except (page.PageError, httpx.HTTPError, httpx.InvalidURL, OSError) as e:
            log.error("Bandcamp: cannot play %s: %s", uri, e)
            return None
