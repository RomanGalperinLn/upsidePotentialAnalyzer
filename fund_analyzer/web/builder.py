"""Run one report build through the CLI — the same code path as the desktop app.

A subprocess (not an in-process call) so a crash, hang or memory spike in one
build can't take the web server down, and so the website's numbers are the
CLI's numbers by construction.
"""
from __future__ import annotations

import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from ..security import sanitize_ticker

ROOT = Path(__file__).resolve().parent.parent.parent
KINDS = ("fund", "stock")


@dataclass
class BuildResult:
    ok: bool
    seconds: float
    detail: str = ""        # last line of CLI output on failure — for logs, never shown to visitors


def build_report_file(kind: str, ticker: str, target: Path, timeout: float = 900) -> BuildResult:
    if kind not in KINDS:
        raise ValueError(f"unknown report kind {kind!r}")
    ticker = sanitize_ticker(ticker)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".partial.html")
    cmd = ([sys.executable, "-m", "fund_analyzer", "report", ticker, "--yes", "--out", str(tmp)]
           if kind == "fund" else
           [sys.executable, "-m", "fund_analyzer", "stock-report", ticker, "--out", str(tmp)])
    start = time.monotonic()
    try:
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        ok = proc.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0
        lines = (proc.stderr or proc.stdout or "").strip().splitlines()
        detail = "" if ok else (lines[-1][:300] if lines else f"exit {proc.returncode}")
    except subprocess.TimeoutExpired:
        ok, detail = False, f"timed out after {timeout:.0f}s"
    if ok:
        tmp.replace(target)          # atomic: a half-written report is never served
    elif tmp.exists():
        tmp.unlink()
    return BuildResult(ok, time.monotonic() - start, detail)
