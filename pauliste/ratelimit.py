"""In-memory sliding-window rate limiter."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Callable

KEYS = 2000  # beyond, those with nothing left to count are forgotten


class RateLimiter:
    def __init__(self, max_events: int, window_s: float, clock: Callable[[], float] = time.monotonic):
        self.max_events = max_events
        self.window_s = window_s
        self.clock = clock
        self._events: dict[str, deque[float]] = defaultdict(deque)

    def hit(self, key: str) -> bool:
        """Record one event for key; False if the limit is already reached."""
        now = self.clock()
        if len(self._events) > KEYS:
            for k in [k for k, q in self._events.items() if not q or now - q[-1] >= self.window_s]:
                del self._events[k]
        q = self._events[key]
        while q and now - q[0] >= self.window_s:
            q.popleft()
        if len(q) >= self.max_events:
            return False
        q.append(now)
        return True

    def allowed(self, key: str) -> bool:
        """Whether hit() would pass, without recording anything."""
        q = self._events.get(key)
        return not q or sum(self.clock() - t < self.window_s for t in q) < self.max_events

    @property
    def blocking(self) -> bool:
        """Whether someone is refused now."""
        return any(not self.allowed(key) for key in list(self._events))

    def clear(self) -> None:
        self._events.clear()
