"""Pure presentation logic for the Fund Upside Analyzer GUI.

This module holds every decision the window delegates to — input
normalization, number formatting, the coverage-percentage conversion, the
low-coverage threshold, the worker-message/run-id protocol, and CSV export.
It imports **only** the Python standard library: no tkinter, no
customtkinter, no matplotlib, no engine, no yfinance. That is deliberate — it
lets the mandated offline tests exercise all of this with no display and no
heavy GUI dependency, and keeps ``fund_gui.py`` a thin widget shell.
"""

from __future__ import annotations

import csv
import io
import re
from collections import namedtuple
from typing import Any, Callable, Protocol

# --- Verbatim user-facing text --------------------------------------------

CAVEAT_FOOTER = (
    "Upside = blended sell-side analyst consensus (~12-month horizon). "
    "Screening signal only — not a valuation, not investment advice. "
    "Holdings are as reported by the data provider and may lag by weeks or "
    "months."
)

LOW_COVERAGE_WARNING = "⚠ Low target coverage — the blended figure is unreliable."

NOT_A_FUND_MESSAGE = "Enter a ticker, not a fund name."

RATE_LIMIT_HINT = "Yahoo may be rate-limiting — wait a minute and retry."

NO_TARGETS_MESSAGE = "No analyst targets found"

#: B (covered weight as a share of top-N weight) below this shows the amber
#: warning. Exactly 60% does NOT warn (the boundary is inclusive-safe).
LOW_COVERAGE_THRESHOLD = 0.60

#: Placeholder marker shown when a holding has no usable upside.
NO_TARGET_MARKER = "•"


# --- Input normalization (§6) ---------------------------------------------


def normalize_input(raw: str) -> tuple[str | None, str | None]:
    """Normalize a raw ticker entry into ``(ticker, error)``.

    Strips whitespace, drops leading ``$``, uppercases. Returns:
      * ``(None, None)`` for empty input — the click should be ignored;
      * ``(None, message)`` when the input contains an internal space — it is
        a fund name, not a ticker, and no run should start;
      * ``(ticker, None)`` for a clean ticker.
    """
    ticker = raw.strip().lstrip("$").strip().upper()
    if not ticker:
        return None, None
    if " " in ticker:
        return None, NOT_A_FUND_MESSAGE
    return ticker, None


# --- Number formatting (§5) -----------------------------------------------


def fmt_weight(weight: float | None) -> str:
    """Weight as ``x.xx%`` (two decimals); ``—`` if missing."""
    if weight is None:
        return "—"
    return f"{weight * 100.0:.2f}%"


def fmt_money(value: float | None) -> str:
    """Price/target as ``1,234.56``; ``—`` if missing."""
    if value is None:
        return "—"
    return f"{value:,.2f}"


def fmt_upside(upside: float | None) -> str:
    """Upside as ``+x.x%`` (signed, one decimal); ``n/a`` if missing."""
    if upside is None:
        return "n/a"
    return f"{upside * 100.0:+.1f}%"


def row_marker(upside: float | None) -> str:
    """Marker-column glyph: ``•`` when the row has no upside, else empty."""
    return NO_TARGET_MARKER if upside is None else ""


# --- Coverage math (§3) ----------------------------------------------------


def coverage_of_top_n(coverage: float, top_n_weight: float) -> float | None:
    """Convert the engine's fund-fraction coverage into a share of top-N weight.

    ``B = coverage / top_n_weight``. Returns ``None`` when ``top_n_weight`` is
    zero (or non-positive) — there is no top-N weight to be a fraction of, so
    the ratio is undefined rather than infinite.
    """
    if top_n_weight <= 0:
        return None
    return coverage / top_n_weight


