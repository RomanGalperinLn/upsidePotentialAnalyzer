"""TargetProvider protocol + chain runner (§8).

Default order: yfinance -> fmp -> finnhub. First non-None wins; the winning
provider name travels with the target. A provider that raises logs a warning and
falls through — it never crashes the run.
"""
from __future__ import annotations

import logging
from typing import Protocol, Sequence

from spyglass.models import PriceTarget

log = logging.getLogger("spyglass.targets")


class TargetProvider(Protocol):
    name: str

    def get_target(self, symbol: str) -> PriceTarget | None: ...


def build_chain(force_provider: str | None = None) -> list:
    """Assemble available providers. Optional providers self-gate on env keys."""
    from spyglass.fetch.targets.yfin import YFinanceTargets
    providers: list = [YFinanceTargets()]
    try:
        from spyglass.fetch.targets.fmp import FmpTargets
        p = FmpTargets.if_configured()
        if p is not None:
            providers.append(p)
    except ImportError:
        pass
    try:
        from spyglass.fetch.targets.finnhub import FinnhubTargets
        p = FinnhubTargets.if_configured()
        if p is not None:
            providers.append(p)
    except ImportError:
        pass
    if force_provider:
        forced = [p for p in providers if p.name == force_provider]
        if not forced:
            raise ValueError(f"provider {force_provider!r} is not available "
                             f"(active: {[p.name for p in providers]})")
        return forced
    return providers


def get_target(symbol: str, providers: Sequence[TargetProvider]) -> PriceTarget | None:
    for p in providers:
        try:
            target = p.get_target(symbol)
        except Exception as exc:                      # noqa: BLE001 — fall through (§8)
            log.warning("provider %s failed for %s: %s", p.name, symbol, exc)
            continue
        if target is not None:
            return target
    return None
