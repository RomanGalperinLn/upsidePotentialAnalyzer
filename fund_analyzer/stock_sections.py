"""Analytical sections of the per-stock report (§5–§9). Pure, n/a-safe.

Every builder takes already-fetched data and returns a plain dict for the
renderer. Numbers reuse the shared analytics (rebase / regress / drawdown), so
they match the rest of the app; language is strictly descriptive — no
signal-speak, no advice. Missing inputs degrade to disclosed n/a, never to a
fabricated value or a silently different peer set.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

import numpy as np
import pandas as pd

from . import analytics as an
from . import technicals as tech
from .benchmark import _SECTOR_NAME_PATTERNS
import re

# --- formatting ---------------------------------------------------------------


def _pct(v: float | None, places: int = 1, signed: bool = False) -> str:
    return "n/a" if v is None else f"{v * 100.0:{'+' if signed else ''}.{places}f}%"


def _num(v: float | None, places: int = 2) -> str:
    return "n/a" if v is None else f"{v:.{places}f}"


def _mult(v: float | None, places: int = 1) -> str:
    return "n/a" if v is None else f"{v:.{places}f}×"


def _money(v: float | None) -> str:
    if v is None:
        return "n/a"
    a = abs(v)
    if a >= 1e12:
        return f"${v / 1e12:.2f}T"
    if a >= 1e9:
        return f"${v / 1e9:.2f}B"
    if a >= 1e6:
        return f"${v / 1e6:.2f}M"
    if a >= 100:
        return f"${v:,.0f}"
    return f"${v:,.2f}"


NEGATIVE_MULTIPLE_NOTE = "not meaningful with negative earnings"
TRUNCATED_NOTE = "History shorter than the requested window; showing the maximum available and disclosing it."


# --- sector ETF resolution (§5.1) --------------------------------------------


def resolve_sector_etf(
    sector_name: str | None, sector_map: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Map a sector name (e.g. 'Technology') to its XL* ETF via the shared map.

    Reuses the benchmark module's sector-name patterns so the key normalization
    matches the fund report. Returns ``{proxy, name, matched_key}`` or None.
    """
    if not sector_name:
        return None
    text = str(sector_name).lower()
    key = next((s for pattern, s in _SECTOR_NAME_PATTERNS if re.search(pattern, text)), None)
    if key is None:
        return None
    entry = sector_map.get(key)
    if not entry:
        return None
    return {"proxy": entry.get("proxy"), "name": entry.get("name"), "matched_key": key}


# --- rebase / regression helpers ---------------------------------------------


def _rebased(series_map: dict[str, pd.Series | None], window: str) -> dict[str, Any] | None:
    """Align the given price series over the window and rebase each to 100."""
    prepared: dict[str, pd.Series] = {}
    for name, prices in series_map.items():
        if prices is None:
            continue
        sliced = an.window_slice(prices, window)
        if len(sliced) >= 2:
            prepared[name] = sliced
    if not prepared:
        return None
    keys = list(prepared)
    aligned = an.align(*prepared.values())
    if not aligned or aligned[0].empty:
        return None
    out: dict[str, Any] = {"dates": [str(i)[:10] for i in aligned[0].index], "order": keys}
    for key, s in zip(keys, aligned):
        out[key] = [round(float(v), 3) for v in an.rebase(s, 100.0).tolist()]
    return out


def _corr(a: pd.Series | None, b: pd.Series | None, frequency: str) -> float | None:
    if a is None or b is None:
        return None
    ra, rb = an.align(an.to_returns(a, frequency), an.to_returns(b, frequency))
    if len(ra) < an.MIN_OBSERVATIONS:
        return None
    return float(np.corrcoef(ra.values, rb.values)[0][1])


def _relation(symbol_prices, ref_prices, window, frequency) -> dict[str, Any]:
    """Beta, R², and correlation of the stock vs one reference series."""
    sym = an.to_returns(an.window_slice(symbol_prices, window), frequency) if symbol_prices is not None else None
    ref = an.to_returns(an.window_slice(ref_prices, window), frequency) if ref_prices is not None else None
    if sym is None or ref is None:
        return {"beta": None, "r2": None, "correlation": None, "observations": 0}
    reg = an.regress(sym, ref, 0.0, frequency)
    return {"beta": reg.beta, "r2": reg.r_squared, "correlation": _corr(
        an.window_slice(symbol_prices, window), an.window_slice(ref_prices, window), frequency),
        "observations": reg.observations}


