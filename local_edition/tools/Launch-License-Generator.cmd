@echo off
setlocal
set "PY_EXE=C:\Program Files\DENTIX\python\python.exe"
if not exist "%PY_EXE%" set "PY_EXE=python"

"%PY_EXE%" "%~dp0license_generator_ui.py"
if errorlevel 1 (
    echo.
    echo [DENTIX] Failed to launch License Generator. Make sure Python or DENTIX Local Edition is installed.
    pause
)
endlocal
