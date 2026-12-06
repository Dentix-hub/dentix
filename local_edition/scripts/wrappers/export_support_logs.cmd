@echo off
setlocal
set "DENTIX_ENV_FILE=C:\ProgramData\DENTIX\config\.env"
set "DENTIX_DATA_DIR=C:\ProgramData\DENTIX"
set "PG_BIN_DIR=C:\Program Files\DENTIX\postgres\bin"
set "APP_DIR=C:\Program Files\DENTIX\app"
set "PYTHON_EXE=C:\Program Files\DENTIX\python\python.exe"
set "PYTHONPATH=%APP_DIR%"
set "OUT_DIR=%USERPROFILE%\Desktop"

cd /d "%APP_DIR%"
"%PYTHON_EXE%" -m backend.local.support_bundle --output "%OUT_DIR%\dentix-support-logs.zip"
echo Support bundle saved to Desktop.
pause
endlocal