# --- §5.1 benchmark + sector comparison --------------------------------------


def build_comparison(
    *, symbol: str, symbol_prices: pd.Series | None,
    benchmark_prices: pd.Series | None, sector_prices: pd.Series | None,
    benchmark_symbol: str | None, sector_symbol: str | None,
    window: str = "1Y", frequency: str = "weekly",
) -> dict[str, Any]:
    """Rebased chart + beta/R²/correlation vs market benchmark and sector ETF."""
    series = {symbol.upper(): symbol_prices}
    if benchmark_symbol:
        series[benchmark_symbol.upper()] = benchmark_prices
    if sector_symbol:
        series[sector_symbol.upper()] = sector_prices
    return {
        "window": window,
        "rebased": _rebased(series, window),
        "benchmark": {"symbol": benchmark_symbol.upper() if benchmark_symbol else None,
                      **_relation(symbol_prices, benchmark_prices, window, frequency)},
        "sector": {"symbol": sector_symbol.upper() if sector_symbol else None,
                   **_relation(symbol_prices, sector_prices, window, frequency)},
        "note": "Rebased to 100 at the window start; beta travels with its R².",
    }


# --- §5.2 peer table ----------------------------------------------------------

#: Columns shown side-by-side (canonical metric key → header + formatter kind).
PEER_COLUMNS: list[tuple[str, str, str]] = [
    ("forward_pe", "P/E (fwd)", "mult"),
    ("pb", "P/B", "mult"),
    ("ev_ebitda", "EV/EBITDA", "mult"),
    ("roe", "ROE", "pct"),
    ("net_margin", "Net margin", "pct"),
    ("revenue_growth", "Rev. growth", "pct"),
    ("dividend_yield", "Div. yield", "pct"),
]


def _fmt(kind: str, v: float | None) -> str:
    return {"mult": _mult, "pct": _pct, "num": _num}.get(kind, _num)(v)


def _median(values: Sequence[float]) -> float | None:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return None
    n = len(vals)
    mid = n // 2
    return vals[mid] if n % 2 else (vals[mid - 1] + vals[mid]) / 2.0


def build_peer_table(
    *, own: Mapping[str, Any], peers: Sequence[Mapping[str, Any]],
    selection_method: str,
) -> dict[str, Any]:
    """Side-by-side key ratios with a peer-median column (§5.2).

    Peers with a missing cell contribute nothing to that column's median; the
    contributing count is shown. ADR/foreign peers are flagged. The selection
    method is always disclosed — we never silently swap in a different set.
    """
    columns = [{"key": k, "label": lbl, "kind": kind} for k, lbl, kind in PEER_COLUMNS]

    def row_for(entry: Mapping[str, Any]) -> dict[str, Any]:
        cells = {}
        for k, _lbl, kind in PEER_COLUMNS:
            val = entry.get(k)
            cells[k] = {"value": val, "str": _fmt(kind, val)}
        return {"symbol": str(entry.get("symbol") or "").upper(),
                "name": entry.get("name"), "is_adr": bool(entry.get("is_adr")),
                "cells": cells}

    own_row = row_for(own)
    peer_rows = [row_for(p) for p in peers]

    median: dict[str, Any] = {}
    counts: dict[str, int] = {}
    for k, _lbl, kind in PEER_COLUMNS:
        vals = [p.get(k) for p in peers if p.get(k) is not None]
        counts[k] = len(vals)
        med = _median(vals)
        median[k] = {"value": med, "str": _fmt(kind, med)}

    return {
        "columns": columns, "own": own_row, "peers": peer_rows,
        "median": median, "counts": counts, "peer_count": len(peer_rows),
        "selection_method": selection_method,
        "has_adr": any(p["is_adr"] for p in peer_rows),
        "note": "Peer median is taken over available values only; the contributing count is shown.",
    }


# --- §6.1 key figures ---------------------------------------------------------

