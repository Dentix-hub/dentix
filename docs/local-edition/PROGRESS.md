# DENTIX Local Edition v1 — Implementation Progress Log

- **Worktree:** `/home/ubuntu/DENTIX-offline`
- **Branch:** `offline`
- **Starting `origin/staging` commit:** `3f83e66893bb526a1c168bb8dbf0cb9f4d9b4a52` (`feat(marketing): elevate bilingual landing pages, a11y contrast, and dark studio inspector (#394)`)
- **Eslam working folder (read-only checked):** `/home/ubuntu/dentix-ai-assistant-a04`, branch `feat/ai-assistant-a04-privacy-accounting`, status `?? docs/audits/`.

## Workflow Trigger Audit (Phase 0)

| Workflow | `on:` triggers | Can deploy from `offline`? |
|---|---|---|
| `.github/workflows/ci.yml` | `push: [ main, staging, offline ]`, `pull_request: [ main, staging, offline ]` | No (CI only) |
| `.github/workflows/cd.yml` | `workflow_run` (`branches: [main, staging]`), `workflow_dispatch`; `deploy-staging` checks `head_branch == 'staging'`, `production-change-gate` checks `head_branch == 'main'` | **No** |
| `.github/workflows/branch-governance.yml` | `pull_request: [main, staging]`, `push: [main, staging]`, `workflow_dispatch` | **No** |
| `.github/workflows/history-secret-scan.yml` | `pull_request: [main, staging]`, `workflow_dispatch` | **No** |
| `.github/workflows/mobile.yml` | `pull_request: [ main, staging ]` | **No** |

---

## Slice L1 — Offline hygiene, Prefect code removal, LAN-over-HTTP readiness

- **Files changed:**
  - `.github/workflows/ci.yml` (`push.branches` / `pull_request.branches` include `offline`)
  - `.gitignore` (allow `!frontend/public/fonts/`, `!backend/local/`, `!frontend/src/local/`)
  - `docs/local-edition/BRANCH_RULES.md`, `docs/local-edition/PROGRESS.md`
  - `backend/core/config.py` (`is_cookie_secure`, `is_hsts_enabled`, `is_geoip_enabled`)
  - `backend/routers/auth/login.py` (cookie calls use `is_cookie_secure()`)
  - `backend/routers/clinic_google.py` (`L51` cookie uses `is_cookie_secure()`; `L37` https check unchanged)
  - `backend/middleware/security_headers.py` (HSTS gated by `is_hsts_enabled()`)
  - `backend/services/file_service.py` (`get_upload_root()` honoring `UPLOAD_DIR`)
  - `backend/main.py` (uses `get_upload_root()`, safe guarded `logos`/`assets` static subdirs)
  - `backend/services/geoip_service.py` (short-circuits offline when `GEOIP_ENABLED=false`)
  - `backend/workers/event_processor.py`, `backend/workers/subscription_checker.py`, `backend/tasks/email_flows.py`, `backend/tests/test_email_flows_honesty.py`, deleted `backend/workers/prefect_worker.py`
  - `backend/tests/test_local_l1_hygiene.py`
  - `frontend/public/fonts/cairo-arabic.woff2`, `frontend/public/fonts/cairo-latin.woff2`
  - `frontend/src/index.css`, `frontend/index.html`
  - `frontend/src/local/edition.js`, `frontend/src/local/pwaRegisterNoop.js`
  - `frontend/vite.config.js`, `frontend/scripts/build.mjs`, `frontend/src/App.jsx`, `frontend/src/pages/Settings.jsx`, `frontend/src/pwa/usePwaInstall.js`
  - `frontend/src/api/apiOrigin.js`, `frontend/src/api/apiClient.js`, `frontend/src/api/apiOrigin.test.js`
