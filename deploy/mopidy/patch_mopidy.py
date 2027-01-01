"""Fix Mopidy 4: a track stopped right as it ends could freeze Mopidy for good. The stop waits for the sound to end,
while the sound, about to finish, waits for Mopidy to choose what comes next. That second wait now has a limit.

python3 patch_mopidy.py <path to mopidy/core/_playback.py>
"""

import pathlib
import re
import sys

CALL = re.compile(r"""( +)self\.core\.actor_ref\.ask\(
( +ProxyCall\(
 +attr_path=\("playback", "_on_about_to_finish"\),
 +args=\(\),
 +kwargs=\{\},
 +\),
)\1\)
""")
WAIT_S = 4  # less than the 10 s Pauliste gives to a call


def _limited(m: re.Match) -> str:
    pad = m[1]
    inner = "".join("    " + line for line in m[2].splitlines(keepends=True))
    return (f"{pad}import pykka\n\n{pad}try:\n{pad}    self.core.actor_ref.ask(\n{inner}{pad}        timeout={WAIT_S},\n{pad}    )\n"
            f"{pad}except pykka.Timeout:\n{pad}    logger.warning(\"end of a track: no answer from the core, going on\")\n")


def patch(source: str) -> str:
    out, n = CALL.subn(_limited, source)
    if n != 1:
        raise SystemExit("Mopidy has changed: patch_mopidy.py no longer applies")
    return out


if __name__ == "__main__":
    path = pathlib.Path(sys.argv[1])
    path.write_text(patch(path.read_text(encoding="utf-8")), encoding="utf-8")
