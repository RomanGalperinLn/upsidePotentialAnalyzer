"""Glossary of metric terms (§10) — one definition per term, app-wide reusable.

Definitions are plain-language, 1–2 sentences, and strictly descriptive (no
advice). The report's glossary page is *auto-collected*: as sections render they
:meth:`TermCollector.mark` each metric they show, and the page is built from
exactly those marks — so it never drifts. Two-way symmetry is enforced by
:func:`build_glossary` (every marked term must have a definition) and by the
renderer (every definition shown corresponds to a marked term); §13.8 tests both.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping


@dataclass(frozen=True)
class GlossaryEntry:
    key: str
    term: str
    definition: str


def _e(key: str, term: str, definition: str) -> tuple[str, GlossaryEntry]:
    return key, GlossaryEntry(key, term, definition)


#: The canonical definitions. Keys are the term identifiers used in mark()/markers.
GLOSSARY: dict[str, GlossaryEntry] = dict([
    _e("composite", "Composite standing",
       "A blended standing that combines the report's signal dimensions (analyst, "
       "ownership, fundamentals, momentum), each on a −1 to +1 scale and renormalized "
       "over whatever is available. It summarizes measured data and is descriptive, not a verdict."),
    _e("percentile", "Percentile",
       "Where a value sits within a comparison group, from 0 (lowest) to 100 (highest). "
       "A 75th-percentile reading is above three-quarters of the group."),
    _e("upside", "Target upside",
       "The percentage difference between the analysts' consensus price target and the "
       "current price. It is a third-party consensus figure, not our own estimate."),
    _e("target", "Price target (consensus)",
       "The analysts' consensus price target, a third-party figure for roughly a 12-month "
       "horizon, reported here as the median or mean of covering analysts."),
    _e("consensus", "Analyst consensus mix",
       "The distribution of analyst ratings aggregated across covering analysts, from most "
       "positive to most negative."),
    _e("dispersion", "Target dispersion",
       "How spread out analyst targets are, measured as (high − low) ÷ target. Wider "
       "dispersion means less agreement among analysts."),
    _e("analyst_coverage", "Analyst coverage",
       "The number of analysts contributing price targets or ratings for the stock."),
    _e("beta", "Beta",
       "How much a fund or stock tends to move for a 1% move in its benchmark, estimated by "
       "regressing returns. A beta above 1 implies larger-than-market swings."),
    _e("r_squared", "R²",
       "The share of a fund's or stock's return variation explained by its benchmark, from 0 to 1. "
       "A low R² means the benchmark explains little, so the beta is less reliable."),
    _e("correlation", "Correlation",
       "How closely two return series move together, from −1 (opposite) to +1 (in lockstep)."),
    _e("volatility", "Volatility",
       "The annualized standard deviation of returns — a gauge of how much the price fluctuates."),
    _e("drawdown", "Drawdown",
       "The decline from a prior peak to a later trough, as a percentage. Maximum drawdown "
       "is the worst such decline over a period."),
    _e("rebased", "Rebased chart",
       "A chart technique that sets every series to a common starting value of 100, so "
       "relative performance over the window is directly comparable."),
    _e("market_cap", "Market capitalization",
       "Share price multiplied by shares outstanding — the market value of the equity."),
    _e("enterprise_value", "Enterprise value",
       "Market capitalization plus net debt — an estimate of the cost to acquire the whole business."),
    _e("pe", "P/E (price-to-earnings)",
       "Share price divided by earnings per share. It is not meaningful when earnings are negative."),
    _e("forward_pe", "Forward P/E",
       "Price-to-earnings computed with forecast next-year earnings rather than trailing earnings."),
    _e("peg", "PEG ratio",
       "The price-to-earnings ratio divided by an earnings growth rate, viewing the multiple relative to growth."),
    _e("pb", "P/B (price-to-book)",
       "Market value divided by book (accounting) shareholders' equity."),
    _e("ps", "P/S (price-to-sales)",
       "Market value divided by revenue."),
    _e("ev_ebitda", "EV/EBITDA",
       "Enterprise value divided by earnings before interest, taxes, depreciation, and "
       "amortization — a valuation multiple that is neutral to capital structure."),
    _e("gross_margin", "Gross margin",
       "Gross profit as a percentage of revenue."),
    _e("operating_margin", "Operating margin",
       "Operating profit as a percentage of revenue."),
    _e("net_margin", "Net margin",
       "Net income as a percentage of revenue."),
    _e("roe", "Return on equity (ROE)",
       "Net income divided by shareholders' equity — profit generated per dollar of equity."),
    _e("roa", "Return on assets (ROA)",
       "Net income divided by total assets — profit generated per dollar of assets."),
    _e("debt_equity", "Debt / equity",
       "Total debt divided by shareholders' equity — a measure of financial leverage."),
    _e("current_ratio", "Current ratio",
       "Current assets divided by current liabilities — a short-term liquidity gauge."),
    _e("fcf_yield", "Free-cash-flow yield",
       "Free cash flow divided by market value — cash generation relative to price."),
    _e("revenue_growth", "Revenue growth",
       "The percentage change in revenue versus the prior period."),
    _e("eps_growth", "EPS growth",
       "The percentage change in earnings per share versus the prior period."),
    _e("eps", "Earnings per share (EPS)",
       "Net income divided by shares outstanding."),
    _e("revenue", "Revenue",
       "A company's total sales over a period."),
    _e("dividend_yield", "Dividend yield",
       "Annual dividends per share divided by the share price."),
    _e("payout_ratio", "Payout ratio",
       "The share of earnings paid out to shareholders as dividends."),
    _e("sma_50", "50-day average",
       "The average closing price over the last 50 trading days — a short-term trend reference."),
    _e("sma_200", "200-day average",
       "The average closing price over the last 200 trading days — a common long-term trend reference."),
    _e("rsi", "RSI (14-day)",
       "The Relative Strength Index, a 0–100 oscillator comparing recent gains with recent "
       "losses. It describes past price action, not a signal."),
    _e("macd", "MACD",
       "Moving Average Convergence Divergence: the gap between two moving averages and its own "
       "signal line, describing recent trend and momentum."),
    _e("momentum_12_1", "12-1 momentum",
       "Total return from about twelve months ago to about one month ago (skipping the most "
       "recent month), a standard momentum measure."),
    _e("week_52_position", "52-week position",
       "Where the current price sits between its 52-week low (0%) and its 52-week high (100%)."),
    _e("insider", "Insider activity",
       "Purchases and sales of the company's own shares by its officers and directors, reported "
       "with a short filing lag."),
    _e("institutional", "Institutional ownership",
       "Ownership by large investors that file quarterly 13F reports, published with up to a 45-day lag."),
    _e("active_share", "Active share",
       "The percentage of a portfolio's holdings that differ from its benchmark."),
    _e("proxy", "Benchmark proxy",
       "An index cannot be bought directly, so the report compares against a low-cost ETF that "
       "tracks it — the proxy; the index it stands in for is always named alongside it."),
    _e("currency_treatment", "Currency treatment (hedged vs unhedged)",
       "Whether a fund or its benchmark neutralizes foreign-currency moves (hedged) or leaves "
       "them in the return (unhedged); comparing a hedged fund with an unhedged benchmark mixes "
       "the two and changes both return and volatility."),
    _e("effective_n", "Effective number of holdings",
       "How many equally-weighted positions would give the same concentration as the fund; "
       "far below the raw holding count means a few names dominate. It is 1 ÷ HHI."),
    _e("hhi", "HHI (concentration)",
       "The Herfindahl–Hirschman Index — the sum of squared weights. Higher means more "
       "concentrated; its reciprocal is the effective number of holdings."),
    _e("tracking_error", "Tracking error",
       "The annualized standard deviation of the fund's return minus its benchmark's — how "
       "tightly it follows the benchmark. Higher means it diverges more."),
    _e("alpha", "Alpha (Jensen's)",
       "The annualized return the fund earned beyond what its beta exposure to the benchmark "
       "would predict — a historical residual, not a forecast."),
    _e("sharpe", "Sharpe ratio",
       "Return earned above the risk-free rate per unit of the fund's total volatility; a higher "
       "ratio means more return for the amount of risk taken."),
    _e("sortino", "Sortino ratio",
       "Like the Sharpe ratio, but it divides only by downside volatility, so upside swings are "
       "not counted against the fund as risk."),
    _e("information_ratio", "Information ratio",
       "Active return over the benchmark divided by tracking error — the excess return earned per "
       "unit of deviation from the benchmark."),
    _e("capture", "Up / down capture",
       "How much of the benchmark's rises (up capture) and falls (down capture) the fund tends to "
       "move with; 1.0 matches the benchmark, and above 1 means the fund amplifies the move."),
    _e("value_at_risk", "Value at Risk (VaR)",
       "An estimate of how much the fund might lose over one period at a stated confidence level; "
       "a 95% figure is the loss exceeded only about one period in twenty."),
    _e("active_return", "Active return",
       "The fund's return minus its benchmark's return over the same window — the part not "
       "explained by simply tracking the benchmark."),
    _e("coverage", "Coverage",
       "The share of the fund's total weight held by the holdings actually analyzed; the rest is "
       "disclosed as not analyzed, never treated as zero."),
    _e("contribution", "Return contribution",
       "How much a single holding added to or subtracted from the fund's total return over the "
       "window, combining the holding's own return with its portfolio weight."),
    _e("expense_ratio", "Expense ratio",
       "The annual fee a fund charges as a percentage of assets, deducted from returns in good "
       "years and bad."),
    _e("turnover", "Portfolio turnover",
       "The lesser of a fund's total purchases or total sales over the fiscal year, divided by "
       "average monthly net assets — the 'lesser of' strips out investor inflows/outflows so the "
       "figure reflects manager trading, and 100% is roughly the equivalent of replacing the "
       "whole portfolio once a year. Higher turnover generally implies higher trading costs and, "
       "in taxable accounts, more taxable events — a cost fact, not a judgment."),
    _e("weight_drift", "Weight drift",
       "How a holding's position size changes over time. Part is passive (prices move) and part "
       "is active (the manager trades); this report separates the two."),
    _e("active_change", "Active weight change",
       "The part of a weight change the manager caused: actual weight minus the no-trade "
       "counterfactual weight. Entries and exits are entirely active by construction."),
    _e("passive_drift", "Passive drift",
       "The part of a weight change caused by price movement alone — the weight a holding would "
       "have had if the manager did nothing, grown by its own return and renormalized."),
])


def define(key: str) -> GlossaryEntry | None:
    return GLOSSARY.get(key)


class TermCollector:
    """Records which metric terms a report actually renders (auto-sync core)."""

    def __init__(self) -> None:
        self.terms: set[str] = set()

    def mark(self, key: str) -> str:
        """Record term ``key`` as rendered; return its display term for inline use."""
        self.terms.add(key)
        entry = GLOSSARY.get(key)
        return entry.term if entry else key

    def mark_if(self, condition: Any, key: str) -> None:
        if condition is not None and condition is not False:
            self.terms.add(key)


def build_glossary(terms: Iterable[str]) -> tuple[list[GlossaryEntry], list[str]]:
    """Entries for the marked terms (sorted by display term) plus any *missing*.

    ``missing`` lists marked terms with no definition — a drift error that must
    stay empty (§13.8 direction: every marker has an entry).
    """
    known: list[GlossaryEntry] = []
    missing: list[str] = []
    for key in set(terms):
        entry = GLOSSARY.get(key)
        if entry is None:
            missing.append(key)
        else:
            known.append(entry)
    known.sort(key=lambda e: e.term.lower())
    return known, sorted(missing)


#: Checklist criterion key → glossary term (rows are always rendered).
_CHECKLIST_TERM = {
    "eps_positive": "eps", "revenue_growth": "revenue_growth", "roe": "roe",
    "debt_equity": "debt_equity", "price_200dma": "sma_200",
    "analysts": "analyst_coverage", "dispersion": "dispersion",
}


def register_report_terms(
    collector: TermCollector, *, data: Any,
    key_figures: Mapping[str, Any] | None = None,
    comparison: Mapping[str, Any] | None = None,
    technicals: Mapping[str, Any] | None = None,
    five_year: Mapping[str, Any] | None = None,
    dividends: Mapping[str, Any] | None = None,
    ownership: Mapping[str, Any] | None = None,
    earnings: Mapping[str, Any] | None = None,
    valuation_history: Mapping[str, Any] | None = None,
    checklist: Any | None = None,
) -> None:
    """Mark every metric term that the report actually shows (§10 auto-collect).

    Presence-gated: a term is marked only when its metric has a value in a
    rendered block, so the glossary page mirrors the report exactly.
    """
    c = collector
    # Headline / analyst view.
    c.mark_if(data.composite, "composite")
    c.mark_if(data.percentile, "percentile")
    c.mark_if(data.target, "target")
    c.mark_if(data.upside, "upside")
    c.mark_if(data.dispersion, "dispersion")
    c.mark_if(data.n_analysts, "analyst_coverage")
    c.mark_if(data.beta_to_benchmark, "beta")
    c.mark_if(data.r2_to_benchmark, "r_squared")
    c.mark_if(data.volatility_annual, "volatility")
    for comp in getattr(data, "components", []):
        if comp.get("key") == "analyst" and comp.get("available"):
            c.mark("consensus")

    # Key figures — mark only the figures that (a) have a value and (b) are defined.
    for fig in (key_figures or {}).get("figures", []):
        if fig.get("value") is not None and fig.get("key") in GLOSSARY:
            c.mark(fig["key"])
    if (key_figures or {}).get("week52"):
        c.mark("week_52_position")

    # Comparison + 5y history.
    if comparison and comparison.get("rebased"):
        c.mark("rebased")
    if comparison and comparison.get("benchmark", {}).get("correlation") is not None:
        c.mark("correlation")
    if five_year:
        if five_year.get("rebased"):
            c.mark("rebased")
        if five_year.get("drawdown"):
            c.mark("drawdown")

    # Technicals. (macd_above_signal is a bool shown either way → gate on presence.)
    if technicals and technicals.get("available"):
        c.mark_if(technicals.get("rsi14"), "rsi")
        if technicals.get("macd_above_signal") is not None:
            c.mark("macd")
        c.mark_if(technicals.get("sma50"), "sma_50")
        c.mark_if(technicals.get("sma200"), "sma_200")
        c.mark_if(technicals.get("momentum_12_1"), "momentum_12_1")
        if technicals.get("week52"):
            c.mark("week_52_position")

    # Earnings / valuation history.
    if earnings and earnings.get("available"):
        if earnings.get("revenue_series"):
            c.mark("revenue")
        if earnings.get("eps_series"):
            c.mark("eps")
    if valuation_history and valuation_history.get("available"):
        c.mark("pe")

    # Dividends & ownership.
    if dividends and dividends.get("pays"):
        c.mark("dividend_yield")
        c.mark_if(dividends.get("payout_ratio"), "payout_ratio")
    if ownership:
        if ownership.get("insider", {}).get("available"):
            c.mark("insider")
        if ownership.get("institutional", {}).get("available"):
            c.mark("institutional")

    # Checklist rows — only the ones that were actually MEASURED. Marking every
    # row regardless of status made a thinly-covered stock define Debt/equity,
    # Return on equity and Revenue growth in its glossary while rendering all
    # three as n/a, which is the opposite of "the glossary mirrors the report".
    if checklist is not None:
        for crit in getattr(checklist, "criteria", []):
            term = _CHECKLIST_TERM.get(crit.key)
            if term and getattr(crit, "status", None) != "n/a":
                c.mark(term)


def register_fund_report_terms(collector: TermCollector, data: Mapping[str, Any]) -> None:
    """Mark the metric terms the FUND report actually renders (§10 auto-collect).

    The fund-side counterpart of :func:`register_report_terms`: presence-gated
    against the computed report dict, so the fund report's glossary lists exactly
    the terms it shows — a figure that renders is defined, one that is absent is
    not. Keep this in step with the section renderers in ``report.builder``.
    """
    c = collector
    analysis = data.get("analysis") or {}
    primary = data.get("primary_benchmark")
    regression = (data.get("regressions") or {}).get(primary)
    risk = (data.get("risk") or {}).get(primary)

    # Executive dashboard.
    c.mark_if(analysis.get("blended_upside"), "upside")
    c.mark_if(analysis.get("coverage"), "coverage")
    c.mark_if((data.get("conclusion_metrics") or {}).get("dispersion_label"), "dispersion")
    c.mark_if(analysis.get("effective_n"), "effective_n")
    c.mark_if(analysis.get("hhi"), "hhi")
    if regression is not None:
        c.mark("beta")
        c.mark("r_squared")
        c.mark_if(getattr(regression, "alpha_annual", None), "alpha")

    # Risk & sensitivity table (gate each column on its own value).
    if risk is not None:
        c.mark_if(getattr(risk, "volatility", None), "volatility")
        c.mark_if(getattr(risk, "max_drawdown", None), "drawdown")
        c.mark_if(getattr(risk, "tracking_error", None), "tracking_error")
        c.mark_if(getattr(risk, "sharpe", None), "sharpe")
        c.mark_if(getattr(risk, "sortino", None), "sortino")
        c.mark_if(getattr(risk, "information_ratio", None), "information_ratio")
        if getattr(risk, "up_capture", None) is not None or \
                getattr(risk, "down_capture", None) is not None:
            c.mark("capture")
        if any(getattr(risk, key, None) is not None for key in
               ("var_historical_95", "var_historical_99", "var_normal_95")):
            c.mark("value_at_risk")

    # Performance table — the active (fund − benchmark) column.
    for row in data.get("returns") or []:
        if (row.get("active") or {}).get(primary) is not None:
            c.mark("active_return")
            break

    # Performance chart is always rebased to 100.
    if (data.get("charts") or {}).get("performance"):
        c.mark("rebased")

    # Return attribution.
    att = data.get("attribution") or {}
    if att.get("top_contributors") or att.get("top_detractors"):
        c.mark("contribution")

    # Allocation vs benchmark + costs.
    active = data.get("active") or {}
    if active.get("active_share") is not None and not active.get("suppressed"):
        c.mark("active_share")
    c.mark_if(active.get("fund_expense"), "expense_ratio")

    # Holdings maps: correlation (bubble colour) + composite standing (matrix).
    if data.get("bubble_map"):
        c.mark("correlation")
    if (data.get("quality_matrix") or {}).get("available"):
        c.mark("composite")
        c.mark("percentile")

    # Benchmark disclosure (§2.4): the report always names an index and its ETF
    # proxy; an international comparison also discloses currency treatment.
    resolution = data.get("benchmark_resolution") or {}
    if resolution.get("primary"):
        c.mark("proxy")
    if resolution.get("candidates"):        # the empirical-fit table shows R² + TE
        c.mark("tracking_error")
        c.mark("r_squared")
    if resolution.get("currency_mismatch_possible"):
        c.mark("currency_treatment")

    # Turnover & weight-drift.
    turnover = data.get("turnover") or {}
    if turnover.get("reported_ratio") is not None or turnover.get("dashboard_line"):
        c.mark("turnover")
    if turnover.get("latest"):
        c.mark("weight_drift")
        c.mark("active_change")
        c.mark("passive_drift")