- **Phase 0 / Code Evidence:**
  - `backend/routers/auth/login.py:69,113-144,552-583` (`is_cookie_secure()`); `backend/routers/clinic_google.py:51`.
  - `backend/middleware/security_headers.py:46` (`font-src 'self' data: https:;`), `frontend/vercel.json` (`font-src 'self' https://fonts.gstatic.com;`).
  - `backend/workers/event_processor.py:98-105` (`while True` loop catches `CancelledError` and `Exception`); `backend/workers/subscription_checker.py:124-137` (`while True` loop catches `CancelledError` and `Exception`).
  - `backend/tasks/email_flows.py:4-33` keeps logger `"prefect.email_tasks"` and exact `{"status": "sent"}` / `{"status": "failed", "reason": "smtp_unavailable"}` returns.
- **Tests + Results:**
  - `ENVIRONMENT=test PYTHONPATH=. .venv/bin/pytest --no-cov backend/tests/test_local_l1_hygiene.py backend/tests/test_email_flows_honesty.py backend/tests/test_security_headers.py -v` -> **11 passed** (exit 0).
  - `cd frontend && npx vitest run src/api/apiOrigin.test.js src/components/InstallPrompt.test.jsx src/pwa/PwaInstallManager.test.jsx src/features/settings/SettingsTabs/PwaDiagnostics.test.jsx` -> **4 files, 21 passed** (exit 0).
  - `cd frontend && npm run build` -> PASSED (`verify-marketing-artifacts.mjs` passed, `dist/sw.js` generated).
  - `cd frontend && VITE_DENTIX_EDITION=local npm run build -- --outDir dist-local` -> PASSED (`verifyLocalBuild` passed: `index.html` present, `sw.js` absent, `ar/` absent, self-hosted `cairo-*.woff2` present, zero `fonts.googleapis.com`/`fonts.gstatic.com`).
- **UNVERIFIED (Windows VM):** HTTP LAN cookie behavior in real Chrome/Edge on Windows over LAN IP.
- **Open questions:** None.

## Slice L2a — Edition flag, local dependency manifest, startup runner

- **Files changed:**
  - `backend/core/config.py` (`get_edition()`, `is_local_edition()`)
  - `backend/core/env_loader.py` (`load_dentix_env` honoring `DENTIX_ENV_FILE`)
  - `backend/database.py`, `backend/auth.py`, `backend/alembic/env.py`, `backend/scripts/preflight_migrations.py`, `scripts/ops/guarded_backup.py`, `scripts/ops/guarded_restore.py` (wired `load_dentix_env`)
  - `backend/core/cache.py`, `backend/routers/upload.py`, `backend/core/startup.py`, `backend/services/web_push_service.py` (guarded excluded cloud deps under `is_local_edition()`)
  - `backend/main.py` (local lifespan skips `firebase_manager.initialize()` and `subscription_checker`, keeps `poll_outbox`; `FRONTEND_DIST_DIR`; `/` serves SPA without `/ar` redirect when `DENTIX_EDITION=local`)
  - `backend/local/__init__.py`, `backend/local/startup.py`, `backend/local/reset_owner_password.py`
  - `local_edition/requirements-local.txt` (89 pinned deps from `uv.lock`, excluding `prefect, chromadb, sentence-transformers, firebase-admin, ddtrace, cloudinary, redis, gunicorn`), `local_edition/tools/check_local_deps.py`
  - `backend/tests/test_local_l2a_startup.py`
- **Phase 0 / Code Evidence:**
  - `backend/scripts/preflight_migrations.py:380-405,2549-2569` (`_database_url()` honors `MIGRATION_DATABASE_URL`, `main()` handles empty-DB bootstrap + RLS + Alembic stamp + `assistant_provider_windows` isolation).
  - `backend/scripts/seed_material_categories.py:72-75` and `backend/scripts/seed_procedure_material_defaults.py:279-282` swallow exceptions and rollback without re-raising -> `backend/local/startup.py` verifies exact post-seed counts (`global_procedures`, `material_categories`, `procedure_material_defaults`, `subscription_plans`) and `super_admin == 0` and raises loudly on mismatch.
  - Real PostgreSQL test created real non-superuser `dentix_app` (`NOBYPASSRLS`) and `dentix_sys` (`BYPASSRLS`) roles; verified `verify_system_database_role()`, `assistant_provider_windows` privilege denial for `dentix_app`, global catalog read access, clinic edit preservation on re-run, and `reset_owner_password` unlock/session revocation.
