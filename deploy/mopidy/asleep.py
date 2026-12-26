"""Standby: no Mopidy, no downloads, only this until Pauliste wakes the player up.

python3 asleep.py <flag file> <command...>

logwatch.py leaves the flag on POST /sleep, and the entrypoint runs this while the flag is there. POST /wake on
$CONTROL_PORT (6679), reachable from Pauliste only, removes it and runs the command in this process's place.
"""

import os
import signal
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def make(flag: Path, address: tuple[str, int]) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def answer(self, status: int) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            self.answer(200 if self.path == "/asleep" else 404)

        def do_POST(self):
            if self.path != "/wake":
                self.answer(200 if self.path == "/sleep" else 404)
                return
            try:
                flag.unlink(missing_ok=True)
            except OSError as e:
                print(f"asleep: cannot wake up: {e}", file=sys.stderr, flush=True)
                self.answer(500)
                return
            self.answer(200)
            threading.Thread(target=self.server.shutdown, daemon=True).start()

        def log_message(self, *_):
            pass

    return HTTPServer(address, Handler)


def wait(server: HTTPServer) -> None:
    server.serve_forever(poll_interval=1)
    server.server_close()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))  # first process of the container: no default action
    print("asleep: standby, waiting for the host", file=sys.stderr, flush=True)
    wait(make(Path(sys.argv[1]), ("0.0.0.0", int(os.environ.get("CONTROL_PORT") or 6679))))
    print("asleep: waking up", file=sys.stderr, flush=True)
    os.execvp(sys.argv[2], sys.argv[2:])
