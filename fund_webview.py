"""Pywebview entry point for the Fund Analyzer web UI.

Hosts ``ui/web/index.html`` in a native OS webview and wires the
:class:`fund_analyzer.api.Api` bridge to it. The Python engine (providers,
core, report, CLI) is unchanged — this module only presents the web frontend.

Why a local HTTP server instead of a ``file://`` URL
----------------------------------------------------
The frontend is built from ES modules (``import``/``export``). Browsers —
including WKWebView (macOS), Edge WebView2 (Windows), and WebKitGTK (Linux) —
refuse to load ES modules from a ``file://`` origin (it is treated as an opaque
``null`` origin and the module fetch is blocked by CORS). Serving the assets
over a loopback HTTP server gives them a real ``http://127.0.0.1`` origin, so
modules load identically on every platform. The server binds to 127.0.0.1 only
and serves a fixed asset directory — nothing else is exposed.

The same server powers the browser-dev workflow (``--serve``): open the printed
URL in a normal browser and the UI runs against the JS mock (``api.js`` MOCK),
no webview or rebuild required (§9.6).

Runtime rendering
-----------------
No Chromium is bundled: Windows uses the OS Edge WebView2 runtime, macOS uses
WKWebView, Linux WebKitGTK — keeping the packaged app small (§9). If WebView2
is absent on Windows, pywebview raises at start; we catch it and print an
honest, actionable message (install the Evergreen bootstrapper) rather than
dying opaquely, and note the CustomTkinter GUI remains available as a fallback
(``python -m fund_gui``).
"""

from __future__ import annotations

import argparse
import functools
import logging
import os
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("fund_webview")


# --- asset resolution ---------------------------------------------------------


def asset_dir() -> str:
    """Directory containing index.html + css/js/vendor.

    Frozen (PyInstaller) builds bundle the web assets under
    ``sys._MEIPASS/ui/web`` (see FundAnalyzer.spec datas); a source checkout
    serves them from ``ui/web`` next to this file.
    """
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, "ui", "web")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui", "web")


# --- loopback static server ---------------------------------------------------


class _QuietHandler(SimpleHTTPRequestHandler):
    """SimpleHTTPRequestHandler rooted at the asset dir, without console spam."""

    def log_message(self, *args: object) -> None:  # noqa: D401 - silence access log
        log.debug("http %s", args)


def start_static_server(directory: str, host: str = "127.0.0.1", port: int = 0):
    """Serve ``directory`` on a loopback HTTP server in a daemon thread.

    Returns ``(server, base_url)``. Port 0 picks a free ephemeral port so
    multiple instances never collide.
    """
    handler = functools.partial(_QuietHandler, directory=directory)
    server = ThreadingHTTPServer((host, port), handler)
    actual_port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, name="assets-http", daemon=True)
    thread.start()
    return server, f"http://{host}:{actual_port}"


# --- native dialog bridge -----------------------------------------------------


def _make_save_dialog(window):
    """Return a ``save_dialog(suggested) -> path|None`` bound to the window.

    Runs on the js_api worker thread (pywebview marshals the native dialog to
    the GUI thread and blocks until the user chooses), so the async worker that
    calls it does not touch the GUI thread directly.
    """
    import webview

    def save_dialog(suggested: str) -> str | None:
        directory = os.path.expanduser("~")
        result = window.create_file_dialog(
            webview.SAVE_DIALOG, directory=directory, save_filename=suggested
        )
        if not result:
            return None
        return result if isinstance(result, str) else result[0]

    return save_dialog


# --- window construction ------------------------------------------------------


