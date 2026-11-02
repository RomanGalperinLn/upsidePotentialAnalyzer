"""Data-quality confidence line (pure).

The app already *knows* when it is working with thin or unvalidated data —
top-10-only holdings, a missing category, a benchmark it could not empirically
validate, a stale issuer file. That honesty normally lives in scattered internal
flags. This module gathers it into one compact, factual line per report/tab so
the user can calibrate how much weight to put on everything else.

It states facts, never a grade or a verdict — "based on 10 of ~2,900 holdings
(49% of fund weight)", not "low-quality data". Each fact carries an ``ok`` flag
so a UI can colour it, but the text is descriptive either way.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass
class DataQualityFact:
    key: str
    label: str
    value: str
    ok: bool

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "label": self.label, "value": self.value, "ok": self.ok}


@dataclass
class DataQuality:
    line: str
    facts: list[DataQualityFact] = field(default_factory=list)

    @property
    def all_ok(self) -> bool:
        return all(f.ok for f in self.facts)

    def to_dict(self) -> dict[str, Any]:
        return {"line": self.line, "all_ok": self.all_ok,
                "facts": [f.to_dict() for f in self.facts]}


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def _basis_fact(analysis: Mapping[str, Any]) -> DataQualityFact:
    total = analysis.get("total_holdings_count")
    analyzed = len(analysis.get("rows_ext") or []) or None
    coverage = analysis.get("coverage")
    full = analysis.get("holdings_full")
    cov = f"{_pct(coverage)} of fund weight" if coverage is not None else "coverage n/a"
    if full:
        total_str = f"all {total} holdings" if total else "full holdings"
        value = f"{total_str} ({cov} analyzed)"
        ok = coverage is None or coverage >= 0.5
    else:
        seen = f"top {analyzed}" if analyzed else "top holdings"
        of = f" of ~{total}" if total else ""
        value = f"{seen}{of} holdings ({cov})"
        ok = coverage is not None and coverage >= 0.5
    return DataQualityFact("basis", "Holdings basis", value, ok)


def _staleness_fact(analysis: Mapping[str, Any]) -> DataQualityFact:
    as_of = analysis.get("holdings_as_of")
    src = analysis.get("holdings_source")
    if as_of:
        value = f"as of {as_of}" + (f" ({str(src).split(' ')[0]})" if src else "")
        return DataQualityFact("staleness", "Holdings freshness", value, True)
    return DataQualityFact("staleness", "Holdings freshness", "as-of date unavailable", False)


def _category_fact(meta: Mapping[str, Any]) -> DataQualityFact:
    cat = meta.get("category")
    if cat:
        return DataQualityFact("category", "Category", str(cat), True)
    return DataQualityFact("category", "Category", "unavailable (weakens benchmark inference)", False)


def _benchmark_fact(resolution: Mapping[str, Any]) -> DataQualityFact:
    primary = resolution.get("primary") or "n/a"
    flags = set(resolution.get("flags") or [])
    r2 = None
    for c in resolution.get("candidates") or []:
        if c.get("symbol") == primary and c.get("r_squared") is not None:
            r2 = c["r_squared"]
            break
    if "UNRESOLVED" in flags:
        return DataQualityFact("benchmark", "Benchmark",
                               f"{primary} — unresolved, total-market fallback", False)
    if "UNVALIDATED" in flags:
        return DataQualityFact("benchmark", "Benchmark",
                               f"{primary} — not empirically validated (short history)", False)
    if "METADATA_CONFLICT" in flags:
        return DataQualityFact("benchmark", "Benchmark",
                               f"{primary} — metadata/returns conflict, empirical winner used", False)
    r2_str = f" (R²={r2:.2f})" if r2 is not None else ""
    switched = " [empirically switched]" if "AUTO_SWITCH" in flags else ""
    return DataQualityFact("benchmark", "Benchmark", f"{primary} validated{r2_str}{switched}", True)


def assess(
    analysis: Mapping[str, Any],
    *,
    resolution: Mapping[str, Any] | None = None,
    meta: Mapping[str, Any] | None = None,
    turnover: Mapping[str, Any] | None = None,
) -> DataQuality:
    """Assemble the confidence line from whatever is available (pure).

    ``analysis`` is the flat analyze result (coverage/depth/as-of are enough for
    the always-available basis + freshness facts). ``meta`` adds the category
    fact; ``resolution`` (report/benchmark paths only) adds the benchmark
    empirical-validation fact; ``turnover`` adds a flag when the reported ratio
    failed the plausibility check (§3.4).
    """
    facts = [_basis_fact(analysis)]
    if meta is not None:
        facts.append(_category_fact(meta))
    if resolution is not None:
        facts.append(_benchmark_fact(resolution))
    facts.append(_staleness_fact(analysis))
    if turnover is not None and turnover.get("reported_suspect"):
        facts.append(DataQualityFact(
            "turnover", "Reported turnover",
            "source value failed a plausibility check — suppressed", False))
    line = "Based on " + " · ".join(f.value for f in facts) + "."
    return DataQuality(line=line, facts=facts)


# --- per-stock confidence line (§2.7) ----------------------------------------

#: Below this many covering analysts, the consensus figures are thin enough to
#: flag — it matches the stock checklist's own coverage threshold.
_THIN_COVERAGE = 5

#: An R² this low means the benchmark explains almost nothing, so the beta
#: printed beside it should be read with that in mind.
_WEAK_FIT_R2 = 0.20


def _coverage_fact(n_analysts: Any) -> DataQualityFact:
    if not n_analysts:
        return DataQualityFact("coverage", "Analyst coverage",
                               "no analyst coverage", False)
    n = int(n_analysts)
    plural = "analyst" if n == 1 else "analysts"
    return DataQualityFact("coverage", "Analyst coverage", f"{n} {plural}",
                           n >= _THIN_COVERAGE)


def _figures_fact(present: int, total: int) -> DataQualityFact:
    if not total:
        return DataQualityFact("figures", "Fundamentals", "no fundamentals", False)
    return DataQualityFact("figures", "Fundamentals",
                           f"{present} of {total} key figures",
                           present >= total * 0.4)


def _peers_fact(peer_count: Any) -> DataQualityFact:
    n = int(peer_count or 0)
    if n == 0:
        return DataQualityFact("peers", "Peer set", "no comparable peers", False)
    plural = "peer" if n == 1 else "peers"
    return DataQualityFact("peers", "Peer set", f"{n} sector {plural}", n >= 3)


def _fit_fact(benchmark: Any, r2: Any) -> DataQualityFact | None:
    if not benchmark:
        return None
    if r2 is None:
        return DataQualityFact("fit", "Benchmark fit", f"{benchmark} (fit not measured)", False)
    ok = float(r2) >= _WEAK_FIT_R2
    tail = "" if ok else " — weak fit, beta is imprecise"
    return DataQualityFact("fit", "Benchmark fit", f"{benchmark} R²={float(r2):.2f}{tail}", ok)


def _price_asof_fact(as_of: Any) -> DataQualityFact:
    if as_of:
        return DataQualityFact("staleness", "Price freshness", f"prices to {as_of}", True)
    return DataQualityFact("staleness", "Price freshness", "as-of date unavailable", False)


def assess_stock(
    *,
    n_analysts: Any = None,
    figures_present: int = 0,
    figures_total: int = 0,
    peer_count: Any = 0,
    benchmark: Any = None,
    r2: Any = None,
    as_of: Any = None,
    degraded: bool = False,
    corroboration: Mapping[str, Any] | None = None,
) -> DataQuality:
    """The per-stock confidence line (§2.7). Pure.

    The stock report's counterpart to :func:`assess`: same
    :class:`DataQualityFact` vocabulary and the same "state the fact, never a
    grade" rule, but the facts that calibrate a *single security* are how many
    analysts cover it, how much of the fundamentals table the provider actually
    disclosed, how many comparable peers backed the medians, and whether the
    benchmark explains its moves at all.

    ``degraded`` (no fundamentals provider) is stated as its own fact rather
    than silently lowering the others, so the reader can tell "the provider has
    no data on this company" apart from "we were run without a provider".
    """
    facts = [_coverage_fact(n_analysts)]
    # The figures fact is accurate in both modes — a reduced run still shows the
    # key figures Yahoo supplies, so report the count rather than a blanket
    # "no data" that the visible 9-of-23 table would contradict.
    facts.append(_figures_fact(figures_present, figures_total))
    if degraded:
        facts.append(DataQualityFact(
            "provider", "Provider",
            "no company-data provider (FMP) — peers, earnings & ownership omitted", False))
    else:
        facts.append(_peers_fact(peer_count))
    fit = _fit_fact(benchmark, r2)
    if fit is not None:
        facts.append(fit)
    facts.append(_price_asof_fact(as_of))
    corr = _corroboration_fact(corroboration)
    if corr is not None:
        facts.append(corr)
    line = "Based on " + " · ".join(f.value for f in facts) + "."
    return DataQuality(line=line, facts=facts)


def _corroboration_fact(check: Mapping[str, Any] | None) -> DataQualityFact | None:
    """A second-source corroboration/disagreement fact for the confidence line
    (§5.4). ``ok`` is True for agreement (quiet corroboration), False for a
    flagged disagreement — the reported number is unchanged either way."""
    if not check:
        return None
    return DataQualityFact("corroboration", "Second source",
                           str(check.get("text") or ""), bool(check.get("agree")))
