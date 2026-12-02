# Offline-first layer — Dentix Capacitor app

Capacitor-only. Every behaviour here is gated on `isCapacitorNative()`
(`Capacitor.isNativePlatform()`); the plain web build is untouched.

## Files

| File | What it does |
|---|---|
| `offlineDb.js` | Raw IndexedDB store (`dentix-offline`, v2: `outbox` + `readCache` + 18 mirror stores + `mirrorMeta`) with a memory fallback. Append-only outbox. |
| `mirror.js` | Local data mirror: collection registry, write-through (`mirrorGetResponse`), offline reads + patient search + client-side list filters. |
| `CachedDataNote.jsx` | Shared amber "data may be old" note for any screen served from the mirror/read cache. |
| `queueable.js` | Queueability rules, body serialisation, Arabic labels, the 202 queued-response contract, offline events, temp ids, collapse/dependency rules, pending-mirror helpers. |
| `syncEngine.js` | FIFO flush through the normal axios instance. Drop-only-on-2xx. Dependency gate + mirror confirmation on confirm. Conflict capture on 409/422 (NEEDS-REVIEW + server version). |
| `syncCoordinator.js` | Phase C: the single owner of a full sync cycle — flush, then pull, then invalidate. One state machine, one in-flight cycle, backoff retry, auth-blocked resume. |
| `conflictReview.js` | Phase C: conflict classification (clinical/financial/other) + the three user resolutions (retry / keep server version / discard local change). |
| `readCache.js` | Cached GETs: exactly the three daily lists, 24 h TTL. |
| `offlineStatus.js` | Tiny event-based sync-status store for the UI. Phase C: state machine (idle/syncing/failed/up-to-date), flush progress, per-collection pull status, persisted last-sync timestamp. |
| `useOfflineSync.js` | `initOfflineSync({ api })` wiring (recovery + boot flush, backoff retry) and `useOfflineSyncStatus()` hook. Phase C: full-cycle triggers incl. token-refresh resume. |
| `PendingSyncBadge.jsx` | Badge + panel listing queued items, retry, per-item discard. Phase C: NEEDS-REVIEW section with both versions + the three resolutions, sync progress, last-sync time, pull status. |
| `index.js` | Barrel. apiClient must NOT import this (see below). |

## Local data mirror (Phase A)

The read cache only holds three whole-response lists. The mirror
(`mirror.js`, stores in `offlineDb.js` v2) holds the RECORDS: patients
(with a name/phone/file-number search index), appointments,
next-visit requests, treatments, tooth status, clinical workspace,
work items, care sessions, clinical plans, prescriptions, payments,
expenses, materials, stock (keyed by material_id), categories,
warehouses, lab orders, laboratories. Storage: raw IndexedDB, zero new
dependencies — Dexie/idb were evaluated and rejected (the mirror needs
only keyPath stores, a few indexes and getAll/put, all already wrapped
in offlineDb.js); no native SQLite plugin (IndexedDB persists in the
WebView's data directory, which is all the mirror needs).

- **Write-through:** the apiClient response interceptor mirrors every
  successful GET for a mirrored collection (same fire-and-forget block
  as the read cache). Server-wins; list responses upsert, never delete.
- **Seeding:** `warmReadCache.js` fetches all global collections once
  after sign-in/recovery (throttled 5 min) and walks the whole patient
  directory; per-patient clinical data is warmed only for patients
  with an appointment in the next 7 days (cap 25) — warming every
  patient would be N x 9 requests. Any other patient is mirrored on
  first online open of their detail page.
- **Offline reads:** the api modules fall back to the mirror on
  network error (Capacitor only); payments/expenses/lab orders apply
  the server's filters client-side (search, dates, ids, status,
  skip/limit). Reads return null when never seeded or stale (24 h TTL),
  so the caller surfaces the original error instead of ancient data.
- **Stale label:** every served mirror read carries `_offlineCached` /
  `_cachedAt`; `CachedDataNote` renders the amber note on Appointments,
  Dashboard, Patients, Payments, Expenses, Inventory, lab orders and
  patient detail screens.
