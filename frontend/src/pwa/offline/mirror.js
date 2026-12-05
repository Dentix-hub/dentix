// Local data mirror — a real on-device store for the Dentix Capacitor app.
//
// WHY THIS EXISTS: the UPDATE 3/4 read cache (`readCache.js`) only holds
// three whole-response lists (patients, appointments, dashboard stats)
// keyed by URL+params. It cannot answer "show patient 42", "search for
// Ahmed offline", "list this month's payments" or "show the stock list" —
// every other screen goes blank offline. The mirror stores the RECORDS
// themselves (one store per collection, keyed by server id) so any
// mirrored read can be served from the device.
//
// STORAGE CHOICE (raw IndexedDB, zero new dependencies): the existing
// offlineDb.js layer already wraps raw IndexedDB with an IndexedDB +
// memory backend pair, and the mirror reuses it unchanged — the same
// backend-pluggable store, the same persistence guarantee, the same
// test setup (memory backend in jsdom). A library (Dexie/idb) would add
// a dependency and a second storage abstraction for no concrete gain:
// the mirror needs keyPath stores, a few indexes and getAll/put — all
// one-liners on the raw API, already written in offlineDb.js. No native
// dependency (no Capacitor SQLite plugin) is used: IndexedDB in the
// Android WebView persists in the app's data directory and survives
// restarts, which is all the mirror needs; SQLite would add a native
// plugin, a second source of truth and a Play-approval surface for no
// capability this design requires.
//
// WHAT IS MIRRORED (collection → API endpoints, key, list vs detail):
//   patients            list GET /api/v1/patients (PatientSummary[], id)
//                       + directory GET /api/v1/patients/directory
//                         (PatientDirectoryItem[], id — merged into the
//                         same store, fields merged never clobbered)
//                       + search GET /api/v1/patients/search (Patient[])
//                       + detail GET /api/v1/patients/{id} (Patient, id)
//                       Search index: name / phone / file_number
//                       (file_number === patient id, backend model).
//   appointments        list GET /api/v1/appointments (Appointment[], id)
//                       No single-appointment GET exists in the frontend;
//                       a detail read is served from the mirrored list.
//   nextVisitRequests   list GET /api/v1/next-visit-requests (id)
//   treatments          per-patient list
//                       GET /api/v1/patients/{id}/treatments (id)
//   toothStatus         per-patient value (single array)
//                       GET /api/v1/patients/{id}/tooth_status
//   clinicalWorkspace   per-patient value (single object)
//                       GET /api/v1/patients/{id}/clinical-workspace
//   clinicalWorkItems   per-patient list
//                       GET /api/v1/patients/{id}/clinical-work-items
//   careSessions        per-patient list
//                       GET /api/v1/patients/{id}/care-sessions
//                       + single GET .../care-sessions/{sessionId}
//   clinicalPlans       per-patient list
//                       GET /api/v1/patients/{id}/clinical-plans
//   prescriptions       per-patient list
//                       GET /api/v1/patients/{id}/prescriptions
//   payments            list GET /api/v1/payments (Payment[], id)
//                       + per-patient GET /api/v1/patients/{id}/payments
//                         (same records, same store)
//   expenses            list GET /api/v1/expenses (Expense[], id)
//   materials           list GET /api/v1/inventory/materials (id)
//   stock               list GET /api/v1/inventory/stock (key: material_id)
//   categories          list GET /api/v1/inventory/categories (id)
//   warehouses          list GET /api/v1/inventory/warehouses (id)
//   labOrders           list GET /api/v1/lab-orders (id)
//                       + per-patient GET /api/v1/patients/{id}/lab_orders
//   laboratories        list GET /api/v1/laboratories (id)
//
// NOT mirrored: dashboard stats + finance aggregates (readCache keeps
// them), auth, file attachments, AI, admin, push, search-result pages
// beyond the patient directory, and anything needing a live server id.
//
// CONFLICT RULE: server-wins for reads. Every successful online GET
// overwrites its mirror records (write-through, see mirrorGetResponse);
// a list response upserts its items and never deletes — a record the
// server deleted lingers at most until its entry goes stale (TTL).
// Queued offline writes still go through the outbox (UPDATE 3); the
// mirror is read-only from the client's point of view until the server
// confirms a write and the next GET refreshes it.
//
// TTL: mirror entries expire after MIRROR_TTL_MS (24h, same as the read
// cache). A read with no sync marker (never fetched) or a stale marker
// returns null — the caller then surfaces the original network error.
// Every served mirror read is labelled stale in the UI (CachedDataNote).
//
// SCOPE: Capacitor native mode ONLY. All helpers are pure functions over
// the offline store; callers gate on isCapacitorNative() (the apiClient
// response interceptor and the api-module fallbacks), so the plain web
// build is byte-for-byte unchanged.

import { toCachedResponse } from './readCache';
import {
    MIRROR_META_STORE,
    MIRROR_STORES,
    MIRROR_PATIENTS_STORE,
    MIRROR_APPOINTMENTS_STORE,
    MIRROR_NEXT_VISIT_REQUESTS_STORE,
    MIRROR_TREATMENTS_STORE,
    MIRROR_TOOTH_STATUS_STORE,
    MIRROR_CLINICAL_WORKSPACE_STORE,
    MIRROR_CLINICAL_WORK_ITEMS_STORE,
    MIRROR_CARE_SESSIONS_STORE,
    MIRROR_CLINICAL_PLANS_STORE,
    MIRROR_PRESCRIPTIONS_STORE,
    MIRROR_PAYMENTS_STORE,
    MIRROR_EXPENSES_STORE,
    MIRROR_MATERIALS_STORE,
    MIRROR_STOCK_STORE,
    MIRROR_CATEGORIES_STORE,
    MIRROR_WAREHOUSES_STORE,
    MIRROR_LAB_ORDERS_STORE,
    MIRROR_LABORATORIES_STORE,
} from './offlineDb';

export const MIRROR_TTL_MS = 24 * 60 * 60 * 1000;

// Phase B — pending writes in the mirror (see applyQueuedWriteToMirror
// below): a queued offline write is applied to the mirror immediately,
// marked `_pending: true` with the queue id, so the user sees their own
// change in lists/detail screens while offline. A server refresh must
// NOT clobber a pending record (mirrorGetResponse skips pending
// records, and preserves pending tooth-status entries), and a record
// the user deleted offline must NOT come back from a refresh before
// the delete syncs (tombstones — see writeTombstone). On sync
// confirmation the pending entry is replaced with the server version
// (confirmPendingMirrorWrite); on discard/collapse the pre-write
// snapshot (mirrorBefore, kept on the outbox item) is restored
// (revertPendingMirrorWrite). The outbox stays the source of truth —
// the mirror is only a view of it.

// ---------------------------------------------------------------------------
// Collection registry
// ---------------------------------------------------------------------------
//
// kind:
//   'list'            global list; each item keyed by its idField
//   'record'          single global record (detail GET); keyed by idField
//   'perPatientList'  list scoped to one patient; key `${patientId}:${id}`
//   'perPatientValue' one value per patient (array or object);
//                     stored under key `patient:${patientId}`
// merge: when true, an incoming item is field-merged over the stored
// record instead of replacing it (patients: a directory item is a subset
// of a PatientSummary/detail record and must never delete fields).

const PATIENT_ID = '(\\d+)';

