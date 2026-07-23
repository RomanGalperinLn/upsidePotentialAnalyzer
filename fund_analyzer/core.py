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
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Protocol, Sequence

if TYPE_CHECKING:  # pragma: no cover - typing only, avoids a runtime cycle
    from .providers.base import HoldingsProvider, HoldingsResult, Provider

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

#: Depth defaults for full holdings files: analyze in weight order until this
#: cumulative fraction of the fund is reached, never more than the cap.
DEFAULT_COVERAGE_TARGET = 0.90
DEPTH_CAP = 50

#: Quote-fetch politeness: the worker pool stays small on purpose (Yahoo
#: tolerance, not throughput). Configurations above this log a warning.
MAX_POLITE_WORKERS = 6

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
FLAG_WIDE_DISPERSION = "wide-dispersion"
FLAG_TARGETS_DISAGREE = "targets-disagree"  # FMP vs Yahoo consensus diverge

#: (high − low) / target above this marks "wide analyst disagreement" —
#: strictly greater; exactly 0.6 does not flag.
DISPERSION_THRESHOLD = 0.60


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
    """One position in a fund's holdings list.

    ``weight`` is ALWAYS a fraction of the whole fund (0.083 == 8.3%),
    normalized at the provider boundary. Issuer full-holdings files also
    supply ``sector`` and ``asset_class`` (used to classify cash/futures/FX
    rows without burning a quote lookup); Yahoo top-10 leaves them None.
    Negative weights (payables/shorts) are carried through, never dropped.
    """

    symbol: str
    weight: float
    name: str | None = None
    sector: str | None = None
    asset_class: str | None = None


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
    # v2 additive fields (all optional; absent in old cache entries)
    sector: str | None = None  # Yahoo sector (issuer-file sector wins if set)
    trailing_pe: float | None = None
    forward_pe: float | None = None
    market_cap: float | None = None  # for holdings-weighted cap-tier detection
    expected_move: float | None = None  # options-implied ±fraction (Mode C)
    expected_move_expiry: str | None = None  # expiry date the move refers to
    dispersion: float | None = None  # (high − low) / target, set by the model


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
    # v2: holdings provenance & depth (additive; defaults preserve v1 shape)
    holdings_source: str = "Yahoo top-10"
    holdings_full: bool = False
    total_holdings_count: int = 0  # rows in the source file (0 = unknown/v1)
    total_weight: float | None = None  # Σ all source-row weights (fund fraction)
    depth_desc: str = ""  # human description of the analyzed slice
    hhi: float | None = None  # Σw² over analyzed positive weights
    effective_n: float | None = None  # (Σw)²/Σw² — generalized, labeled basis
    modes: dict[str, "ModeResult"] = field(default_factory=dict)
    fund_implied_move: tuple[float, str] | None = None  # (±fraction, expiry)

    @property
    def effective_n_basis(self) -> str:
        """Basis label the metrics must always carry (§4.1)."""
        return f"over the analyzed {self.top_n_weight * 100.0:.1f}% of the fund"

    @property
    def unanalyzed_tail(self) -> float | None:
        """Fund weight beyond the analyzed set (None when depth unknown)."""
        if self.total_weight is None:
            return None
        return self.total_weight - self.top_n_weight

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


def apply_config_thresholds(
    low_coverage: float | None = None, dispersion: float | None = None
) -> None:
    """Apply user-config threshold overrides (§8) to the module constants.

    Called once at startup by the engine/CLI/GUI after ``load_config``.
    Module-level on purpose: the thresholds are read in properties and the
    evaluate path, and threading them through every call would bloat pure
    function signatures for a start-up-time setting.
    """
    global LOW_COVERAGE_THRESHOLD, DISPERSION_THRESHOLD
    if low_coverage is not None and 0 < low_coverage <= 1:
        LOW_COVERAGE_THRESHOLD = float(low_coverage)
    if dispersion is not None and dispersion > 0:
        DISPERSION_THRESHOLD = float(dispersion)


def normalize_ticker(raw: str) -> str:
    """Normalize user ticker input: strip, drop a leading ``$``, uppercase.

    Raises :class:`FundAnalyzerError` for empty input, and for input with
    internal spaces ("Enter a ticker, not a fund name." — name resolution is
    an explicit non-goal).
    """
    ticker = raw.strip()
    while ticker.startswith("$"):
        ticker = ticker[1:]
    ticker = ticker.strip()
    if not ticker:
        raise FundAnalyzerError("No ticker provided.")
    if " " in ticker:
        raise FundAnalyzerError("Enter a ticker, not a fund name.")
    # Security allowlist (T3): reject anything that is not a real ticker BEFORE
    # it can be interpolated into a provider URL or a filesystem path — this is
    # the boundary that blocks query/CRLF injection and path traversal.
    from .security import UnsafeInputError, sanitize_ticker

    try:
        return sanitize_ticker(ticker)
    except UnsafeInputError as exc:
        raise FundAnalyzerError(str(exc)) from exc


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
            quote.dispersion = dispersion_ratio(
                quote.target_low, quote.target_high, target
            )
            if quote.dispersion is not None and quote.dispersion > DISPERSION_THRESHOLD:
                # Wide analyst disagreement — the target stays in the blend
                # but the row is marked low-conviction.
                _add_flag(flags, FLAG_WIDE_DISPERSION)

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


# --- Concentration metrics (§4.1) -------------------------------------------


def concentration(weights: Sequence[float]) -> tuple[float | None, float | None]:
    """HHI and effective number of holdings over the analyzed set.

    ``HHI = Σ wᵢ²`` and ``effective N = (Σ wᵢ)² / Σ wᵢ²`` — the generalized
    form, because analyzed weights are fractions of the whole fund and do NOT
    sum to 1. Only positive weights participate (shorts/payables are not
    "concentration"). Returns ``(None, None)`` for an empty/degenerate set.

    The caller must label the basis when displaying: an effective N computed
    on a top-10 slice reads very differently from one on 90% of the fund.
    """
    positive = [w for w in weights if w > 0]
    if not positive:
        return None, None
    hhi = sum(w * w for w in positive)
    if hhi <= 0:
        return None, None
    total = sum(positive)
    return hhi, (total * total) / hhi


