"""HTTP layer: guest API, share endpoint, host API, SSE, party-code gate."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import io
import itertools
import json
import logging
import math
import os
import re
import secrets
import signal
import threading
import time
from pathlib import Path
from typing import AsyncIterator, Awaitable, Callable
from urllib.parse import quote, unquote, urlencode, urlsplit

import anyio
import httpx
import segno
from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from fastapi.staticfiles import StaticFiles

from . import asleep, i18n
from .art import ArtFinder, art_url
from .exports import YouTubeMatcher, ids_key, known_ids, link_of, local_time, playlist_links, to_csv, to_text
from .gerbeur import Gerbeur, GerbeurError
from .genres import Genres
from .gerbeur_publish import CHOICES, GerbeurAccount, Publisher, choose
from .health import Health
from .clips import Clips
from .audio import AudioHub, Listener
from .config import Settings
from .i18n import tr
from .links import parse_playlist
from .models import Track
from .mopidy import MopidyError
from .party import Party
from .player import Player
from .radio import BURST_S, HEADERS, Radio, RadioResponse
from .ratelimit import RateLimiter
from .refusals import Refusals
from .resolve import SEARCH_SOURCES
from .scenes import Scenes, Screens
from .spectrum import Analyzer, pcm_client, spectrum_events
from .stats import compute
from .youtube_account import AccountError, YouTubeAccount

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
YEAR = 365 * 24 * 3600
PUBLIC_PATHS = ("/healthz", "/i18n.js", "/manifest.webmanifest", "/host.webmanifest", "/sw.js", "/host", "/stats",
                "/radio.mp3", "/radio.m3u", "/pauliste.m3u")  # the radio checks its own key: players have no cookie
PUBLIC_PREFIXES = ("/static/", "/api/host/", "/api/player/")
# Still open to the guests once the party is closed: that is when they take the list home.
AFTER_PATHS = ("/historique", "/api/history", "/api/like", "/api/playlist", "/api/art")
AFTER_PREFIXES = ("/api/export/",)
# What the radio page needs: its cookie opens nothing else.
RADIO_PATHS = ("/radio", "/api/radio", "/api/events", "/api/spectrum", "/api/art")
# At the radio's own address, nothing but the radio exists.
RADIO_HOST_PUBLIC = ("/healthz", "/i18n.js", "/radio.mp3", "/radio.m3u", "/pauliste.m3u")
PRESENCE_S = 1.0
LISTENERS_S = 30.0
HOST_EVERY_S, HOST_GAP_S = 4.0, 0.1
VOLUME_S = 0.5  # the host page does not wait longer for a player to tell its volume
SAVE_DELAY_S = 1.0  # party snapshots: one write per second at most


def readable(value):
    """JSON may hold halves of characters ("\\ud800") that nothing can write afterwards: neither the save nor a page."""
    if isinstance(value, str):
        return value.encode("utf-8", "ignore").decode()
    if isinstance(value, list):
        return [readable(v) for v in value]
    if isinstance(value, dict):
        return {readable(k): readable(v) for k, v in value.items()}
    return value


class ReadableRequest(Request):
    async def json(self):
        return readable(await super().json())


class ReadableRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request: Request) -> Response:
            resp = await handler(ReadableRequest(request.scope, request.receive))
            if request.method == "POST" and resp.status_code == 200 and request.query_params.get("state") \
                    and request.url.path.startswith("/api/host/") and "set-cookie" not in resp.headers:
                # The host's page has just acted: what it must show comes with the answer, not one round trip later.
                resp = JSONResponse({**json.loads(resp.body), "state": await request.app.state.host_view()})
            return resp
        return handle


NO_CODE_HTML = """<!doctype html><html lang="fr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Pauliste</title>
<body style="font-family:system-ui;text-align:center;padding:3em 1em;background:#141415;color:#fff">
<h1>🎶 Pauliste</h1><p>Scanne le QR code de la soirée pour entrer, ou tape son code.</p>
<form action="/" style="display:grid;gap:.8em;max-width:18em;margin:1.5em auto">
<input name="code" required autocomplete="off" autocapitalize="none" spellcheck="false" aria-label="Code de la soirée" placeholder="Code de la soirée"
 style="font:inherit;padding:.8em;border-radius:.6em;border:1px solid #444;background:#0f0f10;color:#fff;text-align:center">
<button style="font:inherit;font-weight:600;padding:.8em;border:0;border-radius:.6em;background:#fff;color:#141415">Entrer</button>
</form><p role="alert"></p></body></html>"""

NO_RADIO_HTML = """<!doctype html><html lang="fr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Pauliste</title>
<body style="font-family:system-ui;text-align:center;padding:3em 1em;background:#141415;color:#fff">
<h1>📻 Pauliste</h1><p>Ouvre une première fois la radio avec le lien d'invitation de l'hôte.</p></body></html>"""

CLOSED_HTML = """<!doctype html><html lang="fr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Pauliste</title>
<body style="font-family:system-ui;text-align:center;padding:3em 1em;background:#141415;color:#fff">
<h1>🌙 Pauliste</h1><p>La soirée est terminée, merci d'être venu·e !</p>
<p><a href="/historique" style="color:#fff">Revoir les titres joués et tes likes</a></p></body></html>"""


def client_ip(request) -> str:
    """Traefik appends the real client address last in X-Forwarded-For."""
    xff = request.headers.get("x-forwarded-for")
    if xff:
        return xff.split(",")[-1].strip()
    return request.client.host if request.client else "?"


async def sse_events(
    party: Party, is_disconnected: Callable[[], Awaitable[bool]], ping_s: float = 15
) -> AsyncIterator[str]:
    q = party.subscribe()
    try:
        yield f"data: {json.dumps(party.public_state(), ensure_ascii=False)}\n\n"
        while not await is_disconnected():
            try:
                state = await asyncio.wait_for(q.get(), ping_s)
            except asyncio.TimeoutError:
                yield ": ping\n\n"
                continue
            yield f"data: {state}\n\n"  # serialized once by the party for every page
    finally:
        party.unsubscribe(q)


async def host_events(
    view: Callable[[], Awaitable[dict]], party: Party, is_disconnected: Callable[[], Awaitable[bool]],
    every_s: float = HOST_EVERY_S, gap_s: float = HOST_GAP_S,
) -> AsyncIterator[str]:
    """The host page's state at each change, and now and then for what changes by itself (tokens, laptop)."""
    changed = party.watch()
    try:
        while not await is_disconnected():
            changed.clear()
            yield f"data: {json.dumps(await view(), ensure_ascii=False, separators=(',', ':'))}\n\n"
            await asyncio.sleep(gap_s)  # changes come in bursts
            try:
                await asyncio.wait_for(changed.wait(), every_s)
            except asyncio.TimeoutError:
                pass
    finally:
        party.unwatch(changed)


