"""Every text of the interface has its translation, and the instance speaks one language throughout."""

import ast
import html
import json
import re
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from pauliste import i18n
from pauliste.app import create_app
from pauliste.config import Settings
from pauliste.fairqueue import FairQueue
from pauliste.health import TEXTS
from pauliste.party import THEMES, VISUAL_STYLES, Party
from pauliste.player import Player
from pauliste.refusals import REASONS
from pauliste.resolve import Resolver
from pauliste.store import Store
from pauliste.tokens import TokenBook
from tests.fakes import FakeMopidy

ROOT = Path(i18n.__file__).parent
STR = r'"((?:[^"\\]|\\.)*)"'
SAME = {"Pauliste", "PIN", "Mail", "PLAYLIST", "PAULISTE", "NOW PLAYING", "QR code", "Volume", "Maximum", "mono", "kbps",
        "kHz", "Spotify", "YouTube", "Chrome", "Safari", "Pause",
        "Minimal", "Synthwave", "Mopidy", "🌙 Pauliste", "🎶 Pauliste", "📻 Pauliste", "M3U", "Playlist {name}", "{n} like", "{n} likes",
        "likes", "Radio"}  # may be left out of a translation


def markup(text: str) -> set[str]:
    text = re.sub(r"<(script|style|svg)\b.*?</\1>|<!--.*?-->", "<i>", text, flags=re.S)
    found = {" ".join(html.unescape(m).split()) for m in re.findall(r">([^<>]+)<", text)}
    found |= {html.unescape(v) for _, v in re.findall(r'\b(placeholder|aria-label|title|alt)="([^"]+)"', text)}
    return {f for f in found if re.search(r"[A-Za-zÀ-ÿ]{2}", f)}


def in_python(path: Path) -> set[str]:
    return {n.args[0].value for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "tr" and n.args and isinstance(n.args[0], ast.Constant)}


def used() -> set[str]:
    out = set(TEXTS.values()) | set(THEMES.values()) | set(VISUAL_STYLES.values()) | set(REASONS.values()) | {"soiree", "likes"}
    for f in ROOT.glob("*.py"):
        out |= in_python(f)
    app = (ROOT / "app.py").read_text(encoding="utf-8")
    for page in re.findall(r'_HTML = """(.*?)"""', app, flags=re.S):
        out |= markup(page)
    for f in (ROOT / "static").glob("*.html"):
        out |= markup(f.read_text(encoding="utf-8"))
    for f in [*(ROOT / "static").glob("*.js"), *(ROOT / "static").glob("*.mjs"), *(ROOT / "static" / "themes").glob("*.js")]:
        s = f.read_text(encoding="utf-8")
        out |= {json.loads(f'"{m}"') for m in re.findall(r"\btr\(\s*" + STR, s)}
        for one, many in re.findall(r"\btrn\([^\"]*?" + STR + r",\s*" + STR, s):
            out |= {one, many}
        if f.parent.name == "themes":
            for block in re.findall(r"html: `(.*?)`,?\n", s, flags=re.S):
                out |= markup(block)
    return out


@pytest.fixture(autouse=True)
def back_to_french():
    yield
    i18n.set_lang("fr")


@pytest.mark.parametrize("lang", [name for name in i18n.languages() if name != "fr"])
def test_translation_is_complete(lang):
    data = json.loads((ROOT / "locales" / f"{lang}.json").read_text(encoding="utf-8"))
    texts, wanted = data["texts"], used()
    assert sorted(wanted - SAME - set(texts)) == []  # to translate
    assert sorted(set(texts) - wanted) == []  # no longer used
    for fr, there in texts.items():
        assert there and set(re.findall(r"\{\w+\}", there)) == set(re.findall(r"\{\w+\}", fr)), fr
    assert len(data["months"]) == 12


def test_unknown_language_is_refused_with_the_choices():
    with pytest.raises(ValueError, match="en"):
        i18n.set_lang("../x")


def test_language_from_the_environment():
    base = {"HOST_PIN": "1", "PARTY_CODE": "x", "COOKIE_SECRET": "s"}
    assert Settings.from_env(base).ui_lang == "fr"
    assert Settings.from_env({**base, "UI_LANG": ""}).ui_lang == "fr"
    assert Settings.from_env({**base, "UI_LANG": " EN "}).ui_lang == "en"


def test_values_are_filled_once():
    assert i18n.tr("Titre illisible, passé : {track}", track="{track} {x}") == "Titre illisible, passé : {track} {x}"


async def serve(tmp_path, lang):
    fake = FakeMopidy()
    http = httpx.AsyncClient()
    resolver = Resolver(fake, http)
    party = Party(TokenBook(), FairQueue(), resolver, Store(tmp_path / "s.json"))
    settings = Settings(host_pin="1234", party_code="fete", cookie_secret="s", data_dir=str(tmp_path), ui_lang=lang)
    app = create_app(settings, party, Player(party, fake, resolver, []), start_player=False)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver")


async def test_english_instance_speaks_english(tmp_path):
    async with await serve(tmp_path, "en") as c:
        assert "Scan the party" in (await c.get("/")).text  # no code yet
        assert '"lang": "en"' in (await c.get("/i18n.js")).text  # /host needs it without the party's cookie
        await c.get("/?code=fete")
        for path in ("/", "/host", "/historique", "/screen"):
            page = (await c.get(path)).text
            assert '<html lang="en">' in page and "/i18n.js" in page
        assert "Add a track" in (await c.get("/")).text
        script = await c.get("/i18n.js")
        assert (await c.get("/i18n.js", headers={"If-None-Match": script.headers["etag"]})).status_code == 304
        assert (await c.get("/manifest.webmanifest")).json()["lang"] == "en"
        r = await c.post("/api/join", json={"name": ""})
        assert "between 1 and 24" in r.json()["message"]
        await c.post("/api/host/login", json={"pin": "1234"})
        assert {"id": "vinyl", "name": "Vinyl"} in (await c.get("/api/host/state")).json()["themes"]


async def test_french_pages_are_served_as_written(tmp_path):
    async with await serve(tmp_path, "fr") as c:
        await c.get("/?code=fete")
        assert (await c.get("/")).text == (ROOT / "static" / "index.html").read_text(encoding="utf-8")


@pytest.mark.skipif(not shutil.which("node"), reason="node absent")
def test_script_works_in_a_page():
    i18n.set_lang("en")
    code = i18n.script() + """
console.log(JSON.stringify([tr("Ajouté par {name}", { name: "$& {name}" }), trn(0, "jeton", "jetons"), trn(1, "jeton", "jetons"),
  trHtml('<b class="x">En ce moment</b><img alt="QR code de la soirée">'), LOCALE]));"""
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == ["Added by $& {name}", "tokens", "token",
                               '<b class="x">Now playing</b><img alt="Party QR code">', "en-GB"]