- **Coexistence:** the mirror lives alongside `outbox` + `readCache`
  (DB v2 upgrade creates only new stores; v1 data is untouched, no
  migration). The outbox/sync engine are unchanged.

## Conflict rule

- **Reads: server-wins.** A fresh server response overwrites the read
  cache; after a flush confirms writes, active React Query queries are
  invalidated so the server render replaces cached data.
- **Queued mutations: last-write-wins in FIFO order.** Each queued
  mutation is replayed to the server exactly as recorded. A 409/422
  rejection marks the item FAILED and the engine continues — the client
  NEVER auto-overwrites server data and NEVER silently drops the change;
  the user resolves it from the pending-sync panel.
- **NEEDS-REVIEW (Phase C):** a 409/422 also flags the item
  `needsReview` and captures the CURRENT server version of the record
  (best-effort GET of the same URL; POST creates have no single record
  to fetch, so their server version stays empty). The pending-sync
  panel shows BOTH versions — the queued local version and the server
  version — and the user decides: retry the change against current
  server state, keep the server version (local change discarded, server
  version written into the mirror), or discard the local change
  (mirror reverts to its pre-write snapshot). This is absolute for
  clinical and financial records (tooth status, care sessions,
  clinical findings/procedures/plans, prescriptions, treatments,
  payments, expenses, salaries): they are NEVER auto-merged by code.
  Other kinds follow the same flagging path — one rule everywhere.

## Phase C — the sync engine (flush-then-pull cycle)

`syncCoordinator.js` owns the one full cycle; `useOfflineSync.js`
only wires its triggers. A cycle is:

1. **FLUSH** — `flushOutbox()` replays the outbox FIFO (unchanged
   semantics: drop-only-on-2xx; 401 stops without losing the queue;
   409/422 FAILED and continue; 5xx/network FAILED and stop; backoff
   5s×2ⁿ capped at 5 min). The flush reports per-item progress
   ("3 of 12 pending") and owns no state transitions
   (`reportState: false`) — the coordinator drives the machine.
2. **PULL** — only when the flush did not stop: `warmReadCache({
   force: true })` re-fetches every mirrored collection (the same
   list the cache warmer uses — one definition, one code path — plus
   the directory walk and the upcoming-patients clinical warm). Each
   success is mirrored by the response interceptor with list-upserts
   only (a partial page never deletes mirror records the server simply
   did not return) and tombstones respected, so a locally-deleted
   record is never resurrected and a pending record is never
   clobbered. Per-collection status (syncing/done/failed) is reported
   into the status store. The pull is skipped when there is no session
   to pull with (logged-out boot must not spray 401s) or while
   offline; a failed collection does not fail the cycle — the next
   recovery/boot re-pulls.
3. **INVALIDATE** — when the flush confirmed anything or the pull
   fetched anything, active React Query queries are invalidated
   (server-wins for reads).
4. **DONE** — state up-to-date, last-sync timestamp persisted.

**State machine** (`offlineStatus.js`): idle → syncing → done
(up-to-date) | failed. `DONE` ('done') IS the up-to-date state
(`UP_TO_DATE` is an alias for the same value). The snapshot also
carries flush progress, per-collection pull status, the auth-blocked
flag and the last-sync timestamp. Last-sync metadata is persisted in
the offline store's `mirrorMeta` (`sync:meta`) on every transition;
on boot, `restoreSyncStatus()` reads it back — a stored 'syncing'
means the app was killed mid-sync, so it restores as 'idle' and the
boot trigger resumes the cycle.

**Triggers:** verified recovery, boot when ONLINE, manual retry from
the badge, and a successful token refresh after a sync was blocked
by 401 (`dentix:auth-refreshed`, dispatched by apiClient.js after a
Capacitor refresh succeeds; the coordinator resumes only when a cycle
is actually auth-blocked). A second trigger while a cycle is in
flight JOINS the in-flight cycle — never a duplicate flush. A cycle
that stops on 5xx/network schedules ONE backoff retry; recovery and
manual retry cancel it. No background sync while the app is killed
(the Capacitor WebView path used here has no Background Sync API).

