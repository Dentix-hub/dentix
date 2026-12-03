// Durable offline storage for the Dentix Capacitor app.
//
// CONFLICT RULE (see also syncEngine.js and OFFLINE_INTEGRATION_PATCH.md):
//   * Reads: server-wins. A fresh server response overwrites the read cache.
//   * Queued mutations: last-write-wins in FIFO order. Each queued mutation
//     is replayed to the server exactly as recorded; if the server rejects
//     one with 409/422 it stays queued as FAILED for the user to resolve —
//     the client NEVER auto-overwrites server data.
//
// SCOPE: Capacitor native mode ONLY. Every public helper in this folder is
// a no-op (or returns null/empty) on the plain web, so the web app at
// dentixs.app / the HF Space behaves exactly as before. The gate is
// isCapacitorNative() (Capacitor.isNativePlatform()).
//
// WHY RAW IndexedDB: no IndexedDB library is installed (no idb /
// localForage / Dexie in package.json) and the task requires minimal new
// dependencies, so this file wraps the platform API directly. The service
// worker CANNOT provide offline API behaviour here: /api is NetworkOnly in
// src/pwa/sw.js and the fetch handler ignores cross-origin requests, while
// the Capacitor app talks cross-origin (https://localhost app ->
// dentix-dentix.hf.space API). The offline layer therefore lives in the
// app layer (axios + this durable store), not in the SW.
//
// PERSISTENCE GUARANTEE: the outbox is APPEND-ONLY until the server
// confirms an item. Items are removed ONLY after a 2xx replay (see
// syncEngine.flushOutbox). IndexedDB on the Android WebView persists in
// the app's data directory and survives app restarts. If IndexedDB is
// unavailable (private mode, quota, blocked open) the store falls back to
// an in-memory backend and reports backendName === 'memory' — in that
// mode queued items do NOT survive a restart, and the UI must say so.
// That fallback is honest, not silent: callers can read backendName.
//
// TESTABILITY: the store is backend-pluggable. Production uses the
// IndexedDB backend; tests use the memory backend (jsdom ships no
// IndexedDB and no fake-indexeddb is installed). The logic (FIFO order,
// drop-only-on-2xx, append-only) lives in the store/sync engine, not in
// the backend, so memory-backend tests exercise the real guarantees.

export const OFFLINE_DB_NAME = 'dentix-offline';
// Version 2 adds the local data mirror stores (see mirror.js). The v1
// stores (outbox + readCache) are left untouched by the upgrade, so
// queued writes and cached lists survive the upgrade with no migration.
export const OFFLINE_DB_VERSION = 2;
export const OUTBOX_STORE = 'outbox';
export const READ_CACHE_STORE = 'readCache';

/**
 * Local data mirror stores (Phase A). Every mirror store holds envelope
 * records `{ key, data, updatedAt, patientId }` with keyPath 'key' — the
 * mirror layer (mirror.js) computes keys, so the store layer stays
 * generic. `mirrorMeta` records per-collection sync markers
 * `{ key, updatedAt }` so a read can tell "fetched and empty" apart
 * from "never fetched". See mirror.js for the collection registry.
 */
