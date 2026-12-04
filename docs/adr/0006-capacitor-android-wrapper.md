# ADR 0006 — Capacitor wrapper for the Dentix Android app (vs. continuing Flutter)

Status: ACCEPTED  
Date: 2026-12-03

## Evidence

- `frontend/capacitor.config.json`, `frontend/android/` (`app.dentix.web`)
- `frontend/src/api/capacitorAuth.js` (Bearer auth + `@capacitor/preferences` session)
- `frontend/src/pwa/offline/` (IndexedDB mirror, outbox, sync engine)
- PR #391 (`capacitor-android` → `staging`): Capacitor trial + review fixes
- `frontend/src/pwa/offline/sessionScope.js`, `frontend/src/pwa/connectivity/`

## Context

The Flutter mobile app (v1.9.0) was reviewed page-by-page against the web program on 2026-12-02: of 205 web features, 70 complete, 71 partial, 58 missing — no visual odontogram, no real calendar, 2 of 7 appointment statuses, no payment history/receipts, lab orders without financial figures, dead push notifications, wrong home-screen numbers. Reaching full parity in Flutter meant re-implementing the whole program a second time, feature by feature, with a second set of bugs (silent save failures were already found in the Flutter build).

The web program itself is already a responsive PWA. Wrapping it in a Capacitor native shell puts the real program — every page, every feature, the same code — on Android with no re-implementation. The trial APK (6.9 MB) was tested by Eslam on his phone: login works, pages are mobile-friendly, actions save.

## Decision

Ship the Android app as a Capacitor wrapper around the existing React web app (`app.dentix.web`), not as a continued Flutter re-implementation:

- The wrapper adds only native-shell concerns: Bearer-token auth (cookies do not work across the `https://localhost` origin), session persistence via `@capacitor/preferences`, a Dentix launcher icon, an offline-first layer (IndexedDB mirror + durable outbox + sync engine), and connectivity gating — all of it gated on `isCapacitorNative()` so the plain web build is untouched.
- The Flutter app is not deleted; it stays as-is. If the Capacitor route ever fails a requirement the wrapper cannot meet, the Flutter code remains the fallback.
- The wrapper must never fork program behaviour: no feature may be re-implemented inside the wrapper that already exists in the web app.

## Consequences

- Feature parity is inherited, not built: any web feature ships on Android as soon as it ships on the web.
- Offline is the wrapper's own responsibility: queued writes replay with `Idempotency-Key`, conflicts go to NEEDS-REVIEW, and offline data is scoped by (tenant_id, user_id) and wiped on logout/identity change (PR #391 C1/H4 fixes). Honest limit (verified 2026-12-03): the backend honours `Idempotency-Key` ONLY on `POST /api/v1/payments` (`@idempotent(expire=120)` — 120 seconds), so expenses, salaries, laboratory payments, inventory receive/consume and clinical-charge invoicing are never queued offline at all (they would double-apply if a 2xx were lost). Follow-up slice: extend backend `@idempotent` to those routes (with a longer expiry) so they can be queued safely.
- Security tradeoffs are explicit and pre-production: tokens live in `@capacitor/preferences` (readable by any WebView script) until the Keystore-backed move recorded in `capacitorAuth.js`; `android:allowBackup="false"` closes the backup-extraction hole meanwhile.
- Known limitation (PR #391 M2, documented not fixed): reopening the app offline still kicks the user to login — there is no offline session snapshot yet; a snapshot must be tenant/user-scoped with a limited lifetime before it is safe to add.
- This ADR is ACCEPTED for the trial/staging track. Promotion to main still requires the HIGH_RISK review gate in `AGENTS.md` (auth, tenant isolation, finance replay) and Eslam's staging test.

## Non-goals

This ADR does not claim the wrapper is a store release: no keystore token storage, no Firebase push, no production base-URL change, and the 27 generated binary assets (launcher icons, splash PNGs, `gradle-wrapper.jar`) are not yet in the PR branch.
