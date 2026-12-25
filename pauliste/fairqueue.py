"""Round-robin queue: each guest gets a turn, in the order they added tracks.

A guest's k-th pending item (k from 0, by added_at) sorts at
(played_count(guest) + k, added_at). Newcomers therefore go before guests who
have already been played; ties go to whoever added first.

The pinned item (already loaded for the next turn) stays first whatever comes in: a newcomer
goes second at best, and the next track never changes once it is being prepared.
"""

from __future__ import annotations

from dataclasses import replace

from .models import QueueItem, Track


class FairQueue:
    def __init__(self) -> None:
        self._items: list[QueueItem] = []
        self._played: dict[str, int] = {}
        self.pinned: str | None = None

    def pin(self, item_id: str) -> None:
        """Keep this item first until it leaves the queue (ignored if it is not queued)."""
        if any(it.id == item_id for it in self._items):
            self.pinned = item_id

    def add(self, item: QueueItem) -> None:
        self._items.append(item)

    def remove(self, item_id: str) -> QueueItem | None:
        for i, it in enumerate(self._items):
            if it.id == item_id:
                if item_id == self.pinned:
                    self.pinned = None
                return self._items.pop(i)
        return None

    def ordered(self) -> list[QueueItem]:
        per_guest: dict[str | None, int] = {}
        keyed = []
        for it in sorted(self._items, key=lambda x: x.added_at):
            k = per_guest.get(it.guest_id, 0)
            per_guest[it.guest_id] = k + 1
            keyed.append(((self.played_count(it.guest_id) + k, it.added_at), it))
        keyed.sort(key=lambda kv: (kv[1].id != self.pinned, kv[0]))
        return [it for _, it in keyed]

    def pop_next(self) -> QueueItem | None:
        order = self.ordered()
        if not order:
            return None
        return self.take(order[0].id)

    def take(self, item_id: str) -> QueueItem | None:
        """Remove an item because it is being played."""
        item = self.remove(item_id)
        if item and item.guest_id is not None:
            self._played[item.guest_id] = self._played.get(item.guest_id, 0) + 1
        return item

    def played_count(self, gid: str | None) -> int:
        return self._played.get(gid, 0) if gid is not None else 0

    def forget(self, gid: str) -> None:
        """A guest is gone: their waiting items and their turns played."""
        for it in [i for i in self._items if i.guest_id == gid]:
            self.remove(it.id)
        self._played.pop(gid, None)

    def replace_track(self, item_id: str, track: Track) -> None:
        for i, it in enumerate(self._items):
            if it.id == item_id:
                self._items[i] = replace(it, track=track)
                return

    def __len__(self) -> int:
        return len(self._items)

    def to_dict(self) -> dict:
        return {"items": [it.to_dict() for it in self._items], "played": dict(self._played)}

    @classmethod
    def from_dict(cls, d: dict) -> "FairQueue":
        q = cls()
        q._items = [QueueItem.from_dict(x) for x in d["items"]]
        q._played = dict(d["played"])
        return q
