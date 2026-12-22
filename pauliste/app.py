"""HTTP layer: guest API, share endpoint, host API, SSE, party-code gate."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import hmac
import io
import json
import logging
import math
import secrets
from pathlib import Path
from typing import AsyncIterator, Awaitable, Callable
from urllib.parse import quote, unquote, urlencode, urlsplit

import anyio
import segno
from fastapi import Body, Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .art import ArtFinder, art_url
from .health import Health
from .audio import AudioHub, Listener
from .config import Settings
from .links import parse_playlist
from .mopidy import MopidyError
from .party import Party
from .player import Player
from .ratelimit import RateLimiter
from .resolve import SEARCH_SOURCES
from .spectrum import Analyzer, pcm_client, spectrum_events

log = logging.getLogger(__name__)

STATIC = Path(__file__).parent / "static"
YEAR = 365 * 24 * 3600
PUBLIC_PATHS = ("/healthz", "/manifest.webmanifest", "/sw.js", "/host")
PUBLIC_PREFIXES = ("/static/", "/api/host/", "/api/player/")
PRESENCE_S = 1.0

NO_CODE_HTML = """<!doctype html><html lang="fr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Pauliste</title>
<body style="font-family:system-ui;text-align:center;padding:3em 1em;background:#141415;color:#fff">
<h1>🎶 Pauliste</h1><p>Scanne le QR code de la soirée pour entrer.</p></body></html>"""

CLOSED_HTML = """<!doctype html><html lang="fr"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Pauliste</title>
<body style="font-family:system-ui;text-align:center;padding:3em 1em;background:#141415;color:#fff">
<h1>🌙 Pauliste</h1><p>La soirée est terminée, merci d'être venu·e !</p></body></html>"""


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
            yield f"data: {json.dumps(state, ensure_ascii=False)}\n\n"
    finally:
        party.unsubscribe(q)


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


async def watch_presence(hub: AudioHub, party: Party) -> None:
    while True:
        party.set_player_connected(hub.listening())
        await asyncio.sleep(PRESENCE_S)


