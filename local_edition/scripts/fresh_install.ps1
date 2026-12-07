param(
    [string]$InstallRoot = "C:\Program Files\DENTIX",
    [string]$DataDir = "C:\ProgramData\DENTIX",
    [int]$PgPort = 54329,
    [int]$LocalPort = 8080
)

$ErrorActionPreference = "Stop"

$PythonExe = Join-Path $InstallRoot "python\python.exe"
$PgBinDir = Join-Path $InstallRoot "postgres\bin"
$AppDir = Join-Path $InstallRoot "app"
$EnvFile = Join-Path $DataDir "config\.env"
$PgData = Join-Path $DataDir "pgdata"
$WinSW = Join-Path $InstallRoot "winsw\WinSW-x64.exe"

Write-Host "[DENTIX] Creating persistent data directories in $DataDir ..."
foreach ($sub in @("config", "uploads", "backups\local", "rollback", "logs")) {
    New-Item -ItemType Directory -Force -Path (Join-Path $DataDir $sub) | Out-Null
}

# Grant SYSTEM + Administrators + current installer user SID temporarily so Windows initdb restricted token can initialize pgdata
$CurrentSid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value
icacls $DataDir /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" "*${CurrentSid}:(OI)(CI)F" | Out-Null

$env:PYTHONPATH = "$AppDir;$InstallRoot"
$env:PG_BIN_DIR = $PgBinDir

if (Test-Path $EnvFile) {
    throw "[DENTIX] Refusing fresh_install because $EnvFile already exists! Use upgrade_install.ps1 instead."
}

# 1. Generate config/.env once (with two distinct random passwords + Fernet + Backup keys)
& $PythonExe "$InstallRoot\scripts\provision_env.py" `
    --env-file $EnvFile `
    --data-dir $DataDir `
    --app-dir $AppDir `
    --pg-bin-dir $PgBinDir `
    --pg-port $PgPort `
    --local-port $LocalPort
if ($LASTEXITCODE -ne 0) { throw "Failed to provision $EnvFile" }

# Read provisioned role passwords without printing secrets
$AppPass = ""
$SysPass = ""
foreach ($line in Get-Content $EnvFile) {
    if ($line -match "^DATABASE_URL=postgresql://dentix_app:([^@]+)@") { $AppPass = $Matches[1] }
    if ($line -match "^SYSTEM_DATABASE_URL=postgresql://dentix_system:([^@]+)@") { $SysPass = $Matches[1] }
}
if (-not $AppPass -or -not $SysPass) { throw "Could not parse role passwords from $EnvFile" }

# One-time bootstrap password for PostgreSQL superuser during initial local provisioning
$Rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $Buf = New-Object byte[] 24
    $Rng.GetBytes($Buf)
    $BootPass = [Convert]::ToBase64String($Buf).Replace("+", "A").Replace("/", "B").Replace("=", "")
}
finally {
    $Rng.Dispose()
}
$TmpPwFile = Join-Path $env:TEMP ("dentix-pgboot-" + [guid]::NewGuid().ToString("N") + ".txt")
[System.IO.File]::WriteAllText($TmpPwFile, $BootPass, [System.Text.Encoding]::ASCII)

try {
    # 2. Initialize PostgreSQL 16 with data checksums + durability parameters
    & $PythonExe "$InstallRoot\scripts\init_postgres.py" initdb --pgdata $PgData --port $PgPort --pwfile $TmpPwFile
    if ($LASTEXITCODE -ne 0) { throw "Failed to initialize pgdata" }

    # Tighten ACLs back to SYSTEM + Administrators only and reset pgdata inheritance
    icacls $DataDir /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" | Out-Null
    icacls $PgData /reset /T | Out-Null

    # Grant NT AUTHORITY\NetworkService (*S-1-5-20) traverse on $DataDir + Full Control on pgdata and logs only (never config\.env)
    icacls $DataDir /grant "*S-1-5-20:(RX)" | Out-Null
    icacls $PgData /grant "*S-1-5-20:(OI)(CI)F" /T | Out-Null
    icacls (Join-Path $DataDir "logs") /grant "*S-1-5-20:(OI)(CI)F" /T | Out-Null

    # 3. Install & start DentixPostgres Windows service via WinSW
    $PgServiceExe = Join-Path $InstallRoot "services\DentixPostgres.exe"
    Copy-Item -Force $WinSW $PgServiceExe
    & $PgServiceExe install
    if ($LASTEXITCODE -ne 0) { throw "Failed to install DentixPostgres service" }
    $PgSvc = Get-CimInstance -ClassName Win32_Service -Filter "Name='DentixPostgres'"
    $ChangeRes = Invoke-CimMethod -InputObject $PgSvc -MethodName Change -Arguments @{ StartName = "NT AUTHORITY\NetworkService"; StartPassword = "" }
    if ($ChangeRes.ReturnValue -ne 0) { throw "Failed to configure DentixPostgres account (code $($ChangeRes.ReturnValue))" }
    & $PgServiceExe start
    if ($LASTEXITCODE -ne 0) { throw "Failed to start DentixPostgres service" }

    # 4. Provision non-superuser dual roles (dentix_app NOBYPASSRLS, dentix_system BYPASSRLS) and dentix_local
    $env:PGPASSWORD = $BootPass
    & $PythonExe "$InstallRoot\scripts\init_postgres.py" provision-roles `
        --port $PgPort `
        --app-password $AppPass `
        --system-password $SysPass `
        --wait-seconds 30
    if ($LASTEXITCODE -ne 0) { throw "Failed to provision PostgreSQL dual roles" }
}
finally {
    Remove-Item -Force -ErrorAction SilentlyContinue $TmpPwFile
    Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
}

# 5. Run pre-start migrations, RLS/assistant isolation verification, and catalog seeding
$env:DENTIX_ENV_FILE = $EnvFile
& $PythonExe -m backend.local.startup
if ($LASTEXITCODE -ne 0) { throw "backend.local.startup failed during fresh install" }

# 6. Install & start DentixApp Windows service via WinSW
$AppServiceExe = Join-Path $InstallRoot "services\DentixApp.exe"
Copy-Item -Force $WinSW $AppServiceExe
& $AppServiceExe install
if ($LASTEXITCODE -ne 0) { throw "Failed to install DentixApp service" }
& $AppServiceExe start
if ($LASTEXITCODE -ne 0) { throw "Failed to start DentixApp service" }

# 7. Inbound Windows Firewall rule for clinic LAN devices (LocalSubnet on Any profile so Public/Private Wi-Fi both work safely)
$RuleName = "DENTIX Local Edition (LAN $LocalPort)"
if (Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue) {
    Remove-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
}
New-NetFirewallRule -DisplayName $RuleName `
    -Direction Inbound -Protocol TCP -LocalPort $LocalPort `
    -Profile Any -RemoteAddress LocalSubnet -Action Allow | Out-Null

# 8. Warn about Windows sleep/hibernate settings on Clinic Server PC
Write-Warning "[DENTIX] يرجى التأكد من إيقاف وضع السكون (Sleep / Hibernate) في إعدادات الطاقة لنظام Windows حتى لا يتوقف النظام عن أجهزة الاستقبال والأطباء."
Write-Host "[DENTIX] Fresh installation completed successfully."
