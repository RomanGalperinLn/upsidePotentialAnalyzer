"""The Twelve Data second-source layer: cross-validation + gap-fill provenance.

Twelve Data is never primary (§6). This module holds the two pure decisions that
keep it in its lane:

* :func:`cross_validate` — compare a second opinion against the primary value and
  return a *finding*. It NEVER returns a blended or substituted number; the
  caller keeps the primary's figure in every branch. Disagreement is surfaced as
  a flag + a confidence-line note, so the user learns a number is contested
  rather than trusting false precision.
* :func:`gapfill_provenance` — record, per field, that a figure the primary
  providers could not supply came from Twelve Data, so a mixed-source report can
  show which field came from where (§4.3).

Both are pure and offline-testable; the network lives in
:class:`~fund_analyzer.providers.twelvedata.TwelveDataClient`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

SOURCE_TWELVEDATA = "Twelve Data"

#: Carried on a figure whose two sources disagree beyond tolerance (§5.2). The
#: primary value is still the reported one; this only records the contest.
FLAG_SOURCE_DISAGREEMENT = "SOURCE_DISAGREEMENT"


@dataclass(frozen=True)
class CrossCheck:
    """The result of comparing a primary figure with a second source.

    The reported number is ALWAYS ``primary_value`` — this object never carries a
    replacement. ``agree`` is the only thing that changes downstream: below
    tolerance it is a quiet corroboration, above it a flagged disagreement.
    """

    kind: str                 # "price" | "target" | "benchmark_close" | …
    label: str                # human label, e.g. "current price"
    primary_value: float
    primary_source: str
    second_value: float
    second_source: str
    gap: float                # |primary − second| / |primary|, a fraction
    tolerance: float
    agree: bool
    as_of_primary: str | None = None
    as_of_second: str | None = None

    @property
    def flag(self) -> str | None:
        return None if self.agree else FLAG_SOURCE_DISAGREEMENT

    @property
    def gap_pct(self) -> str:
        return f"{self.gap * 100:.1f}%"

    def confidence_text(self) -> str:
        """The one line for the data-quality confidence line (§5.4).

        Timing-aware wording (§5.5): two providers quote at different moments, so
        a difference is framed as the sources differing, not one being wrong.
        """
        if self.agree:
            return (f"{self.label} corroborated by {self.second_source} "
                    f"({self.gap_pct} difference)")
        return (f"sources disagree on {self.label}: "
                f"{self.primary_value:g} ({self.primary_source}) vs "
                f"{self.second_value:g} ({self.second_source}) — a {self.gap_pct} gap "
                f"(possibly different quote times); {self.primary_source} value shown")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "label": self.label,
            "primary_value": self.primary_value, "primary_source": self.primary_source,
            "second_value": self.second_value, "second_source": self.second_source,
            "gap": round(self.gap, 6), "gap_pct": self.gap_pct,
            "tolerance": self.tolerance, "agree": self.agree,
            "flag": self.flag, "as_of_primary": self.as_of_primary,
            "as_of_second": self.as_of_second, "text": self.confidence_text(),
        }


def cross_validate(
    *,
    kind: str,
    label: str,
    primary_value: float | None,
    primary_source: str,
    second_value: float | None,
    second_source: str = SOURCE_TWELVEDATA,
    tolerance: float,
    as_of_primary: str | None = None,
    as_of_second: str | None = None,
) -> CrossCheck | None:
    """Compare two sources for one figure; return the finding, or None.

    None when either value is missing or the primary is non-positive (no basis
    for a relative gap). The reported number is the caller's ``primary_value`` in
    every case — this function has no way to change it, by construction.
    """
    if primary_value is None or second_value is None:
        return None
    try:
        pv = float(primary_value)
        sv = float(second_value)
    except (TypeError, ValueError):
        return None
    if pv <= 0:
        return None
    gap = abs(pv - sv) / abs(pv)
    return CrossCheck(
        kind=kind, label=label, primary_value=pv, primary_source=primary_source,
        second_value=sv, second_source=second_source, gap=gap,
        tolerance=float(tolerance), agree=gap <= float(tolerance),
        as_of_primary=as_of_primary, as_of_second=as_of_second,
    )


@dataclass(frozen=True)
class Provenance:
    """One field's source attribution for the provenance table (§4.3)."""

    field: str
    source: str
    as_of: str | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"field": self.field, "source": self.source,
                "as_of": self.as_of, "note": self.note}


def gapfill_provenance(field: str, as_of: str | None = None, note: str = "") -> Provenance:
    """Attribute a gap-filled ``field`` to Twelve Data (never presented as the
    primary source — §4.3)."""
    return Provenance(field=field, source=SOURCE_TWELVEDATA, as_of=as_of, note=note)
