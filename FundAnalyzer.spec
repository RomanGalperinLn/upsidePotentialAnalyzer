# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for FundAnalyzer — onedir, windowed, Windows.

Build:   pyinstaller FundAnalyzer.spec
Output:  dist/FundAnalyzer/FundAnalyzer.exe  (+ its _internal payload folder)

Hidden layers encoded here (see README §Build):
  * collect-all customtkinter — its JSON theme files are *data* files that
    PyInstaller silently omits; the frozen app then crashes on theme load.
  * collect-all curl_cffi — yfinance's HTTP transport ships native binaries
    that must be collected or every request fails inside the bundle.
  * Qt backends excluded so matplotlib rides on TkAgg only — materially
    smaller build, and it prevents a stray Qt import from being frozen in.

onedir (COLLECT) is intentional: --onefile would unpack 150-300 MB of pandas +
matplotlib to a temp dir on every launch (5-15 s startup) and trips more AV
false positives. See the README for the --onefile alternative and tradeoffs.
"""

import os

from PyInstaller.utils.hooks import collect_all

datas: list = []
binaries: list = []
hiddenimports: list = []

# Mandatory collect-alls. curl_cffi carries native transport binaries;
# customtkinter carries JSON theme data; openpyxl (v2: SSGA XLSX holdings
# files) ships data files PyInstaller misses; weasyprint (v6 PDF) ships data
# and Python deps (pydyf, tinycss2, cssselect2, pyphen, tinyhtml5).
for _pkg in ("customtkinter", "curl_cffi", "openpyxl", "weasyprint"):
    try:
        _d, _b, _h = collect_all(_pkg)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception as _exc:  # weasyprint optional — build must not fail on it
        print(f"[spec] collect_all({_pkg}) skipped: {_exc}")

# --- v6 PDF: WeasyPrint native runtime (GTK/Pango/Cairo/Fontconfig) ----------
#
# THE HARD PART. collect_all only gathers the Python package — WeasyPrint's
# actual rendering needs native GTK/Pango/Cairo/Fontconfig DLLs that are NOT
# in the wheel. On a clean Windows box without them, write_pdf() raises
# OSError at import; the app then degrades to browser print (never crashes),
# but for a true one-click PDF the GTK runtime DLLs must be bundled here.
#
# Approach (must be verified on the windows-latest CI build, per §3.3):
#   1. Install the GTK3 runtime on the build machine (e.g. the
#      gtk3-runtime installer, or MSYS2's mingw-w64 pango). The CI workflow
#      sets GTK_RUNTIME_BIN to its `bin` directory.
#   2. We bundle every DLL from that directory into the app root so WeasyPrint
#      finds libgobject-2.0, libpango, libcairo, libfontconfig, etc. at runtime.
#   3. A default font (DejaVuSans) is bundled so HTML/CSS text resolves on a
#      machine with minimal fonts (chart text is already rasterized in the
#      base64 PNGs and needs nothing).
#
# If GTK bundling proves infeasible or bloats the exe unacceptably, ship with
# browser-print as the default PDF path (config pdf_engine=browser) and drop
# this block — the app still works, just without one-click WeasyPrint PDF.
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

# Bundle the assets folder (icon etc.) only if it exists — guarded so the
# build succeeds with no icon present.
if os.path.isdir("assets"):
    datas += [("assets", "assets")]

# v2: the issuer-holdings registry ships with the app (resolved through
# sys._MEIPASS by fund_analyzer.paths.bundled_data_path).
datas += [
    (os.path.join("fund_analyzer", "data", "issuer_registry.json"),
     os.path.join("fund_analyzer", "data")),
]
_icon = os.path.join("assets", "icon.ico")
icon = _icon if os.path.exists(_icon) else None


a = Analysis(
    ["fund_gui.py"],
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