def parse_stats(text: str) -> tuple[float, int] | None:
    """(buffer_s, underruns) sent by the laptop, or None if malformed."""
    try:
        d = json.loads(text)
        buffer_s, underruns = d["buffer_s"], d["underruns"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    if type(buffer_s) not in (int, float) or type(underruns) is not int:
        return None
    try:
        buffer_s = float(buffer_s)
    except OverflowError:
        return None
    return (buffer_s, underruns) if math.isfinite(buffer_s) else None


async def send_audio(sock: WebSocket, listener: Listener) -> None:
    while True:
        item = await listener.get()
        if isinstance(item, bytes):
            await sock.send_bytes(item)
        elif item["type"] == "replaced":
            await sock.close(4410)
            return
        else:
            await sock.send_json(item)


async def receive_stats(sock: WebSocket, hub: AudioHub, listener: Listener) -> None:
    while True:
        message = await sock.receive()
        if message["type"] == "websocket.disconnect":
            return
        stats = parse_stats(message.get("text") or "")
        if stats:
            hub.report(listener, *stats)


async def watch_presence(listening: Callable[[], bool], party: Party) -> None:
    while True:
        party.set_player_connected(listening())
        await asyncio.sleep(PRESENCE_S)


async def watch_listeners(radio: Radio, party: Party) -> None:
    while True:
        party.history.listeners(radio.count, party.clock())
        await asyncio.sleep(LISTENERS_S)


ORDER_MAX = 4096  # characters in a message between screens
PLAYER_CONTROL_PORT = 6679  # deploy/mopidy/logwatch.py
WAKE_TRIES, WAKE_RETRY_S = 60, 2.0
LEAVE_S = 4  # pages keep connections open: the server would wait for them for ever


def leave_process() -> None:
    """End this process: Docker starts the container again."""
    log.warning("restart asked by the host")
    late = threading.Timer(LEAVE_S, os._exit, [1])
    late.daemon = True
    late.start()
    os.kill(os.getpid(), signal.SIGTERM)


async def ask_player(http: httpx.AsyncClient, mopidy_url: str, method: str, what: str) -> int | None:
    """The status answered on the player's control port, None without an answer."""
    try:
        r = await http.request(method, f"http://{urlsplit(mopidy_url).hostname}:{PLAYER_CONTROL_PORT}/{what}", timeout=5)
        return r.status_code
    except httpx.HTTPError:
        return None


async def wake_players(http: httpx.AsyncClient, urls: list[str]) -> None:
    """At each start: a player left asleep comes back, the others do nothing."""
    async def wake(url: str) -> None:
        for _ in range(WAKE_TRIES):
            if await ask_player(http, url, "POST", "wake") is not None:
                return
            await asyncio.sleep(WAKE_RETRY_S)

    await asyncio.gather(*map(wake, urls))


async def restart_player(http: httpx.AsyncClient, mopidy_url: str) -> bool:
    return await ask_player(http, mopidy_url, "POST", "restart") == 200


def create_app(
    settings: Settings,
    party: Party,
    player: Player,
    *,
    start_player: bool = True,
    analyzer: Analyzer | None = None,
    hub: AudioHub | None = None,
    mixer=None,
    radio: Radio | None = None,
    leave: Callable[[], None] = leave_process,
) -> FastAPI:
    analyzer = analyzer or Analyzer()
    i18n.set_lang(settings.ui_lang)

    def sign(value: str) -> str:
        return asleep.sign(settings.cookie_secret, value)

    party_cookie = sign("party:" + settings.party_code)
    host_cookie = sign("host:" + settings.host_pin)
    player_cookie = sign("player:" + settings.host_pin)  # sound only, never the host controls
    radio_key = sign("radio:" + settings.party_code)[:32]  # listening only; a new party code cancels old links
    radio_host = urlsplit(settings.radio_url).hostname if settings.radio_url else None
    player_urls = [u for u in (settings.mopidy_url, settings.mopidy_url_b) if u]
    login_limit = RateLimiter(5, 60)
    wrong_pins = RateLimiter(20, 600)  # from everywhere together; beyond, each address gets fewer tries, but nobody is locked out
    slow_login = RateLimiter(1, 60)
    code_limit = RateLimiter(10, 60)  # wrong party codes

    def may_listen(value: str) -> bool:
        return settings.radio_open or hmac.compare_digest(value.encode(), radio_key.encode())

    add_limit = RateLimiter(10, 60)
    search_limit = RateLimiter(30, 60)

    health = Health(party.resolver.http, party.resolver.subsonic, settings.status_dir, navidrome=party.resolver.navidrome)

    scenes, screens = Scenes(settings.scenes_dir), Screens()
    party.scenes = scenes.there
    clips = Clips(party, party.resolver.http, settings.mopidy_url, Path(settings.status_dir) / "clips")

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks = []
        if start_player:
            app.state.playing = asyncio.create_task(player.run())
            app.state.waker = asyncio.create_task(wake_players(party.resolver.http, player_urls))
            tasks.append(asyncio.create_task(health.run()))
            tasks.append(asyncio.create_task(clips.run()))
            if settings.spectrum_source and mixer is None:  # with two decks the mix feeds the spectrum
                tasks.append(asyncio.create_task(pcm_client(*settings.spectrum_source, analyzer)))
            if hub:
                tasks.append(asyncio.create_task(watch_presence(someone_listening(hub, radio), party)))
                if radio:
                    tasks.append(asyncio.create_task(radio.run()))
                    tasks.append(asyncio.create_task(watch_listeners(radio, party)))
                if mixer is not None:
                    sources = [settings.audio_source, settings.audio_source_b]
                    tasks.append(asyncio.create_task(mixer.run(sources if all(sources) else [])))
                    tasks.append(asyncio.create_task(hub.pad_loop()))
                elif settings.audio_source:
                    tasks.append(asyncio.create_task(hub.run(*settings.audio_source)))
                else:  # sound fed from elsewhere (the demo): silences still padded
                    tasks.append(asyncio.create_task(hub.pad_loop()))
        yield
        for task in (*tasks, app.state.playing, app.state.waker):
            if task:
                task.cancel()
        if publisher and publisher.task:
            publisher.task.cancel()  # run again, it goes on from there
        party.flush()  # the last grouped changes

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.router.route_class = ReadableRoute
    app.state.health = health
    app.state.player = player
    app.state.playing = app.state.waker = None  # tasks that standby stops
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def set_cookie(resp: Response, key: str, value: str, max_age: int = YEAR) -> None:
        resp.set_cookie(key, value, max_age=max_age, httponly=True, secure=settings.secure_cookies, samesite="lax")

    def is_api(path: str) -> bool:
        return path.startswith("/api/")

    @app.middleware("http")
    async def gate(request: Request, call_next):
        resp = await guard(request, call_next)
        # Without this, browsers guess: an old page after the party closed, or an old script after an update.
        if not is_api(request.url.path):
            resp.headers.setdefault("Cache-Control", "no-cache")
        return resp

    def no_code(problem: str = "", status: int = 403) -> Response:
        page = i18n.translate_html(NO_CODE_HTML).replace('<p role="alert">', f'<p role="alert">{problem}')
        return HTMLResponse(page, status_code=status)

    async def guard(request: Request, call_next):
        path = request.url.path
        params = dict(request.query_params)
        at_radio = radio_host is not None and request.url.hostname == radio_host
        if at_radio:
            if path == "/":
                path = request.scope["path"] = "/radio"
            if path in RADIO_HOST_PUBLIC or path.startswith("/static/"):
                return await call_next(request)
            if path not in RADIO_PATHS:
                return Response(status_code=404)
        if path == "/radio" and "key" in params and may_listen(params["key"]):  # the invitation: remembered
            params.pop("key")
            target = ("/" if at_radio else "/radio") + ("?" + urlencode(params) if params else "")
            resp = RedirectResponse(target, status_code=303)
            set_cookie(resp, "radio", radio_key)
            return resp
        if path in RADIO_PATHS and may_listen(request.cookies.get("radio", "")):
            return await call_next(request)
        if at_radio:
            if is_api(path):
                return JSONResponse({"error": "no_radio"}, status_code=403)
            return HTMLResponse(i18n.translate_html(NO_RADIO_HTML), status_code=403)
        if path == "/radio" and request.cookies.get("party") == party_cookie:  # a guest needs no invitation
            resp = await call_next(request)
            set_cookie(resp, "radio", radio_key)
            return resp
        if path == "/radio":
            return HTMLResponse(i18n.translate_html(NO_RADIO_HTML), status_code=403)
        code = params.get("code", "").strip()
        newcomer = request.cookies.get("party") != party_cookie
        if code and newcomer and not code_limit.allowed(client_ip(request)):
            return no_code(tr("Trop d'essais, attends une minute."), 429)
        if code == settings.party_code:
            params.pop("code")
            target = path + ("?" + urlencode(params) if params else "")
            resp = RedirectResponse(target, status_code=303)
            set_cookie(resp, "party", party_cookie)
            return resp
        k = params.get("k")
        if k and party.guest(k) is not None:
            # Home-screen app (own cookie jar on iPhone): log back in as this guest.
            params.pop("k")
            target = path + ("?" + urlencode(params) if params else "")
            resp = RedirectResponse(target, status_code=303)
            set_cookie(resp, "device", k)
            set_cookie(resp, "party", party_cookie)
            return resp
        if path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIXES):
            return await call_next(request)
        if request.cookies.get("party") != party_cookie:
            if is_api(path):
                return JSONResponse({"error": "no_party"}, status_code=403)
            if code:
                code_limit.hit(client_ip(request))
                return no_code(tr("Ce n'est pas le bon code."))
            return no_code()
        if party.closed and path not in AFTER_PATHS and not path.startswith(AFTER_PREFIXES):
            if is_api(path):
                return JSONResponse({"error": "closed"}, status_code=403)
            return HTMLResponse(i18n.translate_html(CLOSED_HTML), status_code=403)
        return await call_next(request)

    def device_of(request: Request) -> str | None:
        return request.cookies.get("device")

    def guest_view(device: str | None) -> dict:
        g = party.guest(device) if device else None
        if g is None:
            return {"guest": None, "balance": 0, "seconds_to_next": None}
        return {
            "k": device,  # the guest's own key, put in the URL for the home-screen app
            "guest": {"id": g.id, "name": g.name, "banned": g.banned},
            "balance": party.tokens.balance(g.id),
            "seconds_to_next": party.tokens.seconds_to_next(g.id),
            "cap": party.tokens.cap,
            "liked": party.history.liked_ids(g.id),
            "mine": party.mine(g.id),
        }

    # ---- pages --------------------------------------------------------
    @app.get("/healthz")
    async def healthz():
        return Response("ok", media_type="text/plain")

    def translated(request: Request, body: str, kind: str) -> Response:
        """Made from the files and the language: the browser asks each time, and gets it only if it changed."""
        etag = f'"{hashlib.sha1(body.encode()).hexdigest()}"'
        headers = {"ETag": etag, "Cache-Control": "no-cache"}
        if etag in request.headers.get("if-none-match", ""):
            return Response(status_code=304, headers=headers)
        return Response(body, media_type=kind, headers=headers)

    def page(request: Request, name: str) -> Response:
        return translated(request, i18n.translate_html((STATIC / name).read_text(encoding="utf-8")), "text/html")

    @app.get("/i18n.js")
    async def texts(request: Request):
        return translated(request, i18n.script(), "text/javascript")

    @app.get("/")
    async def index(request: Request):
        return page(request, "index.html")

    @app.get("/host")
    async def host_page(request: Request):
        return page(request, "host.html")

    @app.get("/stats")
    async def stats_page(request: Request):
        return page(request, "stats.html")  # asks for the PIN itself

    @app.get("/historique")
    async def history_page(request: Request):
        return page(request, "history.html")

    @app.get("/screen")
    async def screen_page(request: Request):
        return page(request, "screen.html")

    @app.get("/radio")
    async def radio_page(request: Request):
        """The TV screen without its party side (no PIN, no QR code), and a button to listen."""
        html = i18n.translate_html((STATIC / "screen.html").read_text(encoding="utf-8"))
        return translated(request, html.replace("<body>", "<body data-radio>", 1), "text/html")

    @app.get("/sw.js")
    async def service_worker():
        return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers={"Service-Worker-Allowed": "/"})

    @app.get("/manifest.webmanifest")
    async def manifest(request: Request):
        device = device_of(request)
        start = f"/?k={device}" if device and party.guest(device) is not None else "/"
        data = {
            "name": "Pauliste",
            "short_name": "Pauliste",
            "description": tr("Le juke-box de la soirée dans ta poche : choisis un titre, dépense un jeton, à toi les enceintes"),
            "lang": i18n.lang(),
            "id": "/",
            "start_url": start,
            "scope": "/",
            "display": "standalone",
            "orientation": "portrait",
            "background_color": "#141415",
            "theme_color": "#141415",
            "icons": [
                {"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
                {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
            ],
            "share_target": {
                "action": "/share",
                "method": "GET",
                "params": {"title": "title", "text": "text", "url": "url"},
            },
        }
        return JSONResponse(data, media_type="application/manifest+json", headers={"Cache-Control": "no-store"})

    @app.get("/host.webmanifest")
    async def host_manifest():
        """The host's page as an app of its own, beside the guest's. It holds no key: the page asks for the PIN."""
        data = {
            "name": tr("Pauliste, hôte"),
            "short_name": tr("Pauliste hôte"),
            "lang": i18n.lang(),
            "id": "/host",
            "start_url": "/host",
            "scope": "/host",
            "display": "standalone",
            "background_color": "#141415",
            "theme_color": "#141415",
            "icons": [{"src": f"/static/host-icon-{n}.png", "sizes": f"{n}x{n}", "type": "image/png", "purpose": "any maskable"}
                      for n in (192, 512)],
        }
        return JSONResponse(data, media_type="application/manifest+json", headers={"Cache-Control": "no-store"})

    @app.get("/qr.svg")
    async def qr():
        buf = io.BytesIO()
        segno.make(f"{settings.public_url}/?code={settings.party_code}", error="m").save(
            buf, kind="svg", scale=10, border=2, dark="#000", light="#fff"
        )
        return Response(buf.getvalue(), media_type="image/svg+xml")

    # ---- guest API ----------------------------------------------------
    @app.get("/api/config")
    async def config():
        return {"ios_shortcut_url": settings.ios_shortcut_url}

    @app.get("/api/state")
    async def state():
        return party.public_state()

    art = ArtFinder(party.resolver.http, party.resolver.subsonic, party.resolver.navidrome)
    art_limit = RateLimiter(240, 60)

    @app.get("/api/clip/{video_id}")
    async def clip(video_id: str):
        f = clips.file(video_id)
        if f is None:
            return Response(status_code=404)
        return FileResponse(f, media_type="video/mp4", headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/api/scenes")
    def scene_list(request: Request):
        if not may_watch(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return JSONResponse(scenes.plans(), headers={"Cache-Control": "no-store"})

    @app.api_route("/api/scenes/{film_id}", methods=["GET", "HEAD"])
    def scene(request: Request, film_id: str):
        if not may_watch(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        f = scenes.file(film_id)
        if f is None:
            return Response(status_code=404)
        return FileResponse(f, media_type="video/mp4", headers={"Cache-Control": "private, no-cache"})

    @app.websocket("/api/screens")
    async def screen_orders(sock: WebSocket):
        # The HTTP gate does not see WebSockets: check origin and session here.
        origin = urlsplit(sock.headers.get("origin", "")).netloc
        if not origin or origin != sock.headers.get("host"):
            await sock.close()
            return
        await sock.accept()
        if not may_watch(sock):
            await sock.close(4401)
            return
        me = screens.join(lead=False, sound=False)

        async def send() -> None:
            while True:
                await sock.send_json(await me.out.get())

        async def receive() -> None:
            while True:
                text = await sock.receive_text()
                try:
                    message = readable(json.loads(text)) if len(text) <= ORDER_MAX else None
                except (ValueError, RecursionError):
                    message = None
                kind = message.get("type") if isinstance(message, dict) else None
                if kind == "ping":  # at once, ahead of the orders: the page sets its clock on it
                    await sock.send_json({"type": "pong", "t": message.get("t"), "server": time.time()})
                elif kind == "hello":
                    screens.change(me, lead=message.get("lead") is True, sound=message.get("sound") is True,
                                   showing=message.get("showing") is True)
                    party.copies_watching = screens.watching
                elif kind == "cue":
                    screens.cue(me, message)
                elif kind == "sound":  # its delay, and the test card
                    screens.cue(me, message, "sound")
                elif kind == "ask":  # the test card, asked from another screen
                    screens.ask(me, message)

        async def until_closed(work: Awaitable[None]) -> None:
            try:
                await work
            except (WebSocketDisconnect, RuntimeError, KeyError):  # KeyError: bytes instead of text
                pass
            group.cancel_scope.cancel()  # either side ending ends both

        try:
            async with anyio.create_task_group() as group:
                group.start_soon(until_closed, send())
                group.start_soon(until_closed, receive())
        finally:
            screens.leave(me)
            party.copies_watching = screens.watching

    @app.get("/api/art")
    async def cover(request: Request, uri: str = "", artist: str = "", title: str = ""):
        """A cover for a track that came without one: Subsonic's own, else Deezer's."""
        if not uri or len(uri) > 200 or len(artist) > 200 or len(title) > 200:
            return Response(status_code=400)
        if not art_limit.hit(client_ip(request)):
            return Response(status_code=429)
        found = await art.find(uri, artist, title)
        cache = {"Cache-Control": "private, max-age=86400"}
        if found is None:
            return Response(status_code=404, headers={"Cache-Control": "private, max-age=60"})
        if found.url:
            return RedirectResponse(found.url, status_code=302, headers=cache)
        return Response(found.data, media_type=found.content_type, headers=cache)

    @app.get("/api/events")
    async def events(request: Request):
        return StreamingResponse(
            sse_events(party, request.is_disconnected),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/spectrum")
    async def spectrum(request: Request):
        return StreamingResponse(
            spectrum_events(analyzer, request.is_disconnected),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/me")
    async def me(request: Request):
        return guest_view(device_of(request))

    @app.post("/api/join")
    async def join(request: Request, body: dict = Body(...)):
        device = device_of(request) or secrets.token_urlsafe(16)
        try:
            party.join(device, str(body.get("name", "")))
        except ValueError as e:
            return JSONResponse({"error": "bad_name", "message": str(e)}, status_code=400)
        add_result = None
        # Cookies are latin-1 only: the shared text is stored percent-encoded.
        pending = unquote(request.cookies.get("pending_share", ""))
        if pending:
            add_result = (await party.add(device, pending)).to_dict()
        data = guest_view(device)
        data["add_result"] = add_result
        resp = JSONResponse(data)
        set_cookie(resp, "device", device)
        if pending:
            resp.delete_cookie("pending_share")
        return resp

    @app.post("/api/add")
    async def add(request: Request, body: dict = Body(...)):
        device = device_of(request) or ""
        if not add_limit.hit(device or client_ip(request)):
            return JSONResponse({"ok": False, "error": "slow_down"}, status_code=429)
        if body.get("uri"):
            result = await party.add_uri(device, str(body["uri"]))
        else:
            result = await party.add(device, str(body.get("text", "")))
        return JSONResponse({**result.to_dict(), "me": guest_view(device)}, status_code=200 if result.ok else 400)

    @app.post("/api/cancel")
    async def cancel(request: Request, body: dict = Body(...)):
        """A guest takes back one of their tracks: the token comes back."""
        device = device_of(request) or ""
        if not add_limit.hit(device or client_ip(request)):
            return JSONResponse({"ok": False, "error": "slow_down"}, status_code=429)
        error = party.cancel(device, str(body.get("id", "")))
        data = guest_view(device)
        data.update(ok=error is None, error=error)
        return JSONResponse(data, status_code=200 if error is None else 400)

    @app.get("/api/search")
    async def search(request: Request, q: str = "", source: str = ""):
        q = q.strip()[:100]
        if source and source not in SEARCH_SOURCES:
            return JSONResponse({"error": "bad_source"}, status_code=400)
        if len(q) < 2:
            return []
        device = device_of(request) or ""
        if not search_limit.hit(device or client_ip(request)):
            return JSONResponse({"error": "slow_down"}, status_code=429)
        try:
            tracks = await party.resolver.search(q, source or None, gone=request.is_disconnected)
        except MopidyError:
            return JSONResponse({"error": "source_down" if source else "unavailable"}, status_code=503)
        pending = [i.track for i in party.queue.ordered()]
        if party.now_playing:
            pending.append(party.now_playing.track)
        queued = {u for t in pending + [i.track for i in party.approvals] for u in (t.uri, t.origin)}
        return [{**t.to_dict(), "image": art_url(t), "queued": t.uri in queued, "long": party.too_long(t)}
                for t in tracks]

    @app.get("/share")
    async def share(request: Request, text: str = "", url: str = "", title: str = ""):
        shared = " ".join(p for p in (text, url, title) if p)
        device = device_of(request)
        if not device or party.guest(device) is None:
            resp = RedirectResponse("/?join=1", status_code=303)
            set_cookie(resp, "pending_share", quote(shared[:1000], safe=""), max_age=600)
            if not device:
                set_cookie(resp, "device", secrets.token_urlsafe(16))
            return resp
        if not add_limit.hit(device):
            return RedirectResponse("/?error=slow_down", status_code=303)
        result = await party.add(device, shared)
        added = "approval" if result.approval else result.item.id if result.ok else None
        target = f"/?added={added}" if result.ok else f"/?error={result.error}"
        return RedirectResponse(target, status_code=303)

    # ---- history, likes, exports ----------------------------------------
    matcher = YouTubeMatcher(party.history, party.resolver)
    account = YouTubeAccount(settings.youtube_cookies)
    publisher = None
    if settings.gerbeur_mcp_url:
        publisher = Publisher(GerbeurAccount(settings.gerbeur_mcp_url, party.resolver.http), party.history, matcher,
                              Genres(party.resolver.http))
    like_limit = RateLimiter(60, 60)
    playlist_limit = RateLimiter(6, 60)
    saving = asyncio.Lock()  # two taps must not create two playlists

    def track_view(row: dict) -> dict:
        t = Track(row["uri"], row["title"], row["artist"], row["source"], image=row["image"])
        keep = ("id", "title", "artist", "album", "played_at", "guest_name", "playlist", "likes", "liked")
        return {**{k: row[k] for k in keep}, "image": art_url(t), "link": link_of(row)}

    def evening_view(evening: dict) -> dict:
        return {k: evening[k] for k in ("id", "started_at", "playlist_url")}

    def guest_id(request: Request) -> str:
        g = party.guest(device_of(request) or "")
        return g.id if g else ""

    def rows_of(what: str, guest: str) -> list[dict] | None:
        """The evening, or this guest's likes, in the order they were played."""
        if what == "soiree":
            return party.history.tracks(party.history.current_evening())[::-1]
        if what == "likes" and guest:
            return party.history.liked_by(guest)[::-1]
        return None

    def offset(tz: int) -> int:
        """Minutes ahead of UTC, from the browser: the server does not know the guests' clock."""
        return max(-840, min(840, tz))

    def day(at: float, tz: int) -> str:
        return i18n.date(local_time(at, offset(tz)))

    def export_file(rows: list[dict], fmt: str, name: str, heading: str, tz: int) -> Response:
        if fmt == "csv":
            body, kind = to_csv(rows, offset(tz)), "text/csv"
        elif fmt == "txt":
            body, kind = to_text(heading, rows, offset(tz)), "text/plain"
        else:
            return JSONResponse({"error": "bad_format"}, status_code=404)
        stamp = local_time(rows[0]["played_at"] if rows else party.clock(), offset(tz)).strftime("%Y-%m-%d")
        return Response(body.encode(), media_type=f"{kind}; charset=utf-8", headers={
            "Content-Disposition": f'attachment; filename="pauliste-{tr(name)}-{stamp}.{fmt}"', "Cache-Control": "no-store"})

    @app.get("/api/history")
    async def history(request: Request):
        guest, h = guest_id(request), party.history
        evening = h.current_evening()
        rows, about = h.tracks(evening, guest), h.evening(evening)
        if about:
            about = {**evening_view(about), "playlist_current": about["playlist_key"] == ids_key(known_ids(rows[::-1]))}
        return {
            "guest": bool(guest) and not party.guests[guest].banned,
            "evening": about,
            "tracks": [track_view(r) for r in rows],
            "likes": [track_view(r) for r in h.liked_by(guest)] if guest else [],
        }

    @app.post("/api/like")
    async def like(request: Request, body: dict = Body(...)):
        device = device_of(request) or ""
        if not like_limit.hit(device or client_ip(request)):
            return JSONResponse({"ok": False, "error": "slow_down"}, status_code=429)
        ok = party.like(device, str(body.get("id", "")), body.get("liked") is not False)
        return JSONResponse({"ok": ok} if ok else {"ok": False, "error": "not_likable"}, status_code=200 if ok else 400)

    @app.get("/api/export/{what}.{fmt}")
    async def export(request: Request, what: str, fmt: str, tz: int = 0):
        rows = rows_of(what, guest_id(request))
        if rows is None:
            return JSONResponse({"error": "no_guest" if what == "likes" else "bad_export"}, status_code=404)
        when = day(rows[0]["played_at"], tz) if rows else ""
        heading = tr("Mes titres préférés, Pauliste") if what == "likes" else tr("Pauliste, soirée du {day}", day=when)
        return export_file(rows, fmt, what, heading, tz)

    @app.post("/api/playlist")
    async def playlist(request: Request, body: dict = Body(...)):
        """YouTube playlist links, no account needed."""
        rows = rows_of(str(body.get("what", "")), guest_id(request))
        if rows is None:
            return JSONResponse({"error": "bad_export"}, status_code=404)
        if not playlist_limit.hit(device_of(request) or client_ip(request)):
            return JSONResponse({"error": "slow_down"}, status_code=429)
        found, missing, pending = await matcher.match(rows)
        links = [{"url": url, "count": n} for url, n in playlist_links(found)]
        return {"links": links, "missing": missing, "pending": pending}

    # ---- laptop playing the sound --------------------------------------
    def may_play(conn: Request | WebSocket) -> bool:
        return hmac.compare_digest(conn.cookies.get("player", "").encode(), player_cookie.encode())

    def may_watch(conn: Request | WebSocket) -> bool:  # the scenes: the PIN, never the party's code alone
        return may_play(conn) or hmac.compare_digest(conn.cookies.get("host", "").encode(), host_cookie.encode())

    @app.post("/api/player/login")
    async def player_login(request: Request, body: dict = Body(...)):
        return pin_login(request, body, "player", player_cookie)

    @app.get("/api/player/status")
    async def player_status(request: Request):
        return {"enabled": hub is not None, "authorized": may_play(request)}

    @app.websocket("/api/audio")
    async def audio(sock: WebSocket, client: str = "", force: int = 0):
        # The HTTP gate does not see WebSockets: check origin and session here.
        origin = urlsplit(sock.headers.get("origin", "")).netloc
        if hub is None or not origin or origin != sock.headers.get("host"):
            await sock.close()
            return
        await sock.accept()  # a page can only read the close code of an accepted socket
        if not may_play(sock):
            await sock.close(4401)
            return
        listener = hub.attach(client[:64], force=bool(force))
        if listener is None:
            await sock.close(4409)
            return

        async def until_closed(work: Awaitable[None]) -> None:
            try:
                await work
            except (WebSocketDisconnect, RuntimeError, KeyError):  # KeyError: bytes instead of text
                pass
            group.cancel_scope.cancel()  # either side ending ends both

        try:
            await sock.send_json({"type": "hello", "buffer_s": hub.buffer_s})
            async with anyio.create_task_group() as group:
                group.start_soon(until_closed, send_audio(sock, listener))
                group.start_soon(until_closed, receive_stats(sock, hub, listener))
        except (WebSocketDisconnect, RuntimeError, KeyError):  # KeyError: bytes instead of text
            pass
        finally:
            hub.detach(listener)

    # ---- radio --------------------------------------------------------
    def radio_url(name: str) -> str:
        return f"/{name}?key={radio_key}"

    radio_base = settings.radio_url or settings.public_url
    radio_invite = f"{settings.radio_url}/?key={radio_key}" if settings.radio_url else f"{settings.public_url}/radio?key={radio_key}"

    def radio_refused(key: str) -> Response | None:
        if radio is None or not may_listen(key):
            return Response(status_code=403)
        return None

    @app.get("/api/radio")
    async def radio_info():
        return {"on": radio is not None and radio.on(), "url": radio_url("radio.mp3"), "m3u": radio_url("pauliste.m3u"),
                "burst_s": BURST_S, **({"position": radio.head, "live": radio.live_start(), "oldest": radio.oldest} if radio else {}),
                "add": f"{settings.public_url}/"}  # asks for the party code, unless already given

    @app.api_route("/pauliste.m3u", methods=["GET", "HEAD"])
    @app.api_route("/radio.m3u", methods=["GET", "HEAD"])
    async def radio_playlist(key: str = ""):
        body = f"#EXTM3U\n#EXTINF:-1,Pauliste\n{radio_base}{radio_url('radio.mp3')}\n"
        return radio_refused(key) or Response(body, media_type="audio/x-mpegurl", headers={
            "Content-Disposition": 'attachment; filename="pauliste.m3u"', "Cache-Control": "no-store"})

    @app.api_route("/radio.mp3", methods=["GET", "HEAD"])
    async def radio_stream(request: Request, key: str = "", start: int | None = Query(None, alias="from")):
        refused = radio_refused(key)
        if refused:
            return refused
        if request.method == "HEAD":
            return Response(media_type="audio/mpeg", headers=HEADERS)
        listener = radio.attach(start)
        if listener is None:  # off or full: players may try again later
            return Response(status_code=503, headers={"Retry-After": "30"})
        return RadioResponse(radio, listener, titles=request.headers.get("icy-metadata") == "1")

    # ---- host API -----------------------------------------------------
    def require_host(request: Request) -> None:
        if not hmac.compare_digest(request.cookies.get("host", ""), host_cookie):
            raise HTTPException(401, "PIN requis")

    def pin_login(request: Request, body: dict, cookie: str, value: str) -> Response:
        limit = login_limit if wrong_pins.allowed("all") else slow_login
        if not limit.hit(client_ip(request)):
            return JSONResponse({"error": "slow_down"}, status_code=429)
        if not hmac.compare_digest(str(body.get("pin", "")).encode(), settings.host_pin.encode()):
            wrong_pins.hit("all")
            return JSONResponse({"error": "bad_pin"}, status_code=401)
        resp = JSONResponse({"ok": True})
        set_cookie(resp, cookie, value)
        set_cookie(resp, "party", party_cookie)
        return resp

    @app.post("/api/host/login")
    async def host_login(request: Request, body: dict = Body(...)):
        return pin_login(request, body, "host", host_cookie)

    host = Depends(require_host)

    def set_visualizer(body: dict) -> Response:
        on, style = body.get("on"), body.get("style")
        if (on is not None and not isinstance(on, bool)) or not party.set_visualizer(
                on, None if style is None else str(style), body.get("copies") is True):
            return JSONResponse({"error": "bad_visualizer"}, status_code=400)
        return JSONResponse({"ok": True})

    @app.post("/api/player/visualizer")
    async def player_visualizer(request: Request, body: dict = Body(...)):
        if not may_play(request):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return set_visualizer(body)

    @app.post("/api/host/visualizer", dependencies=[host])
    async def host_visualizer(body: dict = Body(...)):
        return set_visualizer(body)

    boot, views = secrets.token_hex(4), itertools.count(1)

    async def host_view() -> dict:
        try:
            volume = await asyncio.wait_for(player.get_volume(), VOLUME_S)
        except Exception:
            volume = None
        data = party.host_state()  # nothing is awaited from here on: a higher number is a later state
        data["at"] = [boot, next(views)]
        data["volume"] = volume
        data["loading"] = player.loading
        data["player"] = hub.status() if hub else None
        data["radio"] = {"on": party.radio, "listeners": radio.count,
                         "page": radio_invite, "url": radio_base + radio_url("pauliste.m3u")} if radio else None
        data["decks"] = player.decks  # two Mopidy: crossfade available
        data["party_url"] = f"{settings.public_url}/?code={settings.party_code}"
        data["health"] = health.warnings()
        data["next_ready"] = player.next_status()
        data["blocked"] = {"code": code_limit.blocking, "pin": login_limit.blocking or slow_login.blocking}
        return data

    app.state.host_view = host_view

    @app.get("/api/host/state", dependencies=[host])
    async def host_state():
        return await host_view()

    @app.get("/api/host/events", dependencies=[host])
    async def host_stream(request: Request):
        return StreamingResponse(
            host_events(host_view, party, request.is_disconnected),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/host/unblock", dependencies=[host])
    async def host_unblock():
        """Too many wrong codes, typed in good faith: at a party, all the guests share one address."""
        for limit in (code_limit, login_limit, slow_login, wrong_pins):
            limit.clear()
        return {"ok": True}

    @app.post("/api/host/skip", dependencies=[host])
    async def host_skip(body: dict | None = Body(None)):
        item_id = (body or {}).get("item_id")
        how = await player.ask_skip(item_id if isinstance(item_id, str) else None)
        return {"ok": True, "skipped": how is not None, **({"pending": True} if how == "asked" else {})}

    @app.post("/api/host/seek", dependencies=[host])
    async def host_seek(body: dict = Body(...)):
        pos = body.get("position_ms")
        if not isinstance(pos, (int, float)) or isinstance(pos, bool):
            return JSONResponse({"error": "bad_position"}, status_code=400)
        return {"ok": await player.seek(str(body.get("item_id", "")), int(pos))}

    @app.post("/api/host/pause", dependencies=[host])
    async def host_pause(body: dict = Body(...)):
        ok = await (player.pause() if body.get("paused") else player.resume())
        return {"ok": ok, "paused": party.paused_at is not None}

    @app.post("/api/host/remove", dependencies=[host])
    async def host_remove(body: dict = Body(...)):
        return {"ok": party.remove(str(body.get("item_id", "")), refund=bool(body.get("refund", True)))}

    @app.post("/api/host/grant", dependencies=[host])
    async def host_grant(body: dict = Body(...)):
        party.grant(str(body.get("guest_id", "")), int(body.get("n", 1)))
        return {"ok": True}

    @app.post("/api/host/ban", dependencies=[host])
    async def host_ban(body: dict = Body(...)):
        party.ban(str(body.get("guest_id", "")), bool(body.get("banned", True)))
        return {"ok": True}

    @app.post("/api/host/guests/remove", dependencies=[host])
    async def host_remove_guest(body: dict = Body(...)):
        return {"ok": party.remove_guest(str(body.get("guest_id", "")))}

    @app.post("/api/host/guests/clear", dependencies=[host])
    async def host_clear_guests():
        return {"ok": True, "removed": party.clear_guests()}

    @app.post("/api/host/restart", dependencies=[host])
    async def host_restart(body: dict = Body(...)):
        what = body.get("what")
        if what == "app":
            party.flush()  # before anything else: nothing is lost if the end is not clean
            asyncio.get_running_loop().call_later(0.3, leave)  # the answer goes out first
            return {"ok": True}
        if what != "players":
            return JSONResponse({"error": "bad_restart"}, status_code=400)
        done = await asyncio.gather(*(restart_player(party.resolver.http, u) for u in player_urls))
        failed = [str(n) for n, ok in enumerate(done, 1) if not ok]
        if failed:
            return JSONResponse({"error": tr("Pas de réponse du lecteur {n} : son image est-elle à jour ? Sinon, redémarre son conteneur.",
                                             n=", ".join(failed))}, status_code=502)
        return {"ok": True}

    @app.post("/api/host/sleep", dependencies=[host])
    async def host_sleep():
        """Everything stops but three tiny servers waiting for the host (asleep.py). All or nothing."""
        web, flag = party.resolver.http, asleep.flag_of(settings.data_dir)

        async def refused(method: str, what: str) -> Response | None:
            done = await asyncio.gather(*(ask_player(web, u, method, what) for u in player_urls))
            failed = [str(n) for n, status in enumerate(done, 1) if status != 200]
            return JSONResponse({"error": tr("Pas de mise en veille : le lecteur {n} ne répond pas, ou son image n'est pas à jour.",
                                             n=", ".join(failed))}, status_code=502) if failed else None

        if problem := await refused("GET", "asleep"):  # before touching anything
            return problem
        try:
            flag.write_text(str(int(time.time())))
        except OSError:
            log.warning("cannot write %s", flag, exc_info=True)
            return JSONResponse({"error": tr("Pas de mise en veille : le dossier des données est en lecture seule ou plein.")},
                                status_code=500)
        running = app.state.playing
        for task in (running, app.state.waker):  # neither takes the players' silence for a failure, nor wakes them
            if task:
                task.cancel()
        if problem := await refused("POST", "sleep"):
            flag.unlink(missing_ok=True)
            app.state.waker = asyncio.create_task(wake_players(web, player_urls))
            if running:
                app.state.playing = asyncio.create_task(player.run())
            return problem
        party.set_paused(True)  # the music waits for the host when everything is back
        party.flush()
        asyncio.get_running_loop().call_later(0.3, leave)  # the answer goes out first
        return {"ok": True}

    @app.post("/api/host/volume", dependencies=[host])
    async def host_volume(body: dict = Body(...)):
        return {"ok": await player.set_volume(int(body.get("level", 50)))}

    @app.post("/api/host/settings", dependencies=[host])
    async def host_settings(body: dict = Body(...)):
        try:
            initial, refill, cap = int(body["initial"]), float(body["refill_minutes"]), int(body["cap"])
        except (KeyError, TypeError, ValueError):
            return JSONResponse({"error": "bad_settings"}, status_code=400)
        if initial < 0 or refill <= 0 or cap < 1:
            return JSONResponse({"error": "bad_settings"}, status_code=400)
        party.configure(initial, refill, cap)
        return {"ok": True}

    @app.post("/api/host/approve", dependencies=[host])
    async def host_approve(body: dict = Body(...)):
        return {"ok": party.approve(str(body.get("item_id", "")), bool(body.get("ok", True)))}

    @app.post("/api/host/max-minutes", dependencies=[host])
    async def host_max_minutes(body: dict = Body(...)):
        minutes = body.get("minutes")
        if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or not 0 <= minutes <= 600:
            return JSONResponse({"error": "bad_minutes"}, status_code=400)
        party.set_max_minutes(minutes)
        return {"ok": True}

    @app.post("/api/host/normalize", dependencies=[host])
    async def host_normalize(body: dict = Body(...)):
        party.set_normalize(bool(body.get("on", True)))
        return {"ok": True}

    @app.post("/api/host/tight", dependencies=[host])
    async def host_tight(body: dict = Body(...)):
        party.set_tight(bool(body.get("on", True)))
        return {"ok": True}

    @app.post("/api/host/fade", dependencies=[host])
    async def host_fade(body: dict = Body(...)):
        seconds = body.get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds != seconds:
            return JSONResponse({"error": "bad_fade"}, status_code=400)
        party.set_fade(seconds)
        return {"ok": True}

    @app.get("/api/host/playlists", dependencies=[host])
    async def host_playlists():
        found = []
        for source in filter(None, (player.library, player.site)):
            try:
                found += await source.list_playlists()
            except Exception:
                log.info("playlists unavailable", exc_info=True)
        return found

    @app.post("/api/host/fallback", dependencies=[host])
    async def host_fallback_add(body: dict = Body(...)):
        text = str(body.get("text", ""))
        uri = parse_playlist(text)
        try:
            if uri is None and player.site:
                uri = await player.site.find(text)
            if uri is None or (uri.startswith("gerbeur:") and not player.site):
                return JSONResponse({"error": "bad_playlist"}, status_code=400)
            source = player.site if player.site and player.site.owns(uri) else player.library
            tracks = await source.expand(uri)
            name = await source.playlist_name(uri) if tracks else None
        except GerbeurError:
            return JSONResponse({"error": "site_unavailable"}, status_code=503)
        except MopidyError:
            return JSONResponse({"error": "unavailable"}, status_code=503)
        if not tracks:
            return JSONResponse({"error": "empty_playlist"}, status_code=400)
        name = name or uri
        try:
            image = await source.image(uri)
        except MopidyError:
            image = None
        party.add_fallback(uri, name, len(tracks), image)
        return {"ok": True, "name": name, "count": len(tracks), "image": image}

    @app.post("/api/host/fallback/remove", dependencies=[host])
    async def host_fallback_remove(body: dict = Body(...)):
        return {"ok": party.remove_fallback(str(body.get("uri", "")))}

    @app.post("/api/host/theme", dependencies=[host])
    async def host_theme(body: dict = Body(...)):
        if not party.set_theme(str(body.get("theme", ""))):
            return JSONResponse({"error": "bad_theme"}, status_code=400)
        return {"ok": True}

    @app.post("/api/host/closed", dependencies=[host])
    async def host_closed(body: dict = Body(...)):
        party.set_closed(bool(body.get("closed", True)))
        if radio and party.closed:
            radio.close_all()
        return {"ok": True}

    @app.post("/api/host/radio", dependencies=[host])
    async def host_radio(body: dict = Body(...)):
        if radio is None:
            return JSONResponse({"error": "no_radio"}, status_code=400)
        party.set_radio(bool(body.get("on", True)))
        if not party.radio:
            radio.close_all()
        return {"ok": True}

    @app.get("/api/host/history", dependencies=[host])
    async def host_history(evening: int | None = None):
        h = party.history
        evenings = h.evenings()
        chosen = evening if evening is not None else (evenings[0]["id"] if evenings else None)
        rows = h.tracks(chosen)
        return {"evenings": evenings, "evening": chosen, "tracks": [track_view(r) for r in rows],
                "account": account.enabled, "publish": publish_view(chosen, rows) if publisher and rows else None}

    def publish_view(evening: int, rows: list[dict]) -> dict:
        return {**publisher.view(evening, rows), "last": evening == party.history.current_evening()}

    @app.get("/api/host/publish", dependencies=[host])
    async def host_publish_state(evening: int):
        rows = party.history.tracks(evening)
        if not publisher or not rows:
            return JSONResponse({"error": "bad_export"}, status_code=404)
        return publish_view(evening, rows)

    @app.post("/api/host/publish", dependencies=[host])
    async def host_publish(body: dict = Body(...)):
        """That evening as a public playlist on the Gerbeur site, once it is over."""
        what = body.get("what")
        try:
            evening, tz = int(body.get("evening")), int(body.get("tz") or 0)
        except (TypeError, ValueError, OverflowError):
            return JSONResponse({"error": "bad_export"}, status_code=400)
        if not publisher or what not in CHOICES:
            return JSONResponse({"error": "bad_export"}, status_code=400)
        rows = party.history.tracks(evening)[::-1]
        if not choose(rows, what):
            return JSONResponse({"error": "bad_export"}, status_code=404)
        if evening == party.history.current_evening() and not party.closed:
            return JSONResponse({"error": "party_open"}, status_code=409)
        when = day(rows[0]["played_at"], tz)
        title = {"guests": tr("Pauliste, soirée du {day} : titres des invités", day=when),
                 "all": tr("Pauliste, soirée du {day}", day=when),
                 "likes": tr("Pauliste, soirée du {day} : titres likés", day=when)}[what]
        if not publisher.start(evening, what, rows, title, tr("Les titres joués, dans l'ordre.")):
            return JSONResponse({"error": "busy"}, status_code=409)
        return publish_view(evening, rows)

    @app.get("/api/host/stats", dependencies=[host])
    async def host_stats_evenings():
        return {"evenings": [{k: e[k] for k in ("id", "started_at", "count")} for e in party.history.evenings()]}

    @app.get("/api/host/stats/{which}", dependencies=[host])
    async def host_stats(which: str):
        """An evening's figures, or those of all of them."""
        everything = which == "all"
        if not everything and not re.fullmatch(r"[0-9]{1,15}", which):
            return JSONResponse({"error": "bad_evening"}, status_code=404)
        evening = None if everything else int(which)
        names = {g.id: g.name for g in party.guests.values()}
        found = compute(party.history.played(evening), party.history.likes(evening), names, everything)
        return found or JSONResponse({"error": "bad_evening"}, status_code=404)

    @app.get("/api/host/export/{evening}.{fmt}", dependencies=[host])
    async def host_export(evening: int, fmt: str, tz: int = 0):
        rows = party.history.tracks(evening)[::-1]
        if not rows:
            return JSONResponse({"error": "bad_export"}, status_code=404)
        return export_file(rows, fmt, "soiree", tr("Pauliste, soirée du {day}", day=day(rows[0]["played_at"], tz)), tz)

    @app.post("/api/host/playlist", dependencies=[host])
    async def host_playlist(body: dict = Body(...)):
        """Links for that evening; with save, a real playlist on the host's YouTube account."""
        try:
            evening, tz = int(body.get("evening")), int(body.get("tz") or 0)
        except (TypeError, ValueError, OverflowError):
            return JSONResponse({"error": "bad_export"}, status_code=400)
        h = party.history
        rows = h.tracks(evening)[::-1]
        if not rows:
            return JSONResponse({"error": "bad_export"}, status_code=404)
        found, missing, pending = await matcher.match(rows)
        out = {"links": [{"url": u, "count": n} for u, n in playlist_links(found)], "missing": missing,
               "pending": pending, "saved": None}
        if body.get("save") and found:
            if not account.enabled:
                return JSONResponse({**out, "error": "no_account"}, status_code=400)
            key = ids_key(found)
            async with saving:
                known = h.evening(evening)
                if known["playlist_key"] == key:  # nothing new since: the same playlist
                    out["saved"] = known["playlist_url"]
                else:
                    try:
                        title = tr("Pauliste, soirée du {day}", day=day(rows[0]["played_at"], tz))
                        out["saved"] = await account.create(title, tr("Les titres joués, dans l'ordre."), found)
                    except AccountError as e:
                        return JSONResponse({**out, "error": str(e)}, status_code=502)
                    h.set_playlist(evening, out["saved"], key)
                    party.history_version += 1
        return out

    return app


def build_radio(party: Party, hub: AudioHub) -> Radio:
    """Off until the host turns it on, and while the party is closed."""
    def title() -> str:
        item = party.now_playing
        return " - ".join(filter(None, (item.track.artist, item.track.title))) if item else "Pauliste"

    radio = Radio(on=lambda: party.radio and not party.closed, title=title)
    hub.tap = radio.feed
    return radio


def someone_listening(hub: AudioHub, radio: Radio | None) -> Callable[[], bool]:
    return lambda: hub.listening() or (radio is not None and radio.listening())


def build_player(settings: Settings, party: Party, mopidy, resolver, http, hub: AudioHub | None, analyzer,
                 radio: Radio | None = None):
    """Two decks and a mixer when a second Mopidy is configured and the laptop plays the sound."""
    refusals = Refusals(settings.status_dir)
    if hub is not None and settings.mopidy_url_b and settings.audio_source_b and settings.audio_source:
        from .decks import DeckPlayer
        from .loudness import Loudness
        from .mixer import Mixer
        from .mopidy import MopidyClient

        mixer = Mixer(hub.feed, analyzer=analyzer)
        decks = [mopidy, MopidyClient(settings.mopidy_url_b, http)]
        player = DeckPlayer(party, decks, mixer, resolver, settings.fallback_uris,
                            loudness=Loudness(Path(settings.status_dir) / "loudness"),
                            listening=someone_listening(hub, radio), on_skip=hub.flush, refusals=refusals,
                            restart=lambda i: restart_player(http, (settings.mopidy_url, settings.mopidy_url_b)[i]))
        return player, mixer
    player = Player(
        party, mopidy, resolver, settings.fallback_uris,
        listening=someone_listening(hub, radio) if hub else None, on_skip=hub.flush if hub else None, refusals=refusals,
    )
    return player, None


def main() -> FastAPI:
    """uvicorn pauliste.app:main --factory"""
    import httpx

    from .fairqueue import FairQueue
    from .history import History
    from .mopidy import MopidyClient
    from .resolve import Resolver, SubsonicCreds
    from .store import Store
    from .tokens import TokenBook

    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it logs whole addresses, the Subsonic login with them
    settings = Settings.from_env()
    http = httpx.AsyncClient(headers={"User-Agent": "pauliste-jukebox/0.1"})
    mopidy = MopidyClient(settings.mopidy_url, http)
    subsonic = navidrome = None
    if settings.subsonic_url and settings.subsonic_user and settings.subsonic_password:
        subsonic = SubsonicCreds(settings.subsonic_url, settings.subsonic_user, settings.subsonic_password)
    if settings.navidrome_url and settings.navidrome_user and settings.navidrome_password:
        navidrome = SubsonicCreds(settings.navidrome_url, settings.navidrome_user, settings.navidrome_password)
    resolver = Resolver(mopidy, http, subsonic, navidrome)
    store = Store(Path(settings.data_dir) / "state.json")
    history = History.open(Path(settings.data_dir) / "history.db")
    saved = store.load()
    if saved:
        party = Party.restore(saved, resolver, store, history=history)
    else:
        party = Party(
            TokenBook(settings.tokens_initial, settings.tokens_refill_minutes * 60, settings.tokens_cap),
            FairQueue(),
            resolver,
            store,
            history=history,
        )
        party.max_minutes = settings.track_max_minutes
    party.save_delay = SAVE_DELAY_S
    hub = AudioHub(settings.audio_buffer_s) if settings.audio_source else None
    analyzer = Analyzer()
    radio = build_radio(party, hub) if hub else None
    player, mixer = build_player(settings, party, mopidy, resolver, http, hub, analyzer, radio)
    if settings.gerbeur_url:
        player.site = Gerbeur(settings.gerbeur_url, http)
    return create_app(settings, party, player, hub=hub, analyzer=analyzer, mixer=mixer, radio=radio)
