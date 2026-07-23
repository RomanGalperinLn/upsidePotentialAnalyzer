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
) -> DataQuality:
    """Assemble the confidence line from whatever is available (pure).

    ``analysis`` is the flat analyze result (coverage/depth/as-of are enough for
    the always-available basis + freshness facts). ``meta`` adds the category
    fact; ``resolution`` (report/benchmark paths only) adds the benchmark
    empirical-validation fact.
    """
    facts = [_basis_fact(analysis)]
    if meta is not None:
        facts.append(_category_fact(meta))
    if resolution is not None:
        facts.append(_benchmark_fact(resolution))
    facts.append(_staleness_fact(analysis))
    line = "Based on " + " · ".join(f.value for f in facts) + "."
    return DataQuality(line=line, facts=facts)
