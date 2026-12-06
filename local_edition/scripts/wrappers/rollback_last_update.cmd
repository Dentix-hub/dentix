@echo off
setlocal
set "DENTIX_ENV_FILE=C:\ProgramData\DENTIX\config\.env"
set "DENTIX_DATA_DIR=C:\ProgramData\DENTIX"
set "PG_BIN_DIR=C:\Program Files\DENTIX\postgres\bin"
set "APP_DIR=C:\Program Files\DENTIX\app"
set "PYTHON_EXE=C:\Program Files\DENTIX\python\python.exe"
set "PYTHONPATH=%APP_DIR%;C:\Program Files\DENTIX\scripts"

echo NOTE: Rollback is ONLY valid immediately after a failed update.
echo Do NOT run rollback if the clinic has already recorded new patient data on the new version.
pause

cd /d "%APP_DIR%"
"%PYTHON_EXE%" "C:\Program Files\DENTIX\scripts\update_manager.py" rollback --install-root "C:\Program Files\DENTIX" --data-dir "%DENTIX_DATA_DIR%"
pause
endlocal
