"""Checklist + change tracking for the per-stock report (§4). Pure.

The checklist is a table of **factual** met / not-met / n-a criteria against
disclosed thresholds — explicitly "configurable descriptive checks, not a
scoring system or recommendation". Comparators are fixed in code and shown next
to each threshold, so exactly-at-threshold behaviour is defined and testable
(§13.4): ``min_*`` criteria use ≥ (at the threshold → met), ``max_*`` use ≤,
and the strict-positivity checks (earnings, growth, price vs 200-day) use >.

Change tracking diffs the current run against the most recent stored snapshot
and reports deltas (target $/%, price, composite-percentile drift, consensus-mix
shift, flipped checklist statuses). With no prior snapshot it says so.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from . import format as fmt
from .stock_report import StockReportData

CHECKLIST_HEADER = (
    "Criteria are configurable descriptive checks measured against disclosed "
    "thresholds — not a scoring system, rating, or recommendation."
)

NO_PRIOR_NOTE = "No prior report on record for this symbol — this is the first snapshot."

#: Rendered in the threshold column when the threshold itself is unavailable, so
#: the row reads as unmeasurable rather than as a broken "> n/a" comparison.
NOT_MEASURABLE = "no threshold available"


# --- formatting ---------------------------------------------------------------


# Aliases onto the one formatting module (§2.4).
_pct = fmt.pct
_num = fmt.num
_money = fmt.price      # every money value here is a share price or target
_ordinal = fmt.ordinal


def _int(v: float | None) -> str:
    return "n/a" if v is None else f"{int(v)}"


# --- checklist ----------------------------------------------------------------


@dataclass
class Criterion:
    """One descriptive check with its measured value, threshold, and status."""

    key: str
    label: str
    value: float | None
    value_str: str
    comparator: str            # ">", ">=", "<="
    threshold: float | None
    threshold_str: str
    status: str                # "met" | "not_met" | "n/a"
    source: str


@dataclass
class Checklist:
    header: str
    criteria: list[Criterion]
    thresholds: dict[str, Any]  # the config thresholds, echoed for display

    def status_map(self) -> dict[str, str]:
        return {c.key: c.status for c in self.criteria}

    def label_map(self) -> dict[str, str]:
        return {c.key: c.label for c in self.criteria}


def _cmp(value: float | None, comparator: str, threshold: float | None) -> str:
    """Factual status. Missing value or threshold → n/a (never imputed)."""
    if value is None or threshold is None:
        return "n/a"
    if comparator == ">":
        return "met" if value > threshold else "not_met"
    if comparator == ">=":
        return "met" if value >= threshold else "not_met"
    if comparator == "<=":
        return "met" if value <= threshold else "not_met"
    return "n/a"  # pragma: no cover - unknown comparator


def _mom_raw(data: StockReportData) -> dict[str, Any]:
    for c in data.components:
        if c.get("key") == "momentum":
            return dict(c.get("raw") or {})
    return {}


def _latest_eps(data: StockReportData) -> float | None:
    hist = (data.earnings or {}).get("history") or []
    for row in reversed(hist):
        if isinstance(row, dict) and row.get("eps") is not None:
            return float(row["eps"])
    return None


def evaluate_checklist(
    data: StockReportData, thresholds: Mapping[str, Any] | None = None
) -> Checklist:
    """Evaluate the default criteria set against config thresholds (§4.1)."""
    t = dict(thresholds or {})
    min_analysts = t.get("min_analysts", 5)
    min_roe = t.get("min_roe", 0.10)
    max_de = t.get("max_debt_equity", 1.0)
    max_disp = t.get("max_dispersion", 0.30)
    min_growth = t.get("min_revenue_growth", 0.0)
    min_eps = t.get("min_eps", 0.0)

    om = data.own_metrics
    mom = _mom_raw(data)
    price = mom.get("price") if mom.get("price") is not None else data.price
    sma200 = mom.get("price_avg_200")
    eps = _latest_eps(data)

    def crit(key, label, value, comparator, threshold, fmt: Callable[[float | None], str],
             source, thr_str=None) -> Criterion:
        # A criterion whose THRESHOLD is itself unavailable (the 200-day average
        # on a short history) has nothing to compare against. Blank the
        # comparator rather than rendering "> n/a", which reads as a broken
        # comparison instead of as an unmeasurable check (§2.1).
        rendered_threshold = thr_str if thr_str is not None else fmt(threshold)
        shown_comparator = comparator if threshold is not None else ""
        if threshold is None:
            rendered_threshold = NOT_MEASURABLE
        return Criterion(
            key=key, label=label, value=value, value_str=fmt(value),
            comparator=shown_comparator, threshold=threshold,
            threshold_str=rendered_threshold,
            status=_cmp(value, comparator, threshold), source=source,
        )

    criteria = [
        crit("eps_positive", "Positive trailing earnings (diluted EPS)", eps, ">", min_eps,
             lambda v: _num(v, 2), "FMP income statement"),
        crit("revenue_growth", "Revenue growth above threshold", om.get("revenue_growth"), ">",
             min_growth, _pct, "FMP fundamentals"),
        crit("roe", "Return on equity at or above threshold", om.get("roe"), ">=", min_roe,
             _pct, "FMP fundamentals"),
        crit("debt_equity", "Debt / equity at or below threshold", om.get("debt_equity"), "<=",
             max_de, lambda v: _num(v, 2), "FMP fundamentals"),
        crit("price_200dma", "Price above its 200-day average", price, ">", sma200,
             _money, "Price history", thr_str=_money(sma200)),
        crit("analysts", "Analyst coverage at or above threshold", data.n_analysts, ">=",
             min_analysts, _int, "Analyst consensus"),
        crit("dispersion", "Target dispersion at or below threshold", data.dispersion, "<=",
             max_disp, _pct, "Analyst consensus"),
    ]
    return Checklist(header=CHECKLIST_HEADER, criteria=criteria, thresholds=t)


# --- snapshot + change tracking ----------------------------------------------


def _consensus_mix(data: StockReportData) -> dict[str, int]:
    for c in data.components:
        if c.get("key") == "analyst":
            raw = c.get("raw") or {}
            return {k: int(raw[k]) for k in ("strong_buy", "buy", "hold", "sell", "strong_sell")
                    if raw.get(k) is not None}
    return {}


def snapshot_from_data(data: StockReportData, checklist: Checklist) -> dict[str, Any]:
    """The pure, serializable snapshot payload persisted for change tracking."""
    return {
        "symbol": data.symbol, "as_of": data.as_of, "price": data.price,
        "target": data.target, "upside": data.upside, "composite": data.composite,
        "percentile": data.percentile, "n_analysts": data.n_analysts,
        "dispersion": data.dispersion, "grades": _consensus_mix(data),
        "checklist": checklist.status_map(),
    }


@dataclass
class Change:
    key: str
    label: str
    text: str
    prior: Any = None
    current: Any = None
    delta: Any = None


@dataclass
class ChangeReport:
    has_prior: bool
    current_as_of: str | None
    prior_as_of: str | None
    changes: list[Change] = field(default_factory=list)
    note: str = ""


def build_change_report(
    current: Mapping[str, Any],
    prior: Mapping[str, Any] | None,
    labels: Mapping[str, str] | None = None,
) -> ChangeReport:
    """Diff the current snapshot against the prior one (§4.2). Pure.

    ``labels`` maps checklist keys to their display labels (from the current
    :class:`Checklist`) so flipped-status lines read naturally.
    """
    cur_as_of = current.get("as_of") or current.get("ts_utc")
    if prior is None:
        return ChangeReport(has_prior=False, current_as_of=cur_as_of,
                            prior_as_of=None, note=NO_PRIOR_NOTE)
    labels = dict(labels or {})
    prior_as_of = prior.get("as_of") or prior.get("ts_utc")
    since = f" since {prior_as_of}" if prior_as_of else ""
    changes: list[Change] = []

    # Analyst median target ($ and %).
    pt, ct = prior.get("target"), current.get("target")
    if pt is not None and ct is not None and pt != ct:
        pct = (ct / pt - 1.0) if pt else None
        changes.append(Change(
            "target", "Analyst median target",
            f"Analyst median target moved {_money(pt)} → {_money(ct)} "
            f"({_pct(pct, signed=True)}){since}.",
            prior=pt, current=ct, delta=ct - pt))

    # Price change.
    pp, cp = prior.get("price"), current.get("price")
    if pp is not None and cp is not None and pp != cp:
        pct = (cp / pp - 1.0) if pp else None
        changes.append(Change(
            "price", "Price",
            f"Price moved {_money(pp)} → {_money(cp)} ({_pct(pct, signed=True)}){since}.",
            prior=pp, current=cp, delta=cp - pp))

    # Composite percentile drift (percentile points).
    pperc, cperc = prior.get("percentile"), current.get("percentile")
    if pperc is not None and cperc is not None and round(pperc) != round(cperc):
        changes.append(Change(
            "percentile", "Composite percentile",
            f"Composite percentile drifted {_ordinal(round(pperc))} → "
            f"{_ordinal(round(cperc))} ({fmt.signed_points(cperc - pperc)} points){since}.",
            prior=pperc, current=cperc, delta=cperc - pperc))

    # Consensus mix shift (buys / holds / sells).
    pg, cg = prior.get("grades") or {}, current.get("grades") or {}
    if pg and cg:
        p_buys = int(pg.get("strong_buy", 0)) + int(pg.get("buy", 0))
        c_buys = int(cg.get("strong_buy", 0)) + int(cg.get("buy", 0))
        p_sells = int(pg.get("sell", 0)) + int(pg.get("strong_sell", 0))
        c_sells = int(cg.get("sell", 0)) + int(cg.get("strong_sell", 0))
        p_holds, c_holds = int(pg.get("hold", 0)), int(cg.get("hold", 0))
        if (p_buys, p_holds, p_sells) != (c_buys, c_holds, c_sells):
            changes.append(Change(
                "consensus", "Consensus mix",
                f"Consensus mix shifted: buys {p_buys} → {c_buys}, holds {p_holds} → "
                f"{c_holds}, sells {p_sells} → {c_sells}{since}.",
                prior=(p_buys, p_holds, p_sells), current=(c_buys, c_holds, c_sells)))

    # Flipped checklist statuses.
    pc, cc = prior.get("checklist") or {}, current.get("checklist") or {}
    for key in sorted(set(pc) & set(cc)):
        if pc[key] != cc[key]:
            label = labels.get(key, key)
            changes.append(Change(
                f"checklist_{key}", label,
                f"Checklist ‘{label}’ changed from "
                f"{pc[key].replace('_', ' ')} to {cc[key].replace('_', ' ')}{since}.",
                prior=pc[key], current=cc[key]))

    return ChangeReport(has_prior=True, current_as_of=cur_as_of,
                        prior_as_of=prior_as_of, changes=changes)
