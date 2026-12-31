# Navidrome source Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Pauliste uses a Navidrome server the way it uses the Subsonic one, both at once.

**Architecture:** the Mopidy image builds `mopidy_navidrome`, a renamed copy of the patched `mopidy_subidy`, whose
tracks are `navidrome:song:<id>`. The app picks the server from that prefix. `Track.source` stays `"subsonic"`.

**Tech Stack:** Python 3.13, Mopidy 4, Mopidy-Subidy 1.1.0, FastAPI, httpx, pytest.

**Spec:** docs/superpowers/specs/2026-12-31-navidrome-source-design.md

## Global Constraints

- `NAVIDROME_URL`, `NAVIDROME_USER`, `NAVIDROME_PASSWORD` optional; empty = nothing changes.
- `subidy:` addresses stay valid. No new container, no new guest button.
- Public repository: no real address or login anywhere. Local branch only, no push.

## Review Focus

- One server returns 10+ hits: the other's still show (Task 2).
- One server is down when Mopidy starts: Mopidy starts, the other works (Task 1).
- Only Navidrome is configured: loudness, covers and shares work without any `SUBSONIC_*` (Tasks 2, 3).
- Both servers use the same song id: cover and loudness come from the right one (Tasks 2, 3).
- Both servers are down: two distinct warnings (Task 2).

### Task 1: Mopidy image

**Files:** create `deploy/mopidy/navidrome/{fork_subidy.py,pyproject.toml}`; modify `deploy/mopidy/{patch_subidy.py,Dockerfile,entrypoint.sh,mopidy.conf.template}`; test `tests/test_deploy.py`

**Produces:** extension and scheme `navidrome`; `fork(source: Path, target: Path) -> None`.

- [ ] Tests: `patch()` removes the `exit()` of a failed ping and refuses a source without it; `fork()` on a miniature
  package leaves no `subidy` except the `Mopidy-Subidy` version lookup, and raises `SystemExit` when a marker
  (`PREFIX = "subidy"`, `config["subidy"]`, `uri_schemes = ["subidy"]`, `ext_name = "subidy"`, `[subidy]`) is missing;
  entrypoint gives `[navidrome] enabled = true` only with `NAVIDROME_URL`.
- [ ] Run `uv run --frozen pytest -q tests/test_deploy.py`: the new ones fail. Implement. They pass.
- [ ] Fork the real Mopidy-Subidy 1.1.0 and check the result.

### Task 2: App

**Files:** modify `pauliste/{config,links,mopidy,resolve,party,art,health,app}.py`, `pauliste/locales/en.json`,
`pauliste/static/host.js`, `scripts/try_resolve.py`, `tests/fakes.py`; tests `test_{links,mopidy,resolve,art,health}.py`

**Produces:** `Resolver(mopidy, http, subsonic=None, navidrome=None)`, `ArtFinder(http, subsonic=None, navidrome=None)`,
`Health(http, subsonic, status_dir, clock=time.time, navidrome=None)`, `parse_link(text, subsonic_url=None, navidrome_url=None)`
with kind `navidrome_share`; `SEARCH_SOURCES: dict[str, list[str]]`, `"subsonic": ["navidrome:", "subidy:"]`;
warnings `navidrome_down`, `navidrome_login`.

- [ ] Tests: one search call for both prefixes; servers alternate (12 + 12 hits gives 5 + 5); a duplicate keeps the
  `navidrome:` one; `navidrome:song:x` accepted by `resolve_uri`; share, cover and ping go to the matching server;
  both down gives both warnings; `navidrome:playlist:x` accepted as a playlist; settings read from the environment.
- [ ] Run those files: the new ones fail. Implement. They pass.

### Task 3: Loudness

**Files:** modify `deploy/mopidy/loudness.py`, `pauliste/loudness.py`; test `tests/test_loudness.py`

- [ ] Tests: a `navidrome:song:` track is measured from `NAVIDROME_URL` with no `SUBSONIC_*` set, and the app finds
  the result; the same id on both servers gives two results; a track whose server is not configured is skipped.
- [ ] Fail, implement, pass.

### Task 4: Documentation and full check

- [ ] Settings and sources in `README.md`, `README.fr.md`, both `deploy/*.env.example`.
- [ ] `uv run --frozen pytest -q` and `node --test "tests/js/*.test.mjs"` pass. Commit.
- [ ] Not possible on this Mac (no Docker): image build and a try with a real Navidrome, to agree with the owner.