def is_low_coverage(b: float | None) -> bool:
    """True when the amber unreliability warning should show.

    ``b`` is coverage-of-top-N as a fraction. Below 60% warns; exactly 60% or
    above does not. ``None`` (no top-N weight at all) does not warn — the
    summary already reads ``n/a`` and a warning would be redundant noise.
    """
    if b is None:
        return False
    return b < LOW_COVERAGE_THRESHOLD


# --- Summary / coverage / status strings ----------------------------------


def summary_line(fund: str, blended_upside: float | None) -> str:
    """Bold summary: ``{FUND} · blended upside {+X.X%}`` (or ``n/a``)."""
    return f"{fund} · blended upside {fmt_upside(blended_upside)}"


def coverage_line(n: int, top_n_weight: float, b: float | None) -> str:
    """Coverage disclosure line.

    ``A`` = top-N weight as % of the whole fund; ``B`` = covered weight as %
    of top-N weight (``n/a`` when undefined). ``n`` is the actual holding
    count, substituted for the spec's ``N`` placeholder.
    """
    a_pct = f"{top_n_weight * 100.0:.1f}%"
    b_pct = "n/a" if b is None else f"{b * 100.0:.1f}%"
    return (
        f"Top {n} holdings = {a_pct} of fund · "
        f"analyst targets cover {b_pct} of top-{n} weight · "
        f"{NO_TARGET_MARKER} = no target (excluded from blend)"
    )


def status_fetching(i: int, n: int, symbol: str) -> str:
    """Progress status text: ``Fetching {symbol} ({i}/{n})…``."""
    return f"Fetching {symbol} ({i}/{n})…"


# --- Error-text handling (§6) ---------------------------------------------

#: Status codes matched as whole tokens — a 404 whose URL embeds a numeric
#: symbol (``4013.T`` contains ``401``) must not read as a rate-limit block.
_BLOCK_CODE_RE = re.compile(r"\b(?:401|403|429)\b")
_BLOCK_PHRASES = ("rate limit", "rate-limit", "too many requests")


def looks_rate_limited(text: str) -> bool:
    """True if an error message smells like a Yahoo 401/403/429 block."""
    if _BLOCK_CODE_RE.search(text):
        return True
    lowered = text.lower()
    return any(phrase in lowered for phrase in _BLOCK_PHRASES)


def augment_error(text: str) -> str:
    """Return the error text, appending the rate-limit hint when it applies."""
    text = (text or "").strip() or "Something went wrong."
    if looks_rate_limited(text) and RATE_LIMIT_HINT not in text:
        return f"{text}  {RATE_LIMIT_HINT}"
    return text


# --- Concentration display (§4.1) ------------------------------------------


def effective_n_line(
    effective_n: float | None, basis: str | None
) -> str:
    """Summary chip like ``effective N ≈ 14.8 (over the analyzed 63.0% …)``.

    The basis label is mandatory — an unlabeled effective N is misleading.
    Empty string when the metric is unavailable.
    """
    if effective_n is None:
        return ""
    label = basis or "basis unknown"
    return f"effective N ≈ {effective_n:.1f} ({label})"


# --- Chart data prep (§5) --------------------------------------------------


def whisker_series(
    rows_ext: list[dict[str, Any]],
) -> tuple[list[str], list[float], list[float], list[tuple[float, float] | None]]:
    """Chart data with conviction bands from extended rows.

    Returns ``(labels, upside%, weight%, whiskers)`` for rows with an upside,
    reversed so the heaviest holding plots at the top. ``whiskers[i]`` is
    ``(low%, high%)`` computed as ``low/price − 1`` and ``high/price − 1``,
    or None when the row lacks low/high/price.
    """
    kept = [r for r in rows_ext if r.get("upside") is not None]
    kept.reverse()
    labels = [str(r["symbol"]) for r in kept]
    upsides = [r["upside"] * 100.0 for r in kept]
    weights = [r["weight"] * 100.0 for r in kept]
    whiskers: list[tuple[float, float] | None] = []
    for r in kept:
        low, high, price = r.get("target_low"), r.get("target_high"), r.get("price")
        if low is not None and high is not None and price:
            whiskers.append(((low / price - 1.0) * 100.0, (high / price - 1.0) * 100.0))
        else:
            whiskers.append(None)
    return labels, upsides, weights, whiskers


