// Conflict review — Phase C. What happens when the server rejects a
// queued mutation with 409/422.
//
// CONFLICT RULE (established in Phase A/B, implemented here — never
// silently auto-merge, never silently drop):
//   * Reads: server-wins (a fresh server response overwrites the cache).
//   * Queued mutations: last-write-wins in FIFO order. Each item is
//     replayed exactly as recorded.
//   * A 409/422 rejection marks the item FAILED + NEEDS-REVIEW (see
//     syncEngine.js: the engine also captures the CURRENT server
//     version of the record with a best-effort GET, stored on the item
//     as `serverVersion`). The change stays queued until the USER
//     decides — the client never auto-overwrites server data and never
//     drops the rejected change on its own.
//   * This is absolute for clinical and financial records (kinds below):
//     a tooth status, care session, clinical finding/procedure/plan,
//     prescription, treatment, payment, expense or salary record in
//     conflict is NEVER merged by code. Other kinds follow the same
//     flagging path (one rule everywhere beats a per-kind maze).
//
// THE USER'S THREE CHOICES (surfaced in PendingSyncBadge):
//   1. Retry — replay the queued change as recorded against the
//      current server state (retryConflictedItem). It may succeed if
//      the server state moved on (e.g. the conflicting record was
//      changed back or deleted elsewhere); if it 409s again it is
//      flagged again with a fresh server version.
//   2. Keep server version — discard the local change AND write the
//      captured server version into the mirror (keepServerVersion), so
//      the local view matches the server exactly.
//   3. Discard the local change — discardOutboxItem (the plain discard):
//      the pending mirror record reverts to its pre-write snapshot.
// A conflicted CREATE has no server version to keep (POSTs never fetch
// one — a collection GET is not a record), so choice 2 is not offered
// for creates; the panel says the server rejected the create.

import { discardOutboxItem, dispatchOfflineQueueChanged } from './queueable';
import { mirrorGetResponse } from './mirror';

/** Entity kinds whose records are clinical (never auto-merged). */
export const CLINICAL_ENTITY_KINDS = new Set([
    'tooth-status',
    'tooth-finding',
    'tooth-symptom',
    'clinical-finding',
    'clinical-procedure',
    'clinical-work-item',
    'clinical-plan',
    'clinical-plan-phase',
    'clinical-plan-item',
    'clinical-attachment-link',
    'clinical-charge',
    'care-session',
    'care-session-step',
    'care-session-observation',
    'care-session-procedure',
    'care-session-draft',
    'treatment',
    'treatment-session',
    'prescription',
]);

/** Entity kinds whose records are financial (never auto-merged). */
export const FINANCIAL_ENTITY_KINDS = new Set([
    'payment',
    'expense',
    'salary-payment',
    'staff-compensation',
    'subscription-payment',
    'lab-payment',
]);

/**
 * Classify a conflicted outbox item: 'clinical' | 'financial' | 'other'.
 * Pure and unit-tested.
 */
export function classifyConflict(item) {
    const kind = item?.entityKind;
    if (CLINICAL_ENTITY_KINDS.has(kind)) return 'clinical';
    if (FINANCIAL_ENTITY_KINDS.has(kind)) return 'financial';
    return 'other';
}

/**
 * Best-effort fetch of the current server version of the record a
 * queued item addresses. Only PUT/PATCH/DELETE items have a single
 * record URL to fetch (a POST create has none — a collection GET is not
 * a record). Uses the injected axios instance (api.request, the same
 * shape the engine replays through) so Bearer/refresh apply. Returns
 * the unwrapped record, or null when it cannot be fetched (404, auth,
 * network, unserialisable, or too large to store). Never throws.
 */
export async function fetchServerVersion(api, item) {
    try {
        if (!api || typeof api.request !== 'function') return null;
        const method = (item?.method || '').toUpperCase();
        if (method !== 'PUT' && method !== 'PATCH' && method !== 'DELETE') return null;
        if (!item?.url || typeof item.url !== 'string') return null;
        // A temp id in the URL means the record never reached the server.
        if (item.url.includes('offline:')) return null;
        const response = await api.request({ method: 'get', url: item.url, _allowOffline: true });
        const data = response?.data ?? null;
        if (data === null || data === undefined) return null;
        // Keep the stored version bounded: a record is small; a list or
        // a huge payload is not a usable "server version" for review.
        let serialised;
        try {
            serialised = JSON.parse(JSON.stringify(data));
        } catch {
            return null;
        }
        if (Array.isArray(serialised) && serialised.length > 50) return null;
        try {
            if (JSON.stringify(serialised).length > 50000) return null;
        } catch {
            return null;
        }
        return serialised;
    } catch {
        return null;
    }
}

/**
 * Choice 1 — retry a conflicted item: put it back to 'pending' with
 * its review flags cleared so the next flush replays it as recorded.
 * Returns false when the item is not a failed queued item.
 */
export async function retryConflictedItem(store, id) {
    try {
        const item = await store.getOutbox(id);
        if (!item || item.status !== 'failed') return false;
        await store.updateOutbox(id, {
            status: 'pending',
            lastError: null,
            failedAt: null,
            needsReview: false,
            serverVersion: null,
            conflictKind: null,
            conflictAt: null,
        });
        dispatchOfflineQueueChanged({ ...item, status: 'pending' }, 'retried');
        return true;
    } catch {
        return false;
    }
}

/**
 * Choice 2 — keep the server version: discard the queued local change
 * (mirror reverts to its pre-write snapshot) and then write the
 * captured server version into the mirror through the normal
 * write-through path, so the local view matches the server exactly.
 * Returns false when there is no captured server version to keep.
 */
export async function keepServerVersion(store, id) {
    try {
        const item = await store.getOutbox(id);
        if (!item || !item.serverVersion) return false;
        const serverVersion = item.serverVersion;
        const url = item.url;
        await discardOutboxItem(store, id);
        await mirrorGetResponse(store, { method: 'get', url }, serverVersion);
        return true;
    } catch {
        return false;
    }
}

/**
 * Summarise a record (local queued body or captured server version)
 * for the review UI: up to `maxFields` top-level scalar fields as
 * `{ key, value }` pairs. Internal/offline bookkeeping fields are
 * skipped; objects/arrays are shown as a short count, never dumped.
 */
export function summariseRecord(value, maxFields = 6) {
    if (!value || typeof value !== 'object') return [];
    const skip = new Set([
        '_pending', '_queueId', '_pendingKind', '_offlineCached', '_cachedAt',
        'tenant_id', 'created_by', 'updated_by',
    ]);
    const pairs = [];
    for (const [key, entry] of Object.entries(value)) {
        if (pairs.length >= maxFields) break;
        if (skip.has(key)) continue;
        if (entry === null || entry === undefined) continue;
        if (typeof entry === 'string' || typeof entry === 'number' || typeof entry === 'boolean') {
            pairs.push({ key, value: String(entry) });
        } else if (Array.isArray(entry)) {
            pairs.push({ key, value: `(${entry.length} عناصر)` });
        } else if (typeof entry === 'object') {
            const id = entry.id ?? entry.name ?? null;
            pairs.push({ key, value: id !== null ? String(id) : '(قيمة مركّبة)' });
        }
    }
    return pairs;
}
