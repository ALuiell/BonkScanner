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
set "PYINSTALLER_VERSION=6.22.3"

if not exist "%PYTHON_EXE%" (
    echo [ERROR] Virtual environment was not found.
    echo Run start.bat first to create .venv and install dependencies.
    pause
    popd
    exit /b 1
)

if exist "docs\.git" (
    echo [SYNC] Updating packaged help from the documentation repository...
    "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File "scripts\sync_help.ps1"
    if errorlevel 1 (
        echo [ERROR] Failed to synchronize in-app help.
        pause
        popd
        exit /b 1
    )
)


"%PYTHON_EXE%" -c "import sys; from importlib.metadata import version; sys.exit(version('pyinstaller') != sys.argv[1])" "%PYINSTALLER_VERSION%" >nul 2>nul
if errorlevel 1 (
    echo [SETUP] Installing PyInstaller %PYINSTALLER_VERSION%...
    "%PYTHON_EXE%" -m pip install "pyinstaller==%PYINSTALLER_VERSION%"
    if errorlevel 1 (
        echo [ERROR] Failed to install PyInstaller %PYINSTALLER_VERSION%.
        pause
        popd
        exit /b 1
    )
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
REM Optional bonkscanner-validator is installed separately in this same venv.
REM Static imports in main.py and app/validator.py bundle it when available.
REM Set BONKSCANNER_REQUIRE_VALIDATOR=1 to prevent a Validator build from
REM silently succeeding without the optional package installed.
if "%BONKSCANNER_REQUIRE_VALIDATOR%"=="1" (
    "%PYTHON_EXE%" -c "import bonkscanner_validator.client, bonkscanner_validator.observer_worker"
    if errorlevel 1 (
        echo [ERROR] Validator package is required but unavailable.
        echo Install the trusted bonkscanner-validator checkout into this venv.
        popd
        exit /b 1
    )
)
REM PyInstaller searches PATH for DLL dependencies. Tool runtimes may contain
REM incompatible ICU or CRT libraries with the same names as system DLLs.
REM Limit only this build's search path to the venv and Windows.
set "PATH=%~dp0%VENV_DIR%\Scripts;%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem"
echo [BUILD] Building executable...
"%PYTHON_EXE%" -m PyInstaller --clean --noupx --noconfirm --noconsole --onefile --paths="src" --additional-hooks-dir="scripts\pyinstaller_hooks" --exclude-module=bonkscanner_validator.discord_runtime --exclude-module=bonkscanner_validator.discord_operations --icon="src\media\bonkscanner_icon.ico" --name "BonkScanner" --hidden-import unicodedata --hidden-import win32cred --hidden-import win32timezone --hidden-import keyring --add-data "src\media;media" src\main.py

if errorlevel 1 (
    echo [ERROR] PyInstaller failed to build the executable.
    pause
    popd
    exit /b 1
)

echo [DONE] Executable built successfully! You can find it in the "dist" folder.
pause
popd
endlocal
