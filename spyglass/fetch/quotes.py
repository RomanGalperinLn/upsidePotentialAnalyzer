"""Current price + currency (§9.1): fast_info last price, info fallback."""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from spyglass.models import Quote

log = logging.getLogger("spyglass.quotes")


def fetch_quote(symbol: str, ticker_factory=None) -> Quote | None:
    import yfinance as yf
    factory = ticker_factory or yf.Ticker
    t = factory(symbol)
    price = None
    currency = None
    try:
        fi = t.fast_info
        price = float(fi["lastPrice"])
        currency = str(fi["currency"])
    except Exception as exc:                          # noqa: BLE001 — try the fallback
        log.debug("fast_info failed for %s: %s", symbol, exc)
    if price is None or currency is None:
        try:
            info = t.info or {}
            price = price if price is not None else info.get("currentPrice")
            currency = currency if currency is not None else info.get("currency")
        except Exception as exc:                      # noqa: BLE001
            log.warning("quote fetch failed for %s: %s", symbol, exc)
            return None
    if price is None or currency is None:
        return None
    return Quote(symbol=symbol, price=float(price), currency=str(currency),
                 as_of=datetime.now(timezone.utc))
