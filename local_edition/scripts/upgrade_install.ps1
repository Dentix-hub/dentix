param(
    [string]$InstallRoot = "C:\Program Files\DENTIX",
    [string]$DataDir = "C:\ProgramData\DENTIX",
    [string]$StagedNewApp = "C:\Program Files\DENTIX\app.new"
)

$ErrorActionPreference = "Stop"

$EnvFile = Join-Path $DataDir "config\.env"
if (-not (Test-Path $EnvFile)) {
    throw "[DENTIX] Cannot upgrade: missing $EnvFile. Run fresh_install.ps1 first."
}

$PythonExe = Join-Path $InstallRoot "python\python.exe"
$PgBinDir = Join-Path $InstallRoot "postgres\bin"
$AppDir = Join-Path $InstallRoot "app"

$env:DENTIX_ENV_FILE = $EnvFile
$env:DENTIX_DATA_DIR = $DataDir
$env:PG_BIN_DIR = $PgBinDir
$env:PYTHONPATH = "$AppDir;$InstallRoot\scripts"

$UpdateRunner = @"
import os
import subprocess
import time
import urllib.request
from pathlib import Path
from backend.core.env_loader import load_dentix_env

load_dentix_env()
from update_manager import perform_update

def stop_app():
    subprocess.run(["net", "stop", "DentixApp"], check=False)
    time.sleep(2)

def start_app():
    subprocess.run(["net", "start", "DentixPostgres"], check=False)
    subprocess.run(["net", "start", "DentixApp"], check=True)

def run_migrations():
    env = os.environ.copy()
    env["PYTHONPATH"] = str(Path(r"$InstallRoot") / "app")
    subprocess.run(
        [r"$PythonExe", "-m", "backend.local.startup"],
        env=env,
        cwd=str(Path(r"$InstallRoot") / "app"),
        check=True,
    )

def check_health():
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8080/api/v1/health", timeout=3) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(2)
    return False

res = perform_update(
    install_root=Path(r"$InstallRoot"),
    data_dir=Path(r"$DataDir"),
    staged_new_app=Path(r"$StagedNewApp"),
    system_database_url=os.environ["SYSTEM_DATABASE_URL"],
    stop_service_fn=stop_app,
    start_service_fn=start_app,
    run_migrations_fn=run_migrations,
    health_check_fn=check_health,
)
print("DENTIX update succeeded:", res)
"@

$TempScript = [System.IO.Path]::GetTempFileName() + ".py"
Set-Content -Path $TempScript -Value $UpdateRunner -Encoding UTF8
try {
    & $PythonExe $TempScript
    if ($LASTEXITCODE -ne 0) {
        throw "[DENTIX] Update failed! See rollback\last_update.json and run rollback_last_update.cmd immediately if needed (before starting clinic work on the new version)."
    }
}
finally {
    Remove-Item -Force -ErrorAction SilentlyContinue $TempScript
}
