import json

from pauliste.store import Store


def test_store_missing_returns_none(tmp_path):
    assert Store(tmp_path / "s.json").load() is None


def test_store_atomic_save(tmp_path):
    p = tmp_path / "sub" / "s.json"
    s = Store(p)
    s.save({"a": 1, "é": "ü"})
    assert s.load() == {"a": 1, "é": "ü"}
    s.save({"a": 2})
    assert json.loads(p.read_text(encoding="utf-8")) == {"a": 2}
    assert [f.name for f in p.parent.iterdir()] == ["s.json"]  # no temp file left
