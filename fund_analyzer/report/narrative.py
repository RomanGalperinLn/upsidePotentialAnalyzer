"""Deterministic, rules-based conclusion (§12) — descriptive, never advisory.

Every sentence is emitted by a template that fires on a computed metric and
states the fact plus its caveat. There is no free-form generation anywhere:
identical inputs produce identical prose, and each sentence traces to a
number shown elsewhere in the report.

The hard rules from §12 are enforced in code, not merely intended:

* :data:`BANNED_PHRASES` are words of recommendation or return-prediction.
  :func:`check_compliance` scans the assembled text and
  :func:`build_conclusion` refuses to emit a sentence containing one, so a
  careless future edit fails loudly instead of shipping advice.
* Every sentence carries the metric key it came from, making traceability
  testable rather than aspirational.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

#: Words/phrases that would turn description into advice or prediction.
#: Matched case-insensitively on word boundaries.
BANNED_PHRASES: tuple[str, ...] = (
    "buy", "sell", "hold", "should", "recommend", "recommended",
    "recommendation", "consider", "avoid", "attractive", "undervalued",
    "overvalued", "cheap", "expensive", "bargain", "opportunity",
    "outperform", "underperform", "will rise", "will fall", "will return",
    "expect to gain", "poised", "set to", "target price implies gains",
    "good investment", "bad investment", "strong buy", "we advise",
    "advisable", "prudent", "safe bet", "sure thing", "guaranteed",
    # audit F-11: retail-facing verdict vocabulary the original list missed.
    # NOTE: "conviction" is deliberately NOT here — the app uses "low-conviction
    # target" / "high-conviction names" as a neutral signal-strength descriptor.
    "compelling", "must own", "must-own", "no-brainer",
    "no brainer", "back up the truck", "table pounder", "table-pounder",
    "slam dunk", "screaming", "can't lose", "cannot lose", "pounding the table",
)

_BANNED_RE = re.compile(
    r"\b(" + "|".join(re.escape(phrase) for phrase in BANNED_PHRASES) + r")\b",
    re.IGNORECASE,
)


@dataclass
class Sentence:
    """One conclusion sentence and the metric that produced it."""

    metric: str
    text: str


def check_compliance(text: str) -> list[str]:
    """Return every banned phrase found in ``text`` (empty list = clean)."""
    return sorted({match.group(1).lower() for match in _BANNED_RE.finditer(text)})


def _pct(value: float | None, places: int = 1, signed: bool = True) -> str | None:
    if value is None:
        return None
    return f"{value * 100.0:{'+' if signed else ''}.{places}f}%"


def _num(value: float | None, places: int = 2) -> str | None:
    return None if value is None else f"{value:.{places}f}"


def build_conclusion(metrics: Mapping[str, Any]) -> list[Sentence]:
    """Assemble the conclusion from computed metrics (§12.2).

    ``metrics`` is a flat mapping produced by the builder; every key is
    optional and a sentence is simply skipped when its inputs are missing —
    the report never invents a claim to fill space. Sentences containing a
    banned phrase are dropped defensively (and would fail the test suite).
    """
    fund = str(metrics.get("fund", "The fund"))
    window = str(metrics.get("window", "the period"))
    primary = metrics.get("primary_benchmark")
    sentences: list[Sentence] = []

    def emit(metric: str, text: str) -> None:
        if text and not check_compliance(text):
            sentences.append(Sentence(metric, text))

    # 1. Performance vs benchmark, always paired with the standing note.
    fund_return = _pct(metrics.get("fund_return"))
    bench_return = _pct(metrics.get("benchmark_return"))
    active = _pct(metrics.get("active_return"))
    if fund_return and bench_return and primary:
        emit(
            "fund_return",
            f"Over {window}, {fund} returned {fund_return} on a total-return "
            f"basis versus {bench_return} for {primary} "
            f"(active {active}). Past performance does not indicate future results.",
        )
    elif fund_return:
        emit(
            "fund_return",
            f"Over {window}, {fund} returned {fund_return} on a total-return "
            "basis. Past performance does not indicate future results.",
        )

    # 2. Beta/alpha with the R² reliability qualifier attached.
    beta = _num(metrics.get("beta"))
    r_squared = _num(metrics.get("r_squared"))
    if beta and r_squared and primary:
        text = (
            f"Its beta to {primary} is {beta} with an R² of {r_squared}; "
            "the lower the R², the less of the fund's movement the benchmark "
            "explains, and the less weight the relative statistics carry."
        )
        alpha = _pct(metrics.get("alpha_annual"))
        if alpha:
            text += (
                f" Annualized alpha over the same window was {alpha}, a "
                "historical residual rather than a projection."
            )
        emit("beta", text)

    # 3. Volatility / drawdown / tracking error — the risk posture vs benchmark.
    volatility = _pct(metrics.get("volatility"), signed=False)
    drawdown = _pct(metrics.get("max_drawdown"))
    tracking = _pct(metrics.get("tracking_error"), signed=False)
    if volatility:
        text = f"Annualized volatility over the window was {volatility}"
        if drawdown:
            text += f", and the deepest peak-to-trough decline was {drawdown}"
        if tracking and primary:
            text += f"; its tracking error versus {primary} was {tracking}"
        emit("volatility", text + ".")

    # 4. Concentration (weight-based only; correlation removed in v4.1).
    effective_n = metrics.get("effective_n")
    if effective_n is not None:
        emit(
            "effective_n",
            f"Measured on the analyzed holdings, the portfolio's effective "
            f"number of positions is approximately {effective_n:.1f}.",
        )

    # 5. Analyst targets — explicitly third-party opinion.
    upside = _pct(metrics.get("blended_upside"))
    if upside:
        dispersion = metrics.get("dispersion_label", "mixed")
        coverage = _pct(metrics.get("coverage_of_analyzed"), signed=False)
        text = (
            f"Consensus analyst targets across covered holdings imply a "
            f"weighted {upside} move, with {dispersion} dispersion between "
            "individual low and high targets"
        )
        if coverage:
            text += f" and target coverage of {coverage} of the analyzed weight"
        emit("blended_upside", text + ". Price targets are third-party opinion, not guarantees.")

    # 5b. Active share vs benchmark + expense ratio (§4A.4) — factual, thresholds
    #     disclosed, no recommendation verbs.
    active_share = metrics.get("active_share")
    bench_etf = metrics.get("active_benchmark")
    if active_share is not None and bench_etf:
        read = metrics.get("active_share_read", "different")
        emit("active_share",
             f"Active share versus {bench_etf} is {active_share * 100:.0f}%, indicating "
             f"holdings that are {read} (0% would be identical, 100% no overlap).")
    fund_exp = metrics.get("fund_expense")
    bench_exp = metrics.get("benchmark_expense")
    if fund_exp is not None and bench_exp is not None and bench_etf:
        emit("expense",
             f"The fund's expense ratio of {fund_exp * 100:.2f}% compares with "
             f"{bench_exp * 100:.2f}% for {bench_etf}; the difference is a certain, "
             "compounding cost rather than an estimate.")

    # 6. Coverage / unanalyzed tail — the honesty closer.
    tail = _pct(metrics.get("unanalyzed_tail"), signed=False)
    if tail:
        emit(
            "unanalyzed_tail",
            f"Finally, {tail} of the fund by weight sits outside the analyzed "
            "holdings and is not reflected in any holdings-derived figure above.",
        )
    return sentences


def render_conclusion_text(sentences: list[Sentence]) -> str:
    """Join sentences into the conclusion paragraph block."""
    return " ".join(sentence.text for sentence in sentences)