def row_marker_ext(upside: float | None, flags: list[str] | None) -> str:
    """Marker-column glyphs from extended row data: ``•`` no target, ``†``
    few analysts, ``!`` suspect, ``~`` wide dispersion."""
    marks = NO_TARGET_MARKER if upside is None else ""
    for flag, glyph in (
        ("few-analysts", "†"),
        ("suspect", "!"),
        ("wide-dispersion", "~"),
    ):
        if flags and flag in flags:
            marks += glyph
    return marks


def chart_series(
    rows: list[tuple[Any, ...]],
) -> tuple[list[str], list[float], list[float]]:
    """Build parallel (labels, upside%, weight%) lists for the bar chart.

    Keeps only rows that have an upside, and returns them in *plot* order —
    reversed from the delivered weight-descending order so that, with
    matplotlib's bottom-origin ``barh``, the heaviest holding lands at the
    top. Returned upsides and weights are in percent.
    """
    kept = [r for r in rows if r[4] is not None]
    kept.reverse()  # delivered heaviest-first -> plot so heaviest is on top
    labels = [str(r[0]) for r in kept]
    upsides = [r[4] * 100.0 for r in kept]
    weights = [r[1] * 100.0 for r in kept]
    return labels, upsides, weights


# --- CSV export (§8) -------------------------------------------------------


def build_csv_text(result: dict[str, Any]) -> str:
    """Serialize a result dict to the exact export CSV layout.

    Header ``symbol,weight,price,target,upside``; one raw-valued row per
    holding (``None`` → empty field); a blank line; then metadata rows
    ``blended_upside``, ``coverage_of_fund``, ``top_n_weight_of_fund``.
    """
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(["symbol", "weight", "price", "target", "upside"])
    for symbol, weight, price, target, upside in result["rows"]:
        writer.writerow(
            [
                symbol,
                _csv_num(weight),
                _csv_num(price),
                _csv_num(target),
                _csv_num(upside),
            ]
        )
    writer.writerow([])  # blank separator line
    writer.writerow(["blended_upside", _csv_num(result.get("blended_upside"))])
    writer.writerow(["coverage_of_fund", _csv_num(result.get("coverage"))])
    writer.writerow(["top_n_weight_of_fund", _csv_num(result.get("top_n_weight"))])
    return buffer.getvalue()


def write_result_csv(result: dict[str, Any], path: str) -> None:
    """Write :func:`build_csv_text` to ``path`` (UTF-8)."""
    with open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(build_csv_text(result))


def default_export_name(fund: str) -> str:
    """Default save-dialog filename: ``{FUND}_upside.csv``."""
    return f"{fund}_upside.csv"


def _csv_num(value: float | None) -> str:
    """Raw numeric value as a string; empty string for ``None``."""
    return "" if value is None else repr(value) if isinstance(value, float) else str(value)


# --- Worker → UI message protocol (§4) ------------------------------------

#: A message from a worker thread to the UI thread, tagged with the run it
#: belongs to and the tab (scope) it targets. ``kind`` is
#: "progress" | "done" | "error". RUN-GUARD DESIGN: guards are INDEPENDENT
#: PER TAB — an Analyze run and a Compare run may proceed concurrently; a
#: new click supersedes only its own tab's prior run.
Message = namedtuple("Message", ["run_id", "kind", "payload", "scope"], defaults=("analyze",))


def progress_message(run_id: int, i: int, n: int, symbol: str, scope: str = "analyze") -> Message:
    """Build a progress message ``payload=(i, n, symbol)``."""
    return Message(run_id, "progress", (i, n, symbol), scope)


