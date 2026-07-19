"""Simple on-disk JSON cache with per-entry TTLs.

One JSON file per key under ``~/.cache/fund_analyzer``. Re-runs within the
TTL are fast and avoid hammering Yahoo (rate-limit protection). ``--no-cache``
swaps in :class:`NullCache`, which stores nothing and returns nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger(__name__)

DEFAULT_CACHE_DIR = Path.home() / ".cache" / "fund_analyzer"

#: Holdings change on a disclosure lag — cache for a day.
HOLDINGS_TTL = 24 * 60 * 60.0
#: Quotes/targets move intraday — cache for 15 minutes.
QUOTE_TTL = 15 * 60.0


class CacheLike(Protocol):
    """Duck type shared by :class:`Cache` and :class:`NullCache`."""

    def get(self, key: str, ttl: float) -> Any | None:
        """Return the cached value for ``key`` if younger than ``ttl`` seconds."""
        ...  # pragma: no cover

    def set(self, key: str, value: Any) -> None:
        """Store a JSON-serializable ``value`` under ``key``."""
        ...  # pragma: no cover


class Cache:
    """File-per-key JSON cache. Corrupt or expired entries read as misses."""

    def __init__(self, directory: Path = DEFAULT_CACHE_DIR) -> None:
        self.directory = directory

    def _path(self, key: str) -> Path:
        # The readable prefix is lossy ("ES=F" and "ES^F" both sanitize to
        # "ES_F"), so a short digest of the raw key keeps files collision-free.
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", key)[:80]
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
        return self.directory / f"{safe}-{digest}.json"

    def get(self, key: str, ttl: float) -> Any | None:
        """Return the value stored under ``key`` if present and fresh, else None."""
        path = self._path(key)
        try:
            with open(path, encoding="utf-8") as fh:
                entry = json.load(fh)
            timestamp = float(entry["ts"])
            if time.time() - timestamp > ttl:
                log.debug("cache expired: %s", key)
                return None
            log.debug("cache hit: %s", key)
            return entry["data"]
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError):
            log.debug("cache entry unreadable, ignoring: %s", path)
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            return None

    def set(self, key: str, value: Any) -> None:
        """Write ``value`` under ``key`` (atomic replace; failures are non-fatal)."""
        path = self._path(key)
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"ts": time.time(), "data": value}, fh)
            os.replace(tmp, path)
        except (OSError, TypeError, ValueError):
            # A broken cache must never break a run.
            log.debug("cache write failed for %s", key, exc_info=True)


class NullCache:
    """Cache that stores nothing — used for ``--no-cache``."""

    def get(self, key: str, ttl: float) -> Any | None:
        """Always a miss."""
        return None

    def set(self, key: str, value: Any) -> None:
        """Discard the value."""
