from pauliste.ratelimit import RateLimiter


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_sliding_window():
    c = Clock()
    rl = RateLimiter(3, 60, clock=c)
    assert [rl.hit("a") for _ in range(4)] == [True, True, True, False]
    assert rl.hit("b") is True
    c.t = 59.9
    assert rl.hit("a") is False
    c.t = 60.1
    assert rl.hit("a") is True