def done_message(run_id: int, result: dict[str, Any], scope: str = "analyze") -> Message:
    """Build a done message carrying the result dict."""
    return Message(run_id, "done", result, scope)


def error_message(run_id: int, text: str, scope: str = "analyze") -> Message:
    """Build an error message carrying the (augmented) error text."""
    return Message(run_id, "error", text, scope)


class UISink(Protocol):
    """What :func:`drain_queue` needs from the UI (a real window or a fake)."""

    def on_progress(self, i: int, n: int, symbol: str) -> None: ...
    def on_done(self, result: dict[str, Any]) -> None: ...
    def on_error(self, message: str) -> None: ...


def drain_queue(get_nowait: Callable[[], Message], sink: UISink, current_run_id: int) -> None:
    """Drain all pending worker messages into ``sink``, dropping stale ones.

    ``get_nowait`` is a zero-arg callable returning the next message or
    raising to signal empty (``queue.Queue.get_nowait`` or any stand-in that
    raises when exhausted). Messages whose ``run_id`` differs from
    ``current_run_id`` are discarded — a superseded slow run can never repaint
    over a newer one. Dispatch order preserves queue order.
    """
    while True:
        try:
            msg = get_nowait()
        except Exception:
            break  # queue empty (queue.Empty) — nothing more to drain
        if msg.run_id != current_run_id:
            continue  # stale: belongs to a superseded run
        _dispatch(msg, sink)


def _dispatch(msg: Message, sink: UISink) -> None:
    if msg.kind == "progress":
        i, n, symbol = msg.payload
        sink.on_progress(i, n, symbol)
    elif msg.kind == "done":
        sink.on_done(msg.payload)
    elif msg.kind == "error":
        sink.on_error(msg.payload)


def drain_scoped(
    get_nowait: Callable[[], Message],
    sinks: dict[str, UISink],
    current_ids: dict[str, int],
) -> None:
    """Scope-aware drain: one shared queue, independent run-guards per tab.

    A message is dispatched to ``sinks[msg.scope]`` only when its run id
    matches that scope's current id; anything else (stale run, unknown
    scope) is discarded. Queue order is preserved within and across scopes.
    """
    while True:
        try:
            msg = get_nowait()
        except Exception:
            break
        sink = sinks.get(msg.scope)
        if sink is None or msg.run_id != current_ids.get(msg.scope):
            continue
        _dispatch(msg, sink)


# --- Upside modes (§5) --------------------------------------------------------

#: Segmented-control label ↔ mode key. Modes are never averaged; the chart,
#: summary, and caveat all follow the active key.
MODE_LABELS: dict[str, str] = {
    "Analyst": "analyst",
    "Valuation": "valuation",
    "Implied ±": "implied_move",
}

#: The always-present holdings-staleness sentence (mode caveats replace only
#: the methodology sentence, never the staleness disclosure).
STALENESS_SENTENCE = (
    "Holdings are as reported by the data provider and may lag by weeks or "
    "months."
)


def mode_caveat_text(mode: dict[str, Any] | None) -> str:
    """Footer text for the active mode: its caveat verbatim + staleness note."""
    if not mode:
        return CAVEAT_FOOTER
    if mode.get("key") == "analyst":
        return CAVEAT_FOOTER  # v1 verbatim text
    return f"{mode.get('caveat', '')}  {STALENESS_SENTENCE}"


def mode_summary_line(
    fund: str, mode: dict[str, Any] | None, fund_implied: dict[str, Any] | None
) -> str:
    """Bold summary line following the active mode."""
    if not mode or mode.get("key") == "analyst":
        blended = mode.get("blended") if mode else None
        return summary_line(fund, blended)
    blended = mode.get("blended")
    if mode.get("key") == "valuation":
        rendered = fmt_upside(blended)
        return f"{fund} · sector-relative valuation {rendered} (cheap > 0, rich < 0)"
    # implied_move — a magnitude, never signed
    rendered = "n/a" if blended is None else f"±{blended * 100.0:.1f}%"
    text = f"{fund} · holdings-weighted implied move {rendered}"
    if fund_implied and fund_implied.get("move") is not None:
        text += (
            f" · fund's own options imply ±{fund_implied['move'] * 100.0:.1f}% "
            f"by {fund_implied.get('expiry')}"
        )
    return text