def dispersion_ratio(
    target_low: float | None, target_high: float | None, target: float | None
) -> float | None:
    """Per-holding analyst disagreement: ``(high − low) / target``.

    None unless all three are present and positive. Values above
    :data:`DISPERSION_THRESHOLD` (strictly) mark a low-conviction target.
    """
    if target_low is None or target_high is None or target is None or target <= 0:
        return None
    return (target_high - target_low) / target


# --- Depth selection (full holdings files) ---------------------------------


def select_analyzed(
    holdings: Sequence[Holding], depth: dict[str, Any] | None
) -> tuple[list[Holding], str]:
    """Choose the analyzed slice of a full holdings list, weight-descending.

    ``depth`` is ``{"top_k": K}`` or ``{"coverage_target": C}`` (cumulative
    fund fraction, capped at :data:`DEPTH_CAP` names). Weights are NOT
    renormalized — they stay fractions of the whole fund, so everything
    beyond the slice is reportable as an explicit unanalyzed tail. Negative
    rows sort to the end and are naturally never selected.
    """
    ordered = sorted(holdings, key=lambda h: h.weight, reverse=True)
    depth = depth or {"coverage_target": DEFAULT_COVERAGE_TARGET}
    if "top_k" in depth:
        k = max(1, int(depth["top_k"]))
        analyzed = ordered[:k]
        desc = f"top {len(analyzed)} names by weight"
    else:
        target = float(depth.get("coverage_target", DEFAULT_COVERAGE_TARGET))
        analyzed = []
        cumulative = 0.0
        for holding in ordered:
            if len(analyzed) >= DEPTH_CAP or cumulative >= target:
                break
            analyzed.append(holding)
            if holding.weight > 0:
                cumulative += holding.weight
        desc = (
            f"top {len(analyzed)} names = {cumulative * 100.0:.1f}% of fund "
            f"(target {target * 100.0:.0f}%, cap {DEPTH_CAP})"
        )
    return analyzed, desc


def _is_equity_holding(holding: Holding) -> bool:
    """True when the row deserves a quote lookup (per its asset class)."""
    from .providers.issuer_holdings import is_equity_asset_class

    return is_equity_asset_class(holding.asset_class)


# --- Quote fetching (sequential or small-pool concurrent) -------------------


def _fetch_one(provider: "Provider", holding: Holding) -> UpsideQuote:
    """Fetch one quote; a failure becomes an error-quote, never an exception."""
    try:
        return provider.get_quote(holding.symbol)
    except Exception as exc:  # one bad holding must never abort the run
        log.debug("quote fetch failed for %s", holding.symbol, exc_info=True)
        return UpsideQuote(symbol=holding.symbol, error=str(exc))


def fetch_quotes(
    analyzed: Sequence[Holding],
    provider: "Provider",
    max_workers: int = 1,
    delay: float = 0.0,
    sleep: Callable[[float], None] = time.sleep,
    progress: Callable[[int, int, str], None] | None = None,
) -> list[UpsideQuote]:
    """Fetch quotes for the analyzed rows, preserving input order.

    Non-equity rows (per issuer asset class) get a synthetic non-equity quote
    with no network fetch. With ``max_workers == 1`` fetches run sequentially
    with ``delay`` seconds between them (v1 behavior); above 1 a small
    ``ThreadPoolExecutor`` runs them concurrently — kept small deliberately as
    Yahoo politeness, not a throughput knob.

    PROGRESS CONTRACT (changed from v1): ``progress(i, n, symbol)`` fires on
    COMPLETION of each row, with ``i`` a lock-guarded monotonically increasing
    count (each value 1..n exactly once) and ``symbol`` the row that just
    finished. Under concurrency it is invoked from worker threads — callbacks
    must be thread-safe (the GUI's is: it only does ``queue.put``).
    """
    n = len(analyzed)
    results: list[UpsideQuote | None] = [None] * n

    def note(count: int, symbol: str) -> None:
        if progress is not None:
            try:
                progress(count, n, symbol)
            except Exception:
                log.debug("progress callback raised", exc_info=True)

    def synthetic(holding: Holding) -> UpsideQuote:
        return UpsideQuote(
            symbol=holding.symbol,
            quote_type=(holding.asset_class or "NON-EQUITY").upper(),
        )

    if max_workers <= 1:
        fetched_any = False
        for i, holding in enumerate(analyzed):
            if fetched_any and delay > 0:
                sleep(delay)
            if _is_equity_holding(holding):
                results[i] = _fetch_one(provider, holding)
                fetched_any = True
            else:
                results[i] = synthetic(holding)
            note(i + 1, holding.symbol)
        return [q for q in results if q is not None]

    if max_workers > MAX_POLITE_WORKERS:
        log.warning(
            "max_workers=%d exceeds the politeness ceiling of %d — expect Yahoo blocks",
            max_workers,
            MAX_POLITE_WORKERS,
        )

    lock = threading.Lock()
    completed = 0

    def tick(symbol: str) -> None:
        nonlocal completed
        with lock:
            completed += 1
            count = completed
        note(count, symbol)

    equity_indices = [i for i, h in enumerate(analyzed) if _is_equity_holding(h)]
    for i, holding in enumerate(analyzed):
        if i not in set(equity_indices):
            results[i] = synthetic(holding)
            tick(holding.symbol)

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            pool.submit(_fetch_one, provider, analyzed[i]): i for i in equity_indices
        }
        for future in as_completed(futures):
            index = futures[future]
            results[index] = future.result()  # _fetch_one never raises
            tick(analyzed[index].symbol)

    return [q for q in results if q is not None]  # original order by index


# --- Holdings resolution (source chain) -------------------------------------


