"""Configuration: env keys, TTLs, limits, paths (§3, §10). Env is read directly."""
from __future__ import annotations

import os
from pathlib import Path

import platformdirs

# --- cache (phase 2 uses these; defined here as the single source of truth) ---
CACHE_DIR = Path(platformdirs.user_cache_dir("spyglass"))
TTL_HOLDINGS_S = 24 * 3600
TTL_TARGETS_S = 12 * 3600
TTL_QUOTES_S = 15 * 60

# --- politeness (§10) ---
SLEEP_MIN_S = 0.25
SLEEP_MAX_S = 0.60
BACKOFF_BASE_S = 1.0
BACKOFF_FACTOR = 2.0
BACKOFF_MAX_TRIES = 3
NETWORK_CALL_CEILING = 150

# --- limits ---
TOP_N_DEFAULT = 10
TOP_N_CAP = 25
MIN_ANALYSTS_DEFAULT = 1
LOW_CONFIDENCE_BELOW = 3        # n_analysts < 3 -> low_confidence flag
SUSPECT_ABS_UPSIDE = 3.0        # |upside| > 300% -> suspect

# --- optional provider keys (presence activates the adapter) ---
def fmp_key() -> str | None:
    return os.environ.get("SPYGLASS_FMP_KEY") or None


def finnhub_key() -> str | None:
    return os.environ.get("SPYGLASS_FINNHUB_KEY") or None
