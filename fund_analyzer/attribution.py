"""Return attribution — what drove a fund's PAST return (pure, §2).

Contribution to return, not raw return: for each analyzed holding over a chosen
window, contributionᵢ ≈ weightᵢ × total-returnᵢ. Both **top contributors AND top
detractors** are surfaced (this is attribution, not a highlight reel), the
window is always shown and adjustable, and the contributions reconcile against
the fund's own window return with an explicit residual/"other" line for the
unanalyzed tail.

Hidden layers made honest (§2.2):
* **First-order approximation** — current weights are applied to window returns
  because holdings-weight *history* is not available; this is stated, not hidden.
* Holdings with insufficient window history are **excluded and disclosed**.
* Strictly retrospective framing (§2.3): "contributed most/least to the fund's
  return over [window]", never "best holding" / "top pick" / any future-quality
  implication. No star/badge.

Pure: the provider layer fetches the window returns and passes them in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

#: The mandatory methodology caveat (fixed boilerplate; states the first-order
#: approximation + past-performance framing). Written to pass the banned-phrase
#: compliance filter applied to all attribution text.
ATTRIBUTION_CAVEAT = (
    "First-order approximation: current weights applied to window returns "
    "(holdings-weight history is not available). Retrospective and "
    "past-performance only — contribution over a past window does not indicate "
    "future results or the quality of a holding."
)


def contributor_label(window: str) -> str:
    """The compliant heading for the positive side — never 'best'."""
    return f"top contributors (past {window})"


def detractor_label(window: str) -> str:
    return f"top detractors (past {window})"


@dataclass
class Contribution:
    """One holding's contribution to the fund's window return."""

    symbol: str
    name: str | None
    weight: float
    window_return: float
    contribution: float          # weight × window_return
    upside: float | None = None  # forward analyst upside (for the §2.4 contrast)

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol, "name": self.name, "weight": self.weight,
            "window_return": self.window_return, "contribution": self.contribution,
            "upside": self.upside,
        }


@dataclass
class Attribution:
    """Return attribution over a window: contributions, top/bottom, reconciliation."""

    window: str
    contributions: list[Contribution]          # analyzed holdings, sorted by contribution desc
    fund_window_return: float | None
    sum_contributions: float                    # Σ over analyzed holdings
    residual: float | None                      # fund_return − Σ (the "other"/tail line)
    analyzed_weight: float                      # Σ analyzed weights (coverage)
    excluded: list[dict[str, Any]] = field(default_factory=list)  # insufficient history
    caveat: str = ATTRIBUTION_CAVEAT

    def top_contributors(self, n: int = 5) -> list[Contribution]:
        return [c for c in self.contributions if c.contribution > 0][:n]

    def top_detractors(self, n: int = 5) -> list[Contribution]:
        neg = [c for c in self.contributions if c.contribution < 0]
        return sorted(neg, key=lambda c: c.contribution)[:n]

    def to_dict(self, n: int = 5) -> dict[str, Any]:
        return {
            "window": self.window,
            "contributor_label": contributor_label(self.window),
            "detractor_label": detractor_label(self.window),
            "top_contributors": [c.to_dict() for c in self.top_contributors(n)],
            "top_detractors": [c.to_dict() for c in self.top_detractors(n)],
            "all_contributions": [c.to_dict() for c in self.contributions],
            "fund_window_return": self.fund_window_return,
            "sum_contributions": self.sum_contributions,
            "residual": self.residual,
            "analyzed_weight": self.analyzed_weight,
            "excluded": self.excluded,
            "caveat": self.caveat,
        }


def compute_attribution(
    rows: Sequence[Mapping[str, Any]],
    returns_by_symbol: Mapping[str, float | None],
    *,
    window: str = "1Y",
    fund_window_return: float | None = None,
) -> Attribution:
    """Attribute the fund's window return to its analyzed holdings (§2.1).

    ``rows`` are the analyzed holdings (each with ``symbol``, ``weight`` and,
    optionally, ``name``/``upside``); ``returns_by_symbol`` maps each symbol to
    its total return over the window (None ⇒ insufficient history → excluded).
    ``fund_window_return`` (the fund's own return over the window) drives the
    residual/"other" reconciliation.
    """
    contributions: list[Contribution] = []
    excluded: list[dict[str, Any]] = []
    analyzed_weight = 0.0
    for row in rows:
        symbol = str(row.get("symbol") or "")
        weight = row.get("weight")
        if not symbol or weight is None:
            continue
        if "non-equity" in (row.get("flags") or []) or weight <= 0:
            continue
        analyzed_weight += float(weight)
        ret = returns_by_symbol.get(symbol)
        if ret is None:
            excluded.append({"symbol": symbol, "weight": float(weight),
                             "reason": "insufficient window history"})
            continue
        contributions.append(Contribution(
            symbol=symbol, name=row.get("name"), weight=float(weight),
            window_return=float(ret), contribution=float(weight) * float(ret),
            upside=row.get("upside"),
        ))
    contributions.sort(key=lambda c: c.contribution, reverse=True)
    sum_contrib = sum(c.contribution for c in contributions)
    residual = (fund_window_return - sum_contrib) if fund_window_return is not None else None
    return Attribution(
        window=window, contributions=contributions, fund_window_return=fund_window_return,
        sum_contributions=sum_contrib, residual=residual, analyzed_weight=analyzed_weight,
        excluded=excluded,
    )