def resolve_holdings(
    ticker: str,
    provider: "Provider",
    holdings_chain: Sequence["HoldingsProvider"] | None,
    warnings: list[str],
) -> "HoldingsResult":
    """Walk the holdings chain; first source that serves wins.

    Sources earlier in the chain that *cover* the ticker but fail add a
    visible fallback warning. The final source's failure propagates (it
    carries the human-readable §3.5 message). With no chain, the v1 path
    (``provider.get_holdings``) is used as-is.
    """
    from .providers.base import HoldingsResult

    if holdings_chain:
        last = len(holdings_chain) - 1
        for position, source in enumerate(holdings_chain):
            covers = getattr(source, "covers", None)
            try:
                result = source.fetch(ticker)
            except FundAnalyzerError:
                if position == last:
                    raise
                result = None
            if result is not None:
                return result
            if position < last and callable(covers) and covers(ticker):
                warnings.append(
                    f"{source.name} holdings unavailable for '{ticker}' — "
                    "fell back to the next source."
                )
        raise HoldingsUnavailableError(
            f"No holdings data for '{ticker}' from any configured source."
        )

    holdings = provider.get_holdings(ticker)
    if not holdings:
        raise HoldingsUnavailableError(
            f"No holdings data for '{ticker}'. The ticker may not exist, or the "
            "provider may not supply holdings for it (common for non-US funds "
            "and some mutual funds)."
        )
    return HoldingsResult(
        holdings=holdings,
        source="Yahoo top-10",
        full=False,
        as_of=provider.get_holdings_as_of(ticker),
    )


# --- Upside modes (§5): pluggable metric strategies --------------------------

MODE_ANALYST = "analyst"
MODE_VALUATION = "valuation"
MODE_IMPLIED = "implied_move"

CAVEAT_ANALYST = (
    "Upside is blended sell-side analyst consensus (~12-month horizon). It is "
    "a screening signal, not a valuation and not investment advice."
)
CAVEAT_VALUATION = (
    "Valuation mode compares each holding's earnings multiple to sector peers "
    "inside this fund only. It is a relative-cheapness screen, not a price "
    "forecast."
)
CAVEAT_IMPLIED = (
    "Implied move is the option market's expected magnitude of movement, not "
    "a direction. It is not comparable to analyst upside."
)

#: A sector needs at least this many peers with a usable multiple before a
#: "median of peers" means anything (no median of one).
MIN_SECTOR_PEERS = 3


@dataclass
class ModeResult:
    """One mode's per-holding values and blend. Modes are NEVER averaged
    together; each carries its own caveat verbatim into every surface."""

    key: str
    directional: bool
    per_holding: dict[str, float | None]  # symbol → mode value (fraction)
    blended: float | None
    covered_weight: float
    caveat: str
    extra: dict[str, Any] = field(default_factory=dict)


class UpsideMode(Protocol):
    """Strategy over analyzed holdings (§5). ``directional=False`` means the
    values are magnitudes (±X%), not signed upside."""

    key: str
    directional: bool
    caveat: str

    def compute(self, rows: Sequence[HoldingRow]) -> ModeResult:
        """Produce per-holding values and the coverage-rescaled blend."""
        ...  # pragma: no cover


def _blend_values(
    rows: Sequence[HoldingRow], values: dict[str, float | None]
) -> tuple[float | None, float]:
    """Coverage-rescaled blend of per-holding mode values (same math as §5.1)."""
    covered = [
        (r.holding.weight, values[r.holding.symbol])
        for r in rows
        if values.get(r.holding.symbol) is not None and r.holding.weight > 0
    ]
    weight = sum(w for w, _v in covered)
    if weight <= 0:
        return None, 0.0
    return sum(w * v for w, v in covered) / weight, weight  # type: ignore[operator]


class AnalystMode:
    """Mode A — the v1 behavior, extracted unchanged: analyst-target upside."""

    key = MODE_ANALYST
    directional = True
    caveat = CAVEAT_ANALYST

    def compute(self, rows: Sequence[HoldingRow]) -> ModeResult:
        values = {
            r.holding.symbol: (r.quote.upside if r.in_blend else None) for r in rows
        }
        blended, weight = _blend_values(rows, values)
        return ModeResult(
            key=self.key,
            directional=True,
            per_holding=values,
            blended=blended,
            covered_weight=weight,
            caveat=self.caveat,
        )


def effective_pe(quote: UpsideQuote) -> float | None:
    """Usable earnings multiple: trailing PE, falling back to forward PE.

    Negative or absent earnings make a PE meaningless → None (row is n/a for
    valuation mode). Provider-level guards already dropped non-positive
    values, but re-check defensively for fake providers.
    """
    for pe in (quote.trailing_pe, quote.forward_pe):
        if pe is not None and pe > 0:
            return pe
    return None


class ValuationMode:
    """Mode B — cross-sectional valuation vs sector peers WITHIN this fund.

    With free Yahoo data there is no usable multiple *history*, so v1 is
    honest about what it computes: each holding's PE against the median PE
    of its sector peers in the same analyzed set. Financials' structurally
    different multiples are handled by construction (they are only compared
    to other financials in the fund). Seam for real historical percentiles:
    ``Provider.get_multiples`` (an FMP-style fundamentals provider plugs in
    there; not built now).
    """

    key = MODE_VALUATION
    directional = True
    caveat = CAVEAT_VALUATION

    def compute(self, rows: Sequence[HoldingRow]) -> ModeResult:
        # Group usable multiples by sector (issuer-file sector wins).
        by_sector: dict[str, list[float]] = {}
        row_pe: dict[str, tuple[str, float]] = {}
        for r in rows:
            sector = r.holding.sector or r.quote.sector
            pe = effective_pe(r.quote)
            if sector and pe is not None and FLAG_NON_EQUITY not in r.quote.flags:
                by_sector.setdefault(sector, []).append(pe)
                row_pe[r.holding.symbol] = (sector, pe)

        medians = {
            sector: _median(pes)
            for sector, pes in by_sector.items()
            if len(pes) >= MIN_SECTOR_PEERS  # no median of one (or two)
        }
        values: dict[str, float | None] = {}
        for r in rows:
            entry = row_pe.get(r.holding.symbol)
            if entry is None:
                values[r.holding.symbol] = None
                continue
            sector, pe = entry
            median_pe = medians.get(sector)
            values[r.holding.symbol] = (
                median_pe / pe - 1.0 if median_pe is not None else None
            )
        blended, weight = _blend_values(rows, values)
        return ModeResult(
            key=self.key,
            directional=True,
            per_holding=values,
            blended=blended,
            covered_weight=weight,
            caveat=self.caveat,
            extra={"sector_medians": medians},
        )