const ROUTES = [
    { pattern: /^\/api\/v1\/patients$/, store: MIRROR_PATIENTS_STORE, kind: 'list', idField: 'id', merge: true },
    { pattern: /^\/api\/v1\/patients\/directory$/, store: MIRROR_PATIENTS_STORE, kind: 'list', idField: 'id', merge: true },
    { pattern: /^\/api\/v1\/patients\/search$/, store: MIRROR_PATIENTS_STORE, kind: 'list', idField: 'id', merge: true },
    { pattern: new RegExp(`^/api/v1/patients/${PATIENT_ID}$`), store: MIRROR_PATIENTS_STORE, kind: 'record', idField: 'id', merge: true },
    { pattern: /^\/api\/v1\/appointments$/, store: MIRROR_APPOINTMENTS_STORE, kind: 'list', idField: 'id' },
    { pattern: /^\/api\/v1\/next-visit-requests$/, store: MIRROR_NEXT_VISIT_REQUESTS_STORE, kind: 'list', idField: 'id' },
    { pattern: new RegExp(`^/api/v1/patients/${PATIENT_ID}/treatments$`), store: MIRROR_TREATMENTS_STORE, kind: 'perPatientList', idField: 'id' },
    { pattern: new RegExp(`^/api/v1/patients/${PATIENT_ID}/tooth_status$`), store: MIRROR_TOOTH_STATUS_STORE, kind: 'perPatientValue' },
    { pattern: new RegExp(`^/api/v1/patients/${PATIENT_ID}/clinical-workspace$`), store: MIRROR_CLINICAL_WORKSPACE_STORE, kind: 'perPatientValue' },
    { pattern: new RegExp(`^/api/v1/patients/${PATIENT_ID}/clinical-work-items$`), store: MIRROR_CLINICAL_WORK_ITEMS_STORE, kind: 'perPatientList', idField: 'id' },
    { pattern: new RegExp(`^/api/v1/patients/${PATIENT_ID}/care-sessions$`), store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', idField: 'id' },
    { pattern: new RegExp(`^/api/v1/patients/${PATIENT_ID}/care-sessions/${PATIENT_ID}$`), store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', idField: 'id', single: true },
    { pattern: new RegExp(`^/api/v1/patients/${PATIENT_ID}/clinical-plans$`), store: MIRROR_CLINICAL_PLANS_STORE, kind: 'perPatientList', idField: 'id' },
    { pattern: new RegExp(`^/api/v1/patients/${PATIENT_ID}/prescriptions$`), store: MIRROR_PRESCRIPTIONS_STORE, kind: 'perPatientList', idField: 'id' },
    { pattern: new RegExp(`^/api/v1/patients/${PATIENT_ID}/payments$`), store: MIRROR_PAYMENTS_STORE, kind: 'list', idField: 'id' },
    { pattern: /^\/api\/v1\/payments$/, store: MIRROR_PAYMENTS_STORE, kind: 'list', idField: 'id' },
    { pattern: /^\/api\/v1\/expenses$/, store: MIRROR_EXPENSES_STORE, kind: 'list', idField: 'id' },
    { pattern: /^\/api\/v1\/inventory\/materials$/, store: MIRROR_MATERIALS_STORE, kind: 'list', idField: 'id' },
    { pattern: /^\/api\/v1\/inventory\/stock$/, store: MIRROR_STOCK_STORE, kind: 'list', idField: 'material_id' },
    { pattern: /^\/api\/v1\/inventory\/categories$/, store: MIRROR_CATEGORIES_STORE, kind: 'list', idField: 'id' },
    { pattern: /^\/api\/v1\/inventory\/warehouses$/, store: MIRROR_WAREHOUSES_STORE, kind: 'list', idField: 'id' },
    { pattern: /^\/api\/v1\/lab-orders$/, store: MIRROR_LAB_ORDERS_STORE, kind: 'list', idField: 'id' },
    { pattern: new RegExp(`^/api/v1/patients/${PATIENT_ID}/lab_orders$`), store: MIRROR_LAB_ORDERS_STORE, kind: 'list', idField: 'id' },
    { pattern: /^\/api\/v1\/laboratories$/, store: MIRROR_LABORATORIES_STORE, kind: 'list', idField: 'id' },
];

/**
 * Route a GET url to its mirror collection. Returns
 * `{ store, kind, patientId, idField, merge, single }` or null when the
 * URL is not mirrored. Pure and unit-tested (mirror.test.js).
 */
export function routeMirrorWrite(url = '') {
    const path = (url || '').split('?')[0];
    for (const route of ROUTES) {
        const match = route.pattern.exec(path);
        if (!match) continue;
        return {
            store: route.store,
            kind: route.kind,
            patientId: match[1] !== undefined ? Number(match[1]) : null,
            idField: route.idField || 'id',
            merge: route.merge === true,
            single: route.single === true,
        };
    }
    return null;
}

export function isMirrorStale(cachedAt, now = Date.now()) {
    if (!cachedAt) return true;
    return now - cachedAt > MIRROR_TTL_MS;
}

/**
 * C3 (PR #391) — should a failed read fall back to cached/mirrored
 * data? Fall back ONLY on network/unreachable/server-5xx/timeout
 * errors (no response at all, or a 5xx). A 4xx means the server
 * answered and refused — 401 expired session, 403 forbidden, 404
 * deleted/not-found — and serving cached PHI as if the request had
 * succeeded hides the refusal (and can show data the user no longer
 * has access to). Callers rethrow 4xx immediately. Used by the
 * mirrorFallback helpers in api/patients.js, billing.js,
 * appointments.js, inventory.js, labs.js and treatments.js.
 */
export function isTransientReadError(error) {
    const status = error?.response?.status;
    if (status === undefined || status === null) return true;
    return status >= 500;
}

/**
 * H6 (PR #391) — id equality that survives temp ids. `Number(x)` turns
 * a temp id (`offline:<queueId>`) into NaN, and NaN === NaN is false,
 * so payments/lab orders of an offline-created patient vanished from
 * patient-filtered mirror reads. String comparison keeps `7` == `'7'`
 * and `'offline:q1'` == `'offline:q1'`; null/undefined never match.
 */
export function sameMirrorId(a, b) {
    if (a === null || a === undefined || b === null || b === undefined) return false;
    return String(a) === String(b);
}

function patientValueKey(patientId) {
    return `patient:${patientId}`;
}

function metaKey(storeName, patientId) {
    return patientId == null ? storeName : `${storeName}:${patientId}`;
}

async function writeMirrorMeta(store, storeName, patientId, now) {
    try {
        await store.putMirror(MIRROR_META_STORE, { key: metaKey(storeName, patientId), updatedAt: now, patientId: patientId ?? null });
    } catch {
        // a missing meta marker only makes the next read report
        // "never fetched" — never fail a good response over it
    }
}

async function readMirrorMeta(store, storeName, patientId) {
    try {
        return await store.getMirror(MIRROR_META_STORE, metaKey(storeName, patientId));
    } catch {
        return null;
    }
}

/**
 * Write-through: store a successful GET response in the mirror
 * (Capacitor only — callers gate on isCapacitorNative(); this helper
 * itself stays pure so the apiClient interceptor can call it
 * unconditionally after the gate). `data` is the UNWRAPPED response
 * data (what api.get resolves to). Only JSON-safe data is stored; a
 * sync marker is written even for an empty list so reads can tell
 * "fetched and empty" from "never fetched". Never throws.
 */
// Global lists whose backend GET defaults to limit=100 (verified in
// backend/routers/patients.py:120, payments.py:98, expenses.py:48) —
// an unfiltered pull is only the first page, so delete-reconciliation
// must never run on them (see the M1 comment inside mirrorGetResponse).
const NO_DELETE_RECONCILE_PATTERNS = [
    /^\/api\/v1\/patients$/,
    /^\/api\/v1\/payments$/,
    /^\/api\/v1\/expenses$/,
    // Follow-up review of 93ef59c6 (2026-12-03): GET /api/v1/appointments
    // also defaults to limit=100 server-side (backend/routers/appointments.py:94,
    // skip=0/limit=100, no cursor), so an unfiltered pull is only the first
    // 100 — reconciling it would delete older appointments from the mirror.
    /^\/api\/v1\/appointments$/,
];

export async function mirrorGetResponse(store, config, data) {
    if (!store) return false;
    if (config?.method && config.method !== 'get') return false;
    const route = routeMirrorWrite(config?.url);
    if (!route) return false;
    try {
        const serialised = JSON.parse(JSON.stringify(data ?? null));
        const now = Date.now();
        if (route.kind === 'perPatientValue') {
            let valueData = serialised;
            try {
                // Phase B: a server refresh must not wipe a pending
                // tooth-status entry (or any pending entry in a
                // per-patient value) before its write syncs — the
                // pending entry wins on its tooth until confirmation.
                const existing = await store.getMirror(route.store, patientValueKey(route.patientId));
                if (Array.isArray(existing?.data) && Array.isArray(serialised)) {
                    const pendingEntries = existing.data.filter(
                        (entry) => entry && typeof entry === 'object' && entry._pending === true,
                    );
                    if (pendingEntries.length > 0) {
                        const merged = [...serialised];
                        for (const pending of pendingEntries) {
                            const toothKey = pending.tooth_number ?? pending.tooth;
                            const index = merged.findIndex(
                                (entry) => entry && typeof entry === 'object'
                                    && (entry.tooth_number ?? entry.tooth) === toothKey,
                            );
                            if (index >= 0) merged[index] = pending;
                            else merged.push(pending);
                        }
                        valueData = merged;
                    }
                }
            } catch {
                // keep the fresh server value
            }
            await store.putMirror(route.store, {
                key: patientValueKey(route.patientId),
                data: valueData,
                updatedAt: now,
                patientId: route.patientId,
            });
            await writeMirrorMeta(store, route.store, route.patientId, now);
            return true;
        }
        const items = Array.isArray(serialised) ? serialised : [serialised];
        // Only per-patient collections scope keys/meta by patient: a
        // per-patient payments list writes into the GLOBAL payments store
        // under the plain payment id (same records as GET /payments).
        const scoped = route.kind === 'perPatientList' || route.kind === 'perPatientValue';
        const recordPatientId = scoped ? route.patientId : null;
        const records = [];
        for (const item of items) {
            if (!item || typeof item !== 'object') continue;
            const id = item[route.idField];
            if (id === undefined || id === null) continue;
            const key = scoped ? `${route.patientId}:${id}` : String(id);
            records.push({ key, data: item, updatedAt: now, patientId: recordPatientId });
        }
        // Phase B: pending writes win locally until sync confirms them.
        // A server refresh must never overwrite a record the user just
        // changed offline (it would visually undo their edit while the
        // outbox still holds it), and a record the user deleted offline
        // must not come back from a refresh before the delete syncs
        // (tombstones — see writeTombstone).
        const tombstoned = await getTombstonedIds(store, route.store);
        const upserts = [];
        for (const record of records) {
            const idKey = String(record.data?.[route.idField] ?? record.key);
            if (tombstoned.has(idKey)) continue;
            let existing = null;
            try {
                existing = await store.getMirror(route.store, record.key);
            } catch {
                existing = null;
            }
            if (existing?.data && typeof existing.data === 'object' && existing.data._pending === true) {
                continue;
            }
            if (route.merge && existing?.data && typeof existing.data === 'object') {
                // Patients: merge over the stored record so a subset payload
                // (directory item) never deletes fields a fuller payload
                // (list/detail) already stored.
                record.data = { ...existing.data, ...record.data };
            }
            upserts.push(record);
        }
        if (upserts.length > 0) {
            await store.putMirrorMany(route.store, upserts);
        }
        // M1 (PR #391) — reconcile full collections on pull: a record
        // the server deleted must not linger in the mirror forever (the
        // old code only upserted). Only for UNFILTERED full-list GETs:
        // no query params at all, not a subset route (/search,
        // /directory — a page of a bigger collection), and only when
        // the route's scope is unambiguous (a global list, or a
        // per-patient list scoped to that patient). A filtered or
        // paginated response must never delete records outside its
        // filter. Pending local writes are never reconciled away.
        // M1 follow-up: GET /api/v1/patients, /payments, /expenses and
        // /appointments default to limit=100 server-side, so an unfiltered
        // pull is only the FIRST page — reconciling it would delete patients
        // #101+ (fetched separately by the directory walk) and
        // payments/expenses/appointments older than the latest 100. Delete-
        // reconciliation is restricted to genuinely full lists:
        // perPatientList collections, next-visit-requests,
        // materials, stock, categories, warehouses, laboratories and
        // lab-orders.
        try {
            const path = (config?.url || '').split('?')[0];
            const params = config?.params || {};
            const isSubsetRoute = /\/search$/.test(path) || /\/directory$/.test(path);
            const isDefaultLimitPaginated = NO_DELETE_RECONCILE_PATTERNS.some((re) => re.test(path));
            const reconcileEligible = !isSubsetRoute
                && !isDefaultLimitPaginated
                && Object.keys(params).length === 0
                && (route.kind === 'perPatientList' || (route.kind === 'list' && route.patientId === null));
            if (reconcileEligible) {
                const freshKeys = new Set(records.map((record) => record.key));
                const existingRecords = route.kind === 'perPatientList'
                    ? await store.listMirrorByPatient(route.store, route.patientId)
                    : await store.listMirror(route.store);
                for (const existingRecord of existingRecords || []) {
                    if (freshKeys.has(existingRecord.key)) continue;
                    if (existingRecord.data && typeof existingRecord.data === 'object' && existingRecord.data._pending === true) continue;
                    await store.deleteMirror(route.store, existingRecord.key);
                }
            }
        } catch {
            // reconciliation must never fail a good response
        }
        await writeMirrorMeta(store, route.store, recordPatientId, now);
        return true;
    } catch {
        return false;
    }
}

// ---------------------------------------------------------------------------
// Read helpers — each returns the axios-shaped cached response
// `{ data, _offlineCached: true, _cachedAt }` (see readCache.js
// toCachedResponse) or null when the mirror has nothing usable for the
// request (never fetched, or stale). Callers fall back to the original
// network error on null.
// ---------------------------------------------------------------------------

function sortRecords(records, sortKey) {
    const copy = [...records];
    if (sortKey) {
        copy.sort((a, b) => {
            const av = a.data?.[sortKey];
            const bv = b.data?.[sortKey];
            if (av == null && bv == null) return (b.data?.id ?? 0) - (a.data?.id ?? 0);
            if (av == null) return 1;
            if (bv == null) return -1;
            if (av < bv) return 1;
            if (av > bv) return -1;
            return 0;
        });
    } else {
        copy.sort((a, b) => (b.data?.id ?? 0) - (a.data?.id ?? 0));
    }
    return copy;
}

async function readMirrorList(store, storeName, { sortKey = null, patientId = null } = {}) {
    if (!store) return null;
    const meta = await readMirrorMeta(store, storeName, patientId);
    if (!meta || isMirrorStale(meta.updatedAt)) return null;
    let records;
    try {
        records = patientId != null
            ? await store.listMirrorByPatient(storeName, patientId)
            : await store.listMirror(storeName);
    } catch {
        return null;
    }
    const sorted = sortRecords(records || [], sortKey);
    return toCachedResponse({ data: sorted.map((record) => record.data), cachedAt: meta.updatedAt });
}

/** Global list read (patients, appointments, materials, stock, ...). */
export async function getMirrorList(store, storeName, options) {
    return readMirrorList(store, storeName, options);
}

/** Single global record read (patient detail, single lab order, ...). */
export async function getMirrorRecord(store, storeName, id) {
    if (!store || id === undefined || id === null) return null;
    let record = null;
    try {
        record = await store.getMirror(storeName, String(id));
    } catch {
        return null;
    }
    if (!record || isMirrorStale(record.updatedAt)) return null;
    return toCachedResponse({ data: record.data, cachedAt: record.updatedAt });
}

/** Per-patient list read (treatments, work items, care sessions, ...). */
export async function getMirrorPatientRecords(store, storeName, patientId, options) {
    return readMirrorList(store, storeName, { ...options, patientId });
}

/** Single per-patient record read (one care session, one work item, ...). */
export async function getMirrorPatientRecord(store, storeName, patientId, id) {
    if (!store || patientId === undefined || patientId === null || id === undefined || id === null) return null;
    let record = null;
    try {
        record = await store.getMirror(storeName, `${patientId}:${id}`);
    } catch {
        return null;
    }
    if (!record || isMirrorStale(record.updatedAt)) return null;
    return toCachedResponse({ data: record.data, cachedAt: record.updatedAt });
}

/** Per-patient single-value read (tooth status array, workspace object). */
export async function getMirrorPatientValue(store, storeName, patientId) {
    if (!store || patientId === undefined || patientId === null) return null;
    const meta = await readMirrorMeta(store, storeName, patientId);
    if (!meta || isMirrorStale(meta.updatedAt)) return null;
    let record = null;
    try {
        record = await store.getMirror(storeName, patientValueKey(patientId));
    } catch {
        return null;
    }
    if (!record) return null;
    return toCachedResponse({ data: record.data, cachedAt: meta.updatedAt });
}

// ---------------------------------------------------------------------------
// Patient search (offline) — name / phone / file_number.
// ---------------------------------------------------------------------------

const ARABIC_DIACRITICS = /[\u064B-\u0652\u0670\u0640]/g;
const ARABIC_INDIC_DIGITS = '٠١٢٣٤٥٦٧٨٩';
const EXTENDED_ARABIC_INDIC_DIGITS = '۰۱۲۳۴۵۶۷۸۹';

/** Normalise for search: lowercase, strip tashkeel/tatweel, fold Arabic-Indic digits to ASCII. */
export function normaliseSearchText(value) {
    return String(value ?? '')
        .replace(ARABIC_DIACRITICS, '')
        .replace(/[\u0660-\u0669]/g, (digit) => String(ARABIC_INDIC_DIGITS.indexOf(digit)))
        .replace(/[\u06F0-\u06F9]/g, (digit) => String(EXTENDED_ARABIC_INDIC_DIGITS.indexOf(digit)))
        .toLowerCase()
        .trim();
}

function digitsOnly(value) {
    return String(value ?? '').replace(/\D/g, '');
}

/**
 * Offline patient search over the mirrored patients list. Matches when
 * the (normalised) query is a substring of the name, of the phone
 * digits, or of the file number (which is the patient id). IndexedDB
 * indexes only support exact/prefix matches, so substring matching
 * scans the mirrored list in JS — the list is clinic-scale (hundreds
 * of records) and the patients store still carries real by-name /
 * by-phone / by-fileNumber indexes for exact/prefix lookups.
 * Returns the cached-response shape or null when the mirror was never
 * seeded (or is stale).
 */
export async function searchMirrorPatients(store, query) {
    if (!store) return null;
    const needle = normaliseSearchText(query);
    if (!needle) return null;
    const meta = await readMirrorMeta(store, MIRROR_PATIENTS_STORE, null);
    if (!meta || isMirrorStale(meta.updatedAt)) return null;
    let records = [];
    try {
        records = await store.listMirror(MIRROR_PATIENTS_STORE);
    } catch {
        return null;
    }
    const needleDigits = digitsOnly(needle);
    const matches = (records || [])
        .map((record) => record.data)
        .filter((patient) => {
            if (!patient || typeof patient !== 'object') return false;
            if (normaliseSearchText(patient.name).includes(needle)) return true;
            const phoneDigits = digitsOnly(patient.phone);
            if (needleDigits && phoneDigits && phoneDigits.includes(needleDigits)) return true;
            const fileNumber = String(patient.file_number ?? patient.id ?? '');
            if (needleDigits && fileNumber && fileNumber.includes(needleDigits)) return true;
            return false;
        });
    matches.sort((a, b) => (b.id ?? 0) - (a.id ?? 0));
    return toCachedResponse({ data: matches, cachedAt: meta.updatedAt });
}

// ---------------------------------------------------------------------------
// Filtered list reads — the server filters these lists (search, dates,
// patient/doctor ids, status...); offline the mirror applies the same
// filters client-side over the mirrored records, then skip/limit.
// A null return means "mirror never seeded / stale" (caller rethrows);
// an empty array means "seeded, nothing matches".
// ---------------------------------------------------------------------------

function dateOf(record) {
    const raw = record?.date ?? record?.created_at ?? null;
    if (!raw) return null;
    const parsed = new Date(raw);
    if (Number.isNaN(parsed.getTime())) return null;
    return parsed.toISOString().slice(0, 10);
}

function applySkipLimit(items, params) {
    const skip = Number(params?.skip) || 0;
    const limit = params?.limit != null ? Number(params.limit) : null;
    const sliced = limit != null ? items.slice(skip, skip + limit) : items.slice(skip);
    return sliced;
}

export async function queryMirrorPayments(store, params = {}) {
    if (!store) return null;
    const meta = await readMirrorMeta(store, MIRROR_PAYMENTS_STORE, null);
    if (!meta || isMirrorStale(meta.updatedAt)) return null;
    let records = [];
    try {
        records = await store.listMirror(MIRROR_PAYMENTS_STORE);
    } catch {
        return null;
    }
    const needle = normaliseSearchText(params.search);
    const needleDigits = digitsOnly(needle);
    let items = (records || []).map((record) => record.data).filter(Boolean);
    if (params.patient_id != null) items = items.filter((p) => sameMirrorId(p.patient_id, params.patient_id));
    if (params.file_number != null) items = items.filter((p) => sameMirrorId(p.patient_file_number ?? p.patient_id, params.file_number));
    if (params.payment_id != null) items = items.filter((p) => sameMirrorId(p.id, params.payment_id));
    if (params.doctor_id != null) items = items.filter((p) => sameMirrorId(p.doctor_id, params.doctor_id));
    if (params.start_date) items = items.filter((p) => { const d = dateOf(p); return d && d >= params.start_date; });
    if (params.end_date) items = items.filter((p) => { const d = dateOf(p); return d && d <= params.end_date; });
    if (needle) {
        items = items.filter((p) => {
            if (normaliseSearchText(p.patient_name).includes(needle)) return true;
            if (normaliseSearchText(p.notes).includes(needle)) return true;
            if (needleDigits && String(p.id).includes(needleDigits)) return true;
            if (needleDigits && String(p.patient_file_number ?? p.patient_id ?? '').includes(needleDigits)) return true;
            return false;
        });
    }
    items.sort((a, b) => (b.id ?? 0) - (a.id ?? 0));
    return toCachedResponse({ data: applySkipLimit(items, params), cachedAt: meta.updatedAt });
}

export async function queryMirrorExpenses(store, params = {}) {
    if (!store) return null;
    const meta = await readMirrorMeta(store, MIRROR_EXPENSES_STORE, null);
    if (!meta || isMirrorStale(meta.updatedAt)) return null;
    let records = [];
    try {
        records = await store.listMirror(MIRROR_EXPENSES_STORE);
    } catch {
        return null;
    }
    const needle = normaliseSearchText(params.search);
    let items = (records || []).map((record) => record.data).filter(Boolean);
    if (params.category) items = items.filter((e) => String(e.category || '').toLowerCase() === String(params.category).toLowerCase());
    if (params.start_date) items = items.filter((e) => { const d = dateOf(e); return d && d >= params.start_date; });
    if (params.end_date) items = items.filter((e) => { const d = dateOf(e); return d && d <= params.end_date; });
    if (needle) {
        items = items.filter((e) => normaliseSearchText(e.item_name).includes(needle) || normaliseSearchText(e.notes).includes(needle));
    }
    items.sort((a, b) => (b.id ?? 0) - (a.id ?? 0));
    return toCachedResponse({ data: applySkipLimit(items, params), cachedAt: meta.updatedAt });
}

export async function queryMirrorLabOrders(store, params = {}) {
    if (!store) return null;
    const meta = await readMirrorMeta(store, MIRROR_LAB_ORDERS_STORE, null);
    if (!meta || isMirrorStale(meta.updatedAt)) return null;
    let records = [];
    try {
        records = await store.listMirror(MIRROR_LAB_ORDERS_STORE);
    } catch {
        return null;
    }
    let items = (records || []).map((record) => record.data).filter(Boolean);
    if (params.patient_id != null) items = items.filter((o) => sameMirrorId(o.patient_id, params.patient_id));
    if (params.laboratory_id != null) items = items.filter((o) => sameMirrorId(o.laboratory_id, params.laboratory_id));
    if (params.status) items = items.filter((o) => String(o.status || '').toLowerCase() === String(params.status).toLowerCase());
    items.sort((a, b) => {
        const av = a.order_date ?? a.created_at ?? '';
        const bv = b.order_date ?? b.created_at ?? '';
        if (av < bv) return 1;
        if (av > bv) return -1;
        return (b.id ?? 0) - (a.id ?? 0);
    });
    return toCachedResponse({ data: items, cachedAt: meta.updatedAt });
}

export async function queryMirrorNextVisitRequests(store, params = {}) {
    if (!store) return null;
    const meta = await readMirrorMeta(store, MIRROR_NEXT_VISIT_REQUESTS_STORE, null);
    if (!meta || isMirrorStale(meta.updatedAt)) return null;
    let records = [];
    try {
        records = await store.listMirror(MIRROR_NEXT_VISIT_REQUESTS_STORE);
    } catch {
        return null;
    }
    let items = (records || []).map((record) => record.data).filter(Boolean);
    if (params.status && params.status !== 'all') {
        items = items.filter((r) => String(r.status || '').toLowerCase() === String(params.status).toLowerCase());
    }
    items.sort((a, b) => (b.id ?? 0) - (a.id ?? 0));
    return toCachedResponse({ data: items, cachedAt: meta.updatedAt });
}

/**
 * Directory-shaped response for the patient directory fallback: the
 * mirrored patients as a page array with `_pagination` attached
 * (non-enumerable, like the apiClient interceptor does for live
 * responses) so usePatientDirectory reads `items._pagination`. A
 * cached/mirrored page never reports more pages.
 */
export async function getMirrorDirectoryPage(store, { q = '', limit = 30 } = {}) {
    if (!store) return null;
    const needle = normaliseSearchText(q);
    let response;
    if (needle) {
        response = await searchMirrorPatients(store, q);
    } else {
        response = await readMirrorList(store, MIRROR_PATIENTS_STORE, {});
    }
    if (!response) return null;
    const items = response.data;
    try {
        Object.defineProperty(items, '_pagination', {
            value: { next_cursor: null, has_more: false, limit },
            writable: true,
            enumerable: false,
            configurable: true,
        });
    } catch {
        // a page without pagination still renders as a single page
    }
    return response;
}

// ---------------------------------------------------------------------------
// Phase B — pending writes in the mirror (queued writes reflected in
// local reads).
//
// RULES:
//   * applyQueuedWriteToMirror(store, item) runs at queue time (the
//     apiClient adapter, right after the item is durably enqueued).
//     It applies the write to the mirror and marks the record
//     `_pending: true` + `_queueId: <item id>` (+ `_pendingKind`:
//     'create' | 'update'). Creates get the temp id
//     (`offline:<queueId>`, see queueable.js) as their local id; bulk
//     creates get one temp record per element (`<tempId>:<index>`).
//     Updates/deletes and nested edits only touch records already in
//     the mirror — an update of a record the device never fetched does
//     not invent a shell record (list reads are meta-gated, so a shell
//     would be invisible there anyway, and a detail read would show a
//     misleading partial record).
//   * Deletes remove the record AND write a tombstone (mirrorMeta
//     store) so a server refresh before sync cannot resurrect it.
//   * Every apply returns { applied, mirrorBefore }: the pre-write
//     snapshot envelope (null for creates — nothing existed; undefined
//     when nothing was applied). The adapter persists it on the outbox
//     item so discard/collapse can restore exactly what was there.
//   * confirmPendingMirrorWrite(store, item, serverData) runs in the
//     sync engine right after a 2xx replay: a create's temp record(s)
//     are replaced with the server-confirmed record(s) (when the
//     response carries usable ids; otherwise the temp records are
//     removed and the next GET refetches them), an update keeps its
//     local values with the pending flags stripped (merged with the
//     server record when it is recognisably the same entity), a delete
//     clears its tombstone, and nested/stock/tooth edits have their
//     pending flags stripped.
//   * revertPendingMirrorWrite(store, item) restores mirrorBefore
//     (used by discardOutboxItem and create→delete collapse).
//   * Writes to collections with no mirror store (settings, users,
//     procedures, price lists, notifications, onboarding, …) return
//     applied:false — they are still queued, just with no local view.
//   * Nothing here ever throws: a mirror failure must never lose a
//     queued write or break a sync. The outbox is the source of truth;
//     the mirror is only a view of it, and the next server GET repairs
//     any view the mirror got wrong.
// ---------------------------------------------------------------------------

function pathOf(url = '') {
    return (url || '').split('?')[0];
}

function queryOf(url = '') {
    const query = (url || '').split('?')[1] || '';
    try {
        return new URLSearchParams(query);
    } catch {
        return new URLSearchParams();
    }
}

/** Patient id from a `/patients/{id}/…` URL segment (mirrors queueable.js — kept local to avoid an import cycle). */
function patientIdFromPath(path) {
    const match = (path || '').match(/\/patients\/([^/?#]+)/);
    if (!match) return null;
    const raw = decodeURIComponent(match[1]);
    const numeric = Number(raw);
    return raw.trim() !== '' && Number.isInteger(numeric) ? numeric : raw;
}

function segment(path, name) {
    const match = (path || '').match(new RegExp(`/${name}/([^/?#]+)`));
    return match ? decodeURIComponent(match[1]) : null;
}

function markPending(data, item, kind) {
    return {
        ...data,
        _pending: true,
        _queueId: item.id,
        _pendingAt: item.createdAt,
        _pendingKind: kind,
    };
}

function stripPending(data) {
    if (!data || typeof data !== 'object') return data;
    const copy = { ...data };
    delete copy._pending;
    delete copy._queueId;
    delete copy._pendingAt;
    delete copy._pendingKind;
    return copy;
}

/** Recursively strip pending flags belonging to one queue item (nested confirms). */
function stripPendingDeep(value, queueId) {
    if (Array.isArray(value)) {
        return value.map((entry) => stripPendingDeep(entry, queueId));
    }
    if (value && typeof value === 'object') {
        const out = {};
        for (const [key, entry] of Object.entries(value)) {
            if ((key === '_pending' || key === '_queueId' || key === '_pendingAt' || key === '_pendingKind')
                && value._queueId === queueId) {
                continue;
            }
            out[key] = stripPendingDeep(entry, queueId);
        }
        return out;
    }
    return value;
}

function snapshot(record) {
    if (!record) return null;
    try {
        return JSON.parse(JSON.stringify(record));
    } catch {
        return null;
    }
}

/** Find a mirror record by id, matching the last key segment (per-patient keys are `<patientId>:<id>`). */
async function findMirrorById(store, storeName, id) {
    if (!store || id === undefined || id === null) return null;
    try {
        const records = await store.listMirror(storeName);
        return (records || []).find((record) => String(record.key).split(':').pop() === String(id)) ?? null;
    } catch {
        return null;
    }
}

async function loadTargetRecord(store, target) {
    if (!store || !target) return null;
    if (target.key) {
        try {
            return await store.getMirror(target.store, target.key);
        } catch {
            return null;
        }
    }
    if (target.lookupId !== undefined && target.lookupId !== null) {
        return findMirrorById(store, target.store, target.lookupId);
    }
    return null;
}

// --- Pending-delete tombstones (mirrorMeta store) -----------------------

function tombstoneKey(storeName, entityId) {
    return `tombstone:${storeName}:${entityId}`;
}

async function writeTombstone(store, storeName, entityId, queueId) {
    if (entityId === undefined || entityId === null) return;
    try {
        await store.putMirror(MIRROR_META_STORE, {
            key: tombstoneKey(storeName, entityId),
            store: storeName,
            entityId: String(entityId),
            queueId,
            updatedAt: Date.now(),
            patientId: null,
        });
    } catch {
        // a missing tombstone only risks a refresh resurrecting the
        // record before sync — never fail the queue over it
    }
}

async function clearTombstone(store, storeName, entityId) {
    if (entityId === undefined || entityId === null) return;
    try {
        await store.deleteMirror(MIRROR_META_STORE, tombstoneKey(storeName, entityId));
    } catch {
        // ignore
    }
}

async function getTombstonedIds(store, storeName) {
    try {
        const metas = await store.listMirror(MIRROR_META_STORE);
        const ids = new Set();
        for (const meta of metas || []) {
            if (typeof meta?.key === 'string' && meta.key.startsWith(`tombstone:${storeName}:`)) {
                ids.add(String(meta.entityId ?? meta.key.slice(`tombstone:${storeName}:`.length)));
            }
        }
        return ids;
    } catch {
        return new Set();
    }
}

// --- Write routing: outbox item → mirror target -------------------------
//
// Target shape (only the fields the op needs are set):
//   store       mirror store holding the record(s)
//   kind        'globalList' | 'perPatientList' | 'toothStatus'
//   op          'create' | 'update' | 'delete' | 'tooth-status' |
//               'stock-adjust' | 'stock-adjust-multi' |
//               'nested-append' | 'nested-update' | 'nested-remove' |
//               'nested-reorder' | 'nested-set'
//   patientId   patient scope (per-patient stores, tooth status)
//   entityId    server id being changed (updates/deletes)
//   key / keys  mirror key(s) for single / bulk creates
//   lookupId    id to find when the key cannot be computed (treatments
//               and prescriptions are addressed by bare id in the URL,
//               but stored per-patient)
//   data/items  record data(s) for creates / nested appends / nested set
//   patch       fields to merge for updates / nested updates
//   delta / adjustments  stock quantity change(s)
//   parentKey/lookupId + arrayField (+phaseId) for nested ops
//   matchId/matchField  which sub-item a nested update/remove targets
//   order       new phase order for nested-reorder

function bodyOf(item) {
    return item.body && typeof item.body === 'object' ? item.body : null;
}

/** One item-data per element: `{ items: [...] }` unwraps, otherwise a single record. */
function asItemDatas(body, tempId) {
    if (Array.isArray(body?.items)) {
        return body.items.map((element, index) => ({
            ...(element && typeof element === 'object' ? element : {}),
            id: `${tempId}:${index}`,
        }));
    }
    if (Array.isArray(body)) {
        return body.map((element, index) => ({
            ...(element && typeof element === 'object' ? element : {}),
            id: `${tempId}:${index}`,
        }));
    }
    return [{ ...(body || {}), id: tempId }];
}

export function resolveWriteTarget(item) {
    if (!item) return null;
    const method = (item.method || '').toUpperCase();
    const path = pathOf(item.url);
    const body = bodyOf(item);
    const patientId = item.patientId ?? patientIdFromPath(path);
    const tempId = item.tempId;

    const globalCreate = (storeName, data) => ({
        store: storeName, kind: 'globalList', op: 'create', patientId: patientId ?? null,
        entityId: tempId, key: String(tempId), data,
    });
    const globalUpdate = (storeName, entityId, patch) => ({
        store: storeName, kind: 'globalList', op: 'update', patientId: patientId ?? null,
        entityId, key: String(entityId), patch,
    });
    const globalDelete = (storeName, entityId) => ({
        store: storeName, kind: 'globalList', op: 'delete', patientId: patientId ?? null,
        entityId, key: String(entityId),
    });
    const perPatientCreate = (storeName, pid, data) => ({
        store: storeName, kind: 'perPatientList', op: 'create', patientId: pid,
        entityId: tempId, key: `${pid}:${tempId}`, data,
    });

    // Patients
    if (path === '/api/v1/patients' && method === 'POST') {
        return globalCreate(MIRROR_PATIENTS_STORE, { ...(body || {}), id: tempId });
    }
    if (/^\/api\/v1\/patients\/[^/]+$/.test(path) && method === 'PUT') {
        return globalUpdate(MIRROR_PATIENTS_STORE, segment(path, 'patients'), body || {});
    }
    if (/^\/api\/v1\/patients\/[^/]+$/.test(path) && method === 'DELETE') {
        return globalDelete(MIRROR_PATIENTS_STORE, segment(path, 'patients'));
    }

    // Appointments
    if (path === '/api/v1/appointments' && method === 'POST') {
        return globalCreate(MIRROR_APPOINTMENTS_STORE, { ...(body || {}), id: tempId });
    }
    if (/^\/api\/v1\/appointments\/[^/]+\/status$/.test(path) && method === 'PUT') {
        const status = queryOf(item.url).get('status');
        return globalUpdate(MIRROR_APPOINTMENTS_STORE, segment(path, 'appointments'), status ? { status } : {});
    }
    if (/^\/api\/v1\/appointments\/[^/]+$/.test(path) && method === 'PUT') {
        return globalUpdate(MIRROR_APPOINTMENTS_STORE, segment(path, 'appointments'), body || {});
    }
    if (/^\/api\/v1\/appointments\/[^/]+$/.test(path) && method === 'DELETE') {
        return globalDelete(MIRROR_APPOINTMENTS_STORE, segment(path, 'appointments'));
    }

    // Next-visit requests
    const nvrGlobal = path.match(/^\/api\/v1\/next-visit-requests\/([^/]+)\/(schedule|cancel)$/);
    if (nvrGlobal && method === 'POST') {
        const status = nvrGlobal[2] === 'schedule' ? 'scheduled' : 'cancelled';
        return globalUpdate(MIRROR_NEXT_VISIT_REQUESTS_STORE, nvrGlobal[1], { status, ...(body || {}) });
    }
    const nvrPatient = path.match(/^\/api\/v1\/patients\/[^/]+\/next-visit-requests\/([^/]+)\/(stop|postpone|resume|handoff)$/);
    if (nvrPatient && method === 'POST') {
        const statusMap = { stop: 'stopped', postpone: 'postponed', resume: 'active', handoff: 'handed_off' };
        return globalUpdate(MIRROR_NEXT_VISIT_REQUESTS_STORE, nvrPatient[1], { status: statusMap[nvrPatient[2]], ...(body || {}) });
    }

    // Care sessions (+ their sub-collections)
    const csBase = path.match(/^\/api\/v1\/patients\/([^/]+)\/care-sessions(?:\/([^/]+))?/);
    if (csBase) {
        const pid = patientIdFromPath(path);
        const sessionId = csBase[2];
        const sessionKey = sessionId ? `${pid}:${sessionId}` : null;
        if (!sessionId && method === 'POST' && path.endsWith('/care-sessions')) {
            return perPatientCreate(MIRROR_CARE_SESSIONS_STORE, pid, { ...(body || {}), id: tempId });
        }
        if (sessionId && /\/finish$/.test(path) && method === 'POST') {
            return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'update', patientId: pid, entityId: sessionId, key: sessionKey, patch: body || {} };
        }
        if (sessionId && /\/transition$/.test(path) && method === 'POST') {
            return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'update', patientId: pid, entityId: sessionId, key: sessionKey, patch: body || {} };
        }
        if (sessionId && /\/link-appointment$/.test(path) && method === 'POST') {
            return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'update', patientId: pid, entityId: sessionId, key: sessionKey, patch: body || {} };
        }
        if (sessionId && /\/steps\/from-template$/.test(path) && method === 'POST') {
            // Template expansion happens server-side; the body carries
            // only a template id, so there is no local step to show.
            return null;
        }
        if (sessionId && /\/steps$/.test(path) && method === 'POST') {
            return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'nested-append', patientId: pid, entityId: sessionId, key: sessionKey, arrayField: 'steps', items: asItemDatas(body, tempId) };
        }
        const stepMatch = path.match(/\/steps\/([^/]+)$/);
        if (sessionId && stepMatch && method === 'PATCH') {
            return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'nested-update', patientId: pid, entityId: sessionId, key: sessionKey, arrayField: 'steps', matchId: stepMatch[1], matchField: 'id', patch: body || {} };
        }
        if (sessionId && /\/observations$/.test(path) && method === 'POST') {
            return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'nested-append', patientId: pid, entityId: sessionId, key: sessionKey, arrayField: 'observations', items: asItemDatas(body, tempId) };
        }
        const amendMatch = path.match(/\/observations\/([^/]+)\/amend$/);
        if (sessionId && amendMatch && method === 'POST') {
            return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'nested-update', patientId: pid, entityId: sessionId, key: sessionKey, arrayField: 'observations', matchId: amendMatch[1], matchField: 'id', patch: body || {} };
        }
        if (sessionId && /\/material-usages$/.test(path) && method === 'POST') {
            return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'nested-append', patientId: pid, entityId: sessionId, key: sessionKey, arrayField: 'material_usages', items: asItemDatas(body, tempId) };
        }
        if (sessionId && /\/addenda$/.test(path) && method === 'POST') {
            return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'nested-append', patientId: pid, entityId: sessionId, key: sessionKey, arrayField: 'addenda', items: asItemDatas(body, tempId) };
        }
        const sessionProcMatch = path.match(/\/procedures\/([^/]+)$/);
        if (sessionId && sessionProcMatch) {
            if (method === 'POST') {
                return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'nested-append', patientId: pid, entityId: sessionId, key: sessionKey, arrayField: 'procedures', items: [{ work_item_id: sessionProcMatch[1], ...(body || {}), id: tempId }] };
            }
            if (method === 'DELETE') {
                return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'nested-remove', patientId: pid, entityId: sessionId, key: sessionKey, arrayField: 'procedures', matchId: sessionProcMatch[1], matchField: 'work_item_id' };
            }
            if (method === 'PATCH') {
                return { store: MIRROR_CARE_SESSIONS_STORE, kind: 'perPatientList', op: 'nested-update', patientId: pid, entityId: sessionId, key: sessionKey, arrayField: 'procedures', matchId: sessionProcMatch[1], matchField: 'work_item_id', patch: body || {} };
            }
        }
        if (sessionId && /\/next-visit-requests$/.test(path) && method === 'POST') {
            return globalCreate(MIRROR_NEXT_VISIT_REQUESTS_STORE, { ...(body || {}), id: tempId, patient_id: pid });
        }
    }

    // Clinical findings / procedures / work items
    if (/^\/api\/v1\/patients\/[^/]+\/clinical-findings(\/bulk)?$/.test(path) && method === 'POST') {
        const pid = patientIdFromPath(path);
        const datas = asItemDatas(body, tempId);
        return {
            store: MIRROR_CLINICAL_WORK_ITEMS_STORE, kind: 'perPatientList', op: 'create', patientId: pid,
            entityId: tempId, keys: datas.map((data) => `${pid}:${data.id}`), items: datas,
        };
    }
    if (/^\/api\/v1\/patients\/[^/]+\/clinical-procedures(\/bulk)?$/.test(path) && method === 'POST') {
        const pid = patientIdFromPath(path);
        const datas = asItemDatas(body, tempId);
        return {
            store: MIRROR_CLINICAL_WORK_ITEMS_STORE, kind: 'perPatientList', op: 'create', patientId: pid,
            entityId: tempId, keys: datas.map((data) => `${pid}:${data.id}`), items: datas,
        };
    }
    const workItemMatch = path.match(/^\/api\/v1\/patients\/([^/]+)\/clinical-work-items\/([^/]+)(\/(correct|status|lab-handoff))?$/);
    if (workItemMatch) {
        const pid = patientIdFromPath(path);
        const workItemId = workItemMatch[2];
        const action = workItemMatch[4];
        if (action === 'lab-handoff' && method === 'POST') {
            return globalCreate(MIRROR_LAB_ORDERS_STORE, { ...(body || {}), id: tempId, patient_id: pid, work_item_id: workItemId });
        }
        if ((action === 'correct' && method === 'POST') || (action === 'status' && method === 'PATCH') || (!action && method === 'PATCH')) {
            return { store: MIRROR_CLINICAL_WORK_ITEMS_STORE, kind: 'perPatientList', op: 'update', patientId: pid, entityId: workItemId, key: `${pid}:${workItemId}`, patch: body || {} };
        }
    }

    // Clinical plans
    const planMatch = path.match(/^\/api\/v1\/patients\/([^/]+)\/clinical-plans(?:\/([^/]+))?/);
    if (planMatch) {
        const pid = patientIdFromPath(path);
        const planId = planMatch[2];
        const planKey = planId ? `${pid}:${planId}` : null;
        if (!planId && method === 'POST' && path.endsWith('/clinical-plans')) {
            return perPatientCreate(MIRROR_CLINICAL_PLANS_STORE, pid, { ...(body || {}), id: tempId });
        }
        if (planId && /\/transition$/.test(path) && method === 'POST') {
            return { store: MIRROR_CLINICAL_PLANS_STORE, kind: 'perPatientList', op: 'update', patientId: pid, entityId: planId, key: planKey, patch: body || {} };
        }
        if (planId && /\/phases\/reorder$/.test(path) && method === 'POST') {
            return { store: MIRROR_CLINICAL_PLANS_STORE, kind: 'perPatientList', op: 'nested-reorder', patientId: pid, entityId: planId, key: planKey, arrayField: 'phases', order: Array.isArray(body?.phase_ids) ? body.phase_ids : [] };
        }
        if (planId && /\/phases$/.test(path) && method === 'POST') {
            return { store: MIRROR_CLINICAL_PLANS_STORE, kind: 'perPatientList', op: 'nested-append', patientId: pid, entityId: planId, key: planKey, arrayField: 'phases', items: asItemDatas(body, tempId) };
        }
        const phaseMatch = path.match(/\/phases\/([^/]+)$/);
        if (planId && phaseMatch && method === 'PATCH') {
            return { store: MIRROR_CLINICAL_PLANS_STORE, kind: 'perPatientList', op: 'nested-update', patientId: pid, entityId: planId, key: planKey, arrayField: 'phases', matchId: phaseMatch[1], matchField: 'id', patch: body || {} };
        }
        if (planId && phaseMatch && method === 'DELETE') {
            return { store: MIRROR_CLINICAL_PLANS_STORE, kind: 'perPatientList', op: 'nested-remove', patientId: pid, entityId: planId, key: planKey, arrayField: 'phases', matchId: phaseMatch[1], matchField: 'id' };
        }
        const phaseItemMatch = path.match(/\/phases\/([^/]+)\/items(?:\/([^/]+))?$/);
        if (planId && phaseItemMatch) {
            if (!phaseItemMatch[2] && method === 'POST') {
                return { store: MIRROR_CLINICAL_PLANS_STORE, kind: 'perPatientList', op: 'nested-append', patientId: pid, entityId: planId, key: planKey, arrayField: 'items', phaseId: phaseItemMatch[1], items: asItemDatas(body, tempId) };
            }
            if (phaseItemMatch[2] && method === 'DELETE') {
                return { store: MIRROR_CLINICAL_PLANS_STORE, kind: 'perPatientList', op: 'nested-remove', patientId: pid, entityId: planId, key: planKey, arrayField: 'items', phaseId: phaseItemMatch[1], matchId: phaseItemMatch[2], matchField: 'id' };
            }
        }
    }

    // Prescriptions
    if (path === '/api/v1/prescriptions' && method === 'POST') {
        const pid = body?.patient_id ?? null;
        return { store: MIRROR_PRESCRIPTIONS_STORE, kind: 'perPatientList', op: 'create', patientId: pid, entityId: tempId, key: `${pid}:${tempId}`, data: { ...(body || {}), id: tempId } };
    }
    if (/^\/api\/v1\/prescriptions\/[^/]+$/.test(path) && method === 'DELETE') {
        return { store: MIRROR_PRESCRIPTIONS_STORE, kind: 'perPatientList', op: 'delete', patientId: null, entityId: segment(path, 'prescriptions'), lookupId: segment(path, 'prescriptions') };
    }

    // Treatments
    if (path === '/api/v1/treatments/tooth_status' && method === 'POST') {
        return { store: MIRROR_TOOTH_STATUS_STORE, kind: 'toothStatus', op: 'tooth-status', patientId: body?.patient_id ?? null, toothNumber: body?.tooth_number ?? body?.tooth ?? null, fields: { condition: body?.condition, ...(body?.status ? { status: body.status } : {}) } };
    }
    if ((path === '/api/v1/treatments/finding' || path === '/api/v1/treatments/symptom') && method === 'POST') {
        if (body?.patient_id != null && (body?.tooth_number ?? body?.tooth) != null && body?.condition) {
            return { store: MIRROR_TOOTH_STATUS_STORE, kind: 'toothStatus', op: 'tooth-status', patientId: body.patient_id, toothNumber: body.tooth_number ?? body.tooth, fields: { condition: body.condition } };
        }
        return null;
    }
    if ((path === '/api/v1/treatments' || path === '/api/v1/treatments/multi-procedure') && method === 'POST') {
        return perPatientCreate(MIRROR_TREATMENTS_STORE, body?.patient_id ?? null, { ...(body || {}), id: tempId });
    }
    const treatmentMatch = path.match(/^\/api\/v1\/treatments\/([^/]+)(?:\/(sessions|materials)(?:\/([^/]+))?)?$/);
    if (treatmentMatch && treatmentMatch[1] !== 'tooth_status' && treatmentMatch[1] !== 'multi-procedure'
        && treatmentMatch[1] !== 'finding' && treatmentMatch[1] !== 'symptom') {
        const treatmentId = treatmentMatch[1];
        const sub = treatmentMatch[2];
        const subId = treatmentMatch[3];
        if (!sub && method === 'PUT') {
            return { store: MIRROR_TREATMENTS_STORE, kind: 'perPatientList', op: 'update', patientId: null, entityId: treatmentId, lookupId: treatmentId, patch: body || {} };
        }
        if (!sub && method === 'DELETE') {
            return { store: MIRROR_TREATMENTS_STORE, kind: 'perPatientList', op: 'delete', patientId: null, entityId: treatmentId, lookupId: treatmentId };
        }
        if (sub === 'sessions' && !subId && method === 'POST') {
            return { store: MIRROR_TREATMENTS_STORE, kind: 'perPatientList', op: 'nested-append', patientId: null, entityId: treatmentId, lookupId: treatmentId, arrayField: 'sessions', items: asItemDatas(body, tempId) };
        }
        if (sub === 'sessions' && subId && method === 'DELETE') {
            return { store: MIRROR_TREATMENTS_STORE, kind: 'perPatientList', op: 'nested-remove', patientId: null, entityId: treatmentId, lookupId: treatmentId, arrayField: 'sessions', matchId: subId, matchField: 'id' };
        }
        if (sub === 'materials' && method === 'POST') {
            return { store: MIRROR_TREATMENTS_STORE, kind: 'perPatientList', op: 'nested-set', patientId: null, entityId: treatmentId, lookupId: treatmentId, arrayField: 'materials', items: Array.isArray(body) ? body : [] };
        }
    }

    // Payments / expenses
    if (path === '/api/v1/payments' && method === 'POST') {
        return globalCreate(MIRROR_PAYMENTS_STORE, { ...(body || {}), id: tempId });
    }
    if (/^\/api\/v1\/payments\/[^/]+$/.test(path) && method === 'DELETE') {
        return globalDelete(MIRROR_PAYMENTS_STORE, segment(path, 'payments'));
    }
    if (path === '/api/v1/expenses' && method === 'POST') {
        return globalCreate(MIRROR_EXPENSES_STORE, { ...(body || {}), id: tempId });
    }
    if (/^\/api\/v1\/expenses\/[^/]+$/.test(path) && method === 'DELETE') {
        return globalDelete(MIRROR_EXPENSES_STORE, segment(path, 'expenses'));
    }

    // Inventory: materials / categories / warehouses / stock
    if (path === '/api/v1/inventory/materials' && method === 'POST') {
        return globalCreate(MIRROR_MATERIALS_STORE, { ...(body || {}), id: tempId });
    }
    if (/^\/api\/v1\/inventory\/materials\/[^/]+$/.test(path) && method === 'PUT') {
        return globalUpdate(MIRROR_MATERIALS_STORE, segment(path, 'materials'), body || {});
    }
    if (/^\/api\/v1\/inventory\/materials\/[^/]+$/.test(path) && method === 'DELETE') {
        return globalDelete(MIRROR_MATERIALS_STORE, segment(path, 'materials'));
    }
    if (path === '/api/v1/inventory/categories' && method === 'POST') {
        return globalCreate(MIRROR_CATEGORIES_STORE, { ...(body || {}), id: tempId });
    }
    if (path === '/api/v1/inventory/warehouses' && method === 'POST') {
        return globalCreate(MIRROR_WAREHOUSES_STORE, { ...(body || {}), id: tempId });
    }
    if (/^\/api\/v1\/inventory\/warehouses\/[^/]+$/.test(path) && method === 'DELETE') {
        return globalDelete(MIRROR_WAREHOUSES_STORE, segment(path, 'warehouses'));
    }
    if (path === '/api/v1/inventory/receive' && method === 'POST') {
        return { store: MIRROR_STOCK_STORE, kind: 'globalList', op: 'stock-adjust', patientId: null, entityId: body?.material_id ?? null, key: String(body?.material_id ?? ''), materialId: body?.material_id, delta: Number(body?.quantity || 0), batchesDelta: 1 };
    }
    if (path === '/api/v1/inventory/consume' && method === 'POST') {
        const adjustments = (Array.isArray(body) ? body : []).map((entry) => ({
            materialId: entry?.material_id,
            delta: -Number(entry?.quantity || 0),
        })).filter((entry) => entry.materialId !== undefined && entry.materialId !== null);
        if (adjustments.length === 0) return null;
        return { store: MIRROR_STOCK_STORE, kind: 'globalList', op: 'stock-adjust-multi', patientId: null, entityId: null, adjustments };
    }

    // Laboratories / lab orders
    if (path === '/api/v1/laboratories' && method === 'POST') {
        return globalCreate(MIRROR_LABORATORIES_STORE, { ...(body || {}), id: tempId });
    }
    if (/^\/api\/v1\/laboratories\/[^/]+$/.test(path) && method === 'PUT') {
        return globalUpdate(MIRROR_LABORATORIES_STORE, segment(path, 'laboratories'), body || {});
    }
    if (/^\/api\/v1\/laboratories\/[^/]+$/.test(path) && method === 'DELETE') {
        return globalDelete(MIRROR_LABORATORIES_STORE, segment(path, 'laboratories'));
    }
    if (path === '/api/v1/lab-orders' && method === 'POST') {
        return globalCreate(MIRROR_LAB_ORDERS_STORE, { ...(body || {}), id: tempId });
    }
    if (/^\/api\/v1\/lab-orders\/[^/]+$/.test(path) && method === 'PUT') {
        return globalUpdate(MIRROR_LAB_ORDERS_STORE, segment(path, 'lab-orders'), body || {});
    }
    if (/^\/api\/v1\/lab-orders\/[^/]+$/.test(path) && method === 'DELETE') {
        return globalDelete(MIRROR_LAB_ORDERS_STORE, segment(path, 'lab-orders'));
    }

    // No mirror store for this write (settings, users, procedures, price
    // lists, notifications, onboarding, financials, lab payments, …):
    // still queued, just with no local view.
    return null;
}