export const MIRROR_META_STORE = 'mirrorMeta';
export const MIRROR_PATIENTS_STORE = 'mirrorPatients';
export const MIRROR_APPOINTMENTS_STORE = 'mirrorAppointments';
export const MIRROR_NEXT_VISIT_REQUESTS_STORE = 'mirrorNextVisitRequests';
export const MIRROR_TREATMENTS_STORE = 'mirrorTreatments';
export const MIRROR_TOOTH_STATUS_STORE = 'mirrorToothStatus';
export const MIRROR_CLINICAL_WORKSPACE_STORE = 'mirrorClinicalWorkspace';
export const MIRROR_CLINICAL_WORK_ITEMS_STORE = 'mirrorClinicalWorkItems';
export const MIRROR_CARE_SESSIONS_STORE = 'mirrorCareSessions';
export const MIRROR_CLINICAL_PLANS_STORE = 'mirrorClinicalPlans';
export const MIRROR_PRESCRIPTIONS_STORE = 'mirrorPrescriptions';
export const MIRROR_PAYMENTS_STORE = 'mirrorPayments';
export const MIRROR_EXPENSES_STORE = 'mirrorExpenses';
export const MIRROR_MATERIALS_STORE = 'mirrorMaterials';
export const MIRROR_STOCK_STORE = 'mirrorStock';
export const MIRROR_CATEGORIES_STORE = 'mirrorCategories';
export const MIRROR_WAREHOUSES_STORE = 'mirrorWarehouses';
export const MIRROR_LAB_ORDERS_STORE = 'mirrorLabOrders';
export const MIRROR_LABORATORIES_STORE = 'mirrorLaboratories';

export const MIRROR_STORES = [
    MIRROR_META_STORE,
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
];

// Per-patient mirror stores: records carry a `patientId` field indexed
// here so a patient's clinical records can be listed without scanning
// other patients' data (the memory backend filters in JS instead).
export const MIRROR_PER_PATIENT_STORES = [
    MIRROR_TREATMENTS_STORE,
    MIRROR_CLINICAL_WORK_ITEMS_STORE,
    MIRROR_CARE_SESSIONS_STORE,
    MIRROR_CLINICAL_PLANS_STORE,
    MIRROR_PRESCRIPTIONS_STORE,
];

/**
 * One queued mutation. `body` is JSON-safe (see queueable.js
 * serialiseRequestBody); the Authorization token is NEVER stored here —
 * it is re-attached at replay time from current storage by the normal
 * axios request interceptor, because tokens rotate.
 *
 * @typedef {Object} OutboxItem
 * @property {string} id            unique id (crypto.randomUUID)
 * @property {number} createdAt     ms epoch; FIFO order key
 * @property {string} method        POST | PUT | PATCH | DELETE
 * @property {string} url           path only, no host (e.g. /api/v1/appointments)
 * @property {Object} headers       extra headers to replay (never Authorization)
 * @property {*}      body          serialised body (JSON-safe) or null
 * @property {string} bodyKind      'empty' | 'json' | 'text' | 'form' | 'urlencoded'
 * @property {string} label         human-readable label, e.g. 'حجز موعد جديد'
 * @property {string} entityKind    'appointment' | 'patient' | 'payment' | ...
 * @property {string|null} entityId server id from the URL, if any
 * @property {'pending'|'failed'} status
 * @property {number} retryCount
 * @property {string|null} lastError
 * @property {number|null} failedAt ms epoch of last failed replay
 */

