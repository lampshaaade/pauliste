"""Standby: a page and a button instead of the whole app, until the host turns it back on.

python -m pauliste.asleep <command...>

The image starts through this. Without the flag that /api/host/sleep leaves in the data folder, the command
(uvicorn) runs at once in this process's place. Only the standard library here: it is what keeps standby small.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import signal
import sys
import threading
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import i18n
from .config import Settings
from .ratelimit import RateLimiter

PAGE = Path(__file__).parent / "static" / "asleep.html"
YEAR = 365 * 24 * 3600
BODY_MAX = 4096


def flag_of(data_dir: str) -> Path:
    return Path(data_dir) / "asleep"


def sign(secret: str, value: str) -> str:
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def same(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8", "replace"), b.encode())


def make(settings: Settings, address: tuple[str, int]) -> ThreadingHTTPServer:
    i18n.set_lang(settings.ui_lang)
    flag = flag_of(settings.data_dir)
    host_cookie = sign(settings.cookie_secret, "host:" + settings.host_pin)  # the app's own
    radio_host = urlsplit(settings.radio_url).hostname if settings.radio_url else None
    tries = RateLimiter(5, 60)
    try:
        since = str(int(flag.read_text()))
    except (OSError, ValueError):
        since = ""
    guest_page = i18n.translate_html(PAGE.read_text(encoding="utf-8")).replace('data-since=""', f'data-since="{since}"')
    host_page = guest_page.replace('<section id="host" hidden>', '<section id="host">')

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def answer(self, status: int, body: str, kind: str = "application/json", cookie: str = "") -> None:
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/healthz":
                self.answer(200, "asleep", "text/plain")
            elif path.startswith(("/api/", "/static/")):
                self.answer(503, '{"error": "asleep"}')
            else:
                at_radio = radio_host is not None and self.headers.get("Host", "").split(":")[0] == radio_host
                self.answer(503, host_page if path == "/host" and not at_radio else guest_page, "text/html")

        do_HEAD = do_GET

        def do_POST(self):
            if urlsplit(self.path).path != "/api/host/wake":
                self.answer(503, '{"error": "asleep"}')
                return
            cookie = ""
            if not self.known():
                if not tries.hit(self.client()):
                    self.answer(429, '{"error": "slow_down"}')
                    return
                if not same(self.pin(), settings.host_pin):
                    self.answer(401, '{"error": "bad_pin"}')
                    return
                cookie = f"host={host_cookie}; HttpOnly; Max-Age={YEAR}; Path=/; SameSite=lax" + \
                         ("; Secure" if settings.secure_cookies else "")
            try:
                flag.unlink(missing_ok=True)
            except OSError as e:
                print(f"asleep: cannot wake up: {e}", file=sys.stderr, flush=True)
                self.answer(500, '{"error": "flag"}')
                return
            self.answer(200, '{"ok": true}', cookie=cookie)
            threading.Thread(target=self.server.shutdown, daemon=True).start()

        def known(self) -> bool:
            try:
                found = SimpleCookie(self.headers.get("Cookie", "")).get("host")
            except CookieError:
                return False
            return found is not None and same(found.value, host_cookie)

        def client(self) -> str:
            """The reverse proxy appends the real address last, as in app.client_ip."""
            return self.headers.get("X-Forwarded-For", "").split(",")[-1].strip() or self.client_address[0]

        def pin(self) -> str:
            try:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if 0 < size <= BODY_MAX else {}
            except (ValueError, RecursionError, OSError):
                return ""
            return str(body.get("pin", "")) if isinstance(body, dict) else ""

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(address, Handler)
    server.daemon_threads = True
    return server


def wait(server: ThreadingHTTPServer) -> None:
    server.serve_forever(poll_interval=1)
    server.server_close()


def main(cmd: list[str]) -> None:
    settings = Settings.from_env()
    if flag_of(settings.data_dir).exists():
        signal.signal(signal.SIGTERM, lambda *_: os._exit(0))  # first process of the container: no default action
        print("asleep: standby, waiting for the host", file=sys.stderr, flush=True)
        wait(make(settings, ("0.0.0.0", 8000)))
        print("asleep: waking up", file=sys.stderr, flush=True)
    os.execv(cmd[0], cmd)


if __name__ == "__main__":
    main(sys.argv[1:])