// --- Apply / confirm / revert ---------------------------------------------

export async function applyQueuedWriteToMirror(store, item) {
    if (!store || !item) return { applied: false, mirrorBefore: undefined };
    try {
        const target = resolveWriteTarget(item);
        if (!target) return { applied: false, mirrorBefore: undefined };
        switch (target.op) {
            case 'create': {
                const now = Date.now();
                const datas = target.items ?? (target.data ? [target.data] : []);
                const keys = target.keys ?? (target.key ? [target.key] : []);
                const records = [];
                datas.forEach((data, index) => {
                    const key = keys[index] ?? keys[0];
                    if (!key) return;
                    records.push({ key, data: markPending(data, item, 'create'), updatedAt: now, patientId: target.patientId ?? null });
                });
                if (records.length === 0) return { applied: false, mirrorBefore: undefined };
                await store.putMirrorMany(target.store, records);
                // H6 (PR #391): a create must write its mirrorMeta
                // marker too — readMirrorList is meta-gated, so without
                // it the treatments/prescriptions/sessions of an
                // offline-created patient read back as null (never
                // fetched) even though the records were just written.
                await writeMirrorMeta(store, target.store, target.patientId ?? null, now);
                return { applied: true, mirrorBefore: null };
            }
            case 'update': {
                const record = await loadTargetRecord(store, target);
                if (!record) return { applied: false, mirrorBefore: undefined };
                const mirrorBefore = snapshot(record);
                const data = markPending({ ...record.data, ...(target.patch || {}) }, item, 'update');
                await store.putMirror(target.store, { ...record, data, updatedAt: Date.now() });
                return { applied: true, mirrorBefore };
            }
            case 'delete': {
                const record = await loadTargetRecord(store, target);
                const mirrorBefore = record ? snapshot(record) : null;
                if (record) await store.deleteMirror(target.store, record.key);
                await writeTombstone(store, target.store, target.entityId, item.id);
                return { applied: true, mirrorBefore };
            }
            case 'tooth-status': {
                if (target.patientId === null || target.patientId === undefined || target.toothNumber === null || target.toothNumber === undefined) {
                    return { applied: false, mirrorBefore: undefined };
                }
                const record = await store.getMirror(target.store, patientValueKey(target.patientId));
                if (!record || !Array.isArray(record.data)) return { applied: false, mirrorBefore: undefined };
                const mirrorBefore = snapshot(record);
                const value = [...record.data];
                const index = value.findIndex(
                    (entry) => entry && typeof entry === 'object'
                        && String(entry.tooth_number ?? entry.tooth ?? '') === String(target.toothNumber),
                );
                const fields = { ...(target.fields || {}) };
                if (index >= 0) {
                    value[index] = markPending({ ...value[index], ...fields }, item, 'update');
                } else {
                    value.push(markPending({ tooth_number: target.toothNumber, ...fields }, item, 'create'));
                }
                await store.putMirror(target.store, { ...record, data: value, updatedAt: Date.now() });
                return { applied: true, mirrorBefore };
            }
            case 'stock-adjust': {
                if (target.materialId === undefined || target.materialId === null) {
                    return { applied: false, mirrorBefore: undefined };
                }
                const record = await store.getMirror(target.store, String(target.materialId));
                if (!record) return { applied: false, mirrorBefore: undefined };
                const mirrorBefore = snapshot(record);
                const data = markPending({
                    ...record.data,
                    total_quantity: Math.max(0, Number(record.data.total_quantity || 0) + target.delta),
                    ...(target.batchesDelta
                        ? { batches_count: Number(record.data.batches_count || 0) + target.batchesDelta }
                        : {}),
                }, item, 'update');
                await store.putMirror(target.store, { ...record, data, updatedAt: Date.now() });
                return { applied: true, mirrorBefore };
            }
            case 'stock-adjust-multi': {
                const befores = [];
                let appliedAny = false;
                for (const adjustment of target.adjustments || []) {
                    const record = await store.getMirror(target.store, String(adjustment.materialId));
                    if (!record) continue;
                    befores.push(snapshot(record));
                    const data = markPending({
                        ...record.data,
                        total_quantity: Math.max(0, Number(record.data.total_quantity || 0) + adjustment.delta),
                    }, item, 'update');
                    await store.putMirror(target.store, { ...record, data, updatedAt: Date.now() });
                    appliedAny = true;
                }
                if (!appliedAny) return { applied: false, mirrorBefore: undefined };
                return { applied: true, mirrorBefore: befores };
            }
            case 'nested-append':
            case 'nested-update':
            case 'nested-remove':
            case 'nested-reorder':
            case 'nested-set': {
                return applyNested(store, target, item);
            }
            default:
                return { applied: false, mirrorBefore: undefined };
        }
    } catch {
        return { applied: false, mirrorBefore: undefined };
    }
}