def mode_chart_series(
    rows: list[tuple[Any, ...]], per_holding: dict[str, float | None]
) -> tuple[list[str], list[float]]:
    """(labels, value %) for a mode chart, heaviest holding on top.

    Rows arrive weight-descending; rows without a value for this mode are
    dropped; the list is reversed for bottom-origin ``barh``.
    """
    kept = [(str(r[0]), per_holding.get(str(r[0]))) for r in rows]
    kept = [(symbol, value) for symbol, value in kept if value is not None]
    kept.reverse()
    return [s for s, _ in kept], [v * 100.0 for _, v in kept]


# --- v3 Signals panel (§4.3) --------------------------------------------------

#: Verbatim §1.3 caveat — must appear on every signal surface.
SIGNALS_CAVEAT = (
    "This is a factor screen ranking holdings by signal strength, not a "
    "prediction of returns. Signals are lagged (insider/13F filings) and "
    "reflect past positioning."
)

SIGNAL_COMPONENT_LABELS = {
    "analyst": "Analyst consensus",
    "insider": "Insider activity",
    "institutional": "Institutional (13F)",
    "fundamentals": "Fundamentals (vs fund peers)",
    "momentum": "Momentum (vs 200d)",
}


def _ordinal(n: int) -> str:
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def signals_rollup_line(rollup: dict[str, Any] | None) -> str:
    """Fund roll-up headline (§4.2) — descriptive, percentile-based."""
    if not rollup or rollup.get("avg_percentile") is None:
        return "No holdings could be scored."
    pct = _ordinal(round(rollup["avg_percentile"]))
    return (
        f"This fund's holdings screen, on average, in the {pct} percentile "
        f"on these signals ({fmt_weight(rollup.get('covered_weight'))} of the "
        f"fund scored, {rollup.get('n_scored', 0)} holdings)."
    )


def signals_tally_line(rollup: dict[str, Any] | None) -> str:
    """Plain tallies that need no trust in the composite (§4.2)."""
    if not rollup:
        return ""
    return (
        f"{rollup.get('insider_buying_count', 0)} with net insider buying · "
        f"{rollup.get('institutional_rising_count', 0)} with rising institutional "
        f"ownership · {rollup.get('bullish_consensus_count', 0)} with bullish consensus"
    )


def signal_score_cell(score: dict[str, Any] | None) -> str:
    """Score-column cell: within-fund percentile (the §1.2 headline)."""
    if not score or score.get("percentile") is None:
        return "n/a"
    return f"{score['percentile']:.0f}"


def signal_holding_row(score: dict[str, Any]) -> tuple[str, str, str]:
    """Parent tree row: (symbol, percentile, composite)."""
    composite = score.get("composite")
    return (
        str(score.get("symbol", "")),
        signal_score_cell(score),
        f"{composite:+.2f}" if composite is not None else "n/a",
    )