class ImpliedMoveMode:
    """Mode C — options-implied expected move (a magnitude, NOT a direction)."""

    key = MODE_IMPLIED
    directional = False
    caveat = CAVEAT_IMPLIED

    def compute(self, rows: Sequence[HoldingRow]) -> ModeResult:
        values = {r.holding.symbol: r.quote.expected_move for r in rows}
        blended, weight = _blend_values(rows, values)
        horizons = {
            r.holding.symbol: r.quote.expected_move_expiry
            for r in rows
            if r.quote.expected_move is not None
        }
        return ModeResult(
            key=self.key,
            directional=False,
            per_holding=values,
            blended=blended,
            covered_weight=weight,
            caveat=self.caveat,
            extra={"horizons": horizons},
        )


ALL_MODES: dict[str, UpsideMode] = {
    MODE_ANALYST: AnalystMode(),
    MODE_VALUATION: ValuationMode(),
    MODE_IMPLIED: ImpliedMoveMode(),
}


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


# --- Options straddle arithmetic (§5.2, pure) --------------------------------


def option_mid(bid: float | None, ask: float | None, last: float | None) -> float | None:
    """Usable option price: mid of a live market, else last trade, else None.

    A zero bid means no real market at that strike — the mid would be half
    the ask, which overstates it — so fall back to ``lastPrice``.
    """
    if bid is not None and ask is not None and bid > 0 and ask > 0:
        return (bid + ask) / 2.0
    if last is not None and last > 0:
        return last
    return None


def straddle_expected_move(
    call_mid: float | None, put_mid: float | None, spot: float | None
) -> float | None:
    """ATM-straddle expected move ≈ (call + put) / spot, as a ±fraction."""
    if call_mid is None or put_mid is None or spot is None or spot <= 0:
        return None
    return (call_mid + put_mid) / spot


# --- v3 signal scoring (pure; §3–§4) -----------------------------------------
#
# Honesty constraints enforced here (v3 §1):
#   * every sub-score exposes its raw inputs and documented formula — the
#     composite is reconstructable by hand from the breakdown;
#   * missing data is `available=False`, NEVER imputed as neutral (§1.4);
#     composite weights renormalize over what is present;
#   * the headline number is a percentile WITHIN the fund's analyzed set,
#     not an absolute calibration (§1.2);
#   * every surface carries SIGNALS_CAVEAT verbatim (§1.3).

SIGNALS_CAVEAT = (
    "This is a factor screen ranking holdings by signal strength, not a "
    "prediction of returns. Signals are lagged (insider/13F filings) and "
    "reflect past positioning."
)

INSIDER_NOTE = (
    "Insider selling is noisy (diversification, taxes, option exercises) — "
    "weighted lightly."
)
INSTITUTIONAL_NOTE = "13F data is quarterly and lagged ~45 days."

#: Upside saturating the analyst sub-score's target component (±50%).
ANALYST_UPSIDE_SATURATION = 0.50
#: Rating-mix vs target-upside blend inside the analyst sub-score.
ANALYST_MIX_WEIGHT = 0.60
#: QoQ institutional holder-count change saturating at ±5%.
INSTITUTIONAL_SATURATION = 0.05
#: Price vs 200-day average saturating at ±25%.
MOMENTUM_SATURATION = 0.25

#: Fundamentals metrics: key → higher_is_better.
FUNDAMENTAL_METRICS: dict[str, bool] = {
    "gross_margin": True,
    "net_margin": True,
    "roe": True,
    "revenue_growth": True,
    "peg": False,
    "debt_equity": False,
}


@dataclass
class SubScore:
    """One signal component: normalized score, raw inputs, availability."""

    key: str
    score: float | None  # in [-1, 1] when available
    available: bool
    raw: dict[str, Any] = field(default_factory=dict)
    note: str = ""


def _clamp(value: float, lo: float = -1.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, value))


def analyst_subscore(
    grades: dict[str, Any] | None, upside: float | None
) -> SubScore:
    """Bullishness from the buy/hold/sell mix blended with target upside.

    ``rating = (2·SB + B − S − 2·SS) / (2·total)`` ∈ [-1, 1]; the upside
    component saturates at ±ANALYST_UPSIDE_SATURATION. With both present the
    blend is MIX_WEIGHT·rating + (1−MIX_WEIGHT)·upside; with one, that one
    alone. TipRanks-sourced fields (if FMP supplies them) ride along in raw,
    labeled — never fabricated (§1.5).
    """
    raw: dict[str, Any] = {"upside": upside}
    rating: float | None = None
    if grades:
        counts = {
            k: int(grades.get(k) or 0)
            for k in ("strong_buy", "buy", "hold", "sell", "strong_sell")
        }
        raw.update(counts)
        raw["consensus"] = grades.get("consensus")
        for key, value in grades.items():
            if str(key).startswith("tipranks_"):
                raw[key] = value  # labeled TipRanks-partnership field
        total = sum(counts.values())
        if total > 0:
            rating = (
                2 * counts["strong_buy"]
                + counts["buy"]
                - counts["sell"]
                - 2 * counts["strong_sell"]
            ) / (2.0 * total)
            raw["rating_component"] = rating
    upside_component: float | None = None
    if upside is not None:
        upside_component = _clamp(upside / ANALYST_UPSIDE_SATURATION)
        raw["upside_component"] = upside_component
    if rating is not None and upside_component is not None:
        score = ANALYST_MIX_WEIGHT * rating + (1 - ANALYST_MIX_WEIGHT) * upside_component
    elif rating is not None:
        score = rating
    elif upside_component is not None:
        score = upside_component
    else:
        return SubScore("analyst", None, False, raw)
    return SubScore("analyst", score, True, raw)


