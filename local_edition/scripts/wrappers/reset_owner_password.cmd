@echo off
setlocal
net session >nul 2>&1
if errorlevel 1 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b 0
)
set "DENTIX_ENV_FILE=C:\ProgramData\DENTIX\config\.env"
set "DENTIX_DATA_DIR=C:\ProgramData\DENTIX"
set "PG_BIN_DIR=C:\Program Files\DENTIX\postgres\bin"
set "APP_DIR=C:\Program Files\DENTIX\app"
set "PYTHON_EXE=C:\Program Files\DENTIX\python\python.exe"
set "PYTHONPATH=%APP_DIR%"

cd /d "%APP_DIR%"
"%PYTHON_EXE%" -m backend.local.reset_owner_password
pause
endlocal
