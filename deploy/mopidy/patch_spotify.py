"""Make Mopidy-Spotify log in again by itself: it only tries when Mopidy starts, and a failure
there (its token service down for a minute) left every search empty until a restart.

python3 patch_spotify.py <path to mopidy_spotify/web.py>
"""

import pathlib
import sys

NEEDED = ("class SpotifyOAuthClient", "def login(self)", "self.user_id", "_authorization_failed",
          "import threading", "import time", "logger = ")
HELPER = '''

RELOGIN_EVERY_S = 60
_login_once = SpotifyOAuthClient.login


def _login(self):
    """Log in; if that fails, keep trying in the background (refused credentials: no use)."""
    if _login_once(self):
        return True

    def again():
        while not self._authorization_failed:
            time.sleep(RELOGIN_EVERY_S)
            try:
                if _login_once(self):
                    logger.warning("Spotify reconnected")  # a warning, so that it is printed
                    return
            except Exception as e:
                logger.warning("Spotify login failed: %s", type(e).__name__)

    threading.Thread(target=again, daemon=True).start()
    return False


SpotifyOAuthClient.login = _login
'''


def patch(source: str) -> str:
    missing = [n for n in NEEDED if n not in source]
    if missing:
        raise SystemExit(f"Mopidy-Spotify has changed: patch_spotify.py no longer applies ({missing})")
    return source + HELPER


if __name__ == "__main__":
    path = pathlib.Path(sys.argv[1])
    path.write_text(patch(path.read_text(encoding="utf-8")), encoding="utf-8")