def insider_subscore(stats: dict[str, Any] | None) -> SubScore:
    """Net insider activity ∈ [-1, 1]: ``(buys − sells)/(buys + sells)``.

    Uses volumes (shares or USD, whatever the source supplied) when non-zero,
    else transaction counts. All-buying → +1, all-selling → −1, none → n/a.
    """
    if not stats:
        return SubScore("insider", None, False, {}, INSIDER_NOTE)
    raw = dict(stats)
    buy_volume = float(stats.get("buy_volume") or 0.0)
    sell_volume = float(stats.get("sell_volume") or 0.0)
    buy_count = int(stats.get("buy_count") or 0)
    sell_count = int(stats.get("sell_count") or 0)
    if buy_volume + sell_volume > 0:
        score = (buy_volume - sell_volume) / (buy_volume + sell_volume)
        raw["basis"] = "volume"
    elif buy_count + sell_count > 0:
        score = (buy_count - sell_count) / (buy_count + sell_count)
        raw["basis"] = "count"
    else:
        return SubScore("insider", None, False, raw, INSIDER_NOTE)
    return SubScore("insider", _clamp(score), True, raw, INSIDER_NOTE)


def institutional_subscore(inst: dict[str, Any] | None) -> SubScore:
    """QoQ change in 13F holder count, saturating at ±5%; as-of carried."""
    if not inst:
        return SubScore("institutional", None, False, {}, INSTITUTIONAL_NOTE)
    raw = dict(inst)
    investors = inst.get("investors")
    prev = inst.get("investors_prev")
    if not investors or not prev or prev <= 0:
        return SubScore("institutional", None, False, raw, INSTITUTIONAL_NOTE)
    qoq = (investors - prev) / prev
    raw["qoq_change"] = qoq
    return SubScore(
        "institutional",
        _clamp(qoq / INSTITUTIONAL_SATURATION),
        True,
        raw,
        INSTITUTIONAL_NOTE,
    )


def percentile_of(values: Sequence[float], x: float) -> float:
    """Percentile of ``x`` within ``values`` (which should include x).

    Tie handling: ``100·(strictly_below + 0.5·equal)/n`` — tied values share
    one percentile; a lone median lands at 50.
    """
    n = len(values)
    if n == 0:
        return 50.0
    below = sum(1 for v in values if v < x)
    equal = sum(1 for v in values if v == x)
    return 100.0 * (below + 0.5 * max(1, equal)) / n


def fundamentals_subscore(
    own: dict[str, Any] | None, peers: Sequence[dict[str, Any]]
) -> SubScore:
    """Cross-sectional fundamentals WITHIN the fund's analyzed set (§3.4).

    Each metric in FUNDAMENTAL_METRICS with a value for this holding and ≥3
    peer observations becomes a percentile among peers (inverted for
    lower-is-better), mapped to [-1, 1] via ``2·pct/100 − 1``; the sub-score
    is the mean over available metrics. "Good fundamentals" therefore means
    relative to this fund's own holdings — no absolute thresholds.
    """
    if not own:
        return SubScore("fundamentals", None, False, {})
    raw: dict[str, Any] = {"metrics": {}}
    parts: list[float] = []
    for metric, higher_better in FUNDAMENTAL_METRICS.items():
        value = own.get(metric)
        if value is None:
            continue
        observations = [
            p[metric] for p in peers if p and p.get(metric) is not None
        ]
        if len(observations) < MIN_SECTOR_PEERS:
            continue
        pct = percentile_of(observations, value)
        if not higher_better:
            pct = 100.0 - pct
        parts.append(2.0 * pct / 100.0 - 1.0)
        raw["metrics"][metric] = {"value": value, "percentile": pct}
    if not parts:
        return SubScore("fundamentals", None, False, raw)
    return SubScore("fundamentals", sum(parts) / len(parts), True, raw)


def momentum_subscore(
    price: float | None, price_avg_200: float | None
) -> SubScore:
    """Transparent trend measure: price vs 200-day average, saturating ±25%.

    Deliberately the least "proprietary" component; weighted lightly and
    skippable via config (§3.5).
    """
    raw = {"price": price, "price_avg_200": price_avg_200}
    if not price or not price_avg_200 or price_avg_200 <= 0:
        return SubScore("momentum", None, False, raw)
    ratio = price / price_avg_200 - 1.0
    raw["vs_200d"] = ratio
    return SubScore("momentum", _clamp(ratio / MOMENTUM_SATURATION), True, raw)


# --- Composite & fund roll-up (§4) -------------------------------------------


@dataclass
class HoldingScore:
    """Composite for one holding — fully reconstructable from components."""

    symbol: str
    composite: float | None  # weighted mean of available sub-scores, [-1, 1]
    percentile: float | None  # within the fund's analyzed set (the headline)
    components: list[SubScore]
    weights_used: dict[str, float]  # renormalized over available components
    weights_configured: dict[str, float]  # the user-visible full vector


def composite_score(
    symbol: str,
    subscores: Sequence[SubScore],
    weights: dict[str, float],
) -> HoldingScore:
    """Weighted mean over AVAILABLE components, weights renormalized (§1.4).

    Unavailable components stay in the breakdown with ``available=False`` so
    the missingness is visible, never hidden as a middling score.
    """
    configured = {s.key: float(weights.get(s.key, 0.0)) for s in subscores}
    usable = [
        s for s in subscores if s.available and s.score is not None and configured[s.key] > 0
    ]
    total_weight = sum(configured[s.key] for s in usable)
    if total_weight <= 0:
        return HoldingScore(symbol, None, None, list(subscores), {}, configured)
    weights_used = {s.key: configured[s.key] / total_weight for s in usable}
    composite = sum(weights_used[s.key] * s.score for s in usable)  # type: ignore[operator]
    return HoldingScore(symbol, composite, None, list(subscores), weights_used, configured)


@dataclass
class SignalRollup:
    """Fund-level aggregation (§4.2): descriptive, not predictive."""

    avg_percentile: float | None  # portfolio-weighted, coverage-rescaled
    avg_composite: float | None
    covered_weight: float
    n_scored: int
    insider_buying_count: int  # tallies that need no trust in the composite
    institutional_rising_count: int
    bullish_consensus_count: int
    caveat: str = SIGNALS_CAVEAT


