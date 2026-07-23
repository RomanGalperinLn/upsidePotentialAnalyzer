@echo off
REM ===========================================================================
REM Build the FundAnalyzer Windows app (onedir, windowed) with PyInstaller.
REM Run on Windows with Python 3.10+ installed. PyInstaller does NOT
REM cross-compile: the .exe must be built on Windows.
REM ===========================================================================
setlocal

echo [1/4] Installing dependencies...
python -m pip install --upgrade pip || goto :error
python -m pip install -r requirements.txt pyinstaller || goto :error

echo [2/5] Running offline tests (Python + JS if node present)...
python -m pytest -q --ignore=tests/test_gui_smoke.py || goto :error
where node >nul 2>nul && (node --test "tests/js/*.test.mjs" || goto :error) || echo   (node not found - skipping JS tests)

echo [3/5] Building with PyInstaller (web UI)...
python -m PyInstaller --noconfirm FundAnalyzer.spec || goto :error

echo [4/5] WebView2 render self-check on the built exe...
"dist\FundAnalyzer\FundAnalyzer.exe" --selfcheck || goto :error

echo [5/5] Zipping onedir bundle for distribution...
powershell -NoProfile -Command "Compress-Archive -Path 'dist\FundAnalyzer\*' -DestinationPath 'dist\FundAnalyzer-windows.zip' -Force" || goto :error

echo.
echo Done.
echo   App:  dist\FundAnalyzer\FundAnalyzer.exe
echo   Zip:  dist\FundAnalyzer-windows.zip
echo   Fallback (no WebView2):  pyinstaller --noconfirm FundAnalyzerClassic.spec
goto :eof

:error
echo.
echo BUILD FAILED (exit code %errorlevel%).
exit /b %errorlevel%