def _raw_summary(key: str, raw: dict[str, Any]) -> str:
    """Compact raw-inputs string so the breakdown is hand-checkable (§1.1)."""
    if not raw:
        return "no data"
    if key == "analyst":
        parts = []
        counts = [raw.get(k) for k in ("strong_buy", "buy", "hold", "sell", "strong_sell")]
        if any(c is not None for c in counts):
            parts.append("SB/B/H/S/SS " + "/".join(str(c or 0) for c in counts))
        if raw.get("upside") is not None:
            parts.append(f"upside {raw['upside'] * 100.0:+.1f}%")
        tipranks = [k for k in raw if str(k).startswith("tipranks_")]
        if tipranks:
            parts.append("TipRanks-sourced: " + ", ".join(f"{k[9:]}={raw[k]}" for k in tipranks))
        return " · ".join(parts) or "no data"
    if key == "insider":
        return (
            f"buys {raw.get('buy_count', 0)} / sells {raw.get('sell_count', 0)} "
            f"over {raw.get('window_months', '?')}mo ({raw.get('basis', 'n/a')} basis)"
        )
    if key == "institutional":
        return (
            f"holders {raw.get('investors', '?')} vs {raw.get('investors_prev', '?')} "
            f"prev qtr · as of {raw.get('as_of', 'unknown')}"
        )
    if key == "fundamentals":
        metrics = raw.get("metrics") or {}
        return " · ".join(
            f"{name} p{int(round(data.get('percentile', 0)))}" for name, data in metrics.items()
        ) or "no metrics"
    if key == "momentum":
        vs = raw.get("vs_200d")
        return f"price vs 200d {vs * 100.0:+.1f}%" if vs is not None else "no data"
    return str(raw)


def signal_component_rows(score: dict[str, Any]) -> list[tuple[str, str, str]]:
    """Child rows: (component label + raw summary, score, weight used).

    Includes UNAVAILABLE components ("n/a") so missingness stays visible
    (§1.4), and the weight column shows the renormalized weight in use
    alongside the configured weight (§1.1).
    """
    rows: list[tuple[str, str, str]] = []
    weights_used = score.get("weights_used") or {}
    configured = score.get("weights_configured") or {}
    for component in score.get("components") or []:
        key = component.get("key", "?")
        label = SIGNAL_COMPONENT_LABELS.get(key, key)
        if component.get("available") and component.get("score") is not None:
            value = f"{component['score']:+.2f}"
            weight = (
                f"{weights_used.get(key, 0.0):.0%} (cfg {configured.get(key, 0.0):g})"
            )
        else:
            value = "n/a"
            weight = f"— (cfg {configured.get(key, 0.0):g})"
        rows.append((f"{label} — {_raw_summary(key, component.get('raw') or {})}", value, weight))
    return rows


# --- Compare tab (§2.4) ------------------------------------------------------


def overlap_headline(overlap: dict[str, Any]) -> str:
    """``QQQ and VUG share 62.4% of portfolio weight across 214 common holdings``."""
    return (
        f"{overlap['fund_a']} and {overlap['fund_b']} share "
        f"{overlap['weighted_overlap'] * 100.0:.1f}% of portfolio weight "
        f"across {overlap['n_shared']} common holdings"
    )


def compare_chart_series(
    shared: list[tuple[str, float, float, float]], top_n: int = 15
) -> tuple[list[str], list[float], list[float], list[float]]:
    """Top-N shared names for the paired bar chart.

    Input rows are ``(symbol, w_a, w_b, contribution)`` sorted by
    contribution descending; output is reversed so the biggest shared
    position plots at the top of a bottom-origin ``barh``. Values in %.
    """
    top = list(shared[:top_n])
    top.reverse()
    labels = [row[0] for row in top]
    weight_a = [row[1] * 100.0 for row in top]
    weight_b = [row[2] * 100.0 for row in top]
    overlap_part = [row[3] * 100.0 for row in top]
    return labels, weight_a, weight_b, overlap_part


# --- v3 Screener tab (§5) -----------------------------------------------------

SCREENER_COLUMNS = (
    ("symbol", "Symbol"),
    ("funds", "Funds"),
    ("aggregate_weight", "Agg wt"),
    ("upside", "Upside"),
    ("percentile", "Pctile"),
    ("insider", "Insider"),
    ("institutional", "Inst"),
    ("sector", "Sector"),
)