def score_holdings(
    rows: Sequence[dict[str, Any]],
    weights: dict[str, float],
    enable_momentum: bool = True,
) -> tuple[dict[str, HoldingScore], SignalRollup]:
    """Score every holding and roll up (§4). Pure — data arrives prepared.

    Each row: ``{symbol, weight, upside, price, price_avg_200, grades,
    insider, institutional, fundamentals}`` (signal entries may be None).
    Percentiles are assigned within this set only (§1.2).
    """
    fundamentals_peers = [r.get("fundamentals") for r in rows if r.get("fundamentals")]
    scores: dict[str, HoldingScore] = {}
    for row in rows:
        subscores = [
            analyst_subscore(row.get("grades"), row.get("upside")),
            insider_subscore(row.get("insider")),
            institutional_subscore(row.get("institutional")),
            fundamentals_subscore(row.get("fundamentals"), fundamentals_peers),
        ]
        if enable_momentum:
            subscores.append(
                momentum_subscore(row.get("price"), row.get("price_avg_200"))
            )
        scores[row["symbol"]] = composite_score(row["symbol"], subscores, weights)

    composites = [s.composite for s in scores.values() if s.composite is not None]
    for score in scores.values():
        if score.composite is not None:
            score.percentile = percentile_of(composites, score.composite)

    weight_by_symbol = {r["symbol"]: float(r.get("weight") or 0.0) for r in rows}
    covered = [
        (weight_by_symbol.get(s.symbol, 0.0), s)
        for s in scores.values()
        if s.composite is not None and weight_by_symbol.get(s.symbol, 0.0) > 0
    ]
    covered_weight = sum(w for w, _s in covered)

    def tally(key: str, predicate: Callable[[SubScore], bool]) -> int:
        count = 0
        for s in scores.values():
            component = next((c for c in s.components if c.key == key), None)
            if component is not None and component.available and predicate(component):
                count += 1
        return count

    rollup = SignalRollup(
        avg_percentile=(
            sum(w * s.percentile for w, s in covered) / covered_weight  # type: ignore[operator]
            if covered_weight > 0
            else None
        ),
        avg_composite=(
            sum(w * s.composite for w, s in covered) / covered_weight  # type: ignore[operator]
            if covered_weight > 0
            else None
        ),
        covered_weight=covered_weight,
        n_scored=len(composites),
        insider_buying_count=tally("insider", lambda c: (c.score or 0) > 0),
        institutional_rising_count=tally("institutional", lambda c: (c.score or 0) > 0),
        bullish_consensus_count=tally("analyst", lambda c: (c.score or 0) > 0),
    )
    return scores, rollup


# --- v3 cross-fund screener (pure; §5) ---------------------------------------


@dataclass
class UniverseRow:
    """One deduplicated symbol across the selected funds' holdings."""

    symbol: str
    memberships: list[tuple[str, float]]  # (fund, weight in that fund)
    data: dict[str, Any] = field(default_factory=dict)  # signal/metric fields

    @property
    def aggregate_weight(self) -> float:
        """Sum of weights across the selected funds (shorts subtract)."""
        return sum(w for _f, w in self.memberships)


def build_universe(
    fund_holdings: dict[str, Sequence[Holding]]
) -> list[UniverseRow]:
    """Union of holdings across funds, deduped by canonical symbol (§5.1).

    Every row is annotated with which funds hold it and at what weight —
    the fund-membership context is the differentiator vs market screeners.
    """
    rows: dict[str, UniverseRow] = {}
    for fund, holdings in fund_holdings.items():
        for holding in holdings:
            key = canonical_symbol(holding.symbol)
            if not key:
                continue
            row = rows.get(key)
            if row is None:
                row = rows[key] = UniverseRow(symbol=key, memberships=[])
            row.memberships.append((fund, holding.weight))
    ordered = sorted(rows.values(), key=lambda r: r.aggregate_weight, reverse=True)
    return ordered


#: Fields a criterion may reference (validated so typos fail loudly).
SCREEN_FIELDS = frozenset(
    {
        "upside", "composite", "percentile", "analyst", "insider",
        "institutional", "fundamentals", "momentum", "dispersion",
        "sector", "market_cap", "aggregate_weight", "n_funds",
    }
)

_OPS: dict[str, Callable[[Any, Any], bool]] = {
    ">": lambda a, b: a > b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    "<=": lambda a, b: a <= b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "contains": lambda a, b: str(b).lower() in str(a).lower(),
}


@dataclass
class Criterion:
    """One explicit predicate: field, operator, threshold, n/a policy.

    ``include_na=False`` (default) means a missing value FAILS the predicate
    — n/a must never silently pass a ``>`` threshold as if it were zero
    (§5.4). ``include_na=True`` lets missing-data rows through explicitly.
    """

    field: str
    op: str
    value: Any
    include_na: bool = False

    def __post_init__(self) -> None:
        if self.field not in SCREEN_FIELDS:
            raise FundAnalyzerError(
                f"Unknown screen field '{self.field}' — valid: "
                f"{', '.join(sorted(SCREEN_FIELDS))}"
            )
        if self.op not in _OPS:
            raise FundAnalyzerError(
                f"Unknown operator '{self.op}' — valid: {', '.join(_OPS)}"
            )

    def matches(self, data: dict[str, Any]) -> bool:
        value = data.get(self.field)
        if value is None:
            return self.include_na
        try:
            return _OPS[self.op](value, self.value)
        except TypeError:
            return self.include_na


def apply_screen(
    rows: Sequence[UniverseRow],
    criteria: Sequence[Criterion],
    match: str = "all",
) -> list[UniverseRow]:
    """Filter the universe; ``match`` combines criteria with AND ("all") or
    OR ("any"). No criteria → everything passes."""
    if not criteria:
        return list(rows)
    combine = all if match != "any" else any
    return [
        row
        for row in rows
        if combine(criterion.matches(_row_data(row)) for criterion in criteria)
    ]


def _row_data(row: UniverseRow) -> dict[str, Any]:
    data = dict(row.data)
    data.setdefault("aggregate_weight", row.aggregate_weight)
    data.setdefault("n_funds", len(row.memberships))
    return data


def sort_universe(
    rows: Sequence[UniverseRow], key: str, descending: bool = True
) -> list[UniverseRow]:
    """Sort by any screen field; rows missing the field always sort LAST."""
    def sort_key(row: UniverseRow):
        value = _row_data(row).get(key)
        missing = value is None
        if isinstance(value, str):
            return (missing, value if not descending else "")
        rank = -(value or 0) if descending else (value or 0)
        return (missing, rank)

    return sorted(rows, key=sort_key)