- **Tests + Results:**
  - `PYTHONPATH=. .venv/bin/python local_edition/tools/check_local_deps.py` -> **OK** (isolated 89-pkg venv, 0 excluded deps, `backend.main`, `backend.local.startup`, `backend.local.reset_owner_password` imported cleanly).
  - `ENVIRONMENT=test PYTHONPATH=. .venv/bin/pytest --no-cov backend/tests/test_local_l2a_startup.py backend/tests/test_marketing_static_routes.py backend/tests/test_safe_config_modes.py -v` -> **49 passed** (exit 0).
- **UNVERIFIED (Windows VM):** `ctypes.windll.shell32.IsUserAnAdmin()` branch on Windows.
- **Open questions:** None.

## Slice L2b — Cloud feature gating

- **Files changed:**
  - `backend/core/config.py` (`get_edition_capabilities()`, `get_subscription_enforcement_mode()` returns `"off"` in local mode)
  - `backend/main.py` (cloud-only routers not mounted in local mode; `edition` + `capabilities` exposed via `/api/v1/global-settings` and `/api/auth/session`; clinic `admin_doctors` preserved)
  - `backend/routers/auth/__init__.py` (unmounts `register` in local mode)
  - `backend/routers/auth/login.py` (exposes `edition` + `capabilities` via `/api/v1/auth/session`)
  - `backend/routers/auth/register.py`, `backend/routers/settings.py` (defense-in-depth 404 guards when local)
  - `backend/tests/test_local_l2b_gating.py`
  - `frontend/src/store/edition.store.js`, `frontend/src/App.jsx`, `frontend/src/api/ocr.js`, `frontend/src/pages/Login.jsx`, `frontend/src/layouts/Layout.jsx`, `frontend/src/pages/Settings.jsx`, `frontend/src/features/settings/SettingsTabs/BackupSettings.jsx`
  - `frontend/src/local/editionGating.test.jsx`
- **Phase 0 / Code Evidence:**
  - `backend/main.py:514-605` (cloud routers unmounted in `if not is_local_edition():` block; `admin_doctors` kept mounted); `backend/routers/auth/__init__.py:13` (`register` unmounted in local mode).
  - `frontend/src/features/patients/PatientTable.jsx:9-19` (`wa.me` links preserved intact).
- **Tests + Results:**
  - `ENVIRONMENT=test PYTHONPATH=. .venv/bin/pytest --no-cov backend/tests/test_local_l2b_gating.py backend/tests/test_rbac.py backend/tests/test_route_uniqueness.py -v` -> **22 passed** (exit 0).
  - `cd frontend && npx vitest run src/local/editionGating.test.jsx src/tests/layoutAIAssistantVisibility.test.jsx` -> **2 files, 8 passed** (exit 0).
- **UNVERIFIED (Windows VM):** End-to-end browser verification of gated UI controls.
- **Open questions:** None.

## Slice L3a — Offline licensing (Ed25519)

