"""Figures about one evening, or all of them, from the history."""

from __future__ import annotations

from collections import Counter, defaultdict

from .match import _words

TOP = 5
SLOT_S = 1800
MAX_SLOTS = 24  # a very long evening gets wider slots
EVENINGS_SHOWN = 20
MIN_TRACKS = 2  # one lucky track does not make a favourite


def song_of(row: dict) -> str:
    """The same song, whichever source it came from."""
    return "".join(_words(row["title"])) + "|" + "".join(_words(row["artist"]))


def heard_s(row: dict) -> float:
    """A pause makes a play longer than its track."""
    lasted = max(0.0, (row["ended_at"] or row["played_at"]) - row["played_at"])
    return min(lasted, row["duration_ms"] / 1000) if row["duration_ms"] else lasted


def slots(rows: list[dict], liked: Counter) -> dict:
    """Tracks and likes of the tracks started in each slot."""
    size = SLOT_S
    first, last = rows[0]["played_at"], rows[-1]["played_at"]
    while last // size - first // size >= MAX_SLOTS:
        size *= 2
    start = int(first // size)
    out = [{"at": (start + n) * size, "tracks": 0, "likes": 0} for n in range(int(last // size) - start + 1)]
    for r in rows:
        slot = out[int(r["played_at"] // size) - start]
        slot["tracks"] += 1
        slot["likes"] += liked[r["id"]]
    return {"size_s": size, "slots": out}


def by_evening(rows: list[dict], liked: Counter) -> dict:
    out: dict[int, dict] = {}
    for r in rows:
        slot = out.setdefault(r["evening"], {"at": r["played_at"], "tracks": 0, "likes": 0})
        slot["tracks"] += 1
        slot["likes"] += liked[r["id"]]
    return {"size_s": None, "slots": list(out.values())[-EVENINGS_SHOWN:]}


def compute(rows: list[dict], likes: list[dict], names: dict[str, str], everything: bool = False) -> dict | None:
    """rows: tracks played, oldest first. likes: {guest_id, play_id}. names: the guests' current names."""
    if not rows:
        return None
    plays = {r["id"]: r for r in rows}
    likes = [x for x in likes if x["play_id"] in plays]
    liked = Counter(x["play_id"] for x in likes)
    known = {r["guest_id"]: r["guest_name"] for r in rows if r["guest_id"] and r["guest_name"]} | names

    songs: dict[str, dict] = {}
    fans, evenings = defaultdict(set), defaultdict(set)
    for r in rows:
        songs[song_of(r)] = r  # the latest play
        evenings[song_of(r)].add(r["evening"])
    for x in likes:
        fans[song_of(plays[x["play_id"]])].add(x["guest_id"])

    def ranking(groups: dict[str, set], at_least: int = 1) -> list[dict]:
        top = sorted((s for s in groups if len(groups[s]) >= at_least), key=lambda s: -len(groups[s]))[:TOP]
        return [{"title": songs[s]["title"], "artist": songs[s]["artist"], "count": len(groups[s])} for s in top]

    artists, written = Counter(), {}
    for r in rows:
        key = "".join(_words(r["artist"] or ""))
        if key:
            artists[key] += 1
            written[key] = r["artist"]

    added = Counter(r["guest_id"] for r in rows if r["guest_id"])
    received = Counter()
    for x in likes:
        owner = plays[x["play_id"]]["guest_id"]
        if owner and owner != x["guest_id"]:  # liking one's own tracks does not count
            received[owner] += 1
    given = Counter(x["guest_id"] for x in likes)
    fair = [g for g in added if added[g] >= MIN_TRACKS and received[g]]
    favourite = max(fair, key=lambda g: (received[g] / added[g], received[g]), default=None)
    generous = given.most_common(1)[0][0] if given else None

    def name(guest: str | None) -> str | None:
        return known.get(guest, "?") if guest else None

    return {
        "tracks": len(rows),
        "seconds": round(sum(heard_s(r) for r in rows)),
        "guests": len(set(added) | set(given)),
        "likes": len(likes),
        "chosen": sum(added.values()),
        "evenings": len({r["evening"] for r in rows}),
        "started_at": rows[0]["played_at"],
        "ended_at": rows[-1]["ended_at"],
        "timeline": by_evening(rows, liked) if everything else slots(rows, liked),
        "liked": ranking(fans),
        "artists": [{"name": written[a], "count": n} for a, n in artists.most_common(TOP)],
        "people": [{"name": name(g), "tracks": n, "likes": received[g]} for g, n in
                   sorted(added.items(), key=lambda x: (-x[1], -received[x[0]]))],
        "favourite": name(favourite),
        "generous": name(generous),
        "returning": ranking(evenings, 2) if everything else [],
    }
