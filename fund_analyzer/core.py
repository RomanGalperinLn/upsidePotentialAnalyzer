"""Pure logic: data model, per-holding evaluation, and blend aggregation.

This module performs no I/O and never imports yfinance. Everything here is
testable with a fake provider and zero network (see tests/).

Seam for future modes (explicit non-goal today, planned later): the
:class:`UpsideModel` protocol is the extension point. The current
implementation, :class:`AnalystTargetModel`, derives upside from sell-side
analyst price targets. A future valuation-based mode (multiples vs.
history/sector) plugs in as a second ``UpsideModel`` implementation without
touching the aggregation math below.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Protocol, Sequence

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids a runtime cycle
    from .providers.base import Provider

log = logging.getLogger(__name__)

# --- Constants -------------------------------------------------------------

#: Fund quote types we accept (§ fund-type validation).
FUND_QUOTE_TYPES = frozenset({"ETF", "MUTUALFUND"})

#: Quote type of a single stock.
EQUITY_QUOTE_TYPE = "EQUITY"

#: A target/price ratio outside these bounds marks the target "suspect"
#: (stale post-split data, bad feed) and excludes the row from the blend.
SANITY_RATIO_MIN = 0.2
SANITY_RATIO_MAX = 5.0

#: Fewer analysts than this marks a target low-confidence (row stays in the
#: blend, but is flagged in the output).
MIN_ANALYSTS = 3

#: If covered weight is below this share of top-N weight, the blended figure
#: gets a prominent unreliability warning.
LOW_COVERAGE_THRESHOLD = 0.60

#: Weights given as percents (e.g. 8.3) rather than fractions (0.083) are
#: detected by their maximum exceeding this. No real single holding is >150%
#: of a fund, and no percent-scaled top holding is below it in practice.
PERCENT_SCALE_CUTOFF = 1.5

# Row flags (machine-readable; report.py maps them to display markers).
FLAG_NON_EQUITY = "non-equity"
FLAG_NO_PRICE = "no-price"
FLAG_NO_TARGET = "no-target"
FLAG_SUSPECT = "suspect"
FLAG_FEW_ANALYSTS = "few-analysts"
FLAG_ERROR = "error"


# --- Errors ----------------------------------------------------------------


class FundAnalyzerError(Exception):
    """Base for all errors shown to the user as a one-line message."""


class NotAFundError(FundAnalyzerError):
    """The ticker resolves to something that is not an ETF/mutual fund."""


class HoldingsUnavailableError(FundAnalyzerError, ValueError):
    """Holdings are empty/None or the ticker is unsupported by the provider."""


# --- Data model ------------------------------------------------------------


@dataclass
class Holding:
    """One position in a fund's top-holdings list.

    ``weight`` is ALWAYS a fraction of the whole fund (0.083 == 8.3%),
    normalized at the provider boundary.
    """

    symbol: str
    weight: float
    name: str | None = None


@dataclass
class UpsideQuote:
    """Price/target data for one holding.

    Providers fill the raw fields (price, target, low/high, analyst count,
    quote type); :class:`AnalystTargetModel` then computes ``upside`` and
    ``flags``. ``resolved_symbol`` records the symbol actually used for the
    lookup (e.g. ``BRK-B`` for a holding reported as ``BRK.B``).
    """

    symbol: str
    price: float | None = None
    target: float | None = None
    upside: float | None = None
    n_analysts: int | None = None
    flags: list[str] = field(default_factory=list)
    quote_type: str | None = None
    target_stat: str | None = None  # "median" or "mean"
    target_low: float | None = None
    target_high: float | None = None
    currency: str | None = None
    resolved_symbol: str | None = None
    error: str | None = None


@dataclass
class HoldingRow:
    """A holding joined with its evaluated quote."""

    holding: Holding
    quote: UpsideQuote

    @property
    def in_blend(self) -> bool:
        """True if this row belongs to the covered set C (§ blend math)."""
        return self.quote.upside is not None and FLAG_SUSPECT not in self.quote.flags


@dataclass
class FundReport:
    """Everything the report layer needs to render or export one run."""

    fund: str
    fund_quote_type: str | None
    requested_top: int
    rows: list[HoldingRow]
    blended_upside: float | None
    blended_low: float | None
    blended_high: float | None
    top_n_weight: float  # Σ weights of the analyzed top-N rows (fraction of fund)
    covered_weight: float  # Σ weights of the covered set C
    range_weight: float  # Σ weights of C-rows that also have low/high targets
    target_stats_used: list[str]  # e.g. ["median"] or ["median", "mean"]
    warnings: list[str]
    holdings_as_of: str | None = None  # provider-supplied as-of date, if any

    @property
    def coverage_of_top_n(self) -> float | None:
        """Covered weight as a fraction of top-N weight (None if no weight)."""
        if self.top_n_weight <= 0:
            return None
        return self.covered_weight / self.top_n_weight

    @property
    def low_coverage(self) -> bool:
        """True when the blended figure should carry an unreliability warning."""
        cov = self.coverage_of_top_n
        return cov is None or cov < LOW_COVERAGE_THRESHOLD


# --- Input normalization ---------------------------------------------------


def normalize_ticker(raw: str) -> str:
    """Normalize user ticker input: strip, drop a leading ``$``, uppercase.

    Raises :class:`FundAnalyzerError` for empty input, and for input with
    internal spaces ("Enter a ticker, not a fund name." — name resolution is
    an explicit non-goal).
    """
    ticker = raw.strip()
    while ticker.startswith("$"):
        ticker = ticker[1:]
    ticker = ticker.strip().upper()
    if not ticker:
        raise FundAnalyzerError("No ticker provided.")
    if " " in ticker:
        raise FundAnalyzerError("Enter a ticker, not a fund name.")
    return ticker


def normalize_weights(weights: Sequence[float]) -> list[float]:
    """Normalize holding weights to fractions.

    Some yfinance versions report weights as percents (``8.3``), others as
    fractions (``0.083``). If the maximum exceeds ``PERCENT_SCALE_CUTOFF``,
    the whole list is treated as percents and divided by 100. Weights are
    stored internally as fractions, always.
    """
    ws = [float(w) for w in weights]
    if ws and max(ws) > PERCENT_SCALE_CUTOFF:
        ws = [w / 100.0 for w in ws]
    return ws


# --- Upside model (the seam) ----------------------------------------------


class UpsideModel(Protocol):
    """Strategy for turning a raw quote into an upside + flags.

    This is the seam for the planned valuation-based mode: implement this
    protocol and pass it to :func:`analyze`.
    """

    def evaluate(self, quote: UpsideQuote) -> UpsideQuote:
        """Return a quote with ``upside`` and ``flags`` populated."""
        ...  # pragma: no cover


class AnalystTargetModel:
    """Upside = (analyst consensus target − price) / price, with guards."""

    def evaluate(self, quote: UpsideQuote) -> UpsideQuote:
        """Populate ``upside`` and ``flags`` on ``quote`` (mutates and returns it).

        Rules applied, in order:
          * fetch error → ``error`` flag, no upside;
          * quote type not EQUITY (cash, bonds, futures, other funds, or
            unresolved) → ``non-equity`` flag, no upside;
          * price/target missing, zero, or negative → treated as missing;
          * target/price ratio outside [SANITY_RATIO_MIN, SANITY_RATIO_MAX]
            → upside still computed for display, but flagged ``suspect`` and
            excluded from the blend;
          * known analyst count < MIN_ANALYSTS → flagged, kept in the blend.
        """
        flags = list(quote.flags)

        if quote.error is not None:
            _add_flag(flags, FLAG_ERROR)

        if quote.quote_type != EQUITY_QUOTE_TYPE:
            # Cash, futures, bonds/CUSIPs, other funds, or lookup failures:
            # visible in the table, never blended.
            _add_flag(flags, FLAG_NON_EQUITY)

        price = quote.price if quote.price is not None and quote.price > 0 else None
        target = quote.target if quote.target is not None and quote.target > 0 else None
        if price is None:
            _add_flag(flags, FLAG_NO_PRICE)
        if target is None:
            _add_flag(flags, FLAG_NO_TARGET)
        quote.price = price
        quote.target = target
        quote.target_low = _positive_or_none(quote.target_low)
        quote.target_high = _positive_or_none(quote.target_high)

        upside: float | None = None
        if (
            price is not None
            and target is not None
            and FLAG_NON_EQUITY not in flags
            and FLAG_ERROR not in flags
        ):
            ratio = target / price
            upside = ratio - 1.0
            if not (SANITY_RATIO_MIN <= ratio <= SANITY_RATIO_MAX):
                # Stale post-split data or a bad feed. Show the raw numbers,
                # but never let one broken row swing the fund number.
                _add_flag(flags, FLAG_SUSPECT)
                log.debug(
                    "%s: target/price ratio %.3f outside [%s, %s] — flagged suspect",
                    quote.symbol,
                    ratio,
                    SANITY_RATIO_MIN,
                    SANITY_RATIO_MAX,
                )
            if quote.n_analysts is not None and quote.n_analysts < MIN_ANALYSTS:
                _add_flag(flags, FLAG_FEW_ANALYSTS)

        quote.upside = upside
        quote.flags = flags
        return quote


def _add_flag(flags: list[str], flag: str) -> None:
    """Append ``flag`` to ``flags`` if not already present (keeps order)."""
    if flag not in flags:
        flags.append(flag)


def _positive_or_none(value: float | None) -> float | None:
    """Return ``value`` if it is a positive number, else None."""
    return value if value is not None and value > 0 else None


#: Convenience alias used by tests and simple callers.
evaluate_quote = AnalystTargetModel().evaluate


# --- Aggregation -----------------------------------------------------------


@dataclass
class BlendResult:
    """Output of :func:`blend_rows` (kept separate for unit testing)."""

    blended_upside: float | None
    blended_low: float | None
    blended_high: float | None
    top_n_weight: float
    covered_weight: float
    range_weight: float


def blend_rows(rows: Sequence[HoldingRow]) -> BlendResult:
    """Weight-blend upside over the covered set C, rescaling by covered weight.

    ``blended = Σ_{i∈C}(wᵢ·uᵢ) / Σ_{i∈C}(wᵢ)`` where C is every row with a
    valid, non-suspect upside. A missing target is NEVER treated as 0% upside
    — rows outside C simply do not participate, and the denominator shrinks
    with them.

    The low/high range is blended the same way over the subset of C that has
    both bounds (its weight is reported as ``range_weight``).
    """
    top_n_weight = sum(r.holding.weight for r in rows)
    covered = [r for r in rows if r.in_blend]
    covered_weight = sum(r.holding.weight for r in covered)

    blended: float | None = None
    if covered_weight > 0:
        blended = (
            sum(r.holding.weight * (r.quote.upside or 0.0) for r in covered)
            / covered_weight
        )

    ranged = [
        r
        for r in covered
        if r.quote.target_low is not None
        and r.quote.target_high is not None
        and r.quote.price is not None
        and r.quote.price > 0
    ]
    range_weight = sum(r.holding.weight for r in ranged)
    blended_low: float | None = None
    blended_high: float | None = None
    if range_weight > 0:
        blended_low = (
            sum(
                r.holding.weight * (r.quote.target_low / r.quote.price - 1.0)  # type: ignore[operator]
                for r in ranged
            )
            / range_weight
        )
        blended_high = (
            sum(
                r.holding.weight * (r.quote.target_high / r.quote.price - 1.0)  # type: ignore[operator]
                for r in ranged
            )
            / range_weight
        )

    return BlendResult(
        blended_upside=blended,
        blended_low=blended_low,
        blended_high=blended_high,
        top_n_weight=top_n_weight,
        covered_weight=covered_weight,
        range_weight=range_weight,
    )


# --- Orchestration ---------------------------------------------------------


def validate_fund_type(ticker: str, quote_type: str | None) -> str | None:
    """Enforce fund-type rules; return a warning string for unknown types.

    Raises :class:`NotAFundError` for stocks and other non-fund quote types.
    Returns a warning message (caller should surface it) when the type could
    not be determined — we attempt holdings anyway in that case.
    """
    if quote_type in FUND_QUOTE_TYPES:
        return None
    if quote_type == EQUITY_QUOTE_TYPE:
        raise NotAFundError(f"'{ticker}' is a stock, not a fund.")
    if quote_type is not None:
        raise NotAFundError(
            f"'{ticker}' has quote type '{quote_type}', not a fund (ETF or mutual fund)."
        )
    return (
        f"Could not confirm '{ticker}' is a fund (quote type unknown) — "
        "attempting holdings anyway."
    )


def analyze(
    ticker: str,
    provider: "Provider",
    top: int = 10,
    delay: float = 0.3,
    model: UpsideModel | None = None,
    sleep: Callable[[float], None] = time.sleep,
    progress: Callable[[int, int, str], None] | None = None,
) -> FundReport:
    """Run the full pipeline for one fund and return a :class:`FundReport`.

    ``provider`` supplies all data (injectable: tests use a fake with zero
    network). ``delay`` seconds are slept between per-holding quote fetches
    to reduce rate-limit risk; ``sleep`` is injectable for tests. One bad
    holding never aborts the run — its row is flagged and the loop continues.

    ``progress``, if given, is called ``(i, n, symbol)`` before each holding
    fetch (1-indexed) — used by the GUI to drive a determinate progress bar.
    A raising progress callback never aborts the run.
    """
    if top < 1:
        raise FundAnalyzerError("--top must be at least 1.")
    model = model if model is not None else AnalystTargetModel()
    warnings: list[str] = []

    quote_type = provider.get_fund_type(ticker)
    type_warning = validate_fund_type(ticker, quote_type)
    if type_warning:
        warnings.append(type_warning)
        log.warning("%s", type_warning)

    holdings = provider.get_holdings(ticker)
    if not holdings:
        # Providers should raise themselves; this is a §3.5 backstop.
        raise HoldingsUnavailableError(
            f"No holdings data for '{ticker}'. The ticker may not exist, or the "
            "provider may not supply holdings for it (common for non-US funds "
            "and some mutual funds)."
        )
    if len(holdings) < top:
        warnings.append(
            f"Only {len(holdings)} holdings available (requested top {top})."
        )
    holdings = holdings[:top]

    rows: list[HoldingRow] = []
    n = len(holdings)
    for i, holding in enumerate(holdings):
        if progress is not None:
            try:
                progress(i + 1, n, holding.symbol)
            except Exception:  # a broken progress callback must not abort
                log.debug("progress callback raised", exc_info=True)
        if i > 0 and delay > 0:
            sleep(delay)
        try:
            quote = provider.get_quote(holding.symbol)
        except Exception as exc:  # one bad holding must never abort the run
            log.debug("quote fetch failed for %s", holding.symbol, exc_info=True)
            quote = UpsideQuote(symbol=holding.symbol, error=str(exc))
        rows.append(HoldingRow(holding=holding, quote=model.evaluate(quote)))

    blend = blend_rows(rows)
    stats_used = sorted(
        {r.quote.target_stat for r in rows if r.quote.target_stat is not None}
    )

    report = FundReport(
        fund=ticker,
        fund_quote_type=quote_type,
        requested_top=top,
        rows=rows,
        blended_upside=blend.blended_upside,
        blended_low=blend.blended_low,
        blended_high=blend.blended_high,
        top_n_weight=blend.top_n_weight,
        covered_weight=blend.covered_weight,
        range_weight=blend.range_weight,
        target_stats_used=stats_used,
        warnings=warnings,
        holdings_as_of=provider.get_holdings_as_of(ticker),
    )
    if report.low_coverage:
        cov = report.coverage_of_top_n
        pct = f"{cov * 100.0:.0f}%" if cov is not None else "0%"
        report.warnings.append(
            f"Only {pct} of top-{len(rows)} weight has usable analyst targets — "
            "the blended upside is unreliable."
        )
    return report