- **Files changed:**
  - Deleted `backend/core/license.py` (confirmed zero imports across `backend/`)
  - `.gitignore` (added private signing key guards `*.dlic.key`, `*signing_private*`, `local_edition/**/*.pem`, `local_edition/**/*.key`)
  - `backend/local/state.py` (`system_settings` async/sync helpers for `local.*` keys, `is_public=False`)
  - `backend/local/qr.py` (offline SVG data-URI QR generator using bundled `qrcode`)
  - `backend/local/licensing/{__init__.py,keys.py,hardware.py,request_code.py,verifier.py,policy.py}`
  - `backend/local/routers/{__init__.py,license.py}` (mounted at `/api/v1/local/license` ONLY when `is_local_edition()`)
  - `local_edition/tools/sign_license.py` (`gen-keypair` and `sign`)
  - `backend/services/commercial_decision.py`, `backend/services/entitlement_service.py`, `backend/services/account_admission_service.py`, `backend/routers/auth/dependencies.py`, `backend/main.py` (local-only policy wiring)
  - `backend/tests/test_local_l3a_licensing.py`
  - `frontend/src/local/ActivatePage.jsx`, `frontend/src/local/LocalStatusBanners.jsx`, `frontend/src/layouts/Layout.jsx`, `frontend/src/App.jsx`
- **Request Code Format (documented):**
  - 37 raw bytes = `version(1B=0x01) + installation_id(16B) + hw0(6B) + hw1(6B) + hw2(6B) + crc16_ccitt(2B)`, Base32 uppercase unpadded (60 chars), formatted as `DNTX1-` + 12 5-char groups (77 chars total).
- **Phase 0 / Code Evidence:**
  - `backend/services/commercial_decision.py:153-161` delegates to `LocalLicensePolicy.evaluate_capability` ONLY when `is_local_edition() and override_mode is None`.
  - `backend/services/entitlement_service.py:132-162` applies local license posture ONLY when `is_local_edition() and override_mode is None`.
  - `backend/routers/auth/dependencies.py:371-376` exempts `/api/v1/local/` from read-only write locks so `/activate`, backups, and support bundle remain accessible in read-only states.
- **Tests + Results:**
  - `ENVIRONMENT=test PYTHONPATH=. .venv/bin/pytest --no-cov backend/tests/test_local_l3a_licensing.py backend/tests/test_commercial_decision_pr02.py backend/tests/test_entitlement_service.py -v` -> **22 passed** (exit 0).
- **UNVERIFIED (Windows VM):** `WindowsHardwareFingerprintProvider` (`winreg` `MachineGuid` + PowerShell `Get-CimInstance Win32_ComputerSystemProduct` / `Win32_DiskDrive`), real Windows clock rollback & hardware swap.
- **Open questions:** Before cutting `local-v1.0.0`, Eslam must run `python local_edition/tools/sign_license.py gen-keypair` on his secure offline machine and replace `EMBEDDED_PUBLIC_KEY_B64` in `backend/local/licensing/keys.py` with his production public key.

## Slice L3b — First-run setup wizard

- **Files changed:**
  - `backend/local/state.py` (fixed `models.SystemSetting` instantiation — column set has `key`, `value`, `description`, `updated_at`, no `is_public`)
  - `backend/local/routers/setup.py` (`/api/v1/local/setup/{status,clinic,activation-info,activate,recovery-sheet,confirm-recovery,backup-destination,complete}`)
  - `backend/main.py` (exempted `/api/v1/local/setup/clinic` from CSRF ONLY when `is_local_edition()`, mounted `local_setup_router.router` under `API_V1_STR` ONLY when `is_local_edition()`)
  - `backend/tests/test_local_l3b_setup.py`
  - `frontend/src/local/SetupWizardPage.jsx`, `frontend/src/local/SetupWizardPage.test.jsx`
  - `frontend/src/App.jsx` (local-gated `/setup` route in both unauthenticated and authenticated trees; incomplete setup redirects to `/setup`)
- **Phase 0 / Code Evidence:**
  - `backend/local/routers/setup.py:55-68` (`_require_setup_owner` enforces `current_user.role == "admin"` + `local.setup_completed != 'true'`), `setup.py:130-235` (creates `Tenant` + `role="admin"` owner with 0 `super_admin` + `crud.seed_tenant_default_procedures` + `AuthService.create_session` + `_set_auth_cookies` + `_set_csrf_cookie`).
  - `backend/models/system.py:132-142` (`SystemSetting` schema verification fixed `state.py`).