def create_app(
    settings: Settings,
    party: Party,
    player: Player,
    *,
    start_player: bool = True,
    analyzer: Analyzer | None = None,
    hub: AudioHub | None = None,
    mixer=None,
) -> FastAPI:
    analyzer = analyzer or Analyzer()

    def sign(value: str) -> str:
        return hmac.new(settings.cookie_secret.encode(), value.encode(), hashlib.sha256).hexdigest()

    party_cookie = sign("party:" + settings.party_code)
    host_cookie = sign("host:" + settings.host_pin)
    player_cookie = sign("player:" + settings.host_pin)  # sound only, never the host controls
    login_limit = RateLimiter(5, 60)
    add_limit = RateLimiter(10, 60)
    search_limit = RateLimiter(30, 60)

    health = Health(party.resolver.http, party.resolver.subsonic, settings.status_dir)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks = []
        if start_player:
            tasks.append(asyncio.create_task(player.run()))
            tasks.append(asyncio.create_task(health.run()))
            if settings.spectrum_source and mixer is None:  # with two decks the mix feeds the spectrum
                tasks.append(asyncio.create_task(pcm_client(*settings.spectrum_source, analyzer)))
            if hub:
                tasks.append(asyncio.create_task(watch_presence(hub, party)))
                if mixer is not None:
                    sources = [settings.audio_source, settings.audio_source_b]
                    tasks.append(asyncio.create_task(mixer.run(sources if all(sources) else [])))
                    tasks.append(asyncio.create_task(hub.pad_loop()))
                elif settings.audio_source:
                    tasks.append(asyncio.create_task(hub.run(*settings.audio_source)))
                else:  # sound fed from elsewhere (the demo): silences still padded
                    tasks.append(asyncio.create_task(hub.pad_loop()))
        yield
        for task in tasks:
            task.cancel()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.health = health
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    def set_cookie(resp: Response, key: str, value: str, max_age: int = YEAR) -> None:
        resp.set_cookie(key, value, max_age=max_age, httponly=True, secure=settings.secure_cookies, samesite="lax")

    def is_api(path: str) -> bool:
        return path.startswith("/api/")

    @app.middleware("http")
    async def gate(request: Request, call_next):
        path = request.url.path
        params = dict(request.query_params)
        if params.get("code") == settings.party_code:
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
            return HTMLResponse(NO_CODE_HTML, status_code=403)
        if party.closed:
            if is_api(path):
                return JSONResponse({"error": "closed"}, status_code=403)
            return HTMLResponse(CLOSED_HTML, status_code=403)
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
        }

    # ---- pages --------------------------------------------------------
    @app.get("/healthz")
    async def healthz():
        return Response("ok", media_type="text/plain")

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/host")
    async def host_page():
        return FileResponse(STATIC / "host.html")

    @app.get("/screen")
    async def screen_page():
        return FileResponse(STATIC / "screen.html")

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
            "description": "Le juke-box de la soirée dans ta poche : choisis un titre, dépense un jeton, à toi les enceintes",
            "lang": "fr",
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

    art = ArtFinder(party.resolver.http, party.resolver.subsonic)
    art_limit = RateLimiter(240, 60)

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
        return JSONResponse(result.to_dict(), status_code=200 if result.ok else 400)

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
            tracks = await party.resolver.search(q, source or None)
        except MopidyError:
            return JSONResponse({"error": "source_down" if source else "unavailable"}, status_code=503)
        pending = [i.track for i in party.queue.ordered()]
        if party.now_playing:
            pending.append(party.now_playing.track)
        queued = {u for t in pending for u in (t.uri, t.origin)}
        return [{**t.to_dict(), "image": art_url(t), "queued": t.uri in queued} for t in tracks]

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
        target = f"/?added={result.item.id}" if result.ok else f"/?error={result.error}"
        return RedirectResponse(target, status_code=303)

    # ---- laptop playing the sound --------------------------------------
    def may_play(conn: Request | WebSocket) -> bool:
        return hmac.compare_digest(conn.cookies.get("player", "").encode(), player_cookie.encode())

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
            except (WebSocketDisconnect, RuntimeError):
                pass
            group.cancel_scope.cancel()  # either side ending ends both

        try:
            await sock.send_json({"type": "hello", "buffer_s": hub.buffer_s})
            async with anyio.create_task_group() as group:
                group.start_soon(until_closed, send_audio(sock, listener))
                group.start_soon(until_closed, receive_stats(sock, hub, listener))
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            hub.detach(listener)

    # ---- host API -----------------------------------------------------
    def require_host(request: Request) -> None:
        if not hmac.compare_digest(request.cookies.get("host", ""), host_cookie):
            raise HTTPException(401, "PIN requis")

    def pin_login(request: Request, body: dict, cookie: str, value: str) -> Response:
        if not login_limit.hit(client_ip(request)):
            return JSONResponse({"error": "slow_down"}, status_code=429)
        if not hmac.compare_digest(str(body.get("pin", "")).encode(), settings.host_pin.encode()):
            return JSONResponse({"error": "bad_pin"}, status_code=401)
        resp = JSONResponse({"ok": True})
        set_cookie(resp, cookie, value)
        set_cookie(resp, "party", party_cookie)
        return resp

    @app.post("/api/host/login")
    async def host_login(request: Request, body: dict = Body(...)):
        return pin_login(request, body, "host", host_cookie)

    host = Depends(require_host)

    @app.get("/api/host/state", dependencies=[host])
    async def host_state():
        data = party.host_state()
        try:
            data["volume"] = await player.get_volume()
        except Exception:
            data["volume"] = None
        data["player"] = hub.status() if hub else None
        data["decks"] = player.decks  # two Mopidy: crossfade available
        data["party_url"] = f"{settings.public_url}/?code={settings.party_code}"
        data["health"] = health.warnings()
        data["next_ready"] = player.next_status()
        return data

    @app.post("/api/host/skip", dependencies=[host])
    async def host_skip(body: dict | None = Body(None)):
        item_id = (body or {}).get("item_id")
        skipped = await player.skip(item_id if isinstance(item_id, str) else None)
        return {"ok": True, "skipped": skipped}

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

    @app.post("/api/host/volume", dependencies=[host])
    async def host_volume(body: dict = Body(...)):
        await player.set_volume(int(body.get("level", 50)))
        return {"ok": True}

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

    @app.post("/api/host/fade", dependencies=[host])
    async def host_fade(body: dict = Body(...)):
        seconds = body.get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds != seconds:
            return JSONResponse({"error": "bad_fade"}, status_code=400)
        party.set_fade(seconds)
        return {"ok": True}

    @app.get("/api/host/playlists", dependencies=[host])
    async def host_playlists():
        try:
            return await player.mopidy.list_playlists()
        except Exception:
            return []

    @app.post("/api/host/fallback", dependencies=[host])
    async def host_fallback_add(body: dict = Body(...)):
        uri = parse_playlist(str(body.get("text", "")))
        if uri is None:
            return JSONResponse({"error": "bad_playlist"}, status_code=400)
        try:
            tracks = await player.mopidy.expand(uri)
            name = await player.mopidy.playlist_name(uri) if tracks else None
        except MopidyError:
            return JSONResponse({"error": "unavailable"}, status_code=503)
        if not tracks:
            return JSONResponse({"error": "empty_playlist"}, status_code=400)
        name = name or uri
        try:
            image = await player.mopidy.image(uri)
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
        return {"ok": True}

    return app