#: (canonical key, label, formatter kind). Order is the rendered order.
KEY_FIGURES: list[tuple[str, str, str]] = [
    ("market_cap", "Market cap", "money"),
    ("enterprise_value", "Enterprise value", "money"),
    ("pe", "P/E (TTM)", "mult"),
    ("forward_pe", "P/E (fwd)", "mult"),
    ("peg", "PEG", "num"),
    ("pb", "P/B", "mult"),
    ("ps", "P/S", "mult"),
    ("ev_ebitda", "EV/EBITDA", "mult"),
    ("gross_margin", "Gross margin", "pct"),
    ("operating_margin", "Operating margin", "pct"),
    ("net_margin", "Net margin", "pct"),
    ("roe", "Return on equity", "pct"),
    ("roa", "Return on assets", "pct"),
    ("debt_equity", "Debt / equity", "num"),
    ("current_ratio", "Current ratio", "num"),
    ("fcf_yield", "FCF yield", "pct"),
    ("revenue_growth", "Revenue growth", "pct"),
    ("eps_growth", "EPS growth", "pct"),
    ("dividend_yield", "Dividend yield", "pct"),
    ("payout_ratio", "Payout ratio", "pct"),
    ("beta", "Beta", "num"),
    ("avg_volume", "Average volume", "int"),
    ("shares_outstanding", "Shares outstanding", "int"),
]

#: Multiples that are meaningless when trailing earnings are negative (§6.1).
_EARNINGS_MULTIPLES = frozenset({"pe", "forward_pe", "peg", "ev_ebitda"})


def _int_str(v: float | None) -> str:
    if v is None:
        return "n/a"
    a = abs(v)
    if a >= 1e9:
        return f"{v / 1e9:.2f}B"
    if a >= 1e6:
        return f"{v / 1e6:.2f}M"
    if a >= 1e3:
        return f"{v / 1e3:.1f}K"
    return f"{v:.0f}"