- **Tests + Results:**
  - `ENVIRONMENT=test PYTHONPATH=. .venv/bin/pytest --no-cov backend/tests/test_local_l3b_setup.py backend/tests/test_local_l3a_licensing.py -v` -> **9 passed** (exit 0).
  - `cd frontend && npx vitest run src/local/SetupWizardPage.test.jsx src/local/editionGating.test.jsx` -> **2 files, 5 passed** (exit 0).
- **UNVERIFIED (Windows VM):** End-to-end browser walkthrough on Windows 10/11 + Recovery Sheet physical print / Save-to-PDF.
- **Open questions:** None.

## Slice L4 — Backups, staged restore, retention, support bundle

- **Files changed:**
  - `backend/local/backup.py` (AES-256-GCM `.dbak` bundle containing `pg_dump --format=custom`, `uploads.tar.gz`, `secrets.json`, `manifest.json`; `resolve_pg_bin` honoring `PG_BIN_DIR`; `pg_restore --list` verification; 14 daily + 4 weekly retention; secondary off-disk copy + >7-day overdue tracking; Alembic schema compatibility check allowing exact/older & refusing newer; staged restore in `rollback/pending_restore.json` applied atomically in `backend.local.startup` with pre-restore safety dump & `ENCRYPTION_KEY` sync)
  - `backend/local/restore_cli.py`, `backend/local/support_bundle.py` (diagnostics + scrubbed 7-day logs ZIP redacting env secrets & PHI)
  - `backend/local/routers/backup.py` (`/api/v1/local/backups/*`, `GET /api/v1/local/support/bundle`)
  - `backend/local/startup.py` (`_run_pending_restore_hook` invokes `apply_pending_restore_if_present()`)
  - `backend/core/config.py` (`is_backup_scheduler_enabled()` defaults `True` when `DENTIX_EDITION=local`, stays `False` in SaaS)
  - `backend/services/backup_scheduler_service.py` (uses `create_local_backup` and `local.backup_schedule_time` when local; SaaS path unchanged)
  - `backend/main.py` (mounts `local_backup_router.router` ONLY when `is_local_edition()`)
  - `backend/tests/test_local_l4_backup_restore.py`
  - `frontend/src/local/LocalBackupSettings.jsx`, `frontend/src/features/settings/SettingsTabs/BackupSettings.jsx`, `frontend/src/local/LocalStatusBanners.jsx`
- **Phase 0 / Code Evidence:**
  - `backend/core/config.py:83-88`, `backend/services/backup_scheduler_service.py:97-115,137-156`, `backend/local/startup.py:119-123`.
  - Real PostgreSQL test verified `pg_dump`/`pg_restore --list`, corrupt & wrong-key rejection, Recovery Sheet key override, newer-schema Arabic refusal, older-schema restore + `backend.local.startup` migration upgrade, interrupted-restore safety dump retention, 14d+4w retention, off-disk secondary copy + >7d warning, and support bundle secret/PHI scrubbing.
- **Tests + Results:**
  - `PG_BIN_DIR=/usr/lib/postgresql/14/bin ENVIRONMENT=test PYTHONPATH=. .venv/bin/pytest --no-cov backend/tests/test_local_l4_backup_restore.py backend/tests/test_backup_scheduler.py backend/tests/test_guarded_backup_tooling.py -v` -> **22 passed** (exit 0).
- **UNVERIFIED (Windows VM):** Windows service restart timing around staged restore + USB flash drive unplug/reconnect behavior under Windows.
- **Open questions:** None.

## Slice L5 — "Connect Other Devices" page