def screen_to_dict(name: str, criteria: Sequence[Criterion], match: str, sort: str) -> dict[str, Any]:
    """Serialize a named screen for config.json saved_screens (§5.3)."""
    return {
        "name": name,
        "match": match,
        "sort": sort,
        "criteria": [
            {"field": c.field, "op": c.op, "value": c.value, "include_na": c.include_na}
            for c in criteria
        ],
    }


def screen_from_dict(raw: dict[str, Any]) -> tuple[str, list[Criterion], str, str]:
    """Deserialize a saved screen; malformed entries raise FundAnalyzerError."""
    criteria = [
        Criterion(
            field=str(c.get("field")),
            op=str(c.get("op")),
            value=c.get("value"),
            include_na=bool(c.get("include_na", False)),
        )
        for c in raw.get("criteria", [])
    ]
    return (
        str(raw.get("name", "unnamed")),
        criteria,
        str(raw.get("match", "all")),
        str(raw.get("sort", "composite")),
    )


# --- Fund overlap (§2) -------------------------------------------------------


def canonical_symbol(symbol: str) -> str:
    """Symbol identity for overlap matching: trim, uppercase, dots→dashes.

    The dot/dash canonicalization makes ``BRK.B`` (issuer files) and
    ``BRK-B`` (Yahoo) the same line. Distinct share classes (GOOG vs GOOGL)
    remain distinct strings and are NEVER merged; ADR/home-listing
    unification is an explicit non-goal.
    """
    return symbol.strip().upper().replace(".", "-")


@dataclass
class SharedHolding:
    """One symbol held by both funds."""

    symbol: str
    weight_a: float
    weight_b: float

    @property
    def contribution(self) -> float:
        """min(w_A, w_B), floored at 0 — a short leg contributes no overlap."""
        return max(0.0, min(self.weight_a, self.weight_b))


@dataclass
class OverlapResult:
    """Weighted overlap of two funds' holdings."""

    fund_a: str
    fund_b: str
    weighted_overlap: float  # Σ min(w_A, w_B) over the union (fraction)
    shared: list[SharedHolding]  # sorted by contribution descending
    weight_a: float  # Σ positive weights known for A
    weight_b: float

    @property
    def n_shared(self) -> int:
        return len(self.shared)


def holdings_weight_map(holdings: Sequence[Holding]) -> dict[str, float]:
    """Canonical-symbol → weight map (duplicate lines summed)."""
    weights: dict[str, float] = {}
    for holding in holdings:
        key = canonical_symbol(holding.symbol)
        if not key:
            continue
        weights[key] = weights.get(key, 0.0) + holding.weight
    return weights


def compute_overlap(
    fund_a: str,
    map_a: dict[str, float],
    fund_b: str,
    map_b: dict[str, float],
) -> OverlapResult:
    """Weighted overlap ``Σ_s min(w_A[s], w_B[s])`` over the union.

    Symbols must already be canonicalized (see :func:`holdings_weight_map`).
    Contributions are floored at zero so negative rows (shorts/payables)
    never subtract from overlap. Symmetric by construction.
    """
    shared: list[SharedHolding] = []
    for symbol in map_a.keys() & map_b.keys():
        entry = SharedHolding(symbol, map_a[symbol], map_b[symbol])
        if entry.contribution > 0:
            shared.append(entry)
    shared.sort(key=lambda s: s.contribution, reverse=True)
    return OverlapResult(
        fund_a=fund_a,
        fund_b=fund_b,
        weighted_overlap=sum(s.contribution for s in shared),
        shared=shared,
        weight_a=sum(w for w in map_a.values() if w > 0),
        weight_b=sum(w for w in map_b.values() if w > 0),
    )


def overlap_depth_caveat(
    full_a: bool, full_b: bool, fund_a: str, fund_b: str
) -> str | None:
    """§2.3 depth-asymmetry caveat; None when both sides are full files."""
    if full_a and full_b:
        return None

    def label(full: bool) -> str:
        return "full" if full else "top-10"

    return (
        f"computed on partial holdings ({fund_a}: {label(full_a)}, "
        f"{fund_b}: {label(full_b)}) — true overlap is likely higher."
    )


# --- Run-over-run delta attribution (§3.4) ----------------------------------


@dataclass
class DeltaAttribution:
    """Decomposition of the blend change between two runs of the same fund.

    Computed over holdings present in BOTH runs with full price/target data
    (the "common set"), weight-blended with current-run weights and rescaled
    like the blend. ``total == target_effect + price_effect + residual``
    exactly (per-symbol algebra guarantees it); the two runs' *published*
    blends may differ slightly from ``total`` because their covered sets can
    differ — this is the documented approximation.
    """

    total: float
    target_effect: float  # Δtarget at old price: (t₁ − t₀) / p₀
    price_effect: float  # Δprice at old target: t₀/p₁ − t₀/p₀
    residual: float
    common_weight: float
    n_common: int


def attribute_change(
    prev_rows: Sequence[tuple[str, float | None, float | None, float | None]],
    curr_rows: Sequence[tuple[str, float | None, float | None, float | None]],
) -> DeltaAttribution | None:
    """Attribute the blended-upside change to target moves vs price moves.

    Rows are ``(symbol, weight, price, target)``. Returns None when no
    holding appears in both runs with complete positive data.
    """
    prev_map = {
        s: (p, t)
        for s, _w, p, t in prev_rows
        if p is not None and t is not None and p > 0 and t > 0
    }
    common: list[tuple[float, float, float, float, float]] = []  # w, p0, t0, p1, t1
    for symbol, weight, p1, t1 in curr_rows:
        if weight is None or weight <= 0 or p1 is None or t1 is None or p1 <= 0 or t1 <= 0:
            continue
        if symbol in prev_map:
            p0, t0 = prev_map[symbol]
            common.append((weight, p0, t0, p1, t1))
    if not common:
        return None

    weight_sum = sum(w for w, *_ in common)
    if weight_sum <= 0:
        return None

    def blend(values: Sequence[float]) -> float:
        return sum(w * v for (w, *_), v in zip(common, values)) / weight_sum

    deltas = [t1 / p1 - t0 / p0 for _w, p0, t0, p1, t1 in common]
    target_effects = [(t1 - t0) / p0 for _w, p0, t0, p1, t1 in common]
    price_effects = [t0 / p1 - t0 / p0 for _w, p0, t0, p1, t1 in common]
    residuals = [
        d - te - pe for d, te, pe in zip(deltas, target_effects, price_effects)
    ]
    return DeltaAttribution(
        total=blend(deltas),
        target_effect=blend(target_effects),
        price_effect=blend(price_effects),
        residual=blend(residuals),
        common_weight=weight_sum,
        n_common=len(common),
    )


