# Synchronised scenes on the screen: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: superpowers:executing-plans, task by task.

**Goal:** scenes cut on the beat for tracks without a clip, in a window of their own if wanted, copied in time on other computers.
**Architecture:** the server serves a private folder and relays the orders of one leading page; every screen plays its own files.
**Spec:** docs/superpowers/specs/2026-12-31-scenes-visualizer-design.md

## Global constraints
- `SCENES_DIR` empty: nothing changes. No film, list or title of a work in this repository, tests included.
- Films, list and orders need the PIN (`player` or `host` cookie). Visualizer off: no computing, no download.
- Cache: 1.5 GB at most, unless everything is kept on the device.

## Review focus
- A guest with the party code only asks for a film: 401. A name such as `../x`: 404.
- The leading page disappears: another one leads. Two pages with the sound: one leads.
- The network drops: the copy goes on alone after 10 s, then follows again.
- A film refused or late: another of the three. The visualizer closed while films load: downloads stop.

## Tasks
1. **Server, films** (`pauliste/scenes.py`, `config.py`, `app.py`, `tests/test_scenes.py`): `Scenes(folder).plans() -> list`, `.file(id) -> Path | None`; `GET /api/scenes`, `GET /api/scenes/{id}`; `scenes: bool` in the public state.
2. **Server, orders** (same files): `Screens.join(lead, sound) -> Screen`, `.leave`, `.cue(screen, dict) -> bool`; WebSocket `/api/screens` (`hello`, `ping`/`pong`, `lead`, `cue`).
3. **Scenes in the page** (`static/scenes/*.mjs`): tempo, choice of shots, drawing, cache, loaded at the first use; `visualizer.js` hands over when the track has no clip.
4. **Orders in the page** (`static/scenes/link.mjs`): clock by round trip, orders sent about 1 s ahead, played at the server's time; clips follow too.
5. **Window, copy, options** (`screen.html`, `screen.js`): detach, `?copie`, full screen, offset with its test card, keep everything.
6. **Texts and docs**: English strings, both READMEs, `.env.example`, `compose.yml`.
7. **Checks**: two browsers, gap between cuts measured; network cut; leak check.
