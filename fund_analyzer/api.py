"""Python↔JS bridge for the Pywebview frontend.

This is the ONLY new logic the web UI adds: a thin API layer over the
unchanged engine. Every method here is a wrapper that calls
:mod:`fund_analyzer.engine` (or config) and returns JSON-serializable data —
no analysis lives here. The engine, providers, core, and report code are
untouched.

Three hidden layers the bridge must get right (v-migration §2), all handled
here and unit-tested without a webview:

* **Serialization** (:func:`to_jsonable`) — the engine returns numpy scalars,
  pandas Series/DataFrames, datetimes, and dataclasses; none of those cross a
  JS bridge intact. Everything is converted to plain dict/list/str/number at
  this boundary.
* **Off-thread long tasks** — analysis/screen/export take seconds and would
  freeze the webview if run inline. They run in a worker thread; the method
  returns immediately with a ``task_id`` and the worker pushes progress/result
  to JS via an injected ``evaluate_js`` callback. Run-id supersession
  (:func:`is_current`) drops a stale run's late results.
* **Structured errors** — engine exceptions are caught at the boundary and
  returned as ``{ok: false, error, kind}`` (with the distinct Yahoo /
  FMP / bad-ticker messages preserved), never an unhandled bridge rejection
  that dies silently in the packaged app.

The ``evaluate_js`` callable is injected by the entry point (``fund_webview``)
so this module imports no webview and stays fully testable offline.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import logging
import math
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

log = logging.getLogger(__name__)


# --- serialization (§2.1) -----------------------------------------------------


def to_jsonable(obj: Any) -> Any:
    """Recursively convert an engine value into JSON-serializable primitives.

    Handles the types that actually leak across the bridge from the engine:
    numpy scalars/arrays, pandas Series/DataFrame/Timestamp/NaT, ``datetime``/
    ``date``, dataclasses, sets, and non-finite floats (→ None, since JSON has
    no NaN/Inf). Unknown objects fall back to ``str`` rather than raising, so
    one unexpected type never sinks a whole payload.
    """
    # Fast path for the common primitives.
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None

    # pandas NaT SUBCLASSES datetime.datetime, so it must be caught before the
    # datetime branch — otherwise its .isoformat() returns the string "NaT".
    if obj is _pandas_nat():
        return None

    # datetimes → ISO strings.
    if isinstance(obj, (dt.datetime, dt.date)):
        return obj.isoformat()

    # Mappings and sequences.
    if isinstance(obj, dict):
        return {str(k): to_jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in obj]

    # Dataclass instances (Benchmark, Detection, Regression, RiskStats, …).
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: to_jsonable(getattr(obj, f.name)) for f in dataclasses.fields(obj)}

    # numpy / pandas — imported lazily so the bridge has no hard dependency.
    converted = _convert_scientific(obj)
    if converted is not _SENTINEL:
        return to_jsonable(converted)

    # Bytes are not meaningful in the UI; drop them explicitly.
    if isinstance(obj, (bytes, bytearray)):
        return None

    # Last resort: stringify, so a stray object never breaks serialization.
    log.debug("to_jsonable stringifying unexpected %s", type(obj).__name__)
    return str(obj)


_SENTINEL = object()
_NAT = _SENTINEL  # cached pd.NaT singleton (lazy, since pandas is imported late)


def _pandas_nat() -> Any:
    global _NAT
    if _NAT is _SENTINEL:
        try:
            import pandas as pd

            _NAT = pd.NaT
        except Exception:  # pragma: no cover
            _NAT = None
    return _NAT


def _convert_scientific(obj: Any) -> Any:
    """Convert a numpy/pandas object one level; return _SENTINEL if not one."""
    module = type(obj).__module__.split(".")[0]
    if module not in {"numpy", "pandas"}:
        return _SENTINEL
    try:
        import numpy as np
        import pandas as pd
    except Exception:  # pragma: no cover - numpy/pandas always present here
        return _SENTINEL

    if isinstance(obj, np.generic):  # numpy scalar (float64, int64, bool_)
        value = obj.item()
        return None if isinstance(value, float) and not math.isfinite(value) else value
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, pd.Timestamp):
        return obj.isoformat()
    if obj is pd.NaT or (isinstance(obj, float) and pd.isna(obj)):
        return None
    if isinstance(obj, pd.Series):
        # Date-indexed series → [{date, value}]; else → list.
        if isinstance(obj.index, pd.DatetimeIndex):
            return [
                {"date": str(idx)[:10], "value": to_jsonable(val)}
                for idx, val in obj.items()
            ]
        return [to_jsonable(v) for v in obj.tolist()]
    if isinstance(obj, pd.DataFrame):
        return {
            "columns": [str(c) for c in obj.columns],
            "rows": [[to_jsonable(v) for v in row] for row in obj.itertuples(index=False)],
        }
    if isinstance(obj, pd.Index):
        return [to_jsonable(v) for v in obj.tolist()]
    return _SENTINEL


def json_dumps(obj: Any) -> str:
    """Serialize to a JSON string, converting engine types first."""
    return json.dumps(to_jsonable(obj), allow_nan=False)


# --- run-id supersession (§2.2, pure) -----------------------------------------


def is_current(channel: str, task_id: int, current: dict[str, int]) -> bool:
    """True if ``task_id`` is still the newest task for ``channel``.

    The frontend and backend both guard on this so a slow superseded run can
    never repaint over a newer one — the web-boundary equivalent of the old
    Tk run-id race guard.
    """
    return current.get(channel) == task_id


# --- error classification (§2.3) ---------------------------------------------


def classify_error(exc: BaseException) -> tuple[str, str]:
    """Return ``(kind, message)`` preserving the distinct prior-version texts."""
    from .core import FundAnalyzerError, NotAFundError
    from .providers.fmp import FmpAuthError, FmpError, FmpQuotaError
    from .providers.yahoo import YahooBlockedError

    message = str(exc) or exc.__class__.__name__
    if isinstance(exc, YahooBlockedError):
        return "yahoo_blocked", message
    if isinstance(exc, FmpAuthError):
        return "fmp_auth", message
    if isinstance(exc, FmpQuotaError):
        return "fmp_quota", message
    if isinstance(exc, FmpError):
        return "fmp", message
    if isinstance(exc, NotAFundError):
        return "not_a_fund", message
    if isinstance(exc, (FundAnalyzerError, ValueError)):
        return "input", message
    return "error", message


def error_payload(exc: BaseException) -> dict[str, Any]:
    kind, message = classify_error(exc)
    return {"ok": False, "kind": kind, "error": message}


# --- the bridge ---------------------------------------------------------------


class Api:
    """Methods exposed to JS as ``window.pywebview.api.<name>``.

    Long tasks return ``{ok, task_id, channel}`` immediately and stream
    progress/result to JS. Synchronous getters return ``{ok, data}`` or
    ``{ok: false, ...}``.
    """

    def __init__(
        self,
        evaluate_js: Callable[[str], Any] | None = None,
        max_workers: int = 3,
    ) -> None:
        # Injected by the entry point; None in tests / browser-dev mode.
        self._evaluate_js = evaluate_js
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="api")
        self._lock = threading.Lock()
        self._current: dict[str, int] = {}   # channel → newest task id
        self._counter = 0

    # -- injection & teardown ----------------------------------------------

    def set_evaluate_js(self, evaluate_js: Callable[[str], Any]) -> None:
        """Wire the webview's thread-safe JS entry point after window creation."""
        self._evaluate_js = evaluate_js

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    # -- async plumbing (§2.2, §2.4) ---------------------------------------

    def _next_task(self, channel: str) -> int:
        with self._lock:
            self._counter += 1
            task_id = self._counter
            self._current[channel] = task_id  # supersede any prior run
        return task_id

    def _push(self, channel: str, task_id: int, payload: dict[str, Any]) -> None:
        """Marshal a message to JS. MUST be the only way Python touches the UI.

        Runs from worker threads; ``window.evaluate_js`` is Pywebview's
        thread-safe entry, so we never touch the DOM directly (§2.4). Stale
        (superseded) task results are dropped here so they never reach JS.
        """
        with self._lock:
            if self._current.get(channel) != task_id:
                return  # superseded — drop
        message = dict(payload, channel=channel, task_id=task_id)
        if self._evaluate_js is None:
            log.debug("no evaluate_js (test/dev): %s", message.get("type"))
            return
        try:
            self._evaluate_js(f"window.__bridge.push({json_dumps(message)})")
        except Exception:  # noqa: BLE001 — a dead webview must not crash the worker
            log.debug("evaluate_js push failed", exc_info=True)

    def _run(self, channel: str, work: Callable[[Callable[..., None]], dict[str, Any]]) -> dict[str, Any]:
        """Start ``work`` on the pool; return the task handle immediately.

        ``work`` receives a ``progress(i, n, label)`` callback and returns the
        serialized result dict. Exceptions become a structured error push.
        """
        task_id = self._next_task(channel)

        def progress(i: int, n: int, label: str) -> None:
            self._push(channel, task_id, {"type": "progress", "i": i, "n": n, "label": label})

        def runner() -> None:
            try:
                data = work(progress)
                self._push(channel, task_id, {"type": "done", "data": to_jsonable(data)})
            except Exception as exc:  # noqa: BLE001 — surface to UI, never die silently
                log.exception("api task failed on channel %s", channel)
                self._push(channel, task_id, {"type": "error", **error_payload(exc)})

        self._pool.submit(runner)
        return {"ok": True, "task_id": task_id, "channel": channel}

    def _guard(self, fn: Callable[[], Any]) -> dict[str, Any]:
        """Run a synchronous getter inside the error boundary."""
        try:
            return {"ok": True, "data": to_jsonable(fn())}
        except Exception as exc:  # noqa: BLE001
            log.exception("api sync call failed")
            return error_payload(exc)

    # -- Analyze -----------------------------------------------------------

    def start_analyze(self, ticker: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        """Analyze a fund (holdings + upside). Channel ``analyze``."""
        opts = opts or {}
        from . import engine

        def work(progress):
            return engine.analyze_fund(
                ticker,
                top_n=int(opts.get("top_n", 10)),
                depth=opts.get("depth"),
                max_workers=int(opts.get("max_workers", 4)),
                mode=str(opts.get("mode", "analyst")),
                progress=progress,
            )

        return self._run("analyze", work)

    # -- Compare -----------------------------------------------------------

    def start_compare(self, fund_a: str, fund_b: str) -> dict[str, Any]:
        """Overlap of two funds. Channel ``compare``."""
        from . import engine

        return self._run("compare", lambda _p: engine.compare_funds(fund_a, fund_b))

    # -- Holding detail (click-through) + attribution (v7) -----------------

    def start_holding_detail(self, fund: str, symbol: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        """Single-security detail composed from the fund's analysis. Channel
        ``holding`` — a newer open supersedes an older one (the stale-view guard,
        §3.7)."""
        opts = opts or {}
        from . import engine

        def work(progress):
            return engine.analyze_holding(fund, symbol, window=opts.get("window"),
                                          cross_fund=opts.get("cross_fund"), progress=progress)

        return self._run("holding", work)

    def start_visual_analytics(self, fund: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        """Bubble map + quality/risk matrix + allocation-vs-benchmark. Channel
        ``visual`` (CIO-class analytics, §1/§2/§3)."""
        opts = opts or {}
        from . import engine

        def work(progress):
            return engine.fund_visual_analytics(
                fund, window=opts.get("window"), y_axis=opts.get("y_axis", "return"),
                risk_axis=opts.get("risk_axis"), progress=progress)

        return self._run("visual", work)

    def start_attribution(self, fund: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        """Return attribution over a window. Channel ``attribution``."""
        opts = opts or {}
        from . import engine

        def work(progress):
            return engine.fund_attribution(fund, window=opts.get("window"),
                                           top_n=int(opts.get("top_n", 5)), progress=progress)

        return self._run("attribution", work)

    def start_turnover(self, fund: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        """Turnover & weight-drift block for a fund (§5). Channel ``turnover``."""
        opts = opts or {}
        from . import engine

        def work(progress):
            return engine.compute_fund_turnover(fund, top_n=int(opts.get("top", 10)),
                                                progress=progress)

        return self._run("turnover", work)

    # -- Benchmark debug ("why this benchmark?") ---------------------------

    def start_benchmark_debug(self, ticker: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        """Full benchmark-resolution trace for a fund. Channel ``benchmark``.

        Network-heavy (holdings + candidate return histories), so it runs
        off-thread and streams the trace back like any other long task.
        """
        opts = opts or {}
        from . import engine

        def work(progress):
            return engine.benchmark_debug(ticker, top_n=int(opts.get("top_n", 10)), progress=progress)

        return self._run("benchmark", work)

    # -- Portfolio (v6: Markowitz/CAPM from a CSV) -------------------------

    def start_portfolio(self, csv_text: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        """Full portfolio analysis from an uploaded CSV. Channel ``portfolio``."""
        opts = opts or {}
        from . import engine

        allowed = ("freq", "window", "allow_shorts", "max_weight", "rf_annual", "market_proxy")
        overrides = {k: opts[k] for k in allowed if opts.get(k) is not None}

        def work(progress):
            return engine.analyze_portfolio_csv(csv_text, progress=progress, **overrides)

        return self._run("portfolio", work)

    def list_portfolios(self) -> dict[str, Any]:
        from . import history, paths

        return self._guard(lambda: history.list_portfolios(paths.history_db_path()))

    def save_portfolio(self, name: str, positions: list[dict[str, Any]], fmt: str = "A") -> dict[str, Any]:
        from . import history, paths

        return self._guard(lambda: {"saved": history.save_portfolio(
            paths.history_db_path(), name, positions, fmt=fmt)})

    # -- History (synchronous — cheap DB reads) ----------------------------

    def history_funds(self) -> dict[str, Any]:
        from . import engine

        return self._guard(engine.list_history_funds)

    def history_runs(self, fund: str) -> dict[str, Any]:
        from . import engine

        return self._guard(lambda: engine.history_runs(fund))

    # -- Signals -----------------------------------------------------------

    def start_signals(self, ticker: str, opts: dict[str, Any] | None = None) -> dict[str, Any]:
        """Analyze then score signals for a fund. Channel ``signals``."""
        opts = opts or {}
        from . import engine

        def work(progress):
            analysis = engine.analyze_fund(
                ticker, top_n=int(opts.get("top_n", 10)), depth=opts.get("depth"),
            )
            payload = engine.fetch_signals(
                analysis,
                progress=progress,
                confirm_over_budget=bool(opts.get("confirm", False)),
            )
            payload["fund"] = analysis.get("fund")
            return payload

        return self._run("signals", work)

    # -- Screener ----------------------------------------------------------

    def start_screen(self, funds: list[str], criteria: dict[str, Any] | None = None,
                     confirm: bool = False) -> dict[str, Any]:
        """Cross-fund signal screener. Channel ``screen``."""
        from . import engine

        criteria = criteria or {}

        def work(progress):
            crit = engine.screen_criteria_from_simple(
                insider_buying=bool(criteria.get("insider_buying")),
                inst_rising=bool(criteria.get("inst_rising")),
                upside_min_pct=criteria.get("upside_min_pct"),
                percentile_min=criteria.get("percentile_min"),
            )
            return engine.run_screen(
                funds, crit, sort=str(criteria.get("sort", "composite")),
                confirm_over_budget=confirm, progress=progress,
            )

        return self._run("screen", work)

    def list_screens(self) -> dict[str, Any]:
        from . import engine

        return self._guard(lambda: [s for s in engine.get_config().saved_screens if isinstance(s, dict)])

    def save_screen(self, name: str, criteria: dict[str, Any]) -> dict[str, Any]:
        from . import engine
        from .core import screen_to_dict

        def do():
            crit = engine.screen_criteria_from_simple(
                insider_buying=bool(criteria.get("insider_buying")),
                inst_rising=bool(criteria.get("inst_rising")),
                upside_min_pct=criteria.get("upside_min_pct"),
                percentile_min=criteria.get("percentile_min"),
            )
            engine.save_screen(screen_to_dict(name, crit, "all", str(criteria.get("sort", "composite"))))
            return {"saved": name}

        return self._guard(do)

    # -- Report / PDF export (§4) ------------------------------------------

    def start_export(self, ticker: str, fmt: str, out_path: str) -> dict[str, Any]:
        """Generate the report and write HTML and/or PDF. Channel ``export``.

        ``out_path`` comes from the native save dialog (the frontend calls
        :meth:`save_dialog` first). The exported artifact is the self-contained
        matplotlib-charted HTML/PDF — independent of the live JS charts (§6).
        """
        from . import engine

        def work(progress):
            outcome = engine.generate_report(ticker, progress=progress, confirm_over_budget=True)
            if not outcome.get("available"):
                return outcome
            stem = out_path.rsplit(".", 1)[0]
            written: dict[str, Any] = {"fund": outcome["fund"], "calls": outcome.get("calls")}
            if fmt in ("html", "both"):
                html_path = stem + ".html"
                with open(html_path, "w", encoding="utf-8") as fh:
                    fh.write(outcome["html"])
                written["html_path"] = html_path
            if fmt in ("pdf", "both"):
                result = engine.write_report_pdf(outcome["html"], stem + ".pdf")
                written["pdf"] = result.to_dict()
            written["available"] = True
            return written

        return self._run("export", work)

    # -- Per-stock report (§11) --------------------------------------------

    def stock_report(self, ticker: str) -> dict[str, Any]:
        """Build the per-stock report; stream progress and return its HTML.

        Channel ``stock_report``. A fund/ETF ticker returns ``{redirect: True,
        to: 'fund', ticker}`` so the frontend can switch to the fund report.
        """
        from . import paths
        from .stock_engine import generate_stock_report

        def work(progress):
            outcome = generate_stock_report(
                ticker, progress=progress, history_db=str(paths.history_db_path()))
            if outcome.get("kind") == "redirect":
                return {"redirect": True, "to": outcome.get("to"),
                        "ticker": outcome.get("ticker"), "reason": outcome.get("reason")}
            return {"kind": "stock", "symbol": outcome["symbol"], "html": outcome["html"],
                    "degraded": outcome.get("degraded", False), "report": outcome["report"]}

        return self._run("stock_report", work)

    def start_stock_export(self, ticker: str, fmt: str, out_path: str) -> dict[str, Any]:
        """Write the per-stock report to HTML and/or PDF. Channel ``export``."""
        from . import engine, paths
        from .stock_engine import generate_stock_report

        def work(progress):
            outcome = generate_stock_report(
                ticker, progress=progress, history_db=str(paths.history_db_path()))
            if outcome.get("kind") == "redirect":
                return {"redirect": True, "to": outcome.get("to"), "ticker": outcome.get("ticker")}
            stem = out_path.rsplit(".", 1)[0]
            written: dict[str, Any] = {"symbol": outcome["symbol"], "available": True,
                                       "degraded": outcome.get("degraded", False)}
            if fmt in ("html", "both"):
                html_path = stem + ".html"
                with open(html_path, "w", encoding="utf-8") as fh:
                    fh.write(outcome["html"])
                written["html_path"] = html_path
            if fmt in ("pdf", "both"):
                written["pdf"] = engine.write_report_pdf(outcome["html"], stem + ".pdf").to_dict()
            return written

        return self._run("export", work)

    def save_dialog(self, suggested: str) -> dict[str, Any]:
        """Native save dialog (injected by the entry point). Returns the path."""
        if self._save_dialog is None:
            return {"ok": False, "error": "no window (dev mode)"}
        try:
            path = self._save_dialog(suggested)
            return {"ok": True, "data": path}
        except Exception as exc:  # noqa: BLE001
            return error_payload(exc)

    _save_dialog: Callable[[str], str | None] | None = None

    def set_save_dialog(self, fn: Callable[[str], str | None]) -> None:
        self._save_dialog = fn

    def open_path(self, path: str) -> dict[str, Any]:
        """Open a written file in the OS default handler."""
        def do():
            import os
            import webbrowser

            webbrowser.open(f"file://{os.path.abspath(path)}")
            return {"opened": path}

        return self._guard(do)

    # -- Config (§11) ------------------------------------------------------

    def glossary(self) -> dict[str, Any]:
        """The full metric glossary as ``{key: {term, definition}}`` — the single
        source the frontend uses for hover tooltips (no duplicated definitions)."""
        def do():
            from .glossary import GLOSSARY
            return {k: {"term": e.term, "definition": e.definition} for k, e in GLOSSARY.items()}

        return self._guard(do)

    def get_config(self) -> dict[str, Any]:
        from .config import load_config

        def do():
            cfg = load_config()
            return {
                "theme": _ui_get(cfg, "theme", "dark"),
                "default_window": _ui_get(cfg, "default_window", [1180, 760]),
                "fmp_configured": bool(cfg.fmp_api_key),
                "signals_provider": cfg.signals_provider,
                "pdf_engine": cfg.pdf_engine,
            }

        return self._guard(do)

    def set_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Persist UI preferences (theme, window) into config.json's ``ui`` map."""
        from . import config as config_mod

        def do():
            cfg = config_mod.load_config()
            ui = dict(getattr(cfg, "ui", {}) or {})
            for key in ("theme", "default_window"):
                if key in patch:
                    ui[key] = patch[key]
            config_mod.save_ui(ui)
            return {"saved": True, "ui": ui}

        return self._guard(do)


def _ui_get(cfg: Any, key: str, default: Any) -> Any:
    ui = getattr(cfg, "ui", None)
    if isinstance(ui, dict) and key in ui:
        return ui[key]
    return default
