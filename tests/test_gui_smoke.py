"""Optional end-to-end GUI smoke test.

Skipped unless a display server and customtkinter are both available (e.g.
run under ``xvfb-run -a python -m pytest tests/test_gui_smoke.py``). It injects
a fake engine — no network — drives one analysis through the real worker/queue/
poll machinery, and asserts the table and summary populated.
"""

from __future__ import annotations

import time

import pytest

# Skip cleanly where no window server is reachable. Probing Tk directly is
# correct across platforms — macOS/Aqua has no DISPLAY, X11 does — so we try to
# open (and destroy) a throwaway root and skip only if that fails.
_tk = pytest.importorskip("tkinter")
try:
    _probe = _tk.Tk()
    _probe.destroy()
except Exception:  # noqa: BLE001
    pytest.skip("no display available", allow_module_level=True)
customtkinter = pytest.importorskip("customtkinter")


FAKE_RESULT = {
    "fund": "QQQ",
    "rows": [
        (f"S{i}", 0.10 - i * 0.005, 100.0 + i, 120.0 + i, 0.20 - i * 0.01)
        for i in range(10)
    ],
    "blended_upside": 0.15,
    "coverage": 0.45,
    "top_n_weight": 0.45,
}


def fake_engine(ticker, top_n=10, polite_delay=0.0, progress=None):
    if progress is not None:
        for i, row in enumerate(FAKE_RESULT["rows"], start=1):
            progress(i, len(FAKE_RESULT["rows"]), row[0])
    return dict(FAKE_RESULT, fund=ticker)


def _pump(app, seconds: float = 3.0) -> None:
    """Spin the tk event loop until the run finishes or the deadline passes."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        app.update()
        if app._result is not None and app._analyze_btn.cget("state") == "normal":
            return
        time.sleep(0.02)


def test_analysis_populates_table_and_summary():
    import fund_gui

    app = fund_gui.FundAnalyzerApp(engine=fake_engine)
    try:
        app._entry.insert(0, "QQQ")
        app._on_analyze()
        _pump(app)

        rows = app._tree.get_children()
        assert len(rows) == 10
        assert "QQQ" in app._summary.cget("text")
        assert "blended upside" in app._summary.cget("text")
        assert app._export_btn.cget("state") == "normal"
    finally:
        app.destroy()


def test_stale_run_does_not_render():
    """A superseded run's late 'done' must not overwrite the newer result."""
    import fund_gui

    app = fund_gui.FundAnalyzerApp(engine=fake_engine)
    try:
        # Simulate a stale done message arriving for run-id 0 while the app is
        # already on a newer run-id.
        app._run_id = 5
        app._queue.put(fund_gui.done_message(0, dict(FAKE_RESULT, fund="STALE")))
        app._poll()
        app.update()
        assert app._result is None  # stale dropped, nothing rendered
    finally:
        app.destroy()
