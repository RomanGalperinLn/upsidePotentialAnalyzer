# assets/

Optional branding assets for the desktop app.

- **`icon.ico`** — drop a Windows icon here to brand the window title bar and
  the packaged `FundAnalyzer.exe`. Use a multi-resolution `.ico` (16, 32, 48,
  256 px).

Both the app ([fund_gui.py](../fund_gui.py), via `resource_path`) and the
PyInstaller build ([FundAnalyzer.spec](../FundAnalyzer.spec)) **guard the
absence of `icon.ico`** — everything runs and builds fine without it. The icon
is applied only on Windows (`.ico` is not a valid macOS/Linux window icon).

No icon is committed by default to keep the repo free of binary blobs.