- **Files changed:**
  - `backend/local/network.py` (`psutil.net_if_addrs()` LAN IPv4 discovery excluding loopback/link-local/unspecified/multicast/reserved, prioritizing physical/RFC1918 LAN IPs, offline `data:image/svg+xml` QRs, `local.last_lan_ip` tracking & `acknowledge_lan_ip_change`)
  - `backend/local/routers/network.py` (`/api/v1/local/network/devices` & `/api/v1/local/network/acknowledge-ip`)
  - `backend/main.py` (mounts `local_network_router.router` ONLY when `is_local_edition()`)
  - `backend/tests/test_local_l5_network.py`
  - `frontend/src/local/ConnectDevicesPage.jsx`, `frontend/src/local/ConnectDevicesPage.test.jsx`
  - `frontend/src/pages/Settings.jsx` (added `devices` / `ربط الأجهزة` tab when `isLocalEdition()`)
  - `frontend/src/local/LocalStatusBanners.jsx` (added IP-change banner linking to `/settings?tab=devices`)
  - `frontend/src/local/SetupWizardPage.jsx` (added compact Connect Devices widget on completion view)
- **Phase 0 / Code Evidence:**
  - `backend/local/network.py:29-145` filters IPv4 interfaces with `ipaddress.IPv4Address`, generates offline SVG QR via `backend/local/qr.py`, persists `local.last_lan_ip` via `backend/local/state.py`.
  - `frontend/src/local/ConnectDevicesPage.jsx:5-26,75-185` displays live URLs, copy button, offline QR `<img>`, IP-change banner, and Arabic clinic LAN setup checklist (Ethernet, sleep off, router DHCP reservation, Private TCP 8080 firewall).
- **Tests + Results:**
  - `ENVIRONMENT=test PYTHONPATH=. .venv/bin/pytest --no-cov backend/tests/test_local_l5_network.py -v` -> **3 passed** (exit 0).
  - `cd frontend && npx vitest run src/local/ConnectDevicesPage.test.jsx src/local/SetupWizardPage.test.jsx` -> **2 files, 3 passed** (exit 0).
- **UNVERIFIED (Windows VM):** 2nd PC / tablet browser login over plain HTTP on real clinic LAN router, Windows Firewall Private profile enforcement.
- **Open questions:** None.

## Slice L6 — Windows installer, WinSW services, update/rollback flow, upgrade safety tools, docs

- **Files changed:**
  - `backend/local/pg_tools.py`, `backend/local/backup.py` (extracted zero-DB-dependency `resolve_pg_bin` honoring `PG_BIN_DIR`)
  - `local_edition/__init__.py`, `local_edition/scripts/{__init__.py,provision_env.py,init_postgres.py,stage_app.py,update_manager.py,fresh_install.ps1,upgrade_install.ps1,build_package.ps1}`
  - `local_edition/scripts/wrappers/{run_dentix_app.cmd,open_dentix.cmd,restart_dentix.cmd,reset_owner_password.cmd,export_support_logs.cmd,restore_backup.cmd,rollback_last_update.cmd}` (every wrapper sets `DENTIX_ENV_FILE=C:\ProgramData\DENTIX\config\.env` and `PG_BIN_DIR`)
  - `local_edition/services/{DentixPostgres.xml,DentixApp.xml}`
  - `local_edition/installer/dentix_local.iss` (immutable `{autopf}\DENTIX` vs persistent `C:\ProgramData\DENTIX`, zero `[UninstallDelete]` on clinic data, optional `.sha256` sidecar self-check, sleep/hibernate warning, UAC Reset Owner Password shortcut)
  - `local_edition/tools/{create_golden_dump.py,test_upgrade_chain.py,check_migration_safety.py}`
  - `local_edition/golden_dumps/{v1.0.0.dump,v1.0.0.meta.json}` (SYNTHETIC clinic dataset only, rev `7f8a9b0c1d2e`)
  - `local_edition/README.md`, `docs/local-edition/INSTALL_GUIDE_AR.md`, `docs/local-edition/SUPPORT_RUNBOOK.md`, `docs/local-edition/WINDOWS_VM_CHECKLIST.md`
  - `backend/tests/test_local_l6_installer_and_updates.py`
