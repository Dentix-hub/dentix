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
