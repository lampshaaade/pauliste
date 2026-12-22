"""Mopidy extension: bandcamp:track:<address of a track page>."""

from mopidy import ext


class Extension(ext.Extension):
    dist_name = "Pauliste-Bandcamp"
    ext_name = "bandcamp"
    version = "1.0.0"

    def get_default_config(self):
        return "[bandcamp]\nenabled = true\n"

    def setup(self, registry):
        from .backend import BandcampBackend

        registry.add("backend", BandcampBackend)