**Kill-mid-sync safety:** every step is resumable, none half-applied.
An outbox item is removed ONLY after its replay resolves 2xx, so a
kill leaves un-confirmed items queued for the next boot and a
confirmed item is never replayed. The pull is idempotent list
upserts; killing mid-pull just means the next pull re-fetches.
Tombstones and pending records survive (mirror write-through rules).
Residual duplicate risk, stated honestly: if a replay's 2xx response
is lost — the server committed the write but the app was killed or
the network dropped before the response arrived — the item stays
queued and the next flush replays it, creating a DUPLICATE server
record. The outbox cannot distinguish "never sent" from "sent,
response lost" without server-side idempotency keys, and the backend
does not accept them today. The window is one replay per
kill-during-confirm; a server uniqueness rule will usually turn the
second attempt into a 409 (flagged NEEDS-REVIEW), but that is not
guaranteed.

## Queueing rule

Queue (Capacitor only) when connectivity is OFFLINE or DEGRADED and the
request is a state-changing, non-auth, serialisable write. Never queue:
GETs, any `/api/v1/auth/*` endpoint, FormData containing a File/Blob,
or bodies that cannot be serialised JSON-safe. The Authorization token
is never stored in the queue; it is re-attached at replay from current
storage. Replay sets `_offlineReplay: true` + `_allowOffline: true` so
the offline guard never re-queues a replay.

## Queued-response contract

A queued write resolves (does not reject) with a 202 pseudo-response
whose `data` is `{ _offlineQueued: true, queueId, label, queuedAt,
method, url, tempId, collapsed }`. `tempId` is `offline:<queueId>` for
creates (and null for updates/deletes of server records) — the local
stand-in id until the server confirms the write and issues a real id.
`collapsed: true` means the write was absorbed by an earlier queued
item (e.g. a delete of a still-queued create, or a delete of a temp id
whose create is already gone) and nothing will ever be sent for it.
Callers MUST check `response?.data?._offlineQueued` before showing a
"saved on the server" toast — a queued write is "saved locally,
pending sync", NOT server-confirmed — and MUST use `tempId`, never
`res.data.id`, when chaining a second write off a queued create.
Until screens check the flag, the PendingSyncBadge + the queued toast
are the visible truth.

## Sync failure rules

- 401 → stop the whole flush, do NOT mark the item failed (re-login
  required), nothing dropped. The cycle records `authBlocked` and
  resumes on the next successful token refresh (Phase C).
- 409/422 or other 4xx → mark FAILED (lastError, retryCount+1), continue.
  409/422 additionally flag NEEDS-REVIEW with the captured server
  version for the user to resolve (Phase C).
- 5xx / network error → mark FAILED, STOP the flush (backoff: 5s × 2^n,
  capped at 5 min; one retry timer only).
- 2xx → remove from outbox, replace the pending mirror entry with the
  server record, rewrite any dependents to the real server id, continue.
- A dependent whose prerequisite FAILED or is gone → marked FAILED with
  an Arabic message naming the prerequisite; it is NEVER sent with a
  temp id. A dependent whose prerequisite is still pending is deferred
  (skipped this pass) — FIFO order normally prevents this.

## Phase B — full write queue (temp ids, collapse, dependencies, pending mirror)

- **Coverage:** every create/update/delete the app performs is
  queueable offline, across patients, appointments, treatments,
  prescriptions, billing/payments, expenses, inventory (materials,
  stock receive/consume/adjust, categories, warehouses), labs,
  clinical (tooth status, workspace, work items, care sessions,
  clinical plans), financials (salaries, compensation, invoices),
  settings, users, procedures, price lists, insurance, medications,
  notifications, onboarding, support and workflow templates. Deliberately
  NOT queueable (deny-list in `queueable.js`, rejected with
  `OFFLINE_WRITE_BLOCKED`): auth, file uploads, AI calls, backup
  restore / Google Drive backup, subscription-payment preview,
  purge-deleted-patients, push-notification registration.
