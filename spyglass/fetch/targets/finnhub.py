"""Optional provider: Finnhub price targets (key-gated).

Activated only when SPYGLASS_FINNHUB_KEY is set. Endpoint (checked against
Finnhub's current docs at build time): ``/api/v1/stock/price-target``. NOTE:
Finnhub serves price targets to premium plans; free keys typically get 403.
Handled as "not authorized" (logged once, no coverage from this provider), and
`spyglass doctor` reports it. Never assumed free; verified at runtime.

Finnhub DOES return `numberOfAnalysts` and `lastUpdated` — so rows sourced here
carry a real analyst count and a real publication-ish timestamp.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from spyglass import config
from spyglass.backoff import with_backoff
from spyglass.models import PriceTarget

log = logging.getLogger("spyglass.targets.finnhub")

BASE = "https://finnhub.io/api/v1/stock/price-target"


class FinnhubTargets:
    name = "finnhub"

    def __init__(self, api_key: str, client=None) -> None:
        self._key = api_key
        self._client = client
        self._auth_failed = False

    @classmethod
    def if_configured(cls) -> "FinnhubTargets | None":
        key = config.finnhub_key()
        return cls(key) if key else None

    def _http(self):
        import httpx
        return self._client or httpx.Client(timeout=10.0)

    def get_target(self, symbol: str) -> PriceTarget | None:
        if self._auth_failed:
            return None
        client = self._http()

        def call():
            r = client.get(BASE, params={"symbol": symbol, "token": self._key})
            if r.status_code in (401, 402, 403):
                raise PermissionError(f"Finnhub {r.status_code}: price targets not "
                                      "authorized on this plan/key")
            r.raise_for_status()
            return r.json()

        try:
            data = with_backoff(call, what=f"finnhub target {symbol}")
        except PermissionError as exc:
            log.warning("%s — disabling finnhub for this run", exc)
            self._auth_failed = True
            return None
        mean = data.get("targetMean") if isinstance(data, dict) else None
        if not mean:                                   # Finnhub returns 0s for unknowns
            return None
        as_of = datetime.now(timezone.utc)
        lu = data.get("lastUpdated")
        if lu:
            try:
                as_of = datetime.fromisoformat(str(lu).replace(" ", "T")) \
                    .replace(tzinfo=timezone.utc)
            except ValueError:
                pass
        n = data.get("numberOfAnalysts")
        return PriceTarget(
            symbol=symbol, mean=float(mean),
            median=_f(data.get("targetMedian")), high=_f(data.get("targetHigh")),
            low=_f(data.get("targetLow")),
            n_analysts=int(n) if n else None, currency=None,
            provider=self.name, as_of=as_of)


def _f(v):
    return float(v) if v else None