def delta_driver_text(attribution: DeltaAttribution) -> str:
    """One-phrase cause: which effect dominated the change.

    Signs: prices RISING pushes upside DOWN (price_effect < 0); analysts
    RAISING targets pushes upside UP (target_effect > 0). When neither
    effect clearly dominates (within 25% of each other) it is "a mix".
    """
    te, pe = attribution.target_effect, attribution.price_effect
    if abs(te) < 1e-12 and abs(pe) < 1e-12:
        return "little change in prices or targets"
    if abs(te) >= 1e-12 and abs(pe) >= 1e-12 and abs(abs(te) - abs(pe)) <= 0.25 * max(abs(te), abs(pe)):
        return "a mix of price moves and target changes"
    if abs(pe) > abs(te):
        return "rising prices" if pe < 0 else "falling prices"
    return "analysts raising targets" if te > 0 else "analysts cutting targets"


# --- Implied-move fetching (Mode C only — chains are slow) -------------------


def _fetch_implied_moves(
    ticker: str,
    rows: Sequence[HoldingRow],
    provider: "Provider",
    max_workers: int,
) -> tuple[float, str] | None:
    """Fetch options-implied moves for equity rows + the fund's own chain.

    Only runs when Mode C is active. Mutates each row's quote in place with
    ``expected_move``/``expected_move_expiry``. Providers without
    ``get_expected_move`` (older fakes) simply yield all-n/a. Returns the
    fund's own implied move — ETFs are themselves optionable, and the gap
    between the fund's move and the holdings-weighted move is the insight
    (index options price in correlation < 1).
    """
    getter = getattr(provider, "get_expected_move", None)
    if getter is None:
        return None

    def fetch_for(row: HoldingRow) -> tuple[HoldingRow, tuple[float, str] | None]:
        try:
            return row, getter(row.quote.resolved_symbol or row.holding.symbol)
        except Exception:
            log.debug(
                "expected-move fetch failed for %s", row.holding.symbol, exc_info=True
            )
            return row, None

    eligible = [r for r in rows if FLAG_NON_EQUITY not in r.quote.flags]
    workers = max(2, max_workers)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for row, move in pool.map(fetch_for, eligible):
            if move is not None:
                row.quote.expected_move, row.quote.expected_move_expiry = move

    try:
        return getter(ticker)
    except Exception:
        log.debug("fund expected-move fetch failed for %s", ticker, exc_info=True)
        return None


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
    holdings_chain: Sequence["HoldingsProvider"] | None = None,
    depth: dict[str, Any] | None = None,
    max_workers: int = 1,
    fetch_implied: bool = False,
) -> FundReport:
    """Run the full pipeline for one fund and return a :class:`FundReport`.

    ``provider`` supplies quote data (injectable: tests use a fake with zero
    network). ``holdings_chain`` optionally supplies holdings sources tried
    in order (issuer full files first, Yahoo top-10 last); without it the v1
    ``provider.get_holdings`` path is used. Full holdings are cut to
    ``depth`` (default: 90% cumulative weight, ≤ 50 names); top-10 sources
    keep the v1 ``top`` semantics. ``max_workers > 1`` fetches quotes
    concurrently (see :func:`fetch_quotes` for the progress contract). One
    bad holding never aborts the run.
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

    holdings_result = resolve_holdings(ticker, provider, holdings_chain, warnings)
    if holdings_result.full:
        analyzed, depth_desc = select_analyzed(holdings_result.holdings, depth)
    else:
        available = holdings_result.holdings
        if len(available) < top:
            warnings.append(
                f"Only {len(available)} holdings available (requested top {top})."
            )
        analyzed = list(available[:top])
        depth_desc = f"top {len(analyzed)} (as reported by {holdings_result.source})"

    quotes = fetch_quotes(
        analyzed,
        provider,
        max_workers=max_workers,
        delay=delay,
        sleep=sleep,
        progress=progress,
    )
    rows = [
        HoldingRow(holding=holding, quote=model.evaluate(quote))
        for holding, quote in zip(analyzed, quotes)
    ]

    fund_implied: tuple[float, str] | None = None
    if fetch_implied:
        fund_implied = _fetch_implied_moves(ticker, rows, provider, max_workers)

    blend = blend_rows(rows)
    hhi, effective_n = concentration([r.holding.weight for r in rows])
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
        holdings_as_of=holdings_result.as_of,
        holdings_source=holdings_result.source,
        holdings_full=holdings_result.full,
        total_holdings_count=len(holdings_result.holdings),
        total_weight=holdings_result.total_weight,
        depth_desc=depth_desc,
        hhi=hhi,
        effective_n=effective_n,
        fund_implied_move=fund_implied,
    )
    # Modes are computed over the SAME rows, never averaged across keys.
    # Analyst + valuation are free (data already fetched); implied only when
    # its chains were fetched.
    report.modes[MODE_ANALYST] = ALL_MODES[MODE_ANALYST].compute(rows)
    report.modes[MODE_VALUATION] = ALL_MODES[MODE_VALUATION].compute(rows)
    if fetch_implied:
        report.modes[MODE_IMPLIED] = ALL_MODES[MODE_IMPLIED].compute(rows)
    if report.low_coverage:
        cov = report.coverage_of_top_n
        pct = f"{cov * 100.0:.0f}%" if cov is not None else "0%"
        report.warnings.append(
            f"Only {pct} of top-{len(rows)} weight has usable analyst targets — "
            "the blended upside is unreliable."
        )
    return report
