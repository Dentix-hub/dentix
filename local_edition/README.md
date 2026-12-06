# DENTIX Local Edition — Windows Build & Packaging Guide

DENTIX Local Edition runs offline on one Windows clinic server PC (`C:\Program Files\DENTIX` for immutable code/binaries, `C:\ProgramData\DENTIX` for clinic data, PostgreSQL 16 data directory, uploads, backups, `.env`, `.dlic`, and logs).

> **Important:** Downloaded Windows binaries (Python embeddable, PostgreSQL zip, WinSW, Inno Setup) are **never committed to Git**. Acquire them via the verified steps below before running `build_package.ps1`.

---

## 1. Prerequisites on Windows Build Machine

1. **Node.js 20 LTS** + npm (`node -v`).
2. **Inno Setup 6.x** (`iscc.exe` on `PATH`).
3. **Production Ed25519 Keypair (CRITICAL BEFORE RELEASE):**
   On Eslam's offline signing machine (never in Git):
   ```powershell
   python local_edition/tools/sign_license.py gen-keypair --private-out <secure-usb>\dentix.dlic.key --public-out pub.b64
   ```
   Copy the generated base64 public key into `EMBEDDED_PUBLIC_KEY_B64` inside `backend/local/licensing/keys.py` **before** tagging `local-v1.0.0`.

---

## 2. Vendored Binary Acquisition & SHA-256 Verification

Create a clean local `C:\dentix-vendor\` directory with three subfolders:

### A. Python 3.11 Embeddable (`C:\dentix-vendor\python-embed\`)
- Download **Python 3.11.x Windows embeddable package (64-bit)** from `https://www.python.org/downloads/release/python-3119/` and verify the official SHA-256 published by python.org (`Get-FileHash -Algorithm SHA256 python-3.11.9-embed-amd64.zip`).
- Extract to `C:\dentix-vendor\python-embed\`.
- Enable `import site` in `python311._pth` (uncomment `import site` and ensure `.` is listed).
- Bootstrap `pip` (`python.exe get-pip.py`) from PyPA's verified `get-pip.py`.

### B. PostgreSQL 16 Portable Binaries (`C:\dentix-vendor\pgsql\`)
- Download the **PostgreSQL 16.x Windows x86-64 binaries zip** from EDB (`https://www.enterprisedb.com/download-postgresql-binaries`) and verify its SHA-256 checksum.
- Extract ONLY `bin/`, `lib/`, and `share/` into `C:\dentix-vendor\pgsql\` (omit `pgAdmin 4`, `StackBuilder`, `doc/`, and symbols to minimize installer footprint).
- Required runtime tools in `bin\`: `initdb.exe`, `pg_ctl.exe`, `postgres.exe`, `pg_dump.exe`, `pg_restore.exe`, `psql.exe`, and supporting DLLs.

### C. WinSW (`C:\dentix-vendor\winsw\WinSW-x64.exe`)
- Download `WinSW-x64.exe` (v2.12.0+) from `https://github.com/winsw/winsw/releases` and verify the release `.sha256` checksum.

---

## 3. Pre-Release Verification Gates (Linux / CI + Build Host)

Before cutting an installer tag (`local-vX.Y.Z`):
1. Sync `offline` with `staging` (`git merge staging` on `offline`; never reverse).
2. Run migration safety check & upgrade chain:
   ```bash
   python local_edition/tools/check_migration_safety.py
   PG_BIN_DIR=/usr/lib/postgresql/14/bin python local_edition/tools/test_upgrade_chain.py
   python local_edition/tools/check_local_deps.py
   ```
3. Build Local Edition installer on Windows:
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File local_edition\scripts\build_package.ps1 `
     -Version 1.0.0 -VendorDir C:\dentix-vendor -OutDir C:\dentix-releases
   ```
   Outputs:
   - `C:\dentix-releases\DENTIX-Local-Setup-1.0.0.exe`
   - `C:\dentix-releases\DENTIX-Local-Setup-1.0.0.exe.sha256`
4. Always distribute the `.exe.sha256` file alongside `.exe` so the installer self-verifies integrity against USB or WhatsApp file corruption.
