"""History presentation: comparability segments + honest basis labels (§A3–A5).

A blended-upside series is only meaningful between runs of the same *basis*
(depth × provider × full-vs-top). Connecting a "top-10, 44.9%" run to a "top-2,
50%" run draws a cliff that is a depth artifact, not a market move. This module
turns a run list into SEGMENTS — maximal stretches of same-basis runs — so the
chart connects only within a segment and marks each basis change as a break with
an annotation, and it builds the full, untruncated basis label the table shows.

Pure and offline-testable; the storage lives in :mod:`fund_analyzer.history`.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence


def basis_key(run: Mapping[str, Any]) -> tuple:
    """Comparability basis of one run: depth × provider × full-vs-top."""
    return (str(run.get("depth_desc") or ""),
            str(run.get("holdings_source") or run.get("provider") or ""),
            bool(run.get("holdings_full")) if run.get("holdings_full") is not None else None)


def _pct(x: Any) -> str:
    try:
        return f"{float(x) * 100:.1f}%"
    except (TypeError, ValueError):
        return "n/a"


def basis_label(run: Mapping[str, Any]) -> str:
    """Full, untruncated basis string for the History table (§A5).

    e.g. "Full holdings — issuer file (ssga), 98.0% of fund weight" or
    "Top 10 holdings — Yahoo, 44.9% of fund weight". Never the truncated
    "as reported by Yahoo top-" the old column produced."""
    source = str(run.get("holdings_source") or run.get("provider") or "unknown source")
    coverage = run.get("top_n_weight")
    if coverage is None:
        coverage = run.get("coverage")
    cov = f", {_pct(coverage)} of fund weight" if coverage is not None else ""
    if run.get("holdings_full"):
        return f"Full holdings — {source}{cov}"
    # The analyzed depth (top-N), NOT the fund's total holdings count — labelling a
    # 10-holding slice "Top 100" (the fund total) would be exactly the confusion
    # this label exists to remove.
    n = run.get("analyzed_count")
    if n is None:
        n = _analyzed_from_depth(run.get("depth_desc"))
    depth = f"Top {int(n)} holdings" if n else "Top holdings"
    return f"{depth} — {source}{cov}"


def _analyzed_from_depth(depth_desc: Any) -> int | None:
    if not depth_desc:
        return None
    import re
    m = re.search(r"top\s+(\d+)", str(depth_desc), re.IGNORECASE)
    return int(m.group(1)) if m else None


def coverage_band(run: Mapping[str, Any]) -> str:
    """Coarse coverage bucket for display grouping (§A3 'coverage band')."""
    cov = run.get("top_n_weight")
    if cov is None:
        cov = run.get("coverage")
    if cov is None:
        return "n/a"
    lo = int(float(cov) * 10) * 10
    return f"{lo}–{lo + 10}%"


def segment_history(runs: Sequence[Mapping[str, Any]], *, min_points: int = 3) -> dict[str, Any]:
    """Split runs (oldest-first) into same-basis segments for the chart (§A3/A4).

    Returns::

        {
          "segments": [ {basis_label, points: [run, …], connectable: bool}, … ],
          "annotations": [ {after_index, text}, … ],   # "depth changed: A → B"
          "comparable_points": int,                     # points that can connect
          "chartable": bool,                            # ≥ min_points comparable
          "reason": str,                                # when not chartable
        }

    A segment with ≥2 points is drawn as a connected line; a 1-point segment is a
    lone marker. A basis change between adjacent runs yields an annotation. When
    fewer than ``min_points`` comparable points exist across all segments, the
    caller shows the "insufficient comparable history" line instead of a chart.
    """
    ordered = [r for r in runs if r.get("blended_upside") is not None]
    segments: list[dict[str, Any]] = []
    annotations: list[dict[str, Any]] = []
    prev_key = None
    prev_label = None
    for r in ordered:
        key = basis_key(r)
        if key != prev_key:
            if prev_key is not None:
                annotations.append({
                    "after_index": len(segments) - 1,
                    "text": f"basis changed: {prev_label} → {basis_label(r)}",
                })
            segments.append({"basis_label": basis_label(r), "basis": list(key), "points": []})
            prev_key, prev_label = key, basis_label(r)
        segments[-1]["points"].append(dict(r))
    for seg in segments:
        seg["connectable"] = len(seg["points"]) >= 2
    comparable = sum(len(s["points"]) for s in segments)
    chartable = comparable >= max(1, int(min_points))
    reason = "" if chartable else (
        f"insufficient comparable history — {comparable} comparable point(s), "
        f"{min_points} needed. Re-analyze this fund over time to build a series.")
    return {
        "segments": segments,
        "annotations": annotations,
        "comparable_points": comparable,
        "n_segments": len(segments),
        "chartable": chartable,
        "reason": reason,
        "min_points": int(min_points),
    }
