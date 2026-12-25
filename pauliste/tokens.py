"""Per-guest token balances with lazy, time-based refill."""

from __future__ import annotations

import time
from typing import Callable


class TokenBook:
    def __init__(
        self,
        initial: int = 3,
        refill_seconds: float = 1200,
        cap: int = 5,
        clock: Callable[[], float] = time.time,
    ):
        self.initial = initial
        self.refill_seconds = refill_seconds
        self.cap = cap
        self._clock = clock
        # guest id -> [balance, last_refill]
        self._accounts: dict[str, list[float]] = {}

    def _account(self, gid: str) -> list[float]:
        now = self._clock()
        acc = self._accounts.get(gid)
        if acc is None:
            acc = [self.initial, now]
            self._accounts[gid] = acc
        balance, last = acc
        if balance >= self.cap:
            acc[1] = now  # time spent full does not count
            return acc
        n = int((now - last) // self.refill_seconds)
        if n > 0:
            acc[0] = min(self.cap, balance + n)
            acc[1] = last + n * self.refill_seconds
        if acc[0] >= self.cap:
            acc[1] = now
        return acc

    def balance(self, gid: str) -> int:
        return int(self._account(gid)[0])

    def seconds_to_next(self, gid: str) -> int | None:
        balance, last = self._account(gid)
        if balance >= self.cap:
            return None
        return int(round(last + self.refill_seconds - self._clock()))

    def spend(self, gid: str) -> bool:
        acc = self._account(gid)
        if acc[0] <= 0:
            return False
        acc[0] -= 1
        return True

    def refund(self, gid: str) -> None:
        self.grant(gid, 1)

    def grant(self, gid: str, n: int) -> None:
        acc = self._account(gid)
        acc[0] = max(0, acc[0] + n)

    def forget(self, gid: str) -> None:
        self._accounts.pop(gid, None)

    def configure(self, initial: int, refill_seconds: float, cap: int) -> None:
        for gid in list(self._accounts):
            self._account(gid)
        self.initial = initial
        self.refill_seconds = refill_seconds
        self.cap = cap
        for acc in self._accounts.values():
            if acc[0] > cap:
                acc[0] = cap

    def to_dict(self) -> dict:
        return {
            "initial": self.initial,
            "refill_seconds": self.refill_seconds,
            "cap": self.cap,
            "accounts": {gid: list(acc) for gid, acc in self._accounts.items()},
        }

    @classmethod
    def from_dict(cls, d: dict, clock: Callable[[], float] = time.time) -> "TokenBook":
        book = cls(d["initial"], d["refill_seconds"], d["cap"], clock)
        book._accounts = {gid: list(acc) for gid, acc in d["accounts"].items()}
        return book