- **Phase 0 / Code Evidence:**
  - `backend/services/tenant_archive.py:52-54` (`TENANT_BACKUP_ENCRYPTION_KEY`, `TENANT_BACKUP_KEY_ID`, `DENTIX_INSTALLATION_ID`); `backend/utils/patient_search_normalization.py:108-109` (`PATIENT_SEARCH_HMAC_KEY` falls back to `ENCRYPTION_KEY`); `backend/scripts/preflight_migrations.py:811-850,1716-1756,2131-2170` (`dentix_app` grants & `assistant_provider_windows` FORCE RLS + REVOKE ALL).
  - `local_edition/scripts/update_manager.py`: checks `updates_until`, enforces `free >= 3 * (pgdata + uploads)`, takes verified `pg_dump` before swapping (`pg_restore --list`), copies previous `app` to `rollback/`, atomically swaps `app.new -> app`, recovers interrupted `app.old`/`app.new`, asserts byte-identical `.env`, provides manual `rollback_last_update` with explicit post-clinic-work restriction in `SUPPORT_RUNBOOK.md`.
- **Tests + Results:**
  - `PG_BIN_DIR=/usr/lib/postgresql/14/bin ENVIRONMENT=test PYTHONPATH=. .venv/bin/pytest --no-cov backend/tests/test_local_l6_installer_and_updates.py -v` -> **7 passed** (exit 0).
  - `PG_BIN_DIR=/usr/lib/postgresql/14/bin PYTHONPATH=. .venv/bin/python local_edition/tools/test_upgrade_chain.py` -> **PASS** (`v1.0.0.dump`, `rev=7f8a9b0c1d2e`, `health=ok`).
  - `PYTHONPATH=. .venv/bin/python local_edition/tools/check_migration_safety.py --since 7f8a9b0c1d2e` -> **0 findings** (full-lineage historical report: 4 findings in pre-v1.0.0 migrations, exit 0).
  - `PYTHONPATH=. .venv/bin/python local_edition/tools/check_local_deps.py` -> **OK**.
- **UNVERIFIED (Windows VM):** All 13 items documented in `docs/local-edition/WINDOWS_VM_CHECKLIST.md`.
- **Open questions:** Production Ed25519 key generation & embedding `EMBEDDED_PUBLIC_KEY_B64` before `local-v1.0.0`.

---

## FINAL GATE Verification

- **Post-L6 Regression & Lint Fixes:**
  - `backend/routers/auth/dependencies.py:10,372-377,457-462` — gated `/api/v1/local/` exemption and custom `entitlements.reason` by `is_local_edition()`, restoring SaaS's exact Arabic expired-subscription detail (`"انتهت صلاحية الاشتراك. يرجى التجديد للتمكن من الإضافة أو التعديل."`).
  - `backend/workers/event_processor.py:52,93` and `backend/workers/subscription_checker.py:111,122` — restored `.fn = <func>` attribute aliases on Prefect-stripped functions (`process_pending_events`, `event_processor_flow`, `check_expired_subscriptions`, `subscription_checker_flow`) with zero Prefect imports and zero edits to SaaS tests.
  - `backend/tests/test_local_l2a_startup.py:113` — removed extraneous `f` prefix flagged by Ruff.
