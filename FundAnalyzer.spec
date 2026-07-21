# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for FundAnalyzer — the WEB UI (pywebview), onedir, windowed.

Build:   pyinstaller FundAnalyzer.spec
Output:  dist/FundAnalyzer/FundAnalyzer.exe  (+ its _internal payload folder)

This is the PRIMARY app: fund_webview.py hosts ui/web/ in the OS webview.
No Chromium is bundled — Windows renders via the Edge WebView2 runtime,
macOS via WKWebView, Linux via WebKitGTK. The classic CustomTkinter GUI is
kept as a legacy fallback: build FundAnalyzerClassic.spec.

Hidden layers encoded here (see README §Packaging):
  * collect-all pywebview (imports as `webview`) — it ships per-platform
    backends and, on Windows, the Microsoft.Web.WebView2 loader assemblies as
    *data/binaries* that PyInstaller omits without collect_all; the frozen app
    then fails to create a window. Its runtime deps (bottle, proxy_tools, and
    on Windows pythonnet/`clr`) are pulled in as hiddenimports.
  * the ui/web assets (index.html, css, js, vendor/chart.umd.min.js) are DATA
    files resolved at runtime through sys._MEIPASS (fund_webview.asset_dir()).
    Chart.js is bundled locally — nothing is fetched from a CDN.
  * collect-all curl_cffi — yfinance's HTTP transport ships native binaries
    that must be collected or every request fails inside the bundle.
  * collect-all customtkinter/openpyxl/weasyprint — data files (themes, XLSX
    support, PDF deps) PyInstaller silently omits. customtkinter is kept so the
    legacy GUI still freezes cleanly from its own spec sharing this logic.
  * Qt backends excluded so matplotlib rides on TkAgg only — the report/export
    charts are matplotlib base64 PNGs (independent of the webview, §6), so the
    Agg/TkAgg path is all the frozen app needs.

onedir (COLLECT) is intentional: --onefile would unpack 150-300 MB of pandas +
matplotlib to a temp dir on every launch (5-15 s startup) and trips more AV
false positives. See the README for the --onefile alternative and tradeoffs.
"""

import os

from PyInstaller.utils.hooks import collect_all, collect_submodules

datas: list = []
binaries: list = []
hiddenimports: list = []

# Mandatory collect-alls. pywebview (webview) carries per-platform backends +
# the WebView2 loader on Windows; curl_cffi carries native transport binaries;
# customtkinter carries JSON theme data; openpyxl (SSGA XLSX holdings) and
# weasyprint (PDF) ship data files PyInstaller misses.
for _pkg in ("webview", "customtkinter", "curl_cffi", "openpyxl", "weasyprint", "scipy"):
    try:
        _d, _b, _h = collect_all(_pkg)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception as _exc:  # weasyprint optional — build must not fail on it
        print(f"[spec] collect_all({_pkg}) skipped: {_exc}")

# pywebview picks its backend by import at runtime; make sure every platform
# backend module is frozen, plus the runtime deps that aren't auto-detected.
try:
    hiddenimports += collect_submodules("webview")
except Exception as _exc:
    print(f"[spec] collect_submodules(webview) skipped: {_exc}")
hiddenimports += [
    "bottle",         # pywebview's local HTTP server
    "proxy_tools",    # pywebview lazy-proxy helper
    "clr",            # pythonnet — Windows edgechromium (WebView2) backend
]

# --- the web assets: bundled and resolved via sys._MEIPASS -------------------
# fund_webview.asset_dir() looks in sys._MEIPASS/ui/web when frozen. A folder
# tuple bundles the whole tree (index.html, css/, js/, vendor/) recursively.
if os.path.isdir(os.path.join("ui", "web")):
    datas += [(os.path.join("ui", "web"), os.path.join("ui", "web"))]
else:
    raise SystemExit("[spec] ui/web not found — the web UI assets are required.")

# --- PDF: WeasyPrint native runtime (GTK/Pango/Cairo/Fontconfig) -------------
#
# collect_all only gathers the Python package — WeasyPrint's rendering needs
# native GTK/Pango/Cairo/Fontconfig DLLs that are NOT in the wheel. On a clean
# Windows box without them, write_pdf() raises OSError at import; the app then
# degrades to browser print (never crashes). For one-click PDF, the CI build
# sets GTK_RUNTIME_BIN to a GTK3 runtime `bin` dir and we bundle its DLLs.
_gtk_bin = os.environ.get("GTK_RUNTIME_BIN")
if _gtk_bin and os.path.isdir(_gtk_bin):
    for _dll in os.listdir(_gtk_bin):
        if _dll.lower().endswith(".dll"):
            binaries += [(os.path.join(_gtk_bin, _dll), ".")]
    print(f"[spec] bundled GTK runtime DLLs from {_gtk_bin}")
else:
    print("[spec] GTK_RUNTIME_BIN not set — PDF will fall back to browser print "
          "on machines without GTK. Set it to bundle the WeasyPrint runtime.")

# Bundle a default font so WeasyPrint's HTML/CSS text renders on minimal-font
# machines (guarded — absence just means it relies on system fonts).
_font = os.path.join("assets", "fonts")
if os.path.isdir(_font):
    datas += [(_font, os.path.join("assets", "fonts"))]

# Bundle the assets folder (icon etc.) only if it exists.
if os.path.isdir("assets"):
    datas += [("assets", "assets")]

# The issuer-holdings registry ships with the app (resolved through
# sys._MEIPASS by fund_analyzer.paths.bundled_data_path).
datas += [
    (os.path.join("fund_analyzer", "data", "issuer_registry.json"),
     os.path.join("fund_analyzer", "data")),
    # v7 benchmark resolver: the known-benchmark registry + researched matrix.
    (os.path.join("fund_analyzer", "data", "benchmark_registry.json"),
     os.path.join("fund_analyzer", "data")),
    (os.path.join("fund_analyzer", "data", "benchmark_matrix.json"),
     os.path.join("fund_analyzer", "data")),
]
_icon = os.path.join("assets", "icon.ico")
icon = _icon if os.path.exists(_icon) else None


a = Analysis(
    ["fund_webview.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,      # onedir: binaries live in COLLECT, not the exe
    name="FundAnalyzer",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,                  # UPX trips more AV heuristics; skip it
    console=False,              # --windowed: no console window
    disable_windowed_traceback=False,
    icon=icon,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="FundAnalyzer",
)
