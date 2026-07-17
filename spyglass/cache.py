"""Disk cache (§10): one small JSON file per key under the platform cache dir.

Keys: ``holdings:{fund}:{top_n}``, ``target:{symbol}``, ``quote:{symbol}``.
(The spec named ``holdings:{fund}``; top_n is part of the key because a cached
top-10 answer is NOT a valid answer to --top 15 — correctness over literalism,
noted in DECISIONS.md.)

Negative results (target=None → no coverage) are cached too: "we asked and there
was nothing" is real information with the same TTL.

Semantics: ``refresh=True`` bypasses reads but still writes; ``enabled=False``
disables the cache entirely.
"""
from __future__ import annotations

import dataclasses
import json
import re
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

from spyglass import config
from spyglass.models import Holding, PriceTarget, Quote

_SAFE = re.compile(r"[^A-Za-z0-9._=^-]")


class Cache:
    def __init__(self, root: Path | None = None, enabled: bool = True,
                 refresh: bool = False, now=time.time) -> None:
        self.root = root or config.CACHE_DIR
        self.enabled = enabled
        self.refresh = refresh
        self._now = now
        if self.enabled:
            self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        return self.root / (_SAFE.sub("_", key) + ".json")

    def get(self, key: str, ttl_s: float) -> tuple[bool, Any]:
        """Returns (hit, value). refresh/disabled -> always a miss."""
        if not self.enabled or self.refresh:
            return False, None
        p = self._path(key)
        if not p.exists():
            return False, None
        try:
            blob = json.loads(p.read_text())
        except (OSError, json.JSONDecodeError):
            return False, None
        if self._now() - blob.get("stored_at", 0) > ttl_s:
            return False, None
        return True, blob.get("value")

    def put(self, key: str, value: Any) -> None:
        if not self.enabled:
            return
        blob = {"stored_at": self._now(), "value": value}
        try:
            self._path(key).write_text(json.dumps(blob, default=_json_default))
        except OSError:
            pass                                       # cache write failure is never fatal


# ---------------- dataclass (de)serialization ----------------

def _json_default(o: Any):
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    raise TypeError(f"unserializable: {type(o)}")


def to_jsonable(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {k: to_jsonable(v) for k, v in dataclasses.asdict(obj).items()}
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, list):
        return [to_jsonable(x) for x in obj]
    if isinstance(obj, dict):
        return {k: to_jsonable(v) for k, v in obj.items()}
    return obj


def quote_from_dict(d: dict | None) -> Quote | None:
    if d is None:
        return None
    return Quote(symbol=d["symbol"], price=d["price"], currency=d["currency"],
                 as_of=datetime.fromisoformat(d["as_of"]))


def target_from_dict(d: dict | None) -> PriceTarget | None:
    if d is None:
        return None
    return PriceTarget(symbol=d["symbol"], mean=d["mean"], median=d.get("median"),
                       high=d.get("high"), low=d.get("low"),
                       n_analysts=d.get("n_analysts"), currency=d.get("currency"),
                       provider=d["provider"], as_of=datetime.fromisoformat(d["as_of"]))


def holding_from_dict(d: dict) -> Holding:
    return Holding(raw_symbol=d.get("raw_symbol"), symbol=d.get("symbol"),
                   name=d["name"], weight=d["weight"], asset_class=d["asset_class"])
