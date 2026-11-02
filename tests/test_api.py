"""Python↔JS bridge tests (§12) — serializer, async, errors, supersession.
Offline, no webview, fake engine where the real one would hit the network."""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import threading
import time

import numpy as np
import pandas as pd
import pytest

import fund_analyzer.api as api_mod
from fund_analyzer.api import (
    Api,
    classify_error,
    error_payload,
    is_current,
    json_dumps,
    to_jsonable,
)


# --- serializer (§2.1) --------------------------------------------------------


class TestSerializer:
    def test_primitives(self):
        assert to_jsonable({"a": 1, "b": "x", "c": True, "d": None}) == {
            "a": 1, "b": "x", "c": True, "d": None
        }

    def test_non_finite_floats_become_none(self):
        assert to_jsonable(float("nan")) is None
        assert to_jsonable(float("inf")) is None
        assert to_jsonable(1.5) == 1.5

    def test_numpy_scalars_and_arrays(self):
        assert to_jsonable(np.float64(3.5)) == 3.5
        assert to_jsonable(np.int64(7)) == 7
        assert to_jsonable(np.bool_(True)) is True
        assert to_jsonable(np.array([1.0, 2.0])) == [1.0, 2.0]
        assert to_jsonable(np.float64("nan")) is None

    def test_datetimes(self):
        assert to_jsonable(dt.date(2026, 7, 21)) == "2026-07-21"
        assert to_jsonable(dt.datetime(2026, 7, 21, 9, 30)).startswith("2026-07-21T09:30")
        assert to_jsonable(pd.Timestamp("2026-01-02")).startswith("2026-01-02")
        assert to_jsonable(pd.NaT) is None

    def test_pandas_date_series(self):
        s = pd.Series([1.0, 2.0], index=pd.to_datetime(["2026-01-02", "2026-01-05"]))
        assert to_jsonable(s) == [
            {"date": "2026-01-02", "value": 1.0}, {"date": "2026-01-05", "value": 2.0}
        ]

    def test_pandas_plain_series_and_frame(self):
        assert to_jsonable(pd.Series([1, 2, 3])) == [1, 2, 3]
        frame = pd.DataFrame({"a": [1, 2], "b": [3.0, 4.0]})
        out = to_jsonable(frame)
        assert out["columns"] == ["a", "b"] and out["rows"] == [[1, 3.0], [2, 4.0]]

    def test_dataclass(self):
        @dataclasses.dataclass
        class Point:
            x: int
            y: float
            when: dt.date

        assert to_jsonable(Point(1, 2.5, dt.date(2026, 1, 1))) == {
            "x": 1, "y": 2.5, "when": "2026-01-01"
        }

    def test_engine_dataclasses_round_trip(self):
        # The real report carries Benchmark / Regression / RiskStats dataclasses
        # and pandas series — the whole thing must serialize.
        from fund_analyzer.analytics import Regression
        from fund_analyzer.benchmarks import Benchmark

        payload = {
            "benchmarks": [Benchmark("IJH", "mid-cap peer", "primary")],
            "regression": Regression(1.2, 0.03, 0.8, 52, "weekly"),
            "series": pd.Series([1.0], index=pd.to_datetime(["2026-01-02"])),
            "nested": {"caps": np.array([1e9, 2e9]), "nan": np.float64("nan")},
        }
        out = to_jsonable(payload)
        assert out["benchmarks"][0]["symbol"] == "IJH"
        assert out["regression"]["beta"] == 1.2
        assert out["nested"]["caps"] == [1e9, 2e9]
        assert out["nested"]["nan"] is None

    def test_json_dumps_is_valid_and_strict(self):
        text = json_dumps({"x": np.float64(1.0), "y": pd.Series([1, 2])})
        assert json.loads(text) == {"x": 1.0, "y": [1, 2]}

    def test_json_dumps_rejects_nan_via_conversion(self):
        # NaN converts to null; the emitted JSON is strict (no bare NaN token).
        assert "NaN" not in json_dumps({"x": float("nan")})

    def test_unknown_object_stringified_not_raised(self):
        class Weird:
            def __str__(self):
                return "weird!"

        assert to_jsonable(Weird()) == "weird!"

    def test_sets_and_tuples(self):
        assert sorted(to_jsonable({1, 2, 3})) == [1, 2, 3]
        assert to_jsonable((1, "a")) == [1, "a"]


