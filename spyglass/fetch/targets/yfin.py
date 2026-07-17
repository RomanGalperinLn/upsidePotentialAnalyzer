"""Default keyless target provider: yfinance (§8).

Shape verified on yfinance 1.2.0 (DECISIONS.md): `analyst_price_targets` is a
flat dict {current, high, low, mean, median} with NO analyst count / currency /
timestamp. Count comes from info['numberOfAnalystOpinions']; currency is left
None (provider does not state it — presumed listing currency); as_of is the
fetch time, documented as such.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from spyglass.models import PriceTarget

log = logging.getLogger("spyglass.targets.yfin")


class YFinanceTargets:
    name = "yfinance"

    def __init__(self, ticker_factory=None) -> None:
        self._factory = ticker_factory

    def get_target(self, symbol: str) -> PriceTarget | None:
        import yfinance as yf
        t = (self._factory or yf.Ticker)(symbol)
        mean = median = high = low = None
        try:
            apt = t.analyst_price_targets or {}
            mean = apt.get("mean")
            median = apt.get("median")
            high = apt.get("high")
            low = apt.get("low")
        except Exception as exc:                      # noqa: BLE001 — fall back to info
            log.debug("analyst_price_targets failed for %s: %s", symbol, exc)

        n_analysts = None
        info = {}
        try:
            info = t.info or {}
            n_analysts = info.get("numberOfAnalystOpinions")
        except Exception as exc:                      # noqa: BLE001 — count stays unknown
            log.debug("info failed for %s: %s", symbol, exc)

        if mean is None:                              # per-field fallback to info keys
            mean = info.get("targetMeanPrice")
            median = median if median is not None else info.get("targetMedianPrice")
            high = high if high is not None else info.get("targetHighPrice")
            low = low if low is not None else info.get("targetLowPrice")
        if mean is None:                              # a mean is required (§8)
            return None
        return PriceTarget(
            symbol=symbol, mean=float(mean),
            median=float(median) if median is not None else None,
            high=float(high) if high is not None else None,
            low=float(low) if low is not None else None,
            n_analysts=int(n_analysts) if n_analysts is not None else None,
            currency=None,                             # yfinance does not state it
            provider=self.name, as_of=datetime.now(timezone.utc))
