param(
    [Parameter(Mandatory = $true)][string]$Version,
    [Parameter(Mandatory = $true)][string]$VendorDir,
    [string]$OutDir = "dist-installer"
)

$ErrorActionPreference = "Stop"

# Build packaging tree inside local_edition/build_staging using vendored binaries:
#   $VendorDir\python-embed\       (Python 3.11 Windows embeddable zip unpacked + get-pip + pip.exe)
#   $VendorDir\pgsql\              (PostgreSQL 16 Windows binaries: bin\ + lib\ + share\)
#   $VendorDir\winsw\WinSW-x64.exe (WinSW v2.12+ x64)

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$StageRoot = Join-Path $RepoRoot "local_edition\build_staging"
if (Test-Path $StageRoot) { Remove-Item -Recurse -Force $StageRoot }
New-Item -ItemType Directory -Force -Path $StageRoot | Out-Null

# 1. Build Local Edition frontend (zero VitePWA / zero Google Fonts)
Push-Location (Join-Path $RepoRoot "frontend")
try {
    npm ci
    if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }
    $env:VITE_DENTIX_EDITION = "local"
    npm run build -- --outDir dist-local
    if ($LASTEXITCODE -ne 0) { throw "Local frontend build failed" }
}
finally {
    Remove-Item Env:VITE_DENTIX_EDITION -ErrorAction SilentlyContinue
    Pop-Location
}

# 2. Prepare bundled Python 3.11 + pinned requirements-local.txt
$PyTarget = Join-Path $StageRoot "python"
Copy-Item -Recurse -Force (Join-Path $VendorDir "python-embed") $PyTarget
$PyExe = Join-Path $PyTarget "python.exe"
& $PyExe -m pip install --no-cache-dir -r (Join-Path $RepoRoot "local_edition\requirements-local.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install requirements-local.txt failed" }
$PthFile = Join-Path $PyTarget "python311._pth"
if (Test-Path $PthFile) {
    $PthLines = [System.Collections.Generic.List[string]]::new([string[]](Get-Content $PthFile))
    foreach ($ExtraPath in @("..\app", "..\scripts")) {
        if ($PthLines -notcontains $ExtraPath) {
            $PthLines.Add($ExtraPath)
        }
    }
    [System.IO.File]::WriteAllLines($PthFile, $PthLines, [System.Text.Encoding]::ASCII)
}

# 3. Stage clean backend + ops + alembic + local frontend dist + compileall .pyc
& $PyExe (Join-Path $RepoRoot "local_edition\scripts\stage_app.py") `
    --repo-root $RepoRoot `
    --frontend-dist (Join-Path $RepoRoot "frontend\dist-local") `
    --output-dir (Join-Path $StageRoot "app") `
    --version $Version
if ($LASTEXITCODE -ne 0) { throw "stage_app.py failed" }

$StagedIco = Join-Path $StageRoot "app\dentix.ico"
if (-not (Test-Path $StagedIco)) { throw "Missing dentix.ico in staged app" }
Copy-Item -Force $StagedIco (Join-Path $StageRoot "dentix.ico")

# 4. Copy stripped PostgreSQL 16 binaries (exclude pgAdmin/StackBuilder/docs) + WinSW + wrappers + services
$PgTarget = Join-Path $StageRoot "postgres"
New-Item -ItemType Directory -Force -Path $PgTarget | Out-Null
Copy-Item -Recurse -Force (Join-Path $VendorDir "pgsql\bin") (Join-Path $PgTarget "bin")
Copy-Item -Recurse -Force (Join-Path $VendorDir "pgsql\lib") (Join-Path $PgTarget "lib")
Copy-Item -Recurse -Force (Join-Path $VendorDir "pgsql\share") (Join-Path $PgTarget "share")

New-Item -ItemType Directory -Force -Path (Join-Path $StageRoot "winsw") | Out-Null
Copy-Item -Force (Join-Path $VendorDir "winsw\WinSW-x64.exe") (Join-Path $StageRoot "winsw\WinSW-x64.exe")

New-Item -ItemType Directory -Force -Path (Join-Path $StageRoot "services") | Out-Null
Copy-Item -Force (Join-Path $RepoRoot "local_edition\services\*.xml") (Join-Path $StageRoot "services")

New-Item -ItemType Directory -Force -Path (Join-Path $StageRoot "scripts") | Out-Null
Copy-Item -Force (Join-Path $RepoRoot "local_edition\scripts\*.py") (Join-Path $StageRoot "scripts")
Copy-Item -Force (Join-Path $RepoRoot "local_edition\scripts\*.ps1") (Join-Path $StageRoot "scripts")
Copy-Item -Force (Join-Path $RepoRoot "local_edition\scripts\wrappers\*.cmd") (Join-Path $StageRoot "scripts")

# 5. Compile Inno Setup installer + emit SHA-256
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$IsccCmd = Get-Command iscc -ErrorAction SilentlyContinue
$IsccExe = $null
if ($IsccCmd) {
    $IsccExe = $IsccCmd.Source
} else {
    foreach ($candidate in @(
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe"
    )) {
        if (Test-Path $candidate) { $IsccExe = $candidate; break }
    }
}
if (-not $IsccExe) {
    throw "Inno Setup 6 (ISCC.exe) not found in PATH or Program Files."
}
& $IsccExe "/DMyAppVersion=$Version" "/DStageDir=$StageRoot" "/O$OutDir" (Join-Path $RepoRoot "local_edition\installer\dentix_local.iss")
if ($LASTEXITCODE -ne 0) { throw "Inno Setup (iscc) failed" }

$ExePath = Join-Path $OutDir "DENTIX-Local-Setup-$Version.exe"
$Hash = (Get-FileHash -Algorithm SHA256 $ExePath).Hash.ToLower()
Set-Content -Path "$ExePath.sha256" -Value "$Hash  $(Split-Path $ExePath -Leaf)" -Encoding ASCII
Write-Host "[DENTIX] Installer built: $ExePath (SHA256: $Hash)"