# --- supersession (§2.2) ------------------------------------------------------


class TestSupersession:
    def test_is_current(self):
        current = {"analyze": 5, "screen": 2}
        assert is_current("analyze", 5, current) is True
        assert is_current("analyze", 4, current) is False   # stale
        assert is_current("compare", 1, current) is False   # unknown channel


# --- error boundary (§2.3) ----------------------------------------------------


class TestErrorBoundary:
    def test_classify_preserves_distinct_kinds(self):
        from fund_analyzer.core import NotAFundError
        from fund_analyzer.providers.fmp import FmpAuthError, FmpQuotaError
        from fund_analyzer.providers.yahoo import YahooBlockedError

        assert classify_error(YahooBlockedError("blocked"))[0] == "yahoo_blocked"
        assert classify_error(FmpAuthError("no key"))[0] == "fmp_auth"
        assert classify_error(FmpQuotaError("limit"))[0] == "fmp_quota"
        assert classify_error(NotAFundError("'AAPL' is a stock"))[0] == "not_a_fund"
        assert classify_error(ValueError("bad"))[0] == "input"
        assert classify_error(RuntimeError("x"))[0] == "error"

    def test_error_payload_shape(self):
        payload = error_payload(ValueError("Enter a ticker, not a fund name."))
        assert payload == {"ok": False, "kind": "input",
                           "error": "Enter a ticker, not a fund name."}


# --- Api async plumbing with a captured evaluate_js ---------------------------


class Capture:
    """Collects the JSON pushed to JS so tests can assert the stream."""

    def __init__(self):
        self.messages: list[dict] = []
        self.done = threading.Event()

    def __call__(self, script: str) -> None:
        assert script.startswith("window.__bridge.push(")
        payload = json.loads(script[len("window.__bridge.push("):-1])
        self.messages.append(payload)
        if payload.get("type") in ("done", "error"):
            self.done.set()


@pytest.fixture
def api():
    a = Api(max_workers=2)
    yield a
    a.shutdown()


