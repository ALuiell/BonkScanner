@echo off
setlocal

pushd "%~dp0"
if errorlevel 1 (
    echo [ERROR] Failed to open the BonkScanner repository directory.
    if not defined BONKSCANNER_BUILD_NONINTERACTIVE pause
    exit /b 1
)

set "PYTHON_EXE=.venv\Scripts\python.exe"
if defined BONKSCANNER_BUILD_PYTHON set "PYTHON_EXE=%BONKSCANNER_BUILD_PYTHON%"
if not exist "%PYTHON_EXE%" (
    echo [ERROR] Project build interpreter was not found.
    if not defined BONKSCANNER_BUILD_NONINTERACTIVE pause
    popd
    exit /b 1
)

REM The build uses the pinned source tree and dependency lock.
REM Synchronize help explicitly before committing documentation changes.
"%PYTHON_EXE%" -B "scripts\build_executable.py"
if errorlevel 1 (
    echo [ERROR] Build or archive verification failed. Do not publish the executable.
    echo Install the locked dependencies explicitly:
    echo "%PYTHON_EXE%" -m pip install -r scripts\requirements-build.lock.txt
    if not defined BONKSCANNER_BUILD_NONINTERACTIVE pause
    popd
    exit /b 1
)

echo [DONE] Executable and packaged assets verified. See dist\BonkScanner.build.json.
if not defined BONKSCANNER_BUILD_NONINTERACTIVE pause
popd
endlocal
exit /b 0
