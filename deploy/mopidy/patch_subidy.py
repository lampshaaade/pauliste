"""Fix Mopidy-Subidy 1.1.0 for Mopidy 4: a song without a year got the date "None", which
Mopidy refuses, and one such song made a whole Subsonic search fail. Keeps 4-digit years only.
A server away at startup no longer ends the program: the other sources play on, and it is used once back.

python3 patch_subidy.py <path to mopidy_subidy/subsonic_api.py>
"""

import pathlib
import sys

OLD = 'date=str(song.get("year")) or "none",'
NEW = 'date=_year(song.get("year")),'
EXIT = "            exit()\n"
STAY = "            pass  # each request tries again\n"
HELPER = '''

def _year(value):
    """A 4-digit year, or None: Mopidy 4 refuses anything else as a date."""
    text = str(value or "").strip()
    return text if len(text) == 4 and text.isdigit() and text != "0000" else None
'''


def patch(source: str) -> str:
    if source.count(OLD) != 1 or source.count(EXIT) != 1:
        raise SystemExit("Subidy has changed: patch_subidy.py no longer applies")
    return source.replace(OLD, NEW).replace(EXIT, STAY) + HELPER


if __name__ == "__main__":
    path = pathlib.Path(sys.argv[1])
    path.write_text(patch(path.read_text(encoding="utf-8")), encoding="utf-8")