class TestAsyncBridge:
    def test_start_returns_task_handle_immediately(self, api, monkeypatch):
        monkeypatch.setattr(
            "fund_analyzer.engine.analyze_fund",
            lambda *a, **k: {"fund": "QQQ", "rows_ext": []},
        )
        cap = Capture()
        api.set_evaluate_js(cap)
        handle = api.start_analyze("QQQ")
        assert handle["ok"] and handle["channel"] == "analyze"
        assert isinstance(handle["task_id"], int)
        assert cap.done.wait(timeout=5)
        types = [m["type"] for m in cap.messages]
        assert types[-1] == "done"
        assert cap.messages[-1]["data"]["fund"] == "QQQ"

    def test_progress_streams(self, api, monkeypatch):
        def fake(ticker, progress=None, **k):
            for i in range(1, 4):
                progress(i, 3, f"S{i}")
            return {"fund": ticker, "rows_ext": []}

        monkeypatch.setattr("fund_analyzer.engine.analyze_fund", fake)
        cap = Capture()
        api.set_evaluate_js(cap)
        api.start_analyze("QQQ")
        assert cap.done.wait(timeout=5)
        progress = [m for m in cap.messages if m["type"] == "progress"]
        assert [p["i"] for p in progress] == [1, 2, 3]

    def test_engine_error_becomes_structured_push(self, api, monkeypatch):
        # A genuine input error (not a not-a-fund) still surfaces as an error push.
        def boom(*a, **k):
            raise ValueError("Enter a ticker, not a fund name.")

        monkeypatch.setattr("fund_analyzer.engine.analyze_fund", boom)
        cap = Capture()
        api.set_evaluate_js(cap)
        api.start_analyze("some name")
        assert cap.done.wait(timeout=5)
        last = cap.messages[-1]
        assert last["type"] == "error" and last["kind"] == "input"
        assert "not a fund name" in last["error"]

    def test_stock_ticker_routes_to_the_stock_report(self, api, monkeypatch):
        # The unified search: a non-fund ticker is NOT an error — analyze_fund
        # raises NotAFundError and the router falls through to the stock report.
        from fund_analyzer.core import NotAFundError

        def not_a_fund(*a, **k):
            raise NotAFundError("'AAPL' is a stock, not a fund.")

        def fake_stock(ticker, **k):
            return {"kind": "stock", "symbol": ticker.upper(), "html": "<h1>AAPL</h1>",
                    "report": {"symbol": ticker.upper()}, "degraded": True,
                    "filename_html": "AAPL_x.html", "filename_pdf": "AAPL_x.pdf"}

        monkeypatch.setattr("fund_analyzer.engine.analyze_fund", not_a_fund)
        monkeypatch.setattr("fund_analyzer.stock_engine.generate_stock_report", fake_stock)
        cap = Capture()
        api.set_evaluate_js(cap)
        api.start_analyze("AAPL")
        assert cap.done.wait(timeout=5)
        done = cap.messages[-1]
        assert done["type"] == "done"
        assert done["data"]["kind"] == "stock" and done["data"]["symbol"] == "AAPL"
        assert done["data"]["html"] == "<h1>AAPL</h1>"

    def test_fund_ticker_is_tagged_kind_fund(self, api, monkeypatch):
        monkeypatch.setattr("fund_analyzer.engine.analyze_fund",
                            lambda *a, **k: {"fund": "QQQ", "rows_ext": []})
        cap = Capture()
        api.set_evaluate_js(cap)
        api.start_analyze("QQQ")
        assert cap.done.wait(timeout=5)
        assert cap.messages[-1]["data"]["kind"] == "fund"

    def test_superseded_run_result_dropped(self, api, monkeypatch):
        # A slow first run must not push its result after a newer run started.
        gate = threading.Event()

        def slow(ticker, progress=None, **k):
            if ticker == "SLOW":
                gate.wait(timeout=5)
            return {"fund": ticker, "rows_ext": []}

        monkeypatch.setattr("fund_analyzer.engine.analyze_fund", slow)
        cap = Capture()
        api.set_evaluate_js(cap)
        first = api.start_analyze("SLOW")
        time.sleep(0.05)
        api.start_analyze("FAST")  # supersedes analyze channel
        assert cap.done.wait(timeout=5)  # FAST done
        gate.set()
        time.sleep(0.1)
        # No message from the superseded (first) task id was delivered.
        assert all(m["task_id"] != first["task_id"] for m in cap.messages)

    def test_no_evaluate_js_does_not_crash(self, api, monkeypatch):
        monkeypatch.setattr("fund_analyzer.engine.analyze_fund",
                            lambda *a, **k: {"fund": "X", "rows_ext": []})
        # evaluate_js never set (dev mode) — worker must not raise.
        handle = api.start_analyze("X")
        assert handle["ok"]
        time.sleep(0.2)


# --- synchronous getters ------------------------------------------------------


class TestSyncGetters:
    def test_history_funds(self, api, monkeypatch):
        monkeypatch.setattr("fund_analyzer.engine.list_history_funds", lambda: ["QQQ", "SPY"])
        assert api.history_funds() == {"ok": True, "data": ["QQQ", "SPY"]}

    def test_history_runs_serializes_dates(self, api, monkeypatch):
        monkeypatch.setattr(
            "fund_analyzer.engine.history_runs",
            lambda fund: [{"ts_utc": "2026-07-01T10:00:00", "blended_upside": 0.1}],
        )
        out = api.history_runs("QQQ")
        assert out["ok"] and out["data"][0]["blended_upside"] == 0.1

    def test_sync_error_boundary(self, api, monkeypatch):
        def boom():
            raise RuntimeError("db locked")

        monkeypatch.setattr("fund_analyzer.engine.list_history_funds", boom)
        out = api.history_funds()
        assert out["ok"] is False and out["kind"] == "error"

    def test_get_config_shape(self, api, monkeypatch, tmp_path):
        import fund_analyzer.config as config_mod
        from fund_analyzer.config import Config

        monkeypatch.setattr(config_mod, "load_config", lambda: Config())
        out = api.get_config()
        assert out["ok"]
        assert out["data"]["theme"] == "dark"
        assert out["data"]["default_window"] == [1180, 760]
        assert out["data"]["fmp_configured"] is False

    def test_set_config_persists_ui(self, api, monkeypatch, tmp_path):
        import fund_analyzer.config as config_mod

        target = tmp_path / "config.json"
        monkeypatch.setattr(config_mod, "config_path", lambda: target)
        monkeypatch.setattr(api_mod, "_ui_get", lambda *a: None)
        out = api.set_config({"theme": "light"})
        assert out["ok"] and out["data"]["ui"]["theme"] == "light"
        assert json.loads(target.read_text())["ui"]["theme"] == "light"
