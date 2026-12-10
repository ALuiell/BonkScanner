@echo off
setlocal

pushd "%~dp0"
if errorlevel 1 (
    echo [ERROR] Failed to open the BonkScanner repository directory:
    echo         %~dp0
    pause
    exit /b 1
)

set "VENV_DIR=.venv"
set "PYTHON_EXE=%VENV_DIR%\Scripts\python.exe"

if not exist "%PYTHON_EXE%" (
    echo [ERROR] Virtual environment was not found.
    echo Run start.bat first to create .venv and install dependencies.
    pause
    popd
    exit /b 1
)

REM Help files are part of the pinned source tree. Run scripts\sync_help.ps1
REM explicitly before committing a help update, not as an implicit build step.
"%PYTHON_EXE%" -B "scripts\build_manifest.py" prepare
if errorlevel 1 (
    echo [ERROR] Build environment or source inputs failed verification.
    echo Install the locked build dependencies explicitly:
    echo "%PYTHON_EXE%" -m pip install -r scripts\requirements-build.lock.txt
    pause
    popd
    exit /b 1
)

REM Assets go in by DIRECTORY, not one --add-data per file. The old list named
REM 18 files by hand, and three of them were simply never added: obs_icon.svg,
REM twitch_icon.svg and in_game_icon.svg. They render fine from source, so the
REM only symptom was a '?' placeholder on the OBS Overlay, Twitch Bot and
REM In-Game Overlay tabs of a built exe -- TabHero draws that when its icon
REM fails to load. A forgotten file cannot happen with a directory rule.
REM
REM src\media is therefore the ship set, including the application QSS theme,
REM and nothing that must not ship may sit in it. Local/reference assets that
REM may be useful later belong under the ignored ui_assets directory instead.
REM
REM BonkScanner.spec is this script's OUTPUT, not its input. Every run
REM regenerates it from these flags, which is why it is gitignored and why
REM editing it by hand never survives.
REM Restrict the build DLL search path to the venv and Windows.
set "BUILD_ORIGINAL_PATH=%PATH%"
set "PATH=%~dp0%VENV_DIR%\Scripts;%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem"
echo [BUILD] Building executable...
"%PYTHON_EXE%" -m PyInstaller --clean --noupx --noconfirm --noconsole --onefile --paths="src" --additional-hooks-dir="scripts\pyinstaller_hooks" --icon="src\media\bonkscanner_icon.ico" --name "BonkScanner" --hidden-import unicodedata --hidden-import win32cred --hidden-import win32timezone --hidden-import keyring --add-data "src\media;media" src\main.py

if errorlevel 1 (
    echo [ERROR] PyInstaller failed to build the executable.
    pause
    popd
    exit /b 1
)

set "PATH=%BUILD_ORIGINAL_PATH%"
"%PYTHON_EXE%" -B "scripts\build_manifest.py" finalize
if errorlevel 1 (
    echo [ERROR] Build receipt failed. Do not publish this executable.
    pause
    popd
    exit /b 1
)

echo [DONE] Executable built successfully! See dist\BonkScanner.build.json for the build receipt.
pause
popd
endlocal
