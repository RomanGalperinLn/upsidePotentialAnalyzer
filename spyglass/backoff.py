"""Small retry helper (§3, §10): exponential backoff + jitter, max 3 tries.

Retries only on retryable signals (HTTP 429/5xx via an exception filter, or
network-ish exceptions). Everything else raises immediately.
"""
from __future__ import annotations

import logging
import random
import time
from typing import Callable, TypeVar

from spyglass import config

log = logging.getLogger("spyglass.backoff")

T = TypeVar("T")


def retryable_http(exc: Exception) -> bool:
    """True for connection errors and HTTP 429/5xx-ish failures."""
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status is not None:
        return status == 429 or 500 <= status < 600
    name = type(exc).__name__.lower()
    return any(k in name for k in ("timeout", "connect", "network", "transport"))


def with_backoff(fn: Callable[[], T], *, what: str = "call",
                 is_retryable: Callable[[Exception], bool] = retryable_http,
                 max_tries: int = config.BACKOFF_MAX_TRIES,
                 base: float = config.BACKOFF_BASE_S,
                 factor: float = config.BACKOFF_FACTOR,
                 sleep: Callable[[float], None] = time.sleep) -> T:
    delay = base
    last: Exception | None = None
    for attempt in range(1, max_tries + 1):
        try:
            return fn()
        except Exception as exc:                      # noqa: BLE001 — filtered below
            last = exc
            if attempt == max_tries or not is_retryable(exc):
                raise
            wait = delay * (0.7 + 0.6 * random.random())      # jitter ±30%
            log.warning("%s failed (%s); retry %d/%d in %.1fs",
                        what, exc, attempt, max_tries - 1, wait)
            sleep(wait)
            delay *= factor
    raise last  # type: ignore[misc]  # unreachable