async function applyNested(store, target, item) {
    const record = await loadTargetRecord(store, target);
    if (!record) return { applied: false, mirrorBefore: undefined };
    const mirrorBefore = snapshot(record);
    const data = JSON.parse(JSON.stringify(record.data));
    let container = data;
    if (target.phaseId) {
        const phase = (data.phases || []).find((entry) => String(entry?.id) === String(target.phaseId));
        if (!phase) return { applied: false, mirrorBefore: undefined };
        container = phase;
    }
    const field = target.arrayField;
    if (target.op === 'nested-append') {
        if (!Array.isArray(container[field])) container[field] = [];
        for (const entry of target.items || []) {
            container[field].push(markPending(entry, item, 'create'));
        }
    } else if (target.op === 'nested-set') {
        container[field] = target.items || [];
    } else if (target.op === 'nested-update') {
        if (!Array.isArray(container[field])) return { applied: false, mirrorBefore: undefined };
        const index = container[field].findIndex(
            (entry) => entry && String(entry[target.matchField] ?? '') === String(target.matchId),
        );
        if (index < 0) return { applied: false, mirrorBefore: undefined };
        container[field][index] = markPending({ ...container[field][index], ...(target.patch || {}) }, item, 'update');
    } else if (target.op === 'nested-remove') {
        if (!Array.isArray(container[field])) return { applied: false, mirrorBefore: undefined };
        const before = container[field].length;
        container[field] = container[field].filter(
            (entry) => !(entry && String(entry[target.matchField] ?? '') === String(target.matchId)),
        );
        if (container[field].length === before) return { applied: false, mirrorBefore: undefined };
    } else if (target.op === 'nested-reorder') {
        if (!Array.isArray(container[field])) return { applied: false, mirrorBefore: undefined };
        const order = target.order || [];
        const byId = new Map(container[field].map((entry) => [String(entry?.id), entry]));
        const reordered = [];
        for (const id of order) {
            const entry = byId.get(String(id));
            if (entry) reordered.push(entry);
        }
        for (const entry of container[field]) {
            if (!order.map(String).includes(String(entry?.id))) reordered.push(entry);
        }
        container[field] = reordered;
    }
    const updated = markPending(data, item, 'update');
    await store.putMirror(target.store, { ...record, data: updated, updatedAt: Date.now() });
    return { applied: true, mirrorBefore };
}