def build_player(settings: Settings, party: Party, mopidy, resolver, http, hub: AudioHub | None, analyzer):
    """Two decks and a mixer when a second Mopidy is configured and the laptop plays the sound."""
    if hub is not None and settings.mopidy_url_b and settings.audio_source_b and settings.audio_source:
        from .decks import DeckPlayer
        from .mixer import Mixer
        from .mopidy import MopidyClient

        mixer = Mixer(hub.feed, analyzer=analyzer)
        decks = [mopidy, MopidyClient(settings.mopidy_url_b, http)]
        player = DeckPlayer(party, decks, mixer, resolver, settings.fallback_uris,
                            listening=hub.listening, on_skip=hub.flush)
        return player, mixer
    player = Player(
        party, mopidy, resolver, settings.fallback_uris,
        listening=hub.listening if hub else None, on_skip=hub.flush if hub else None,
    )
    return player, None


def main() -> FastAPI:
    """uvicorn pauliste.app:main --factory"""
    import httpx

    from .fairqueue import FairQueue
    from .mopidy import MopidyClient
    from .resolve import Resolver, SubsonicCreds
    from .store import Store
    from .tokens import TokenBook

    logging.basicConfig(level=logging.INFO)
    settings = Settings.from_env()
    http = httpx.AsyncClient(headers={"User-Agent": "pauliste-jukebox/0.1"})
    mopidy = MopidyClient(settings.mopidy_url, http)
    creds = None
    if settings.subsonic_url and settings.subsonic_user and settings.subsonic_password:
        creds = SubsonicCreds(settings.subsonic_url, settings.subsonic_user, settings.subsonic_password)
    resolver = Resolver(mopidy, http, creds)
    store = Store(Path(settings.data_dir) / "state.json")
    saved = store.load()
    if saved:
        party = Party.restore(saved, resolver, store)
    else:
        party = Party(
            TokenBook(settings.tokens_initial, settings.tokens_refill_minutes * 60, settings.tokens_cap),
            FairQueue(),
            resolver,
            store,
        )
    hub = AudioHub(settings.audio_buffer_s) if settings.audio_source else None
    analyzer = Analyzer()
    player, mixer = build_player(settings, party, mopidy, resolver, http, hub, analyzer)
    return create_app(settings, party, player, hub=hub, analyzer=analyzer, mixer=mixer)
