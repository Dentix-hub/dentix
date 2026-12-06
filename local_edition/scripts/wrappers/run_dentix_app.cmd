@echo off
setlocal
set "DENTIX_ENV_FILE=C:\ProgramData\DENTIX\config\.env"
set "DENTIX_DATA_DIR=C:\ProgramData\DENTIX"
set "PG_BIN_DIR=C:\Program Files\DENTIX\postgres\bin"
set "APP_DIR=C:\Program Files\DENTIX\app"
set "PYTHON_EXE=C:\Program Files\DENTIX\python\python.exe"
set "PYTHONPATH=%APP_DIR%"
set "PATH=%PG_BIN_DIR%;C:\Program Files\DENTIX\python;%PATH%"

cd /d "%APP_DIR%"
"%PYTHON_EXE%" -m backend.local.startup
if errorlevel 1 (
    echo [DENTIX] Pre-start verification / migration failed! Aborting server start.
    exit /b 1
)

"%PYTHON_EXE%" -m uvicorn backend.main:app --host 0.0.0.0 --port 8080 --workers 1
endlocal