/** Server records usable for replacing temp records after a create confirms. */
function extractServerRecords(serverData) {
    if (Array.isArray(serverData)) {
        return serverData.filter((entry) => entry && typeof entry === 'object' && entry.id !== undefined && entry.id !== null);
    }
    if (serverData && typeof serverData === 'object') {
        if (Array.isArray(serverData.items)) {
            return serverData.items.filter((entry) => entry && typeof entry === 'object' && entry.id !== undefined && entry.id !== null);
        }
        if (serverData.id !== undefined && serverData.id !== null) return [serverData];
        if (serverData.data && typeof serverData.data === 'object' && serverData.data.id != null) return [serverData.data];
    }
    return [];
}

/** The server record for an update confirm, when it is recognisably the same entity. */
function usableServerRecord(serverData, recordData) {
    if (!serverData || typeof serverData !== 'object' || Array.isArray(serverData)) return null;
    if (serverData.id !== undefined && serverData.id !== null
        && recordData && String(serverData.id) === String(recordData.id)) {
        return serverData;
    }
    return null;
}

export async function confirmPendingMirrorWrite(store, item, serverData) {
    if (!store || !item) return false;
    try {
        const target = resolveWriteTarget(item);
        if (!target) return false;
        switch (target.op) {
            case 'create': {
                const keys = target.keys ?? (target.key ? [target.key] : []);
                for (const key of keys) {
                    try {
                        await store.deleteMirror(target.store, key);
                    } catch {
                        // ignore
                    }
                }
                const serverRecords = extractServerRecords(serverData);
                if (serverRecords.length > 0) {
                    const now = Date.now();
                    const records = serverRecords.map((recordData) => {
                        const id = recordData.id;
                        const key = target.kind === 'perPatientList' ? `${target.patientId}:${id}` : String(id);
                        return { key, data: recordData, updatedAt: now, patientId: target.patientId ?? null };
                    });
                    await store.putMirrorMany(target.store, records);
                }
                return true;
            }
            case 'update': {
                const record = await loadTargetRecord(store, target);
                if (!record) return false;
                const merged = usableServerRecord(serverData, record.data);
                const data = stripPending({ ...record.data, ...(merged || {}) });
                await store.putMirror(target.store, { ...record, data, updatedAt: Date.now() });
                return true;
            }
            case 'delete': {
                await clearTombstone(store, target.store, target.entityId);
                return true;
            }
            case 'tooth-status': {
                if (target.patientId === null || target.patientId === undefined) return false;
                const record = await store.getMirror(target.store, patientValueKey(target.patientId));
                if (!record || !Array.isArray(record.data)) return false;
                const value = record.data.map((entry) => {
                    if (!entry || entry._queueId !== item.id) return entry;
                    const serverEntry = serverData && typeof serverData === 'object' && !Array.isArray(serverData)
                        && String(serverData.tooth_number ?? serverData.tooth ?? '') === String(entry.tooth_number ?? entry.tooth ?? '')
                        ? serverData : null;
                    return stripPending({ ...entry, ...(serverEntry || {}) });
                });
                await store.putMirror(target.store, { ...record, data: value, updatedAt: Date.now() });
                return true;
            }
            case 'stock-adjust': {
                const record = await store.getMirror(target.store, String(target.materialId));
                if (!record) return false;
                await store.putMirror(target.store, { ...record, data: stripPending(record.data), updatedAt: Date.now() });
                return true;
            }
            case 'stock-adjust-multi': {
                let confirmed = false;
                for (const adjustment of target.adjustments || []) {
                    const record = await store.getMirror(target.store, String(adjustment.materialId));
                    if (!record) continue;
                    await store.putMirror(target.store, { ...record, data: stripPending(record.data), updatedAt: Date.now() });
                    confirmed = true;
                }
                return confirmed;
            }
            case 'nested-append':
            case 'nested-update':
            case 'nested-remove':
            case 'nested-reorder':
            case 'nested-set': {
                const record = await loadTargetRecord(store, target);
                if (!record) return false;
                const data = stripPendingDeep(record.data, item.id);
                await store.putMirror(target.store, { ...record, data, updatedAt: Date.now() });
                return true;
            }
            default:
                return false;
        }
    } catch {
        return false;
    }
}

