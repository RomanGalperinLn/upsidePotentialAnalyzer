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

echo [2/4] Running offline tests (no network, GUI smoke skipped)...
python -m pytest -q --ignore=tests/test_gui_smoke.py || goto :error

echo [3/4] Building with PyInstaller...
python -m PyInstaller --noconfirm FundAnalyzer.spec || goto :error

echo [4/4] Zipping onedir bundle for distribution...
powershell -NoProfile -Command "Compress-Archive -Path 'dist\FundAnalyzer\*' -DestinationPath 'dist\FundAnalyzer-windows.zip' -Force" || goto :error

echo.
echo Done.
echo   App:  dist\FundAnalyzer\FundAnalyzer.exe
echo   Zip:  dist\FundAnalyzer-windows.zip
goto :eof

:error
echo.
echo BUILD FAILED (exit code %errorlevel%).
exit /b %errorlevel%