export function newOutboxId() {
    try {
        if (typeof globalThis !== 'undefined' && globalThis.crypto?.randomUUID) {
            return globalThis.crypto.randomUUID();
        }
    } catch {
        // fall through to the Math.random fallback below
    }
    return `offline-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

// ---------------------------------------------------------------------------
// IndexedDB backend (raw platform API, no library)
// ---------------------------------------------------------------------------

function openIndexedDb() {
    return new Promise((resolve, reject) => {
        if (typeof indexedDB === 'undefined') {
            reject(new Error('IndexedDB unavailable'));
            return;
        }
        let request;
        try {
            request = indexedDB.open(OFFLINE_DB_NAME, OFFLINE_DB_VERSION);
        } catch (error) {
            reject(error);
            return;
        }
        request.onupgradeneeded = () => {
            const db = request.result;
            if (!db.objectStoreNames.contains(OUTBOX_STORE)) {
                const outbox = db.createObjectStore(OUTBOX_STORE, { keyPath: 'id' });
                outbox.createIndex('by-createdAt', 'createdAt', { unique: false });
            }
            if (!db.objectStoreNames.contains(READ_CACHE_STORE)) {
                db.createObjectStore(READ_CACHE_STORE, { keyPath: 'key' });
            }
            // Local data mirror (v2): one store per collection, all with
            // keyPath 'key' holding `{ key, data, updatedAt, patientId }`
            // envelopes. Old stored data is untouched — the v1 stores are
            // created above only when missing, and no store is deleted or
            // reshaped, so the upgrade needs no data migration.
            for (const storeName of MIRROR_STORES) {
                if (!db.objectStoreNames.contains(storeName)) {
                    const mirrorStore = db.createObjectStore(storeName, { keyPath: 'key' });
                    if (storeName === MIRROR_PATIENTS_STORE) {
                        // Patient search index: name / phone / file number.
                        // IndexedDB indexes only do exact/prefix matches,
                        // so substring search scans the (clinic-scale) list
                        // in JS (see mirror.js searchMirrorPatients); the
                        // indexes exist for exact/prefix lookups and keep
                        // the searched fields indexed at the storage layer.
                        mirrorStore.createIndex('by-name', 'data.name', { unique: false });
                        mirrorStore.createIndex('by-phone', 'data.phone', { unique: false });
                        mirrorStore.createIndex('by-fileNumber', 'data.file_number', { unique: false });
                    }
                    if (MIRROR_PER_PATIENT_STORES.includes(storeName)) {
                        mirrorStore.createIndex('by-patientId', 'patientId', { unique: false });
                    }
                }
            }
        };
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error || new Error('IndexedDB open failed'));
        request.onblocked = () => reject(new Error('IndexedDB open blocked'));
    });
}

function idbRequest(request) {
    return new Promise((resolve, reject) => {
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error || new Error('IndexedDB request failed'));
    });
}

function withStore(db, storeName, mode, run) {
    const tx = db.transaction(storeName, mode);
    const store = tx.objectStore(storeName);
    const result = run(store);
    return Promise.all([
        result,
        new Promise((resolve, reject) => {
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error || new Error('IndexedDB transaction failed'));
            tx.onabort = () => reject(tx.error || new Error('IndexedDB transaction aborted'));
        }),
    ]).then(([value]) => value);
}

class IndexedDbBackend {
    constructor(db) {
        this.db = db;
        this.name = 'indexeddb';
    }

    async enqueueOutbox(item) {
        await withStore(this.db, OUTBOX_STORE, 'readwrite', (store) => idbRequest(store.add(item)));
        return item;
    }

    async listOutbox() {
        const items = await withStore(this.db, OUTBOX_STORE, 'readonly', (store) => {
            // FIFO: createdAt ascending via the index. createdAt is ms epoch;
            // two items in the same millisecond keep insertion order through
            // the index only approximately — ids are random, so callers sort
            // by (createdAt, id) deterministically below as a tie-break.
            const index = store.index('by-createdAt');
            return idbRequest(index.getAll());
        });
        return [...items].sort((a, b) => (a.createdAt - b.createdAt) || (a.id < b.id ? -1 : 1));
    }

    async getOutbox(id) {
        return withStore(this.db, OUTBOX_STORE, 'readonly', (store) => idbRequest(store.get(id)));
    }

    async updateOutbox(id, patch) {
        const existing = await this.getOutbox(id);
        if (!existing) return null;
        const updated = { ...existing, ...patch };
        await withStore(this.db, OUTBOX_STORE, 'readwrite', (store) => idbRequest(store.put(updated)));
        return updated;
    }

    async removeOutbox(id) {
        await withStore(this.db, OUTBOX_STORE, 'readwrite', (store) => idbRequest(store.delete(id)));
    }

    async countOutbox() {
        return withStore(this.db, OUTBOX_STORE, 'readonly', (store) => idbRequest(store.count()));
    }

    async clearOutbox() {
        await withStore(this.db, OUTBOX_STORE, 'readwrite', (store) => idbRequest(store.clear()));
    }

    async putReadCache(entry) {
        await withStore(this.db, READ_CACHE_STORE, 'readwrite', (store) => idbRequest(store.put(entry)));
        return entry;
    }

    async getReadCache(key) {
        const entry = await withStore(this.db, READ_CACHE_STORE, 'readonly', (store) => idbRequest(store.get(key)));
        return entry ?? null;
    }

    async clearReadCache() {
        await withStore(this.db, READ_CACHE_STORE, 'readwrite', (store) => idbRequest(store.clear()));
    }

    // --- Local data mirror (generic envelope records) -------------------
    // Mirror records are `{ key, data, updatedAt, patientId }`. All
    // mirror stores share keyPath 'key'; the mirror layer computes keys.

    async putMirror(storeName, record) {
        await withStore(this.db, storeName, 'readwrite', (store) => idbRequest(store.put(record)));
        return record;
    }

    async putMirrorMany(storeName, records) {
        if (!records.length) return [];
        await withStore(this.db, storeName, 'readwrite', (store) =>
            Promise.all(records.map((record) => idbRequest(store.put(record)))));
        return records;
    }

    async getMirror(storeName, key) {
        const record = await withStore(this.db, storeName, 'readonly', (store) => idbRequest(store.get(key)));
        return record ?? null;
    }

    async listMirror(storeName) {
        return withStore(this.db, storeName, 'readonly', (store) => idbRequest(store.getAll()));
    }

    async listMirrorByPatient(storeName, patientId) {
        const records = await withStore(this.db, storeName, 'readonly', (store) => {
            if (store.indexNames.contains('by-patientId')) {
                return idbRequest(store.index('by-patientId').getAll(patientId));
            }
            return idbRequest(store.getAll());
        });
        return records.filter((record) => record.patientId === patientId);
    }

    async deleteMirror(storeName, key) {
        await withStore(this.db, storeName, 'readwrite', (store) => idbRequest(store.delete(key)));
    }

    async clearMirror(storeName) {
        await withStore(this.db, storeName, 'readwrite', (store) => idbRequest(store.clear()));
    }

    close() {
        try {
            this.db.close();
        } catch {
            // ignore
        }
    }
}

// ---------------------------------------------------------------------------
// Memory backend — tests (jsdom has no IndexedDB) and fallback when the
// platform store cannot be opened. Same interface, same ordering rules.
// A memory store does NOT survive a restart; its backendName says so.
// ---------------------------------------------------------------------------

export class MemoryOfflineBackend {
    constructor() {
        this.name = 'memory';
        this.outbox = new Map();
        this.readCache = new Map();
        this.mirror = new Map();
    }

    _mirrorStore(storeName) {
        if (!this.mirror.has(storeName)) this.mirror.set(storeName, new Map());
        return this.mirror.get(storeName);
    }

    async enqueueOutbox(item) {
        this.outbox.set(item.id, { ...item });
        return item;
    }

    async listOutbox() {
        return [...this.outbox.values()].sort(
            (a, b) => (a.createdAt - b.createdAt) || (a.id < b.id ? -1 : 1),
        );
    }

    async getOutbox(id) {
        return this.outbox.get(id) ?? null;
    }

    async updateOutbox(id, patch) {
        const existing = this.outbox.get(id);
        if (!existing) return null;
        const updated = { ...existing, ...patch };
        this.outbox.set(id, updated);
        return updated;
    }

    async removeOutbox(id) {
        this.outbox.delete(id);
    }

    async countOutbox() {
        return this.outbox.size;
    }

    async clearOutbox() {
        this.outbox.clear();
    }

    async putReadCache(entry) {
        this.readCache.set(entry.key, { ...entry });
        return entry;
    }

    async getReadCache(key) {
        return this.readCache.get(key) ?? null;
    }

    async clearReadCache() {
        this.readCache.clear();
    }

    async putMirror(storeName, record) {
        this._mirrorStore(storeName).set(record.key, { ...record });
        return record;
    }

    async putMirrorMany(storeName, records) {
        const store = this._mirrorStore(storeName);
        for (const record of records) store.set(record.key, { ...record });
        return records;
    }

    async getMirror(storeName, key) {
        return this._mirrorStore(storeName).get(key) ?? null;
    }

    async listMirror(storeName) {
        return [...this._mirrorStore(storeName).values()];
    }

    async listMirrorByPatient(storeName, patientId) {
        return [...this._mirrorStore(storeName).values()]
            .filter((record) => record.patientId === patientId);
    }

    async deleteMirror(storeName, key) {
        this._mirrorStore(storeName).delete(key);
    }

    async clearMirror(storeName) {
        this._mirrorStore(storeName).clear();
    }

    close() {
        // nothing to close
    }
}

/**
 * Create the offline store. Options:
 *   backend: an object implementing the backend interface above (tests
 *     pass `new MemoryOfflineBackend()`). When omitted, the IndexedDB
 *     backend is opened; if that fails, a memory backend is used instead
 *     and backendName === 'memory' (callers MUST surface that the queue
 *     will not survive a restart in that case).
 *   onFallback: optional callback(error) invoked when IndexedDB is
 *     unavailable and the memory fallback is used.
 *
 * The returned store is a singleton per call — callers should keep one
 * instance (see `getOfflineStore()` below).
 */
export async function createOfflineStore({ backend = null, onFallback = null } = {}) {
    let active = backend;
    if (!active) {
        try {
            const db = await openIndexedDb();
            active = new IndexedDbBackend(db);
        } catch (error) {
            try {
                onFallback?.(error);
            } catch {
                // a broken fallback hook must never break the store
            }
            active = new MemoryOfflineBackend();
        }
    }

    return {
        backendName: active.name,

        enqueueOutbox: (item) => active.enqueueOutbox(item),
        listOutbox: () => active.listOutbox(),
        getOutbox: (id) => active.getOutbox(id),
        updateOutbox: (id, patch) => active.updateOutbox(id, patch),
        removeOutbox: (id) => active.removeOutbox(id),
        countOutbox: () => active.countOutbox(),
        clearOutbox: () => active.clearOutbox(),

        putReadCache: (entry) => active.putReadCache(entry),
        getReadCache: (key) => active.getReadCache(key),
        clearReadCache: () => active.clearReadCache(),

        putMirror: (storeName, record) => active.putMirror(storeName, record),
        putMirrorMany: (storeName, records) => active.putMirrorMany(storeName, records),
        getMirror: (storeName, key) => active.getMirror(storeName, key),
        listMirror: (storeName) => active.listMirror(storeName),
        listMirrorByPatient: (storeName, patientId) => active.listMirrorByPatient(storeName, patientId),
        deleteMirror: (storeName, key) => active.deleteMirror(storeName, key),
        clearMirror: (storeName) => active.clearMirror(storeName),

        close: () => active.close(),
    };
}

// Module-level singleton: one store (one IndexedDB connection) per app
// lifetime. The apiClient patch and useOfflineSync both use this.
let singletonPromise = null;

/**
 * The shared offline store. Opens IndexedDB on first call; if the
 * platform store cannot be opened it falls back to memory (backendName
 * === 'memory') and logs the fallback — the queue then does NOT survive
 * a restart, which PendingSyncBadge surfaces.
 */
export function getOfflineStore({ onFallback = null } = {}) {
    if (!singletonPromise) {
        singletonPromise = createOfflineStore({
            onFallback: (error) => {
                try {
                    console.warn('[Offline] IndexedDB unavailable, using memory outbox (will NOT survive restart):', error?.message || error);
                } catch {
                    // ignore
                }
                onFallback?.(error);
            },
        });
    }
    return singletonPromise;
}

/** Test-only: drop the cached singleton so a fresh store can be opened. */
export function resetOfflineStoreForTests() {
    singletonPromise = null;
}