- **Temp ids:** a queued create gets `tempId = offline:<queueId>`.
  The queued response carries it; the pending mirror record is keyed
  by it; any later write referencing it is linked via `dependsOn`
  (first temp queue id found in the URL, body or params).
- **Collapse (at enqueue time):** PUT/PATCH of a still-queued create
  merges into the create body (JSON objects only; a non-JSON body
  stays a dependent item). DELETE of a still-queued create collapses
  the create AND all its dependents and reverts their mirror records
  — nothing is ever sent for a record the server never saw. DELETE of
  a temp id whose create is gone is a collapsed no-op. Update(s) then
  delete of a SERVER id are NOT collapsed (the updates may have
  server-side effects). A write referencing a temp id whose create is
  gone is rejected loudly (`OFFLINE_ORPHANED_WRITE`), never queued.
- **Dependencies (at flush time):** a write is never sent while it
  references a temp id. When its prerequisite confirms, dependents
  are rewritten to the real server id (exact string matches in a body
  become numbers when the id parses as an integer; URLs keep strings)
  and then replayed. Bulk creates have no single server id, so their
  dependents fail loudly instead of being rewritten to a wrong id.
- **Pending mirror:** a queued write is applied to the mirror at
  enqueue time, marked `_pending: true` + `_queueId` (+ `_pendingKind`
  `create`/`update`). Creates appear in lists/detail screens
  immediately; updates/deletes/nested edits only touch records
  already in the mirror (no shell records for unseeded data); deletes
  remove the record and write a tombstone (`mirrorMeta`
  `tombstone:<store>:<id>`) so a server refresh cannot resurrect it.
  The pre-write state is snapshotted as `mirrorBefore` on the outbox
  item, so discarding or collapsing a write restores the mirror
  exactly. On confirm, the temp record is replaced by the server
  record (updates keep local values with pending flags stripped when
  the server record is not recognisably the same entity; stock confirm
  only strips flags, since the server returns a movements count, not a
  stock record). Writes with no mirror store queue fine with no local
  view. Nothing in the mirror layer ever throws; the outbox is the
  source of truth.
- **Params:** writes whose payload lives in query params (e.g. salary
  payments) store `params` on the outbox item and replay them verbatim.

## Cached reads (the three whole-response lists + the record mirror)

- `GET /api/v1/patients`, `GET /api/v1/patients/directory` → `patients-list`
- `GET /api/v1/appointments` → `appointments-list`
- `GET /api/v1/stats/dashboard` → `dashboard-stats`

TTL 24 h; entries served offline are always labelled stale in the UI.
The record mirror (`mirror.js`) additionally holds per-record data for
the collections listed under "Local data mirror" above — patient
details, clinical workspace, teeth, prescriptions, payments detail,
inventory and lab orders are served from the mirror when offline.
NOT cached anywhere: invoices/receipt printing, attachments/files,
search results beyond the patient directory, admin data, AI calls.

## Offline-capable flows (main daily flows)

- Appointments: create, update, status change, cancel/delete.
- Patients: create, update, delete.
- Payments: create payment, delete payment. Expenses: create.
- Next-visit requests: schedule, cancel.
- Care sessions: start, finish, draft save; clinical findings /
  procedures (incl. bulk); prescriptions: create.
- Phase B adds everything else the app can mutate: treatments,
  tooth status, clinical workspace/work items/plans, inventory
  (materials, stock, categories, warehouses), lab orders and
  laboratories, financials (salaries, compensation, invoices),
  settings, users, procedures, price lists, insurance, medications,
  notifications, onboarding, support and workflow templates.

## NOT offline-capable

- File uploads (attachments, images) — FormData with files is never queued.
- Auth: login, 2FA, registration, password reset, refresh, logout.
- AI calls, backup restore / Google Drive backup, subscription-payment
  preview, purge-deleted-patients, push-notification registration
  (deny-listed — these genuinely cannot work offline).
- Invoice/receipt printing, reads beyond the mirrored collections
  (they show the offline banner).

## Limits (honest)

