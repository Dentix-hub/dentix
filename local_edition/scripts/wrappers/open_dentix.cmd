@echo off
setlocal
set "DENTIX_ENV_FILE=C:\ProgramData\DENTIX\config\.env"
set "PG_BIN_DIR=C:\Program Files\DENTIX\postgres\bin"
set "TARGET_URL=http://localhost:8080"

if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" (
    start "" "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" --app=%TARGET_URL%
    exit /b 0
)
if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" (
    start "" "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" --app=%TARGET_URL%
    exit /b 0
)
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" (
    start "" "%ProgramFiles%\Google\Chrome\Application\chrome.exe" --app=%TARGET_URL%
    exit /b 0
)
start "" "%TARGET_URL%"
endlocal