def build(base_url: str):
    """Create the pywebview window + Api, wired once the page has loaded."""
    import webview

    from fund_analyzer.api import Api
    from fund_analyzer.config import load_config

    cfg = load_config()
    win = (getattr(cfg, "ui", {}) or {}).get("default_window", [1180, 760])
    try:
        width, height = int(win[0]), int(win[1])
    except (TypeError, ValueError, IndexError):
        width, height = 1180, 760

    api = Api()
    window = webview.create_window(
        "Fund Analyzer",
        url=f"{base_url}/index.html",
        js_api=api,
        width=width,
        height=height,
        min_size=(720, 520),
    )

    def on_loaded() -> None:
        # window.evaluate_js is pywebview's thread-safe JS entry — the ONLY way
        # the bridge pushes results/progress back to the UI (api.py §2.4).
        api.set_evaluate_js(window.evaluate_js)
        api.set_save_dialog(_make_save_dialog(window))

    window.events.loaded += on_loaded
    return window, api


# --- entry points -------------------------------------------------------------


def run_app(debug: bool = False) -> int:
    """Launch the native window. Returns a process exit code."""
    directory = asset_dir()
    if not os.path.exists(os.path.join(directory, "index.html")):
        print(f"Web assets not found at {directory}", file=sys.stderr)
        return 2

    server, base_url = start_static_server(directory)
    try:
        import webview
    except ImportError:
        print(
            "pywebview is not installed. Install it with:\n"
            "    pip install pywebview\n"
            "or use the CustomTkinter GUI:  python -m fund_gui",
            file=sys.stderr,
        )
        server.shutdown()
        return 2

    _window, api = build(base_url)
    try:
        webview.start(debug=debug)
        return 0
    except Exception as exc:  # noqa: BLE001 - present an honest runtime message
        _print_runtime_help(exc)
        return 1
    finally:
        api.shutdown()
        server.shutdown()


def _print_runtime_help(exc: Exception) -> None:
    """Explain a webview-runtime failure in actionable terms (§9.4 fallback).

    Printed to stderr AND (best-effort) shown in a native Tk dialog, since the
    packaged app is windowed (no console) — otherwise a WebView2-missing user
    would see nothing. The fallback CustomTkinter GUI ships in the same bundle
    (FundAnalyzerClassic), so tkinter is always present.
    """
    msg = str(exc).lower()
    is_webview2 = sys.platform.startswith("win") and (
        "webview2" in msg or "runtime" in msg or "edge" in msg
    )
    lines = [f"The native webview failed to start: {exc}", ""]
    if is_webview2:
        lines += [
            "The Edge WebView2 runtime appears to be missing. Install the free",
            "Evergreen bootstrapper (~2 MB):",
            "    https://developer.microsoft.com/microsoft-edge/webview2/",
            "then relaunch. It ships on Windows 11 and most updated Windows 10",
            "machines, so most users never see this.",
            "",
        ]
    lines += [
        "Meanwhile, the classic desktop GUI needs no webview:",
        "  • from source:      python -m fund_gui",
        "  • packaged build:   FundAnalyzerClassic.spec (see README §Packaging)",
    ]
    text = "\n".join(lines)
    print("\n" + text + "\n", file=sys.stderr)
    try:  # best-effort GUI dialog for the windowed (no-console) build
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Fund Analyzer — webview unavailable", text)
        root.destroy()
    except Exception:  # noqa: BLE001 - dialog is a nicety, never fatal
        pass


