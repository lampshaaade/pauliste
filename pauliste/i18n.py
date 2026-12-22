"""Interface language, one for the whole instance (UI_LANG).

French is the source: every text is written in French in the code and is the key of its
translation in locales/<lang>.json. A text without a translation shows in French. To add a
language, copy locales/en.json and translate the values: UI_LANG then accepts it.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path

FOLDER = Path(__file__).parent / "locales"
STATIC = Path(__file__).parent / "static"
SOURCE = {
    "locale": "fr-FR",
    "months": ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
               "novembre", "décembre"],
    "texts": {},
}
# What a page shows: the text between two tags, and these attributes.
_TEXT = re.compile(r">([^<>]+)<")
_ATTR = re.compile(r'\b(placeholder|aria-label|title|alt)="([^"]+)"')

_lang = "fr"
_data: dict = SOURCE


def languages() -> list[str]:
    return ["fr", *sorted(p.stem for p in FOLDER.glob("*.json"))]


def set_lang(lang: str) -> None:
    global _lang, _data
    if lang not in languages():
        raise ValueError(f"UI_LANG : « {lang} » inconnu / unknown ({', '.join(languages())})")
    _data = SOURCE if lang == "fr" else json.loads((FOLDER / f"{lang}.json").read_text(encoding="utf-8"))
    _lang = lang


def lang() -> str:
    return _lang


def tr(fr: str, **values) -> str:
    """The text in the interface language, {name} replaced by its value."""
    text = _data["texts"].get(fr, fr)
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m[1], m[0])), text)


def date(d) -> str:
    return f"{d.day} {_data['months'][d.month - 1]} {d.year}"


def translate_html(page: str) -> str:
    def text(m: re.Match) -> str:
        key = " ".join(html.unescape(m[1]).split())
        if key not in _data["texts"]:
            return m[0]
        before, after = m[1][: len(m[1]) - len(m[1].lstrip())], m[1][len(m[1].rstrip()):]
        return f">{before}{html.escape(tr(key), quote=False)}{after}<"

    def attr(m: re.Match) -> str:
        return f'{m[1]}="{html.escape(tr(html.unescape(m[2])))}"'

    if _lang == "fr":
        return page
    return _ATTR.sub(attr, _TEXT.sub(text, page)).replace('<html lang="fr">', f'<html lang="{_lang}">')


def script() -> str:
    """/i18n.js: the texts, then the functions the pages use."""
    data = json.dumps({"lang": _lang, "locale": _data["locale"], "texts": _data["texts"]}, ensure_ascii=False)
    return f"globalThis.PAULISTE_I18N = {data};\n" + (STATIC / "i18n.js").read_text(encoding="utf-8")
