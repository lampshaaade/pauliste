from pauliste.fairqueue import FairQueue
from pauliste.models import QueueItem, Track

_t = [0.0]


def item(name: str, guest: str) -> QueueItem:
    _t[0] += 1
    return QueueItem(name, Track(f"spotify:track:{name}", name, "x", "spotify"), guest, _t[0])


def ids(q: FairQueue) -> list[str]:
    return [i.id for i in q.ordered()]


def setup_abc() -> FairQueue:
    q = FairQueue()
    for n in ["a1", "a2", "a3", "a4", "a5"]:
        q.add(item(n, "A"))
    for n in ["b1", "b2"]:
        q.add(item(n, "B"))
    q.add(item("c1", "C"))
    return q


def test_round_robin():
    assert ids(setup_abc()) == ["a1", "b1", "c1", "a2", "b2", "a3", "a4", "a5"]


def test_newcomer_after_plays():
    q = setup_abc()
    assert q.pop_next().id == "a1"
    assert q.pop_next().id == "b1"
    q.add(item("d1", "D"))
    assert ids(q) == ["c1", "d1", "a2", "b2", "a3", "a4", "a5"]
    assert q.played_count("A") == 1


def test_remove_reorders():
    q = setup_abc()
    removed = q.remove("a2")
    assert removed.id == "a2"
    assert ids(q) == ["a1", "b1", "c1", "a3", "b2", "a4", "a5"]
    assert q.remove("nope") is None


def test_pop_empty():
    assert FairQueue().pop_next() is None


def test_replace_track():
    q = setup_abc()
    t = Track("youtube:video:x", "a3", "x", "youtube")
    q.replace_track("a3", t)
    assert [i for i in q.ordered() if i.id == "a3"][0].track == t


def test_dict_roundtrip_keeps_played_counts():
    q = setup_abc()
    q.pop_next()
    q2 = FairQueue.from_dict(q.to_dict())
    assert ids(q2) == ids(q)
    assert q2.played_count("A") == 1


def test_take_counts_as_played():
    q = FairQueue()
    for name, g in (("a0", "A"), ("a1", "A"), ("b2", "B")):
        q.add(item(name, g))
    assert [i.id for i in q.ordered()] == ["a0", "b2", "a1"]
    assert q.take("a0").id == "a0" and q.played_count("A") == 1
    assert q.take("zz") is None
    assert [i.id for i in q.ordered()] == ["b2", "a1"]