- Queued items are NOT visible to other devices until sync confirms
  them; a queued create has no server id until sync — its local
  stand-in is `tempId = offline:<queueId>`, and screens must use that
  (and check `_offlineQueued` before chaining off `res.data.id`).
- If IndexedDB cannot be opened (private mode / quota / blocked), the
  store falls back to memory and the badge warns: queued items then do
  NOT survive a restart.
- Queue order is FIFO by `createdAt`; two writes to the same record in
  one offline session replay in creation order (last-write-wins on the
  server), which is correct only if the user intended both.
- True live refraction / background sync while the app is killed is out
  of scope: sync runs only while the app is open (recovery + boot +
  manual retry + post-refresh resume). There is no Background Sync API in the Capacitor
  WebView path used here.
- Residual duplicate risk (Phase C): a replay whose 2xx response is
  lost (server committed, response never arrived) is replayed on the
  next run and can duplicate the server record — the backend accepts
  no idempotency keys today. See "Phase C" above.

## Import-cycle rule

`apiClient.js` imports ONLY `queueable.js`, `offlineDb.js`,
`offlineStatus.js` directly — never `index.js` / `syncEngine.js` /
`useOfflineSync.js` (those pull React / queryClient / the badge).
The sync engine receives the axios instance by injection.

## Phase D — offline UX (indicator, chips, honest toasts)

- **One persistent status area** (`OfflineStatusBar.jsx`): in Capacitor
  mode `NetworkStatusBanner` renders the bar instead of its old banner
  (web keeps the old banner). The bar is always visible while offline /
  degraded / recovering, and while ONLINE whenever anything is pending,
  failed or syncing — showing connectivity state + last-sync time +
  pending count. Tapping it opens the sync panel.
- **Sync status view** (`PendingSyncBadge.jsx`): no floating button of
  its own any more — it opens on `dentix:open-sync-panel` from the bar.
  Items are grouped NEEDS-REVIEW / FAILED / PENDING with counts; the
  panel is wider/taller (`min(94vw,30rem)`, `max-h-[60vh]`). Discard
  asks for confirmation first (`offline.discard_confirm`); discarding
  still reverts the pending mirror record (Phase B).
- **Pending chips** (`PendingChip.jsx`): any record carrying
  `_pending: true` from the mirror shows an amber "بانتظار المزامنة"
  chip — patients (table + detail header), appointments (list, table,
  kanban), payments, expenses, stock, lab orders, warehouses,
  treatments, care sessions.
- **Stale labels**: `CachedDataNote` was already on Patients,
  Appointments, Dashboard, Payments, Expenses, Stock, Labs, Patient
  detail and Treatment history; Phase D adds it to WarehouseList (the
  last mirror-served list without one).
- **Honest save feedback** (`saveFeedback.js`): `describeSaveResult` /
  `toastSaveResult` / `toastSaveError` / `dismissLoadingToast` /
  `queuedTempId` / `isOrphanedWriteError` / `isOfflineUnavailable`.
  Wired into appointments (update/postpone/status/delete/create/drag,
  quick-create chains off `tempId`, temp patient ids survive into the
  appointment payload), patient create/edit/payment/delete, treatment
  save (linked lab order chains off the treatment `tempId`), lab
  payments, Rx printing (a queued prescription has no server id, so
  printing is refused with a plain message instead of opening
  `/print/rx/undefined`). A queued write shows NO second "saved" toast
  — the banner's "saved on your device" toast is the only one.
- **Cannot-work-offline** (`OfflineBlockedNotice.jsx` +
  `isOfflineUnavailable()`): AI chat answers in-chat that it needs
  internet; login/2FA show `offline.auth_needs_internet` on a network
  failure; file upload is refused up front with
  `offline.upload_needs_internet`; PrintInvoice/PrintRx render the
  notice instead of spinning on "Loading..." while offline.
- **Count accuracy**: `useOfflineSyncStatus` re-reads the outbox on
  every `dentix:offline-queue-changed` event (enqueue, confirm, fail,
  discard, collapse, retry) and on mount, so the bar count survives
  restarts and tracks the whole queue lifecycle.