def selfcheck(timeout: float = 30.0) -> int:
    """Headless render smoke test (used by clean-Windows CI, §9.3).

    Launches a HIDDEN window against the bundled assets, waits for the page to
    load, then evaluates JS to confirm the page actually rendered through the
    platform webview: the title resolved, the locally-bundled Chart.js loaded,
    and the app shell booted (nav buttons exist). Prints ``SELFCHECK OK`` and
    exits 0 on success; exits 1 on failure or timeout. This proves a clean box
    (Windows: with only the WebView2 runtime) renders the frozen bundle — not
    merely that the asset files are present.
    """
    directory = asset_dir()
    if not os.path.exists(os.path.join(directory, "index.html")):
        print(f"SELFCHECK FAILED: assets missing at {directory}", file=sys.stderr)
        return 2
    server, base_url = start_static_server(directory)
    try:
        import webview
    except ImportError as exc:
        print(f"SELFCHECK FAILED: pywebview not installed ({exc})", file=sys.stderr)
        server.shutdown()
        return 2

    result: dict[str, object] = {"ok": False, "detail": "did not load"}
    window = webview.create_window(
        "Fund Analyzer", url=f"{base_url}/index.html", hidden=True, width=900, height=600
    )

    def on_loaded() -> None:
        try:
            title = window.evaluate_js("document.title")
            has_chart = window.evaluate_js("typeof window.Chart !== 'undefined'")
            booted = window.evaluate_js("!!document.querySelector('.nav button')")
            result["ok"] = bool(title) and bool(has_chart) and bool(booted)
            result["detail"] = {"title": title, "chart": has_chart, "booted": booted}
        except Exception as exc:  # noqa: BLE001
            result["detail"] = f"evaluate_js failed: {exc}"
        finally:
            try:
                window.destroy()
            except Exception:  # noqa: BLE001
                pass

    # Watchdog: if `loaded` never fires (e.g. webview stuck), tear down so CI
    # fails fast instead of hanging.
    def watchdog() -> None:
        try:
            window.destroy()
        except Exception:  # noqa: BLE001
            pass

    timer = threading.Timer(timeout, watchdog)
    timer.daemon = True
    timer.start()
    window.events.loaded += on_loaded
    try:
        webview.start()
    except Exception as exc:  # noqa: BLE001
        _print_runtime_help(exc)
        server.shutdown()
        timer.cancel()
        return 1
    timer.cancel()
    server.shutdown()
    if result["ok"]:
        print(f"SELFCHECK OK: {result['detail']}")
        return 0
    print(f"SELFCHECK FAILED: {result['detail']}", file=sys.stderr)
    return 1


def serve_only(port: int = 0) -> int:
    """Browser-dev mode (§9.6): serve the assets and print the URL, no webview.

    Open the URL in a normal browser to iterate on the UI against the JS mock
    (no pywebview, no app rebuild). Ctrl-C to stop.
    """
    directory = asset_dir()
    server, base_url = start_static_server(directory, port=port)
    url = f"{base_url}/index.html"
    print(f"Serving {directory}\n  {url}\n(browser-dev mode — uses the JS mock API; Ctrl-C to stop)")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.shutdown()
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the app — native window with no args, CLI when a subcommand is given.

    Dual-mode (mirrors the classic GUI) so the single packaged executable also
    serves the engine CLI: ``FundAnalyzer.exe report SPY --format pdf``
    generates a PDF headlessly (this is how the clean-Windows CI proves the
    bundled PDF runtime works), a bare ticker/overlap/screen runs the CLI, and
    a double-click (no args) opens the native window. Web-only flags start with
    ``--`` (``--serve``/``--port``/``--debug``); a leading bare word is a CLI
    subcommand and is delegated to :mod:`fund_analyzer.__main__`.
    """
    argv = list(sys.argv[1:]) if argv is None else list(argv)
    if argv and not argv[0].startswith("-"):
        from fund_analyzer.__main__ import main as cli_main

        return cli_main(argv)

    parser = argparse.ArgumentParser(description="Fund Analyzer — web UI (pywebview).")
    parser.add_argument("--serve", action="store_true",
                        help="Serve the web assets for browser-dev (no native window).")
    parser.add_argument("--port", type=int, default=0, help="Port for --serve (default: ephemeral).")
    parser.add_argument("--selfcheck", action="store_true",
                        help="Headless render smoke test (CI): load the page, verify, exit.")
    parser.add_argument("--debug", action="store_true", help="Open the webview devtools.")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    from fund_analyzer.security import install_log_redaction

    install_log_redaction()   # T1: redact key-shaped values from all log output
    if args.selfcheck:
        return selfcheck()
    if args.serve:
        return serve_only(port=args.port)
    return run_app(debug=args.debug)


if __name__ == "__main__":
    raise SystemExit(main())