def build_key_figures(
    *, metrics: Mapping[str, Any], week52: Mapping[str, Any] | None = None,
    next_earnings_date: str | None = None, eps_ttm: float | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """The exact §6.1 figure list, n/a-safe. Negative-earnings multiples → n/a."""
    neg_earnings = eps_ttm is not None and eps_ttm < 0
    figures = []
    for key, label, kind in KEY_FIGURES:
        value = metrics.get(key)
        note = ""
        if neg_earnings and key in _EARNINGS_MULTIPLES and value is not None:
            value, note = None, NEGATIVE_MULTIPLE_NOTE
        if kind == "money":
            s = _money(value)
        elif kind == "mult":
            s = _mult(value)
        elif kind == "pct":
            s = _pct(value)
        elif kind == "int":
            s = _int_str(value)
        else:
            s = _num(value)
        figures.append({"key": key, "label": label, "value": value, "str": s, "note": note})
    return {
        "figures": figures, "as_of": as_of, "next_earnings_date": next_earnings_date,
        "week52": _week52_block(week52),
        "negative_earnings": neg_earnings,
        "note": ("Multiples on negative trailing earnings are shown as n/a "
                 f"({NEGATIVE_MULTIPLE_NOTE})."),
    }


def _week52_block(week52: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not week52:
        return None
    hi, lo, cur = week52.get("high"), week52.get("low"), week52.get("current")
    position = week52.get("position")
    if position is None and hi is not None and lo is not None and cur is not None and hi > lo:
        position = (cur - lo) / (hi - lo)
    return {"high": hi, "low": lo, "current": cur, "position": position,
            "position_str": _pct(position, places=0) if position is not None else "n/a",
            "pct_from_high": week52.get("pct_from_high"),
            "pct_from_low": week52.get("pct_from_low")}


# --- §6.2 earnings block ------------------------------------------------------


def build_earnings_block(earnings: Mapping[str, Any] | None) -> dict[str, Any]:
    """5y revenue/EPS series + surprise history + next date (§6.2)."""
    if not earnings:
        return {"available": False,
                "note": "Earnings history requires a data provider (e.g. FMP)."}
    history = list(earnings.get("history") or [])
    revenue = [{"date": h.get("date"), "value": h.get("revenue")} for h in history if h.get("revenue") is not None]
    eps = [{"date": h.get("date"), "value": h.get("eps")} for h in history if h.get("eps") is not None]
    surprises = list(earnings.get("surprises") or [])
    for s in surprises:
        act, est = s.get("actual"), s.get("estimated")
        s["surprise_pct"] = ((act / est - 1.0) if (act is not None and est not in (None, 0)) else None)
    return {
        "available": bool(revenue or eps or earnings.get("next_date")),
        "revenue_series": revenue, "eps_series": eps,
        "surprises": surprises,
        "surprises_note": ("" if surprises else "Earnings-surprise history not supplied by the provider."),
        "next_date": earnings.get("next_date"),
    }


# --- §6.3 valuation vs own history -------------------------------------------


def build_valuation_history(
    *, current: float | None, history: Sequence[float] | None,
    metric_label: str = "P/E",
) -> dict[str, Any]:
    """Current multiple vs its own 5y range/median; degrade to peers-only."""
    vals = [float(v) for v in (history or []) if v is not None]
    if current is None or len(vals) < 3:
        return {"available": False, "metric": metric_label,
                "note": "Own valuation history unavailable; comparison shown against peers only."}
    lo, hi, med = min(vals), max(vals), _median(vals)
    pos = (current - lo) / (hi - lo) if hi > lo else None
    return {
        "available": True, "metric": metric_label, "current": current,
        "low": lo, "high": hi, "median": med, "position": pos,
        "summary": (f"{_mult(current)} versus a 5-year range of {_mult(lo)}–{_mult(hi)} "
                    f"(median {_mult(med)})."),
    }


# --- §7 technicals (neutral, descriptive) ------------------------------------


def build_technicals(prices: pd.Series | None) -> dict[str, Any]:
    """Descriptive technical strip + neutral sentences (§7). No signal-speak."""
    t = tech.compute_technicals(prices)
    d = t.to_dict()
    sentences: list[str] = []
    if t.pct_from_200dma is not None:
        side = "above" if t.pct_from_200dma >= 0 else "below"
        sentences.append(f"Trades {_pct(abs(t.pct_from_200dma))} {side} its 200-day average.")
    if t.sma50 is not None and t.sma200 is not None:
        rel = "above" if t.sma50 > t.sma200 else "below"
        sentences.append(f"The 50-day average is {rel} the 200-day average.")
    if t.rsi14 is not None:
        sentences.append(f"14-day RSI reads {t.rsi14:.0f}.")
    if t.macd_above_signal is not None:
        rel = "above" if t.macd_above_signal else "below"
        sentences.append(f"MACD line sits {rel} its signal line.")
    if t.week52 and t.week52.get("pct_from_high") is not None:
        sentences.append(f"Sits {_pct(abs(t.week52['pct_from_high']))} below its 52-week high.")
    d["sentences"] = sentences
    d["available"] = t.price is not None
    return d


# --- §8 five-year history -----------------------------------------------------


def build_five_year(
    *, symbol: str, symbol_prices: pd.Series | None,
    benchmark_prices: pd.Series | None, sector_prices: pd.Series | None,
    benchmark_symbol: str | None, sector_symbol: str | None,
    window: str = "5Y",
) -> dict[str, Any]:
    """Rebased 5y chart (stock/benchmark/sector) + drawdown; truncation disclosed."""
    series = {symbol.upper(): symbol_prices}
    if benchmark_symbol:
        series[benchmark_symbol.upper()] = benchmark_prices
    if sector_symbol:
        series[sector_symbol.upper()] = sector_prices
    rebased = _rebased(series, window)

    # Drawdown of the stock over the same window.
    dd_series = None
    truncated = False
    if symbol_prices is not None:
        sliced = an.window_slice(symbol_prices, window)
        if len(sliced) >= 2:
            running_max = sliced.cummax()
            drawdown = (sliced / running_max - 1.0)
            dd_series = {"dates": [str(i)[:10] for i in drawdown.index],
                         "values": [round(float(v), 4) for v in drawdown.tolist()]}
        # Truncated if the available history spans less than the window (by dates,
        # so it's frequency-agnostic — weekly 5y is not falsely flagged).
        idx = an.to_series(symbol_prices).dropna().index
        if len(idx) >= 2:
            span_years = (idx[-1] - idx[0]).days / 365.25
            truncated = span_years + 0.05 < _window_years(window)
    return {
        "window": window, "rebased": rebased, "drawdown": dd_series,
        "truncated": truncated,
        "basis_note": "Total-return (dividend-adjusted) series; splits handled by the adjusted prices.",
        "truncation_note": TRUNCATED_NOTE if truncated else "",
    }


def _window_years(window: str) -> float:
    """Nominal length of a named window in years (for truncation disclosure)."""
    return {"5Y": 5.0, "3Y": 3.0, "1Y": 1.0, "6M": 0.5, "3M": 0.25}.get(window.upper(), 5.0)


# --- §9 dividends & ownership -------------------------------------------------


def build_dividends(
    dividends: Mapping[str, Any] | None, *, dividend_yield: float | None = None,
    payout_ratio: float | None = None,
) -> dict[str, Any]:
    """Dividend yield/payout/streak/ex-date, or an explicit non-payer note (§9)."""
    history = list((dividends or {}).get("history") or [])
    pays = bool(history) or bool(dividend_yield)
    if not pays:
        return {"pays": False, "summary": "Does not pay a dividend.",
                "yield": None, "payout_ratio": None, "ex_date": None, "streak_years": None}
    # Consecutive-year streak from the (descending) history's distinct years.
    years = sorted({str(h.get("date"))[:4] for h in history if h.get("date")}, reverse=True)
    streak = 0
    if years:
        streak = 1
        for a, b in zip(years, years[1:]):
            if int(a) - int(b) == 1:
                streak += 1
            else:
                break
    return {
        "pays": True, "yield": dividend_yield, "payout_ratio": payout_ratio,
        "ex_date": (dividends or {}).get("ex_date"),
        "last_dividend": (dividends or {}).get("last_dividend"),
        "streak_years": streak or None,
        "summary": (f"Yields {_pct(dividend_yield)} with a {_pct(payout_ratio)} payout ratio; "
                    f"most recent ex-date {(dividends or {}).get('ex_date') or 'n/a'}."),
    }


INSIDER_LAG_NOTE = ("Insider filings lag trades by up to two business days; a net figure "
                    "summarizes the trailing window only.")
INSTITUTIONAL_LAG_NOTE = ("13F holdings are reported with up to a 45-day lag after quarter-end; "
                          "the direction reflects that filing quarter.")


def build_ownership(
    *, insider: Mapping[str, Any] | None, institutional: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Insider net activity + institutional QoQ direction, with lag caveats (§9)."""
    ins_block = {"available": False, "note": INSIDER_LAG_NOTE}
    if insider:
        bc = int(insider.get("buy_count") or 0)
        sc = int(insider.get("sell_count") or 0)
        bv = insider.get("buy_volume")
        sv = insider.get("sell_volume")
        net = None
        if bv is not None and sv is not None:
            net = float(bv) - float(sv)
        ins_block = {
            "available": True, "buy_count": bc, "sell_count": sc, "net_value": net,
            "as_of": insider.get("as_of"),
            "summary": (f"{bc} insider acquisition{'s' if bc != 1 else ''} versus {sc} "
                        f"disposal{'s' if sc != 1 else ''} over the trailing six months"
                        + (f" (net {_money(net)})" if net is not None else "") + "."),
            "note": INSIDER_LAG_NOTE,
        }
    inst_block = {"available": False, "note": INSTITUTIONAL_LAG_NOTE}
    if institutional:
        inv = institutional.get("investors")
        prev = institutional.get("investors_prev")
        qoq = ((inv - prev) / prev) if (inv and prev) else None
        direction = "rose" if (qoq or 0) > 0 else ("fell" if (qoq or 0) < 0 else "held steady")
        inst_block = {
            "available": True, "investors": inv, "investors_prev": prev, "qoq": qoq,
            "quarter": institutional.get("quarter") or institutional.get("as_of"),
            "summary": (f"Institutional holder count {direction}"
                        + (f" {_pct(abs(qoq))} quarter-over-quarter" if qoq is not None else "") + "."),
            "note": INSTITUTIONAL_LAG_NOTE,
        }
    return {"insider": ins_block, "institutional": inst_block}
