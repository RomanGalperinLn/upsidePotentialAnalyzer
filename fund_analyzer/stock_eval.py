"""Global Evaluation + Key Points for the per-stock report (§2, §3).

Both are *transparent restatements* of already-computed numbers — never a rating
and never advice:

* :func:`build_global_evaluation` lays out ~6 dimensions, each showing its raw
  inputs. Where a dimension has a v3 sub-score (analyst, quality, momentum) the
  dimension score **is** that sub-score exactly; the descriptive dimensions
  (valuation, risk, ownership) carry ``score=None`` and surface their raw
  figures (ownership exposes the insider and institutional sub-scores verbatim).
  The headline is the v3 composite percentile among sector peers within
  coverage — labeled exactly that, with no verdict word anywhere (§13.2).

* :func:`build_key_points` emits at most six deterministic, templated bullets
  ordered by materiality (largest deviations from peer medians / benchmark
  first). Every bullet's numbers come from a field shown elsewhere in the
  report, so it is traceable (§13.3), and every bullet is banned-phrase-clean.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .report.narrative import check_compliance
from .stock_report import StockReportData

MAX_KEY_POINTS = 6

METRIC_LABELS: dict[str, str] = {
    "pe": "Trailing P/E", "forward_pe": "Forward P/E", "peg": "PEG ratio",
    "roe": "Return on equity", "gross_margin": "Gross margin",
    "net_margin": "Net margin", "debt_equity": "Debt / equity",
    "revenue_growth": "Revenue growth",
}
_PCT_METRICS = frozenset({"roe", "gross_margin", "net_margin", "revenue_growth"})

GLOBAL_EVAL_NOTE = (
    "Each dimension shows its raw inputs; scored dimensions use the v3 "
    "sub-scores renormalized over whatever is available. This is a descriptive "
    "summary of measured data, not a rating, score-out-of-five, or verdict."
)
PERCENTILE_LABEL = "composite percentile among sector peers within coverage"


# --- formatting (deterministic) ----------------------------------------------


def _pct(value: float | None, places: int = 1, signed: bool = False) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100.0:{'+' if signed else ''}.{places}f}%"


def _mult(value: float | None, places: int = 1) -> str:
    return "n/a" if value is None else f"{value:.{places}f}×"


def _num(value: float | None, places: int = 2) -> str:
    return "n/a" if value is None else f"{value:.{places}f}"


def _money(value: float | None) -> str:
    if value is None:
        return "n/a"
    a = abs(value)
    if a >= 1e12:
        return f"${value / 1e12:.2f}T"
    if a >= 1e9:
        return f"${value / 1e9:.2f}B"
    if a >= 1e6:
        return f"${value / 1e6:.2f}M"
    if a >= 100:
        return f"${value:,.0f}"
    return f"${value:,.2f}"


def _metric_str(metric: str, value: float | None) -> str:
    if value is None:
        return "n/a"
    if metric in _PCT_METRICS:
        return _pct(value)
    if metric in ("pe", "forward_pe", "peg"):
        return _mult(value)
    return _num(value)


def _rel_dev(value: float | None, median: float | None) -> float | None:
    """Symmetric relative deviation |a−b|/(|a|+|b|) ∈ [0,1).

    Bounded and unit-free, so a P/E gap and a margin gap rank on one comparable
    materiality scale (§3 "biggest deviations from peer medians"). A raw ratio
    (value/median−1) would explode when the peer median is small; this does not.
    """
    if value is None or median is None:
        return None
    denom = abs(value) + abs(median)
    return abs(value - median) / denom if denom > 0 else None


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


# --- Global Evaluation --------------------------------------------------------


@dataclass
class GlobalDimension:
    """One evaluation dimension with its raw inputs on show (§2)."""

    key: str
    label: str
    score: float | None          # v3 sub-score in [-1,1], or None if descriptive
    available: bool
    inputs: dict[str, Any] = field(default_factory=dict)
    note: str = ""


@dataclass
class GlobalEvaluation:
    dimensions: list[GlobalDimension]
    composite: float | None
    percentile: float | None
    percentile_label: str
    peer_set_size: int
    headline: str
    weights_used: dict[str, float]
    weights_configured: dict[str, float]
    note: str = GLOBAL_EVAL_NOTE


def _component(data: StockReportData, key: str) -> dict[str, Any]:
    for c in data.components:
        if c.get("key") == key:
            return c
    return {"key": key, "score": None, "available": False, "raw": {}, "note": ""}


def build_global_evaluation(data: StockReportData) -> GlobalEvaluation:
    """Assemble the transparent ~6-dimension summary (§2). Pure."""
    analyst = _component(data, "analyst")
    fundamentals = _component(data, "fundamentals")
    momentum = _component(data, "momentum")
    insider = _component(data, "insider")
    institutional = _component(data, "institutional")

    dims: list[GlobalDimension] = []

    # 1. Analyst consensus — the v3 analyst sub-score, inputs visible.
    a_raw = dict(analyst.get("raw") or {})
    dims.append(GlobalDimension(
        "analyst", "Analyst consensus", analyst.get("score"), bool(analyst.get("available")),
        inputs={"upside": data.upside, "target": data.target, "target_stat": data.target_stat,
                "n_analysts": data.n_analysts, "target_low": data.target_low,
                "target_high": data.target_high,
                "buy_mix": {k: a_raw.get(k) for k in
                            ("strong_buy", "buy", "hold", "sell", "strong_sell")
                            if a_raw.get(k) is not None},
                "rating_component": a_raw.get("rating_component"),
                "upside_component": a_raw.get("upside_component")},
    ))

    # 2. Valuation vs peers — descriptive slice; own multiple vs peer median.
    val_inputs: dict[str, Any] = {}
    for metric in ("forward_pe", "pe", "peg"):
        own = data.own_metrics.get(metric)
        med = data.peer_medians.get(metric)
        if own is not None or med is not None:
            val_inputs[metric] = {"own": own, "peer_median": med,
                                  "peer_count": data.peer_metric_counts.get(metric, 0)}
    dims.append(GlobalDimension(
        "valuation", "Valuation vs peers", None, bool(val_inputs), inputs=val_inputs,
        note="Multiples versus the sector-peer median; described, not judged.",
    ))

    # 3. Quality / fundamentals — the v3 fundamentals sub-score.
    metrics_raw = dict((fundamentals.get("raw") or {}).get("metrics") or {})
    q_inputs = {m: {"value": info.get("value"), "percentile": info.get("percentile"),
                    "peer_median": data.peer_medians.get(m),
                    "peer_count": data.peer_metric_counts.get(m, 0)}
                for m, info in metrics_raw.items()}
    dims.append(GlobalDimension(
        "quality", "Quality / fundamentals", fundamentals.get("score"),
        bool(fundamentals.get("available")), inputs=q_inputs,
    ))

    # 4. Risk — descriptive: volatility, beta + R² vs the resolved benchmark.
    risk_avail = data.beta_to_benchmark is not None or data.volatility_annual is not None
    dims.append(GlobalDimension(
        "risk", "Risk", None, risk_avail,
        inputs={"volatility_annual": data.volatility_annual, "beta": data.beta_to_benchmark,
                "r2": data.r2_to_benchmark, "benchmark": data.benchmark_symbol,
                "observations": data.observations, "window": data.window},
        note="Beta travels with its R²; a low R² means the benchmark explains little.",
    ))

    # 5. Momentum / technical — the v3 momentum sub-score (neutral).
    m_raw = dict(momentum.get("raw") or {})
    dims.append(GlobalDimension(
        "momentum", "Momentum / technical", momentum.get("score"),
        bool(momentum.get("available")),
        inputs={"price": m_raw.get("price"), "price_avg_200": m_raw.get("price_avg_200"),
                "vs_200d": m_raw.get("vs_200d")},
        note="Trend measure only (price vs 200-day average); not a signal.",
    ))

    # 6. Ownership — descriptive; exposes the insider & institutional sub-scores.
    dims.append(GlobalDimension(
        "ownership", "Ownership", None,
        bool(insider.get("available") or institutional.get("available")),
        inputs={"insider_score": insider.get("score"),
                "insider_available": bool(insider.get("available")),
                "insider_raw": dict(insider.get("raw") or {}),
                "institutional_score": institutional.get("score"),
                "institutional_available": bool(institutional.get("available")),
                "institutional_raw": dict(institutional.get("raw") or {})},
    ))

    headline = _eval_headline(data.percentile, data.composite, data.peer_set_size)
    return GlobalEvaluation(
        dimensions=dims, composite=data.composite, percentile=data.percentile,
        percentile_label=PERCENTILE_LABEL, peer_set_size=data.peer_set_size,
        headline=headline, weights_used=dict(data.weights_used),
        weights_configured=dict(data.weights_configured),
    )


def _eval_headline(percentile: float | None, composite: float | None, peers: int) -> str:
    """Neutral factual headline — states the standing, never a verdict."""
    if percentile is None or composite is None:
        return ("Composite standing is unavailable — too few peer dimensions were "
                "measured to place this security within coverage.")
    return (f"Composite standing: {_ordinal(round(percentile))} percentile among "
            f"{peers} sector peers within coverage "
            f"(composite {composite:+.2f} on a −1 to +1 scale).")


# --- Key Points (rules engine) -----------------------------------------------


@dataclass
class KeyPoint:
    """One templated, traceable fact (§3)."""

    key: str
    text: str
    materiality: float
    values: dict[str, float] = field(default_factory=dict)


def _candidates(data: StockReportData) -> list[KeyPoint]:
    out: list[KeyPoint] = []

    # Valuation deviation from the peer median (largest first).
    for metric in ("forward_pe", "pe"):
        own = data.own_metrics.get(metric)
        med = data.peer_medians.get(metric)
        if own is not None and med and med > 0:
            label = "forward earnings" if metric == "forward_pe" else "trailing earnings"
            out.append(KeyPoint(
                f"valuation_{metric}",
                (f"Trades at {_mult(own)} {label} versus {_mult(med)} for the sector-peer "
                 f"median ({data.peer_metric_counts.get(metric, 0)} peers)."),
                _rel_dev(own, med) or 0.0, {"own": own, "peer_median": med}))
            break  # one valuation bullet (prefer forward)

    # Analyst target + implied move.
    if data.upside is not None and data.target is not None:
        rng = ""
        if data.target_low is not None and data.target_high is not None:
            rng = f"; range {_money(data.target_low)}–{_money(data.target_high)}"
        na = f"{data.n_analysts} analyst{'s' if (data.n_analysts or 0) != 1 else ''}" \
            if data.n_analysts else "analyst consensus"
        stat = data.target_stat or "consensus"
        out.append(KeyPoint(
            "analyst",
            (f"Analyst {stat} target of {_money(data.target)} is {_pct(data.upside, signed=True)} "
             f"versus the current price ({na}{rng})."),
            abs(data.upside), {"target": data.target, "upside": data.upside}))

    # Insider net activity.
    ins = _component(data, "insider")
    if ins.get("available"):
        raw = dict(ins.get("raw") or {})
        score = ins.get("score") or 0.0
        bc, sc = raw.get("buy_count"), raw.get("sell_count")
        bv, sv = raw.get("buy_volume"), raw.get("sell_volume")
        if bv is not None and sv is not None and (bv or sv):
            net = float(bv) - float(sv)
            direction = "net buying" if net > 0 else ("net selling" if net < 0 else "balanced")
            out.append(KeyPoint(
                "insider",
                (f"Insider transactions show {direction} over the trailing window "
                 f"({_money(bv)} acquired versus {_money(sv)} disposed)."),
                abs(float(score)), {"insider_score": float(score)}))
        elif bc is not None and sc is not None and (bc or sc):
            out.append(KeyPoint(
                "insider",
                (f"{int(bc)} insider acquisition{'s' if bc != 1 else ''} versus {int(sc)} "
                 f"disposal{'s' if sc != 1 else ''} over the trailing window."),
                abs(float(score)), {"insider_score": float(score)}))

    # Institutional QoQ.
    inst = _component(data, "institutional")
    if inst.get("available"):
        raw = dict(inst.get("raw") or {})
        qoq = raw.get("qoq_change")
        if qoq is not None:
            direction = "rose" if qoq > 0 else ("fell" if qoq < 0 else "held")
            out.append(KeyPoint(
                "institutional",
                f"Institutional holder count {direction} {_pct(abs(qoq))} quarter-over-quarter.",
                abs(float(qoq)), {"qoq_change": float(qoq)}))

    # Quality metric with the largest deviation from the peer median.
    metrics_raw = dict((_component(data, "fundamentals").get("raw") or {}).get("metrics") or {})
    best = None
    for metric, info in metrics_raw.items():
        pct = info.get("percentile")
        if pct is None:
            continue
        # Prefer the same relative-deviation scale as valuation; fall back to
        # rank distance only when no peer median is available.
        rel = _rel_dev(info.get("value"), data.peer_medians.get(metric))
        materiality = rel if rel is not None else abs(pct - 50.0) / 50.0
        if best is None or materiality > best[0]:
            best = (materiality, metric, info)
    if best is not None:
        materiality, metric, info = best
        med = data.peer_medians.get(metric)
        med_str = f" versus a sector-peer median of {_metric_str(metric, med)}" if med is not None else ""
        out.append(KeyPoint(
            f"quality_{metric}",
            (f"{METRIC_LABELS.get(metric, metric)} of {_metric_str(metric, info.get('value'))}"
             f"{med_str} ({_ordinal(round(info['percentile']))} percentile among peers)."),
            materiality, {"value": float(info["value"]) if info.get("value") is not None else 0.0}))

    # Trend: price vs its 200-day average.
    m_raw = dict(_component(data, "momentum").get("raw") or {})
    vs = m_raw.get("vs_200d")
    if vs is not None:
        side = "above" if vs > 0 else "below"
        out.append(KeyPoint(
            "momentum",
            f"Trades {_pct(abs(vs))} {side} its 200-day moving average.",
            abs(float(vs)), {"vs_200d": float(vs)}))

    # Risk: beta to the benchmark (secondary weight so it rarely crowds out signal).
    if data.beta_to_benchmark is not None:
        r2 = f", R² {_num(data.r2_to_benchmark)}" if data.r2_to_benchmark is not None else ""
        vol = f"; annualized volatility {_pct(data.volatility_annual)}" if data.volatility_annual is not None else ""
        out.append(KeyPoint(
            "risk",
            (f"Beta of {_num(data.beta_to_benchmark)} to {data.benchmark_symbol or 'the benchmark'}"
             f"{r2}{vol}."),
            abs(data.beta_to_benchmark - 1.0) * 0.5,
            {"beta": data.beta_to_benchmark}))

    return out


#: Deterministic tie-break order when two candidates share a materiality.
_KEY_ORDER = ("valuation_forward_pe", "valuation_pe", "analyst", "quality", "insider",
              "institutional", "momentum", "risk")


def _tie_rank(key: str) -> int:
    for i, prefix in enumerate(_KEY_ORDER):
        if key.startswith(prefix):
            return i
    return len(_KEY_ORDER)


def build_key_points(data: StockReportData, limit: int = MAX_KEY_POINTS) -> list[KeyPoint]:
    """Top-``limit`` materiality-ordered, banned-phrase-clean bullets (§3)."""
    cands = [c for c in _candidates(data) if not check_compliance(c.text)]
    cands.sort(key=lambda c: (-c.materiality, _tie_rank(c.key)))
    return cands[:limit]
