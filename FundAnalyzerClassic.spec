# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for FundAnalyzerClassic — the LEGACY CustomTkinter GUI.

Build:   pyinstaller FundAnalyzerClassic.spec
Output:  dist/FundAnalyzerClassic/FundAnalyzerClassic.exe

This is the fallback UI (§9.5): the pre-migration CustomTkinter desktop app,
kept working unchanged. It has NO webview dependency, so it is the answer when
the Edge WebView2 runtime is unavailable and cannot be installed. The primary
app is the web UI — build FundAnalyzer.spec.

Both specs share the same engine-bundling hidden layers (curl_cffi native
transport, customtkinter theme data, openpyxl/weasyprint data, GTK runtime for
PDF, Qt excluded). See FundAnalyzer.spec for the annotated rationale.
"""

import os

from PyInstaller.utils.hooks import collect_all

datas: list = []
binaries: list = []
hiddenimports: list = []

for _pkg in ("customtkinter", "curl_cffi", "openpyxl", "weasyprint", "scipy"):
    try:
        _d, _b, _h = collect_all(_pkg)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception as _exc:  # weasyprint optional — build must not fail on it
        print(f"[spec] collect_all({_pkg}) skipped: {_exc}")

_gtk_bin = os.environ.get("GTK_RUNTIME_BIN")
if _gtk_bin and os.path.isdir(_gtk_bin):
    for _dll in os.listdir(_gtk_bin):
        if _dll.lower().endswith(".dll"):
            binaries += [(os.path.join(_gtk_bin, _dll), ".")]
    print(f"[spec] bundled GTK runtime DLLs from {_gtk_bin}")
else:
    print("[spec] GTK_RUNTIME_BIN not set — PDF falls back to browser print.")

_font = os.path.join("assets", "fonts")
if os.path.isdir(_font):
    datas += [(_font, os.path.join("assets", "fonts"))]

if os.path.isdir("assets"):
    datas += [("assets", "assets")]

datas += [
    (os.path.join("fund_analyzer", "data", "issuer_registry.json"),
     os.path.join("fund_analyzer", "data")),
    (os.path.join("fund_analyzer", "data", "benchmark_registry.json"),
     os.path.join("fund_analyzer", "data")),
    (os.path.join("fund_analyzer", "data", "benchmark_matrix.json"),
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
    exclude_binaries=True,
    name="FundAnalyzerClassic",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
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
    name="FundAnalyzerClassic",
)
