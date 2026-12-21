from pauliste.tokens import TokenBook


class Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def book(clock):
    return TokenBook(initial=3, refill_seconds=1200, cap=5, clock=clock)


def test_new_guest_has_initial():
    assert book(Clock()).balance("a") == 3


def test_refill_one_per_interval():
    c = Clock()
    b = book(c)
    for _ in range(3):
        assert b.spend("a")
    assert b.balance("a") == 0
    c.t += 1200
    assert b.balance("a") == 1
    c.t += 1199
    assert b.balance("a") == 1
    c.t += 1
    assert b.balance("a") == 2


def test_refill_capped():
    c = Clock()
    b = book(c)
    b.balance("a")
    c.t += 10 * 3600
    assert b.balance("a") == 5


def test_no_banking_while_full():
    c = Clock()
    b = book(c)
    b.balance("a")
    c.t += 2 * 3600
    assert b.balance("a") == 5
    assert b.spend("a")
    assert b.balance("a") == 4
    c.t += 1199
    assert b.balance("a") == 4
    c.t += 1
    assert b.balance("a") == 5


def test_spend_at_zero_fails():
    b = book(Clock())
    for _ in range(3):
        b.spend("a")
    assert b.spend("a") is False
    assert b.balance("a") == 0


def test_refund_and_grant_may_exceed_cap():
    c = Clock()
    b = book(c)
    c.t += 10 * 3600
    b.balance("a")
    c.t += 10 * 3600
    assert b.balance("a") == 5
    b.refund("a")
    assert b.balance("a") == 6
    b.grant("a", 2)
    assert b.balance("a") == 8


def test_seconds_to_next():
    c = Clock()
    b = book(c)
    c.t += 4000
    b.balance("a")  # 3 at join; refill clock running
    b.spend("a")
    assert b.seconds_to_next("a") is not None
    c2 = Clock()
    b2 = book(c2)
    b2.spend("a")
    assert b2.seconds_to_next("a") == 1200
    c2.t += 200
    assert b2.seconds_to_next("a") == 1000
    b3 = TokenBook(initial=5, refill_seconds=1200, cap=5, clock=Clock())
    assert b3.seconds_to_next("a") is None


def test_configure_applies_to_existing():
    c = Clock()
    b = book(c)
    assert b.balance("a") == 3
    b.configure(initial=3, refill_seconds=600, cap=2)
    assert b.balance("a") == 2
    b.spend("a")
    c.t += 600
    assert b.balance("a") == 2


def test_dict_roundtrip():
    c = Clock()
    b = book(c)
    b.spend("a")
    b.grant("b", 1)
    c.t += 100
    b2 = TokenBook.from_dict(b.to_dict(), clock=c)
    assert b2.balance("a") == 2
    assert b2.balance("b") == 4
    assert b2.seconds_to_next("a") == 1100
    assert (b2.initial, b2.refill_seconds, b2.cap) == (3, 1200, 5)
