@echo off
setlocal
set "DENTIX_ENV_FILE=C:\ProgramData\DENTIX\config\.env"
set "PG_BIN_DIR=C:\Program Files\DENTIX\postgres\bin"

echo Restarting DENTIX Local Clinic Server...
net stop DentixApp >nul 2>&1
timeout /t 2 /nobreak >nul
net start DentixPostgres >nul 2>&1
net start DentixApp
if errorlevel 1 (
    echo Failed to restart DentixApp. Check C:\ProgramData\DENTIX\logs\ or run as Administrator.
    pause
    exit /b 1
)
echo DENTIX restarted successfully.
timeout /t 2 /nobreak >nul
endlocal