export async function revertPendingMirrorWrite(store, item) {
    if (!store || !item || item.mirrorBefore === undefined) return false;
    try {
        const target = resolveWriteTarget(item);
        if (!target) return false;
        if (target.op === 'delete') {
            await clearTombstone(store, target.store, target.entityId);
        }
        if (item.mirrorBefore === null) {
            // The apply created temp record(s): remove them.
            const keys = target.keys ?? (target.key ? [target.key] : []);
            for (const key of keys) {
                try {
                    await store.deleteMirror(target.store, key);
                } catch {
                    // ignore
                }
            }
            return true;
        }
        if (Array.isArray(item.mirrorBefore)) {
            for (const envelope of item.mirrorBefore) {
                if (envelope?.key) {
                    try {
                        await store.putMirror(target.store, envelope);
                    } catch {
                        // ignore
                    }
                }
            }
            return true;
        }
        if (item.mirrorBefore?.key) {
            await store.putMirror(target.store, item.mirrorBefore);
            return true;
        }
        return false;
    } catch {
        return false;
    }
}

/**
 * Remove every pending mirror trace of one queue item: temp records
 * tagged with its queue id (including nested sub-items appended by it)
 * and its delete tombstones. Used by discard/collapse when no
 * mirrorBefore snapshot exists (items queued before Phase B), and to
 * clean up dependents of a collapsed create. Best-effort, never throws.
 */
