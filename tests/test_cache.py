"""Tests for the on-disk JSON cache (all against a tmp_path directory)."""

from __future__ import annotations

import json

from fund_analyzer.cache import Cache, NullCache


class TestCache:
    def test_roundtrip(self, tmp_path):
        cache = Cache(tmp_path)
        cache.set("quote:AAPL", {"price": 100.0})
        assert cache.get("quote:AAPL", ttl=60) == {"price": 100.0}

    def test_miss_when_absent(self, tmp_path):
        assert Cache(tmp_path).get("quote:NOPE", ttl=60) is None

    def test_expired_entry_is_a_miss(self, tmp_path):
        cache = Cache(tmp_path)
        cache.set("quote:AAPL", {"price": 100.0})
        path = cache._path("quote:AAPL")
        entry = json.loads(path.read_text())
        entry["ts"] -= 10_000  # age the entry far past any TTL we test
        path.write_text(json.dumps(entry))
        assert cache.get("quote:AAPL", ttl=60) is None

    def test_fresh_entry_within_ttl(self, tmp_path):
        cache = Cache(tmp_path)
        cache.set("holdings:QQQ", [{"symbol": "AAPL", "weight": 0.08}])
        assert cache.get("holdings:QQQ", ttl=86400) is not None

    def test_corrupt_entry_is_a_miss(self, tmp_path):
        cache = Cache(tmp_path)
        cache.set("quote:AAPL", {"price": 1})
        cache._path("quote:AAPL").write_text("{not json")
        assert cache.get("quote:AAPL", ttl=60) is None

    def test_key_sanitization(self, tmp_path):
        cache = Cache(tmp_path)
        cache.set("quote:BRK.B/odd:chars", 1)
        assert cache.get("quote:BRK.B/odd:chars", ttl=60) == 1
        # Everything lives directly inside the cache dir (no path traversal).
        assert all(p.parent == tmp_path for p in tmp_path.iterdir())

    def test_sanitization_collisions_stay_distinct(self, tmp_path):
        # "ES=F" and "ES^F" sanitize to the same readable prefix; the digest
        # suffix must keep them separate entries.
        cache = Cache(tmp_path)
        cache.set("quote:ES=F", "futures")
        cache.set("quote:ES^F", "index")
        assert cache.get("quote:ES=F", ttl=60) == "futures"
        assert cache.get("quote:ES^F", ttl=60) == "index"

    def test_write_failure_is_nonfatal(self, tmp_path):
        target = tmp_path / "not_a_dir"
        target.write_text("file blocks mkdir")
        cache = Cache(target)
        cache.set("quote:AAPL", {"price": 1})  # must not raise
        assert cache.get("quote:AAPL", ttl=60) is None


class TestNullCache:
    def test_stores_nothing(self):
        cache = NullCache()
        cache.set("quote:AAPL", {"price": 100.0})
        assert cache.get("quote:AAPL", ttl=10**9) is None
