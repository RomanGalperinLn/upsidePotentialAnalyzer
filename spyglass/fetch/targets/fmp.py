"""Optional provider: Financial Modeling Prep price-target consensus (key-gated).

Activated only when SPYGLASS_FMP_KEY is set. Endpoint (checked against FMP's
current docs at build time): ``/stable/price-target-consensus``. NOTE: FMP has
historically kept price-target data behind paid plans — the adapter handles
401/402/403 as "not authorized on this plan" (logged once, treated as
no-coverage), and `spyglass doctor` reports the plan situation explicitly.
Never assumed free; verified at runtime.

FMP does not return an analyst count or currency on this endpoint → n_analysts
and currency stay None (currency presumed listing currency; §9.3 conflicts can
only be detected for providers that state one).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from spyglass import config
from spyglass.backoff import with_backoff
from spyglass.models import PriceTarget

log = logging.getLogger("spyglass.targets.fmp")

BASE = "https://financialmodelingprep.com/stable/price-target-consensus"


class FmpTargets:
    name = "fmp"

    def __init__(self, api_key: str, client=None) -> None:
        self._key = api_key
        self._client = client
        self._auth_failed = False

    @classmethod
    def if_configured(cls) -> "FmpTargets | None":
        key = config.fmp_key()
        return cls(key) if key else None

    def _http(self):
        import httpx
        return self._client or httpx.Client(timeout=10.0)

    def get_target(self, symbol: str) -> PriceTarget | None:
        if self._auth_failed:                          # don't hammer a rejected key
            return None
        client = self._http()

        def call():
            r = client.get(BASE, params={"symbol": symbol, "apikey": self._key})
            if r.status_code in (401, 402, 403):
                raise PermissionError(f"FMP {r.status_code}: price targets not "
                                      "authorized on this plan/key")
            r.raise_for_status()
            return r.json()

        try:
            data = with_backoff(call, what=f"fmp target {symbol}")
        except PermissionError as exc:
            log.warning("%s — disabling fmp for this run", exc)
            self._auth_failed = True
            return None
        if not data or not isinstance(data, list):
            return None
        row = data[0]
        mean = row.get("targetConsensus")
        if mean is None:
            return None
        return PriceTarget(
            symbol=symbol, mean=float(mean),
            median=_f(row.get("targetMedian")), high=_f(row.get("targetHigh")),
            low=_f(row.get("targetLow")), n_analysts=None, currency=None,
            provider=self.name, as_of=datetime.now(timezone.utc))


def _f(v):
    return float(v) if v is not None else None