export async function removePendingMirrorForQueue(store, queueId) {
    if (!store || !queueId) return 0;
    let removed = 0;
    try {
        for (const storeName of MIRROR_STORES) {
            if (storeName === MIRROR_META_STORE) continue;
            const records = await store.listMirror(storeName);
            for (const record of records || []) {
                const key = String(record?.key || '');
                const data = record?.data;
                // A whole record is removed ONLY when the record itself
                // is the pending create (its key or its id is the temp
                // id). A record merely TAGGED with the queue id — a
                // server record carrying a pending update, or a parent
                // carrying a pending nested append — must survive: only
                // its tagged sub-items go, and its own pending flags
                // are stripped (the next server GET repairs the values;
                // exact revert needs the mirrorBefore snapshot, which
                // this path is for when it does not exist).
                const isTempRecord = key.includes(`offline:${queueId}`)
                    || (typeof data?.id === 'string' && data.id.startsWith('offline:') && data._queueId === queueId);
                if (isTempRecord) {
                    try {
                        await store.deleteMirror(storeName, record.key);
                        removed += 1;
                    } catch {
                        // ignore
                    }
                    continue;
                }
                if (data && typeof data === 'object') {
                    const cleaned = dropQueuedSubItems(data, queueId);
                    if (cleaned.dropped || data._queueId === queueId) {
                        const nextData = data._queueId === queueId ? stripPending(cleaned.value) : cleaned.value;
                        try {
                            await store.putMirror(storeName, { ...record, data: nextData, updatedAt: Date.now() });
                            removed += 1;
                        } catch {
                            // ignore
                        }
                    }
                }
            }
        }
        const metas = await store.listMirror(MIRROR_META_STORE);
        for (const meta of metas || []) {
            if (typeof meta?.key === 'string' && meta.key.startsWith('tombstone:') && meta.queueId === queueId) {
                try {
                    await store.deleteMirror(MIRROR_META_STORE, meta.key);
                    removed += 1;
                } catch {
                    // ignore
                }
            }
        }
    } catch {
        // best-effort
    }
    return removed;
}

/** Drop sub-items tagged with one queue id from a record's arrays (nested appends). */
function dropQueuedSubItems(value, queueId) {
    if (Array.isArray(value)) {
        let dropped = false;
        const kept = [];
        for (const entry of value) {
            if (entry && typeof entry === 'object' && entry._queueId === queueId) {
                dropped = true;
                continue;
            }
            const nested = dropQueuedSubItems(entry, queueId);
            dropped = dropped || nested.dropped;
            kept.push(nested.value);
        }
        return { value: kept, dropped };
    }
    if (value && typeof value === 'object') {
        let dropped = false;
        const out = {};
        for (const [key, entry] of Object.entries(value)) {
            const nested = dropQueuedSubItems(entry, queueId);
            dropped = dropped || nested.dropped;
            out[key] = nested.value;
        }
        return { value: out, dropped };
    }
    return { value, dropped: false };
}
