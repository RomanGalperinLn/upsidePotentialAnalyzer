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
# files) ships data files PyInstaller misses.
for _pkg in ("customtkinter", "curl_cffi", "openpyxl"):
    _d, _b, _h = collect_all(_pkg)
    datas += _d
    binaries += _b
    hiddenimports += _h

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
