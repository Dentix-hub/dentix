@echo off
setlocal
set "DENTIX_ENV_FILE=C:\ProgramData\DENTIX\config\.env"
set "DENTIX_DATA_DIR=C:\ProgramData\DENTIX"
set "PG_BIN_DIR=C:\Program Files\DENTIX\postgres\bin"
set "APP_DIR=C:\Program Files\DENTIX\app"
set "PYTHON_EXE=C:\Program Files\DENTIX\python\python.exe"
set "PYTHONPATH=%APP_DIR%"

if "%~1"=="" (
    echo Usage: restore_backup.cmd ^<path-to-file.dbak^> [--recovery-key KEY]
    pause
    exit /b 1
)

cd /d "%APP_DIR%"
"%PYTHON_EXE%" -m backend.local.restore_cli %*
if errorlevel 1 (
    pause
    exit /b 1
)
echo Staged restore successfully. Restarting DentixApp to apply...
net stop DentixApp >nul 2>&1
timeout /t 2 /nobreak >nul
net start DentixApp
pause
endlocal