- **Verification Results (all executed on `/home/ubuntu/DENTIX-offline` after final code edits):**
  - **Ruff (`ruff check --config ruff.toml backend`):** `All checks passed!` (exit 0).
  - **Targeted Local + Regression Suites (14 files):** `90 passed, 0 failed` (exit 0 in 150.87s).
  - **Full Backend (`PG_BIN_DIR=/usr/lib/postgresql/14/bin ENVIRONMENT=test PYTHONPATH=. .venv/bin/pytest --no-cov backend/tests/ --maxfail=0 --tb=short -q`):** **`2,264 passed, 342 skipped, 1 failed`** (exit 1 in 670.89s). Sole failure across all 2,607 tests: `backend/tests/test_ci_workflow_contracts.py::test_ci_protected_push_trigger_remains_as_lightweight_cd_handoff` (`AssertionError: assert {'main', 'offline', 'staging'} == {'main', 'staging'}`).
  - **Real PostgreSQL CI Gate (`backend/ci_tests/`, scratch PG 14 DB + non-superuser `dentix_fg_app`/`dentix_fgr_app` `NOBYPASSRLS` and `dentix_fg_sys`/`dentix_fgr_sys` `BYPASSRLS`):**
    - `preflight_migrations`, `check_migration_drift`, and `verify_system_database_role()` -> PASSED.
    - `test_finance_postgres_smoke.py`: **2 passed**; 22 remaining CI suites: **83 passed**; `test_rls_concurrency_postgres.py`: **2 passed** -> Total **87 passed, 0 failed** across all 24 CI suites (exit 0).
  - **Full Frontend (`npm test -- --run && npm run lint && npm run build && VITE_DENTIX_EDITION=local npm run build -- --outDir dist-local`):**
    - Vitest: **206 files passed (206), 1,429 tests passed (1,429)**.
    - ESLint (`npm run lint`): passed (exit 0).
    - SaaS build (`npm run build`): passed (`PWA v1.3.0`, `[verify-marketing] All marketing artifact checks PASSED successfully`).
    - Local build (`VITE_DENTIX_EDITION=local`): `[local-build] Local edition build verified cleanly` (exit 0; build outputs cleaned afterward).
  - **Upgrade & Local Deps Tools:**
    - `check_local_deps.py`: `OK: local deps verified cleanly without excluded cloud packages.` (exit 0).
    - `test_upgrade_chain.py`: `[UPGRADE-CHAIN PASS] v1.0.0.dump: rev=7f8a9b0c1d2e ... health=ok` (exit 0).
    - `check_migration_safety.py --since 7f8a9b0c1d2e`: `Migration safety scan: 0 unannotated findings.` (exit 0).
  - **Safety & Boundary Checks:**
    - Zero diff vs `origin/staging` on forbidden files (`pyproject.toml`, `uv.lock`, `Dockerfile`, `frontend/vercel.json`, `cd.yml`, `branch-governance.yml`, `history-secret-scan.yml`, `mobile.yml`, `backend/alembic/versions/`).
    - `/home/ubuntu/dentix-ai-assistant-a04` untouched (`?? docs/audits/`).
- **CI Contract & LFS Final Resolution (after Eslam's approval):**
  - **Resolved via Option A:** updated `backend/tests/test_ci_workflow_contracts.py:130` on `offline` to assert `{"main", "staging", "offline"}` so CI runs on `offline` pushes while `.github/workflows/cd.yml` remains untouched/deploy-safe.
  - Added `frontend/public/fonts/*.woff2 -filter -diff -merge -text` to `.gitattributes` so offline fonts stay real non-LFS binaries matching `marketing/fonts/*.woff2`.
  - **Re-verified:** `ENVIRONMENT=test PYTHONPATH=. .venv/bin/pytest --no-cov -v backend/tests/test_ci_workflow_contracts.py` -> **37 passed** (exit 0); `.venv/bin/ruff check --config ruff.toml backend` -> `All checks passed!` (exit 0).
  - Updated `frontend/e2e/ui-regression.spec.ts-snapshots/patients-ar-light-visual-mobile-linux.png` (plus `.gitattributes` non-LFS exemption) with the verified `412x839` screenshot from CI Run `47662365995` (`ubuntu-24.04` / Chromium `v1217`) for self-hosted Cairo on mobile (`maxDiffPixelRatio: 0.01` kept strict/untouched).