def screener_row_values(row: dict[str, Any]) -> tuple[str, ...]:
    """Display cells for one screener row (n/a stays visibly n/a)."""
    def num(value: Any, spec: str) -> str:
        return format(value, spec) if value is not None else "n/a"

    return (
        str(row.get("symbol", "")),
        "+".join(row.get("funds") or []),
        f"{(row.get('aggregate_weight') or 0.0) * 100.0:.2f}%",
        num(row.get("upside"), "+.1%"),
        num(row.get("percentile"), ".0f"),
        num(row.get("insider"), "+.2f"),
        num(row.get("institutional"), "+.2f"),
        str(row.get("sector") or "—"),
    )


def screener_sort_rows(
    rows: list[dict[str, Any]], field: str, descending: bool = True
) -> list[dict[str, Any]]:
    """Sort display rows by any column; missing values always last."""
    def key(row: dict[str, Any]):
        value = row.get(field)
        if field == "funds":
            value = len(row.get("funds") or [])
        missing = value is None
        if isinstance(value, str):
            return (missing, value)
        rank = -(value or 0) if descending else (value or 0)
        return (missing, rank)

    return sorted(rows, key=key)


def screener_csv_text(outcome: dict[str, Any]) -> str:
    """CSV export of a screener result (raw values, §5.3)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(
        ["symbol", "funds", "aggregate_weight", "upside", "percentile",
         "analyst", "insider", "institutional", "fundamentals", "momentum",
         "sector", "market_cap"]
    )
    for row in outcome.get("rows") or []:
        writer.writerow(
            [
                row.get("symbol"),
                "+".join(row.get("funds") or []),
                _csv_num(row.get("aggregate_weight")),
                _csv_num(row.get("upside")),
                _csv_num(row.get("percentile")),
                _csv_num(row.get("analyst")),
                _csv_num(row.get("insider")),
                _csv_num(row.get("institutional")),
                _csv_num(row.get("fundamentals")),
                _csv_num(row.get("momentum")),
                row.get("sector") or "",
                _csv_num(row.get("market_cap")),
            ]
        )
    return buffer.getvalue()


# --- Run-over-run delta display (§3.4) -------------------------------------


def delta_line(delta: dict[str, Any] | None) -> str:
    """Summary delta text, e.g.
    ``vs last run (2026-06-30): +9.3% → +8.1% — driven mainly by rising prices``.

    Empty string when there is no prior run. The driver clause appears only
    when the attribution could be computed.
    """
    if not delta:
        return ""
    prev_ts = str(delta.get("prev_ts") or "")[:10] or "earlier"
    text = (
        f"vs last run ({prev_ts}): {fmt_upside(delta.get('prev_blended'))} → "
        f"{fmt_upside(delta.get('curr_blended'))}"
    )
    driver = delta.get("driver")
    if driver:
        text += f" — driven mainly by {driver}"
    return text


# --- History-tab data prep (§3.5) -------------------------------------------


def history_chart_series(
    runs: list[dict[str, Any]],
) -> tuple[list[str], list[float]]:
    """(date labels, blended-upside %) for the history line chart.

    Runs arrive oldest-first; entries without a blend are skipped so the
    line never breaks on a low-coverage n/a run.
    """
    labels: list[str] = []
    values: list[float] = []
    for run in runs:
        blended = run.get("blended_upside")
        if blended is None:
            continue
        labels.append(str(run.get("ts_utc") or "")[:10])
        values.append(blended * 100.0)
    return labels, values


def history_table_rows(runs: list[dict[str, Any]]) -> list[tuple[str, str, str, str]]:
    """(date, blend, coverage, depth) display rows, newest first."""
    rows: list[tuple[str, str, str, str]] = []
    for run in reversed(runs):
        rows.append(
            (
                str(run.get("ts_utc") or "")[:16].replace("T", " "),
                fmt_upside(run.get("blended_upside")),
                fmt_weight(run.get("coverage")),
                str(run.get("depth_desc") or "—"),
            )
        )
    return rows
