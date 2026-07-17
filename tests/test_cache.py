"""§10: TTL expiry, --refresh semantics (bypass read, still write), --no-cache,
dataclass round-trips including negative results."""
from datetime import datetime, timezone

from spyglass.cache import Cache, quote_from_dict, target_from_dict, to_jsonable
from spyglass.models import PriceTarget, Quote

NOW = datetime(2026, 7, 17, 12, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def mk_cache(tmp_path, **kw):
    clock = kw.pop("clock", FakeClock())
    return Cache(root=tmp_path, now=clock, **kw), clock


def test_roundtrip_and_ttl_expiry(tmp_path):
    cache, clock = mk_cache(tmp_path)
    cache.put("quote:AAPL", {"v": 1})
    hit, val = cache.get("quote:AAPL", ttl_s=100)
    assert hit and val == {"v": 1}
    clock.t += 101                                      # past TTL
    hit, _ = cache.get("quote:AAPL", ttl_s=100)
    assert not hit
    clock.t -= 50                                       # back within TTL
    hit, _ = cache.get("quote:AAPL", ttl_s=100)
    assert hit


def test_refresh_bypasses_read_but_still_writes(tmp_path):
    cache, clock = mk_cache(tmp_path)
    cache.put("target:MSFT", "old")
    fresh, _ = mk_cache(tmp_path, refresh=True)
    fresh._now = clock
    hit, _ = fresh.get("target:MSFT", ttl_s=1e9)
    assert not hit                                      # read bypassed
    fresh.put("target:MSFT", "new")
    again, _ = mk_cache(tmp_path)
    again._now = clock
    hit, val = again.get("target:MSFT", ttl_s=1e9)
    assert hit and val == "new"                         # write happened


def test_no_cache_disables_everything(tmp_path):
    cache, _ = mk_cache(tmp_path, enabled=False)
    cache.put("k", 1)
    hit, _ = cache.get("k", ttl_s=1e9)
    assert not hit
    assert list(tmp_path.iterdir()) == []               # nothing written


def test_corrupt_file_is_a_miss(tmp_path):
    cache, _ = mk_cache(tmp_path)
    cache.put("k", 1)
    next(tmp_path.iterdir()).write_text("{not json")
    hit, _ = cache.get("k", ttl_s=1e9)
    assert not hit


def test_dataclass_serde_roundtrip():
    q = Quote(symbol="AAPL", price=333.26, currency="USD", as_of=NOW)
    q2 = quote_from_dict(to_jsonable(q))
    assert q2 == q
    t = PriceTarget(symbol="AAPL", mean=315.78, median=None, high=400.0, low=215.0,
                    n_analysts=43, currency=None, provider="yfinance", as_of=NOW)
    t2 = target_from_dict(to_jsonable(t))
    assert t2 == t
    assert quote_from_dict(None) is None                # negative results survive
    assert target_from_dict(None) is None


def test_key_sanitization(tmp_path):
    cache, _ = mk_cache(tmp_path)
    cache.put("holdings:BRK.B:10", "x")                 # dots/colons must not break paths
    hit, val = cache.get("holdings:BRK.B:10", ttl_s=1e9)
    assert hit and val == "x"
