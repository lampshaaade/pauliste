"""Make mopidy_navidrome out of Mopidy-Subidy (already patched): the same backend under the name
"navidrome", so that Mopidy can use a second server beside the Subsonic one. Run while building the image.

python3 fork_subidy.py <path to mopidy_subidy> <path to write mopidy_navidrome to>
"""

import pathlib
import sys

# What gives Subidy its name in Mopidy. One missing: Subidy has changed, the copy would clash with it.
MARKERS = {
    "__init__.py": 'ext_name = "subidy"',
    "backend.py": 'config["subidy"]',
    "uri.py": 'PREFIX = "subidy"',
    "ext.conf": "[subidy]",
}
SCHEME = 'uri_schemes = ["subidy"]'


def fork(source: pathlib.Path, target: pathlib.Path) -> None:
    files = {f.name: f.read_text(encoding="utf-8") for f in sorted(source.iterdir()) if f.suffix in (".py", ".conf")}
    missing = [name for name, marker in MARKERS.items() if marker not in files.get(name, "")]
    if missing or SCHEME not in files["backend.py"]:
        raise SystemExit("Subidy has changed: fork_subidy.py no longer applies")
    target.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        text = text.replace("mopidy_subidy", "mopidy_navidrome").replace('"subidy"', '"navidrome"')
        text = text.replace("[subidy]", "[navidrome]").replace('name="Subsonic"', 'name="Navidrome"')
        (target / name).write_text(text, encoding="utf-8")


if __name__ == "__main__":
    fork(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]))
