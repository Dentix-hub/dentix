// Queueability rules + queued-response contract for the offline outbox.
//
// Phase B (full write queue): EVERY mutation the app can perform is
// queueable offline in Capacitor mode EXCEPT the deny-list in
// NON_QUEUEABLE_PATTERNS below (auth, AI/live-only calls, backups,
// previews, single-use codes, push registration, destructive admin).
// The interceptor in apiClient.js is generic — it queues any request
// classifyWrite() approves — so coverage lives HERE, in the rules, the
// labels, and the outbox-item fields (params, tempId, dependsOn).
//
// This module is mostly pure (no axios, no IndexedDB, no React) so it
// can be unit-tested in isolation. The exceptions are the async
// store-taking helpers at the bottom (collapseEnqueue,
// resolveDependentsAfterConfirm, discardOutboxItem): they need the
// outbox to collapse/merge items and to rewrite temp ids after a
// create confirms, so they take the store as an argument. They never
// import apiClient or the sync engine (no import cycle).
//
// TEMP IDS + DEPENDENCIES (Phase B):
//   A queued CREATE has no server id until sync confirms it. The
//   queued response therefore carries `tempId: 'offline:<queueId>'`
//   (see createQueuedResponse) and the outbox item carries the same
//   tempId. Screens MUST use that temp id — never invent an id — when
//   they chain a second write off a queued create (e.g. a payment for
//   a patient created offline). The queue detects temp ids in the URL,
//   body and params of later writes and records `dependsOn` (the
//   queue ids of the still-queued creates it references, as an array).
//   The sync engine resolves the dependencies at flush time: when a
//   prerequisite create confirms, every dependent item has its temp
//   references rewritten to the real server id (see
//   resolveDependentsAfterConfirm). A dependent is NEVER sent
//   while its prerequisite is still queued, and NEVER sent referencing
//   a temp id — if the prerequisite is gone without a server id (it
//   failed, or the user discarded it) the dependent is marked FAILED
//   with a loud error instead of being silently dropped or sent with
//   a bogus id.
//
// COLLAPSE RULES (applied at enqueue time, see collapseEnqueue):
//   * update (PUT/PATCH) of a still-queued create → MERGED into the
//     create item's body (one network call; the mirror record is
//     rebuilt from the merged body). Only JSON-object bodies merge;
//     anything else stays a dependent item.
//   * delete of a still-queued create → COLLAPSED: the create (and
//     every item depending on it) is removed from the outbox and its
//     pending mirror record reverted. The server never saw the record,
//     so nothing needs to be sent at all. The delete call still
//     resolves successfully (with `collapsed: true`).
//   * delete of a temp id whose create is already gone → COLLAPSED
//     (already gone locally; nothing to do).
//   * update / dependent create referencing a temp id whose create is
//     gone → ORPHANED: not queued; the caller rejects with
//     OFFLINE_ORPHANED_WRITE (fail loudly, never send a bogus id).
//   * update(s) then delete of a SERVER id are NOT collapsed: the
//     updates may have server-side effects, so FIFO replay (update…
//     then delete) is the safe order.
//
// QUEUEING RULE (Capacitor mode ONLY, see the apiClient patch):
//   * Queue when connectivity is OFFLINE or DEGRADED and the request is a
//     state-changing, non-auth, serialisable write.
//   * NEVER queue: GETs (reads), auth endpoints, file uploads
//     (multipart/FormData containing a File/Blob), bodies that cannot be
//     serialised to JSON-safe form, and the deny-list below. Those keep
//     today's behaviour: the OFFLINE_WRITE_BLOCKED rejection on web, and
//     on Capacitor the same rejection with a clear reason (see
//     classifyWrite reason codes).
//   * The Authorization token is NEVER stored in the queue: it is
//     re-attached at replay time by the normal axios request interceptor,
//     because tokens rotate (refresh) while items sit queued.
//
// QUEUED-RESPONSE CONTRACT (what the caller receives instead of a
// server response):
//   The interceptor short-circuits the request with a per-request axios
//   adapter that resolves a 202 pseudo-response whose `data` is:
//     { _offlineQueued: true, queueId, tempId, label, queuedAt,
//       method, url, collapsed }
//   `tempId` is the local id of a queued create (`offline:<queueId>`),
//   null for non-creates. `collapsed` is true only when a delete
//   collapsed a still-queued create (nothing was sent or queued).
//   It is deliberately NOT shaped like the server envelope
//   ({success, data}), so the response interceptor's unwrap step passes
//   it through unchanged and callers receive it as `response.data`.
//   Existing mutation onSuccess handlers MUST check
//   `response?.data?._offlineQueued` before showing a "saved on the
//   server" toast — a queued write is "saved locally, pending sync", NOT
//   server-confirmed. Until screens are updated to check the flag, the
//   PendingSyncBadge + the `dentix:offline-queued` toast (see the patch)
//   are the visible truth: a queued item is NOT on the server and NOT
//   visible to other devices until sync confirms it. A queued CREATE has
//   no server id until sync.
import { newOutboxId } from './offlineDb';
import { revertPendingMirrorWrite, removePendingMirrorForQueue } from './mirror';
import { getOfflineIdentity } from './sessionScope';

export const OFFLINE_QUEUED_EVENT = 'dentix:offline-queued';
export const OFFLINE_QUEUE_CHANGED_EVENT = 'dentix:offline-queue-changed';
export const OFFLINE_SYNC_STATE_EVENT = 'dentix:offline-sync-state';
// Phase D: dispatched by the persistent OfflineStatusBar when the user
// taps it. PendingSyncBadge listens and opens the sync status panel —
// the bar is the single trigger for the panel, so the badge no longer
// renders its own floating button in the native app.
export const OPEN_SYNC_PANEL_EVENT = 'dentix:open-sync-panel';
// Phase C: dispatched by apiClient.js after a token refresh SUCCEEDS in
// Capacitor mode. The sync coordinator listens for it: a sync blocked by
// 401 resumes only once fresh credentials exist (a refresh that failed
// transiently — cold start, timeout — leaves the outbox untouched, and
// the next successful refresh is the signal to try again).
export const AUTH_REFRESHED_EVENT = 'dentix:auth-refreshed';

/** Auth endpoints are never queued — a login/refresh/logout must either
 *  happen live or fail live; replaying a stale login later is meaningless
 *  and a replayed logout could kill a fresh session. Matches the
 *  OFFLINE_EXEMPT_PATHS list in apiClient.js (keep the two in sync). */
export const OFFLINE_EXEMPT_PATHS = [
    '/api/v1/auth/token',
    '/api/v1/auth/refresh',
    '/api/v1/auth/logout',
    '/api/v1/auth/login/2fa',
];

const AUTH_PREFIX = '/api/v1/auth/';

export const WRITE_METHODS = ['POST', 'PUT', 'PATCH', 'DELETE'];

export function isAuthExempt(url = '') {
    if (url.includes(AUTH_PREFIX)) return true;
    return OFFLINE_EXEMPT_PATHS.some((p) => url.includes(p));
}

/**
 * Mutations that must NEVER be queued even though they are serialisable
 * JSON writes. Each entry is { test(url, method), reason } — the reason
 * is the classifyWrite reason code, surfaced in logs and (via the
 * OFFLINE_WRITE_BLOCKED rejection) to the caller.
 *
 *   ai-request         — needs a live model/server answer; replaying a
 *                        stale question later returns an answer to a
 *                        question nobody is asking any more (and /ocr
 *                        has no backend route at all — it would 404).
 *   backup-restore     — backup upload/preview/confirm/schedule, Drive
 *                        connect/disconnect and Drive backup previews:
 *                        file bytes, OAuth codes and whole-clinic
 *                        restores must happen live, in front of the
 *                        user, never as a surprise replay.
 *   preview-only       — POSTs that return a computed preview the caller
 *                        needs immediately (subscription payment
 *                        preview); a queued 202 carries no preview.
 *   destructive-admin  — irreversible bulk admin actions (purge deleted
 *                        patients): replaying one later could destroy
 *                        records deleted after the queueing.
 *   admin-security     — admin / security-sensitive routes that must
 *                        happen live, in front of an admin, never as a
 *                        surprise replay under a possibly different
 *                        session: ALL of /api/v1/admin/ and ALL of
 *                        /api/v1/users/ except PUT /api/v1/users/me
 *                        (the user's own profile edit). (PR #391 H4 —
 *                        verified: these were queueable before this
 *                        fix; see LABEL_RULES — the rules below still
 *                        label them for the live path, but
 *                        classifyWrite() now denies them offline.)
 *   non-idempotent-financial — financial/inventory POSTs the backend
 *                        does NOT protect with @idempotent, so a lost
 *                        2xx on replay could double-apply them:
 *                        POST /api/v1/expenses,
 *                        POST /api/v1/accounting/salaries,
 *                        POST /api/v1/laboratories/{id}/payments,
 *                        POST /api/v1/inventory/receive,
 *                        POST /api/v1/inventory/consume,
 *                        POST /api/v1/clinical-charges/{id}/invoice.
 *                        Verified 2026-12-03: only POST /api/v1/payments
 *                        has @idempotent (expire=120). These must happen
 *                        live, never queued. (PR #391 H4.)
 *   push-registration  — device push/FCM token registration: the token
 *                        is device- and time-specific; replaying a stale
 *                        registration is meaningless (and push is not
 *                        configured — Firebase is still missing).
 */
export const NON_QUEUEABLE_PATTERNS = [
    { test: (url) => url.includes('/api/v1/ai/') || url.includes('/api/v1/admin/ai/'), reason: 'ai-request' },
    { test: (url) => url.includes('/api/v1/ocr'), reason: 'ai-request' },
    { test: (url) => url.includes('/api/v1/settings/backup/'), reason: 'backup-restore' },
    { test: (url) => url.includes('/api/v1/settings/drive/'), reason: 'backup-restore' },
    { test: (url) => url.includes('/api/v1/admin/subscriptions/payments/preview'), reason: 'preview-only' },
    { test: (url) => url.includes('/api/v1/admin/tenants/') && url.includes('/purge-deleted-patients'), reason: 'destructive-admin' },
    { test: (url) => url.includes('/impersonate'), reason: 'admin-security' },
    { test: (url) => url.includes('/api/v1/admin/tenants/'), reason: 'admin-security' },
    // PR #391 H4 (follow-up): block ALL admin routes, not just the
    // tenant ones above — placed after the more specific entries so
    // their reasons (ai-request, preview-only, destructive-admin)
    // keep winning for those routes.
    { test: (url) => url.includes('/api/v1/admin/'), reason: 'admin-security' },
    { test: (url, method) => method === 'POST' && /\/api\/v1\/users\/register\/?$/.test(url), reason: 'admin-security' },
    {
        test: (url, method) => (method === 'PUT' || method === 'DELETE')
            && /^\/api\/v1\/users\/[^/]+\/?$/.test(url)
            && !/\/api\/v1\/users\/me\/?$/.test(url),
        reason: 'admin-security',
    },
    { test: (url) => url.includes('/push/subscriptions'), reason: 'push-registration' },
    { test: (url) => url.includes('/api/v1/users/me/fcm-token'), reason: 'push-registration' },
    // PR #391 H4 (follow-up): block ALL user routes except the user's
    // own profile edit (PUT /api/v1/users/me) — including
    // PATCH /api/v1/users/* and nested /users/*/* routes. Placed
    // after the fcm-token entry so push registration keeps its own
    // reason.
    {
        test: (url, method) => url.includes('/api/v1/users/')
            && !(method === 'PUT' && /\/api\/v1\/users\/me\/?$/.test(url)),
        reason: 'admin-security',
    },
    // PR #391 H4 (follow-up): financial/inventory POSTs with NO
    // backend @idempotent protection (verified 2026-12-03 — only
    // POST /api/v1/payments has @idempotent, expire=120). A replay
    // whose 2xx was lost would double-apply them, so they must
    // happen live, never queued.
    {
        test: (url, method) => method === 'POST'
            && (
                /^\/api\/v1\/expenses\/?$/.test(url)
                || /^\/api\/v1\/accounting\/salaries\/?$/.test(url)
                || /^\/api\/v1\/laboratories\/[^/]+\/payments\/?$/.test(url)
                || /^\/api\/v1\/inventory\/receive\/?$/.test(url)
                || /^\/api\/v1\/inventory\/consume\/?$/.test(url)
                || /^\/api\/v1\/clinical-charges\/[^/]+\/invoice\/?$/.test(url)
            ),
        reason: 'non-idempotent-financial',
    },
];

/** Reason code for the first deny-list entry matching (method, url), or null. */
export function nonQueueableReason(url = '', _method = '') {
    // Follow-up review of 93ef59c6 (2026-12-03): the $-anchored patterns
    // above (e.g. /expenses/?$) never match a URL carrying a query string,
    // so strip any ?query / #fragment first. All callers pass params
    // separately today, so this is hardening, not a live-path change.
    const cleanUrl = String(url || '').split(/[?#]/)[0];
    for (const entry of NON_QUEUEABLE_PATTERNS) {
        if (entry.test(cleanUrl, _method)) return entry.reason;
    }
    return null;
}

function isFormData(value) {
    return typeof FormData !== 'undefined' && value instanceof FormData;
}

function isFileLike(value) {
    if (typeof File !== 'undefined' && value instanceof File) return true;
    if (typeof Blob !== 'undefined' && value instanceof Blob) return true;
    return false;
}

/**
 * Serialise a request body into a JSON-safe form for the outbox.
 * Returns { queueable, body, bodyKind, reason }.
 *   bodyKind 'empty'      — null/undefined (e.g. DELETE, status-only PUT)
 *   bodyKind 'json'       — plain object / array (the common case)
 *   bodyKind 'text'       — string body, replayed verbatim
 *   bodyKind 'form'       — FormData with string-only entries, replayed as FormData
 *   bodyKind 'urlencoded' — URLSearchParams, replayed verbatim as a string
 * Anything else (File/Blob anywhere, ArrayBuffer, streams) is NOT
 * queueable: file bytes must never be silently held for replay.
 */
export function serialiseRequestBody(data) {
    if (data === undefined || data === null) {
        return { queueable: true, body: null, bodyKind: 'empty', reason: null };
    }
    if (typeof data === 'string') {
        return { queueable: true, body: data, bodyKind: 'text', reason: null };
    }
    if (typeof URLSearchParams !== 'undefined' && data instanceof URLSearchParams) {
        return { queueable: true, body: data.toString(), bodyKind: 'urlencoded', reason: null };
    }
    if (isFormData(data)) {
        const entries = [];
        for (const [key, value] of data.entries()) {
            if (isFileLike(value)) {
                return { queueable: false, body: null, bodyKind: null, reason: 'formdata-with-files' };
            }
            entries.push([key, String(value)]);
        }
        return { queueable: true, body: entries, bodyKind: 'form', reason: null };
    }
    if (Array.isArray(data) || (typeof data === 'object' && data.constructor === Object)) {
        try {
            // Round-trip check: the body must survive JSON exactly.
            const roundTripped = JSON.parse(JSON.stringify(data));
            return { queueable: true, body: roundTripped, bodyKind: 'json', reason: null };
        } catch {
            return { queueable: false, body: null, bodyKind: null, reason: 'unserialisable-body' };
        }
    }
    return { queueable: false, body: null, bodyKind: null, reason: 'unserialisable-body' };
}

/**
 * Serialise axios `params` (query parameters) for the outbox. Some
 * mutations carry their whole payload in params, not the body — e.g.
 * recordSalaryPayment posts a null body with { user_id, month, amount,
 * … } as params. Without storing them the replay would send an empty
 * request. Returns { queueable, params, reason } with params null when
 * the request has no params.
 */
export function serialiseParams(params) {
    if (params === undefined || params === null) {
        return { queueable: true, params: null, reason: null };
    }
    if (typeof params !== 'object') {
        return { queueable: false, params: null, reason: 'unserialisable-params' };
    }
    try {
        const roundTripped = JSON.parse(JSON.stringify(params));
        if (Object.keys(roundTripped).length === 0) {
            return { queueable: true, params: null, reason: null };
        }
        return { queueable: true, params: roundTripped, reason: null };
    } catch {
        return { queueable: false, params: null, reason: 'unserialisable-params' };
    }
}

/**
 * Decide whether an axios request config may be queued while offline.
 * Pure function of (method, url, body, params) — connectivity and
 * Capacitor gating live in the apiClient interceptor, not here.
 * Returns { queueable: boolean, reason: string|null, body, bodyKind, params }.
 * reason codes: 'not-a-write' | 'auth-exempt' | 'ai-request' |
 * 'backup-restore' | 'preview-only' | 'destructive-admin' |
 * 'admin-security' | 'push-registration' | 'formdata-with-files' |
 * 'unserialisable-body' | 'unserialisable-params' | null (queueable).
 */
export function classifyWrite(config = {}) {
    const method = (config.method || 'get').toUpperCase();
    const url = config.url || '';
    if (!WRITE_METHODS.includes(method)) {
        return { queueable: false, reason: 'not-a-write', body: null, bodyKind: null, params: null };
    }
    if (isAuthExempt(url)) {
        return { queueable: false, reason: 'auth-exempt', body: null, bodyKind: null, params: null };
    }
    const denied = nonQueueableReason(url, method);
    if (denied) {
        return { queueable: false, reason: denied, body: null, bodyKind: null, params: null };
    }
    const serialised = serialiseRequestBody(config.data);
    if (!serialised.queueable) {
        return { queueable: false, reason: serialised.reason, body: null, bodyKind: null, params: null };
    }
    const serialisedParams = serialiseParams(config.params);
    if (!serialisedParams.queueable) {
        return { queueable: false, reason: serialisedParams.reason, body: null, bodyKind: null, params: null };
    }
    return { queueable: true, reason: null, body: serialised.body, bodyKind: serialised.bodyKind, params: serialisedParams.params };
}

// ---------------------------------------------------------------------------
// Temporary local ids for queued creates (see the header comment).
// ---------------------------------------------------------------------------

export const TEMP_ID_PREFIX = 'offline:';

/** The local id of a queued create: `offline:<queueId>`. */
export function tempIdFor(queueId) {
    return `${TEMP_ID_PREFIX}${queueId}`;
}

export function isTempId(value) {
    return typeof value === 'string' && value.startsWith(TEMP_ID_PREFIX);
}

/** The queue id embedded in a temp id, or null when the value is not one. */
export function tempQueueIdOf(value) {
    if (!isTempId(value)) return null;
    return value.slice(TEMP_ID_PREFIX.length) || null;
}

/** The queue id of a temp id appearing as a URL path segment, or null. */
export function tempQueueIdFromUrl(url = '') {
    const match = (url || '').match(/(?:^|\/)offline:([^/?#]+)/);
    return match ? match[1] : null;
}

/**
 * The queue id of a temp id that addresses an entity EXACTLY — i.e.
 * the temp id is the LAST path segment — or null. PR #391 H3: the old
 * collapse code used tempQueueIdFromUrl (the FIRST offline:<id> in the
 * path), so a PUT/DELETE on a SUB-resource of an offline-created
 * entity (`/patients/offline:q1/care-sessions/...`) collapsed into (or
 * deleted) the parent create. Only a URL that IS the created entity
 * (`/patients/offline:q1`, no sub-segments after it) may collapse or
 * merge against its create; sub-resource writes stay dependent items
 * and are rewritten to the real id when the create confirms.
 */
export function tempQueueIdForExactEntity(url = '') {
    const path = (url || '').split('?')[0].split('#')[0];
    const parts = path.split('/').filter(Boolean);
    const last = parts.length ? parts[parts.length - 1] : null;
    if (!last) return null;
    return tempQueueIdOf(decodeURIComponent(last));
}

/**
 * Collect every queue id referenced by temp ids anywhere inside a value
 * (URL string, body object/array, params). Used to detect dependencies:
 * a write that mentions another queued create's temp id depends on it.
 */
export function collectTempQueueIds(value, out = new Set()) {
    if (value === null || value === undefined) return out;
    if (typeof value === 'string') {
        if (isTempId(value)) {
            const queueId = tempQueueIdOf(value);
            if (queueId) out.add(queueId);
        } else {
            // H6 (PR #391): a URL can carry MORE than one temp id
            // (…/offline:q1/care-sessions/offline:q2) — collect every
            // occurrence, not just the first, or the second dependency
            // is silently dropped.
            for (const match of value.matchAll(/(?:^|\/)offline:([^/?#]+)/g)) {
                if (match[1]) out.add(match[1]);
            }
        }
        return out;
    }
    if (Array.isArray(value)) {
        for (const entry of value) collectTempQueueIds(entry, out);
        return out;
    }
    if (typeof value === 'object') {
        for (const entry of Object.values(value)) collectTempQueueIds(entry, out);
        return out;
    }
    return out;
}

/**
 * Rewrite every reference to a temp id inside a value (URL string, body
 * object/array, params) to the real server id. A string value that IS
 * exactly the temp id becomes the server id as a NUMBER when it parses
 * as an integer (bodies carry ids like patient_id as numbers); a string
 * merely CONTAINING the temp id (a URL path segment) gets a plain
 * substring replacement and stays a string.
 */
export function rewriteTempReferences(value, tempId, realId) {
    if (value === null || value === undefined) return value;
    if (typeof value === 'string') {
        if (value === tempId) {
            const numeric = Number(realId);
            return Number.isInteger(numeric) ? numeric : String(realId);
        }
        if (value.includes(tempId)) return value.split(tempId).join(String(realId));
        return value;
    }
    if (Array.isArray(value)) {
        return value.map((entry) => rewriteTempReferences(entry, tempId, realId));
    }
    if (typeof value === 'object') {
        const rewritten = {};
        for (const [key, entry] of Object.entries(value)) {
            rewritten[key] = rewriteTempReferences(entry, tempId, realId);
        }
        return rewritten;
    }
    return value;
}

/** The server id of a confirmed create, from the (unwrapped) replay response data. */
export function extractServerId(serverData) {
    if (serverData === null || serverData === undefined) return null;
    if (typeof serverData !== 'object') return null;
    // A bulk create returns an array — there is no single server id to
    // rewrite dependents to, so dependents of a bulk create fail loudly
    // at flush time instead of being rewritten to a wrong id.
    if (Array.isArray(serverData)) return null;
    if (serverData.id !== undefined && serverData.id !== null) return serverData.id;
    if (serverData.data && typeof serverData.data === 'object' && serverData.data.id != null) {
        return serverData.data.id;
    }
    return null;
}

// ---------------------------------------------------------------------------
// Human-readable labels (Arabic first — the app's default language).
// Used by the pending-sync UI so Eslam can see WHAT is waiting, not just
// a count. Unknown JSON writes still queue with a generic label.
// ---------------------------------------------------------------------------

/** Extractor: the `{name}` segment of the path (`/patients/42` → '42'). */
const seg = (name) => (path) => {
    const match = path.match(new RegExp(`/${name}/([^/?#]+)`));
    return match ? decodeURIComponent(match[1]) : null;
};
/** Extractor: the last path segment. */
const lastSeg = (path) => {
    const parts = path.split('/').filter(Boolean);
    return parts.length ? parts[parts.length - 1] : null;
};
/** Extractor: the segment just before an action word (`…/9/stop` → '9'). */
const beforeSeg = (action) => (path) => {
    const parts = path.split('/').filter(Boolean);
    const index = parts.lastIndexOf(action);
    return index > 0 ? parts[index - 1] : null;
};
/** Extractor: a body field (e.g. material_id for a stock receive). */
const bodyField = (key) => (_path, body) => {
    const value = body?.[key];
    return value === undefined || value === null ? null : String(value);
};

// One rule per mutation the app can perform (audited against
// frontend/src/api/*.js). First match wins — specific routes (…/status,
// …/bulk, …/reorder) precede their generic parents. `creates: true`
// marks a POST that creates a new entity: it gets a temp id and its
// entityId is that temp id until sync confirms it.
const LABEL_RULES = [
    // Appointments
    { re: /^\/api\/v1\/appointments$/, methods: ['POST'], label: 'حجز موعد جديد', kind: 'appointment', id: null, creates: true },
    { re: /^\/api\/v1\/appointments\/[^/]+\/status$/, methods: ['PUT'], label: 'تغيير حالة موعد', kind: 'appointment', id: seg('appointments') },
    { re: /^\/api\/v1\/appointments\/[^/]+$/, methods: ['PUT'], label: 'تعديل موعد', kind: 'appointment', id: seg('appointments') },
    { re: /^\/api\/v1\/appointments\/[^/]+$/, methods: ['DELETE'], label: 'حذف موعد', kind: 'appointment', id: seg('appointments') },
    // Patients
    { re: /^\/api\/v1\/patients$/, methods: ['POST'], label: 'تسجيل مريض جديد', kind: 'patient', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+$/, methods: ['PUT'], label: 'تعديل بيانات مريض', kind: 'patient', id: seg('patients') },
    { re: /^\/api\/v1\/patients\/[^/]+$/, methods: ['DELETE'], label: 'حذف مريض', kind: 'patient', id: seg('patients') },
    { re: /^\/api\/v1\/attachments\/[^/]+$/, methods: ['DELETE'], label: 'حذف مرفق', kind: 'attachment', id: seg('attachments') },
    // Payments / expenses
    { re: /^\/api\/v1\/payments$/, methods: ['POST'], label: 'تسجيل دفعة', kind: 'payment', id: null, creates: true },
    { re: /^\/api\/v1\/payments\/[^/]+$/, methods: ['DELETE'], label: 'حذف دفعة', kind: 'payment', id: seg('payments') },
    { re: /^\/api\/v1\/expenses$/, methods: ['POST'], label: 'تسجيل مصروف', kind: 'expense', id: null, creates: true },
    { re: /^\/api\/v1\/expenses\/[^/]+$/, methods: ['DELETE'], label: 'حذف مصروف', kind: 'expense', id: seg('expenses') },
    // Next-visit requests (global + per-patient lifecycle)
    { re: /^\/api\/v1\/next-visit-requests\/[^/]+\/schedule$/, methods: ['POST'], label: 'جدولة زيارة متابعة', kind: 'next-visit-request', id: seg('next-visit-requests') },
    { re: /^\/api\/v1\/next-visit-requests\/[^/]+\/cancel$/, methods: ['POST'], label: 'إلغاء طلب متابعة', kind: 'next-visit-request', id: seg('next-visit-requests') },
    { re: /^\/api\/v1\/patients\/[^/]+\/next-visit-requests\/[^/]+\/stop$/, methods: ['POST'], label: 'إيقاف طلب متابعة', kind: 'next-visit-request', id: beforeSeg('stop') },
    { re: /^\/api\/v1\/patients\/[^/]+\/next-visit-requests\/[^/]+\/postpone$/, methods: ['POST'], label: 'تأجيل طلب متابعة', kind: 'next-visit-request', id: beforeSeg('postpone') },
    { re: /^\/api\/v1\/patients\/[^/]+\/next-visit-requests\/[^/]+\/resume$/, methods: ['POST'], label: 'استئناف طلب متابعة', kind: 'next-visit-request', id: beforeSeg('resume') },
    { re: /^\/api\/v1\/patients\/[^/]+\/next-visit-requests\/[^/]+\/handoff$/, methods: ['POST'], label: 'تحويل طلب متابعة', kind: 'next-visit-request', id: beforeSeg('handoff') },
    // Care sessions
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions$/, methods: ['POST'], label: 'بدء جلسة علاج', kind: 'care-session', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/finish$/, methods: ['POST'], label: 'إنهاء جلسة علاج', kind: 'care-session', id: seg('care-sessions') },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/transition$/, methods: ['POST'], label: 'تغيير حالة جلسة علاج', kind: 'care-session', id: seg('care-sessions') },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/steps\/from-template$/, methods: ['POST'], label: 'تطبيق قالب على جلسة علاج', kind: 'care-session', id: seg('care-sessions') },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/steps$/, methods: ['POST'], label: 'إضافة خطوة لجلسة علاج', kind: 'care-session-step', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/steps\/[^/]+$/, methods: ['PATCH'], label: 'تعديل خطوة في جلسة علاج', kind: 'care-session-step', id: lastSeg },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/observations\/[^/]+\/amend$/, methods: ['POST'], label: 'تعديل ملاحظة في جلسة علاج', kind: 'care-session-observation', id: beforeSeg('amend') },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/observations$/, methods: ['POST'], label: 'تسجيل ملاحظة في جلسة علاج', kind: 'care-session-observation', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/link-appointment$/, methods: ['POST'], label: 'ربط موعد بجلسة علاج', kind: 'care-session', id: seg('care-sessions') },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/next-visit-requests$/, methods: ['POST'], label: 'إنشاء طلب زيارة متابعة', kind: 'next-visit-request', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/material-usages$/, methods: ['POST'], label: 'تسجيل استخدام خامات في الجلسة', kind: 'care-session', id: seg('care-sessions') },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/addenda$/, methods: ['POST'], label: 'إضافة ملحق لجلسة علاج', kind: 'care-session', id: seg('care-sessions') },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/procedures\/[^/]+$/, methods: ['POST'], label: 'إضافة إجراء إلى جلسة علاج', kind: 'care-session-procedure', id: lastSeg },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/procedures\/[^/]+$/, methods: ['DELETE'], label: 'حذف إجراء من جلسة علاج', kind: 'care-session-procedure', id: lastSeg },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/[^/]+\/procedures\/[^/]+$/, methods: ['PATCH'], label: 'تعديل إجراء في جلسة علاج', kind: 'care-session-procedure', id: lastSeg },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/draft$/, methods: ['PUT'], label: 'حفظ مسودة جلسة علاج', kind: 'care-session-draft', id: null },
    { re: /^\/api\/v1\/patients\/[^/]+\/care-sessions\/draft$/, methods: ['DELETE'], label: 'حذف مسودة جلسة علاج', kind: 'care-session-draft', id: null },
    // Clinical findings / procedures / work items
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-findings\/bulk$/, methods: ['POST'], label: 'تسجيل ملاحظات سريرية (مجموعة)', kind: 'clinical-finding', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-findings$/, methods: ['POST'], label: 'تسجيل ملاحظة سريرية', kind: 'clinical-finding', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-procedures\/bulk$/, methods: ['POST'], label: 'تسجيل إجراءات سريرية (مجموعة)', kind: 'clinical-procedure', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-procedures$/, methods: ['POST'], label: 'تسجيل إجراء سريري', kind: 'clinical-procedure', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-work-items\/[^/]+\/correct$/, methods: ['POST'], label: 'تصحيح عنصر سريري', kind: 'clinical-work-item', id: seg('clinical-work-items') },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-work-items\/[^/]+\/status$/, methods: ['PATCH'], label: 'تغيير حالة عنصر سريري', kind: 'clinical-work-item', id: seg('clinical-work-items') },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-work-items\/[^/]+\/lab-handoff$/, methods: ['POST'], label: 'تحويل عنصر سريري إلى معمل', kind: 'lab-order', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-work-items\/[^/]+$/, methods: ['PATCH'], label: 'تعديل عنصر سريري', kind: 'clinical-work-item', id: seg('clinical-work-items') },
    // Clinical plans
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-plans$/, methods: ['POST'], label: 'إنشاء خطة علاج سريرية', kind: 'clinical-plan', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-plans\/[^/]+\/phases\/reorder$/, methods: ['POST'], label: 'إعادة ترتيب مراحل خطة العلاج', kind: 'clinical-plan', id: seg('clinical-plans') },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-plans\/[^/]+\/phases$/, methods: ['POST'], label: 'إضافة مرحلة إلى خطة علاج', kind: 'clinical-plan-phase', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-plans\/[^/]+\/phases\/[^/]+$/, methods: ['PATCH'], label: 'تعديل مرحلة في خطة علاج', kind: 'clinical-plan-phase', id: seg('phases') },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-plans\/[^/]+\/phases\/[^/]+$/, methods: ['DELETE'], label: 'حذف مرحلة من خطة علاج', kind: 'clinical-plan-phase', id: seg('phases') },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-plans\/[^/]+\/phases\/[^/]+\/items$/, methods: ['POST'], label: 'إضافة عنصر إلى مرحلة خطة علاج', kind: 'clinical-plan-item', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-plans\/[^/]+\/phases\/[^/]+\/items\/[^/]+$/, methods: ['DELETE'], label: 'حذف عنصر من مرحلة خطة علاج', kind: 'clinical-plan-item', id: lastSeg },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-plans\/[^/]+\/transition$/, methods: ['POST'], label: 'تغيير حالة خطة علاج', kind: 'clinical-plan', id: seg('clinical-plans') },
    // Clinical attachment links
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-attachment-links$/, methods: ['POST'], label: 'ربط مرفق سريري', kind: 'clinical-attachment-link', id: null, creates: true },
    { re: /^\/api\/v1\/patients\/[^/]+\/clinical-attachment-links\/[^/]+$/, methods: ['DELETE'], label: 'حذف رابط مرفق سريري', kind: 'clinical-attachment-link', id: seg('clinical-attachment-links') },
    // Prescriptions
    { re: /^\/api\/v1\/prescriptions$/, methods: ['POST'], label: 'إنشاء وصفة طبية', kind: 'prescription', id: null, creates: true },
    { re: /^\/api\/v1\/prescriptions\/[^/]+$/, methods: ['DELETE'], label: 'حذف وصفة طبية', kind: 'prescription', id: seg('prescriptions') },
    // Treatments
    { re: /^\/api\/v1\/treatments\/tooth_status$/, methods: ['POST'], label: 'تحديث حالة سن', kind: 'tooth-status', id: null },
    { re: /^\/api\/v1\/treatments\/multi-procedure$/, methods: ['POST'], label: 'إنشاء علاج متعدد الإجراءات', kind: 'treatment', id: null, creates: true },
    { re: /^\/api\/v1\/treatments\/finding$/, methods: ['POST'], label: 'تسجيل ملاحظة على سن', kind: 'tooth-finding', id: null, creates: true },
    { re: /^\/api\/v1\/treatments\/symptom$/, methods: ['POST'], label: 'تسجيل عرض على سن', kind: 'tooth-symptom', id: null, creates: true },
    { re: /^\/api\/v1\/treatments\/[^/]+\/sessions\/[^/]+$/, methods: ['DELETE'], label: 'حذف جلسة علاج', kind: 'treatment-session', id: lastSeg },
    { re: /^\/api\/v1\/treatments\/[^/]+\/sessions$/, methods: ['POST'], label: 'إضافة جلسة علاج', kind: 'treatment-session', id: null, creates: true },
    { re: /^\/api\/v1\/treatments\/[^/]+\/materials$/, methods: ['POST'], label: 'حفظ خامات علاج', kind: 'treatment', id: seg('treatments') },
    { re: /^\/api\/v1\/treatments$/, methods: ['POST'], label: 'إنشاء علاج', kind: 'treatment', id: null, creates: true },
    { re: /^\/api\/v1\/treatments\/[^/]+$/, methods: ['PUT'], label: 'تعديل علاج', kind: 'treatment', id: seg('treatments') },
    { re: /^\/api\/v1\/treatments\/[^/]+$/, methods: ['DELETE'], label: 'حذف علاج', kind: 'treatment', id: seg('treatments') },
    // Inventory
    { re: /^\/api\/v1\/inventory\/warehouses$/, methods: ['POST'], label: 'إنشاء مخزن', kind: 'warehouse', id: null, creates: true },
    { re: /^\/api\/v1\/inventory\/warehouses\/[^/]+$/, methods: ['DELETE'], label: 'حذف مخزن', kind: 'warehouse', id: seg('warehouses') },
    { re: /^\/api\/v1\/inventory\/materials$/, methods: ['POST'], label: 'إضافة خامة', kind: 'material', id: null, creates: true },
    { re: /^\/api\/v1\/inventory\/materials\/[^/]+$/, methods: ['PUT'], label: 'تعديل خامة', kind: 'material', id: seg('materials') },
    { re: /^\/api\/v1\/inventory\/materials\/[^/]+$/, methods: ['DELETE'], label: 'حذف خامة', kind: 'material', id: seg('materials') },
    { re: /^\/api\/v1\/inventory\/receive$/, methods: ['POST'], label: 'استلام مخزون', kind: 'stock', id: bodyField('material_id') },
    { re: /^\/api\/v1\/inventory\/consume$/, methods: ['POST'], label: 'استهلاك مخزون', kind: 'stock', id: null },
    { re: /^\/api\/v1\/inventory\/sessions\/[^/]+\/close$/, methods: ['POST'], label: 'إغلاق جلسة جرد', kind: 'inventory-session', id: seg('sessions') },
    { re: /^\/api\/v1\/inventory\/sessions$/, methods: ['POST'], label: 'فتح جلسة جرد', kind: 'inventory-session', id: null, creates: true },
    { re: /^\/api\/v1\/inventory\/weights$/, methods: ['POST'], label: 'تعيين وزن خامة لإجراء', kind: 'procedure-weight', id: null, creates: true },
    { re: /^\/api\/v1\/inventory\/weights\/[^/]+$/, methods: ['DELETE'], label: 'حذف وزن خامة لإجراء', kind: 'procedure-weight', id: seg('weights') },
    { re: /^\/api\/v1\/inventory\/categories$/, methods: ['POST'], label: 'إنشاء تصنيف خامات', kind: 'category', id: null, creates: true },
    // Laboratories / lab orders
    { re: /^\/api\/v1\/laboratories$/, methods: ['POST'], label: 'إضافة معمل', kind: 'laboratory', id: null, creates: true },
    { re: /^\/api\/v1\/laboratories\/[^/]+$/, methods: ['PUT'], label: 'تعديل معمل', kind: 'laboratory', id: seg('laboratories') },
    { re: /^\/api\/v1\/laboratories\/[^/]+$/, methods: ['DELETE'], label: 'حذف معمل', kind: 'laboratory', id: seg('laboratories') },
    { re: /^\/api\/v1\/lab-orders$/, methods: ['POST'], label: 'إنشاء طلب معمل', kind: 'lab-order', id: null, creates: true },
    { re: /^\/api\/v1\/lab-orders\/[^/]+$/, methods: ['PUT'], label: 'تعديل طلب معمل', kind: 'lab-order', id: seg('lab-orders') },
    { re: /^\/api\/v1\/lab-orders\/[^/]+$/, methods: ['DELETE'], label: 'حذف طلب معمل', kind: 'lab-order', id: seg('lab-orders') },
    { re: /^\/api\/v1\/laboratories\/[^/]+\/payments\/[^/]+\/allocate$/, methods: ['POST'], label: 'تخصيص دفعة معمل لطلب', kind: 'lab-payment', id: seg('payments') },
    { re: /^\/api\/v1\/laboratories\/[^/]+\/payments\/[^/]+\/allocation$/, methods: ['DELETE'], label: 'إلغاء تخصيص دفعة معمل', kind: 'lab-payment', id: seg('payments') },
    { re: /^\/api\/v1\/laboratories\/[^/]+\/payments$/, methods: ['POST'], label: 'تسجيل دفعة لمعمل', kind: 'lab-payment', id: null, creates: true },
    // Clinical charges
    { re: /^\/api\/v1\/clinical-charges\/[^/]+\/invoice$/, methods: ['POST'], label: 'إصدار فاتورة رسوم سريرية', kind: 'clinical-charge', id: seg('clinical-charges') },
    { re: /^\/api\/v1\/clinical-charges\/[^/]+\/void$/, methods: ['POST'], label: 'إلغاء رسوم سريرية', kind: 'clinical-charge', id: seg('clinical-charges') },
    // Financials
    { re: /^\/api\/v1\/accounting\/staff-compensation\/[^/]+$/, methods: ['PATCH'], label: 'تعديل تعويض موظف', kind: 'staff-compensation', id: seg('staff-compensation') },
    { re: /^\/api\/v1\/accounting\/salaries$/, methods: ['POST'], label: 'تسجيل صرف راتب', kind: 'salary-payment', id: null, creates: true },
    { re: /^\/api\/v1\/accounting\/salaries\/[^/]+$/, methods: ['DELETE'], label: 'حذف صرف راتب', kind: 'salary-payment', id: seg('salaries') },
    // Pricing / insurance
    { re: /^\/api\/v1\/price-lists\/[^/]+\/items$/, methods: ['POST'], label: 'إضافة بند إلى قائمة أسعار', kind: 'price-list-item', id: null, creates: true },
    { re: /^\/api\/v1\/price-lists$/, methods: ['POST'], label: 'إنشاء قائمة أسعار', kind: 'price-list', id: null, creates: true },
    { re: /^\/api\/v1\/price-lists\/[^/]+$/, methods: ['PUT'], label: 'تعديل قائمة أسعار', kind: 'price-list', id: seg('price-lists') },
    { re: /^\/api\/v1\/price-lists\/[^/]+$/, methods: ['DELETE'], label: 'حذف قائمة أسعار', kind: 'price-list', id: seg('price-lists') },
    { re: /^\/api\/v1\/insurance-providers$/, methods: ['POST'], label: 'إضافة شركة تأمين', kind: 'insurance-provider', id: null, creates: true },
    { re: /^\/api\/v1\/insurance-providers\/[^/]+$/, methods: ['PUT'], label: 'تعديل شركة تأمين', kind: 'insurance-provider', id: seg('insurance-providers') },
    { re: /^\/api\/v1\/insurance-providers\/[^/]+$/, methods: ['DELETE'], label: 'حذف شركة تأمين', kind: 'insurance-provider', id: seg('insurance-providers') },
    // Procedures
    { re: /^\/api\/v1\/procedures$/, methods: ['POST'], label: 'إضافة إجراء', kind: 'procedure', id: null, creates: true },
    { re: /^\/api\/v1\/procedures\/[^/]+$/, methods: ['PUT'], label: 'تعديل إجراء', kind: 'procedure', id: seg('procedures') },
    { re: /^\/api\/v1\/procedures\/[^/]+$/, methods: ['DELETE'], label: 'حذف إجراء', kind: 'procedure', id: seg('procedures') },
    { re: /^\/api\/v1\/procedure-chart-styles$/, methods: ['PUT'], label: 'حفظ نمط مخطط إجراء', kind: 'procedure-chart-style', id: null },
    { re: /^\/api\/v1\/procedure-chart-styles\/[^/]+$/, methods: ['DELETE'], label: 'حذف نمط مخطط إجراء', kind: 'procedure-chart-style', id: seg('procedure-chart-styles') },
    // Medications
    { re: /^\/api\/v1\/medications\/saved$/, methods: ['POST'], label: 'حفظ دواء', kind: 'saved-medication', id: null, creates: true },
    { re: /^\/api\/v1\/medications\/saved\/[^/]+$/, methods: ['DELETE'], label: 'حذف دواء محفوظ', kind: 'saved-medication', id: seg('saved') },
    // Notifications
    { re: /^\/api\/v1\/notifications\/broadcast$/, methods: ['POST'], label: 'بث إشعار', kind: 'notification', id: null, creates: true },
    { re: /^\/api\/v1\/notifications\/[^/]+\/read$/, methods: ['POST'], label: 'تعليم إشعار كمقروء', kind: 'notification', id: seg('notifications') },
    { re: /^\/api\/v1\/notifications\/[^/]+\/dismiss$/, methods: ['POST'], label: 'تجاهل إشعار', kind: 'notification', id: seg('notifications') },
    { re: /^\/api\/v1\/notifications\/[^/]+$/, methods: ['DELETE'], label: 'حذف إشعار', kind: 'notification', id: seg('notifications') },
    // Onboarding
    { re: /^\/api\/v1\/onboarding\/dismiss$/, methods: ['POST'], label: 'إغلاق الجولة التعريفية', kind: 'onboarding', id: null },
    { re: /^\/api\/v1\/onboarding\/restore$/, methods: ['POST'], label: 'استعادة الجولة التعريفية', kind: 'onboarding', id: null },
    { re: /^\/api\/v1\/onboarding\/tips\/[^/]+$/, methods: ['POST'], label: 'تسجيل مشاهدة تلميح', kind: 'onboarding', id: null },
    { re: /^\/api\/v1\/onboarding\/events$/, methods: ['POST'], label: 'تسجيل حدث تعريفي', kind: 'onboarding', id: null },
    // Settings / profile / users / support / workflow templates / admin
    { re: /^\/api\/v1\/settings\/tenant$/, methods: ['PUT'], label: 'تعديل إعدادات العيادة', kind: 'tenant-settings', id: null },
    { re: /^\/api\/v1\/users\/me$/, methods: ['PUT'], label: 'تعديل الملف الشخصي', kind: 'profile', id: null },
    { re: /^\/api\/v1\/users\/register$/, methods: ['POST'], label: 'تسجيل مستخدم جديد', kind: 'user', id: null, creates: true },
    { re: /^\/api\/v1\/users\/[^/]+$/, methods: ['PUT'], label: 'تعديل مستخدم', kind: 'user', id: seg('users') },
    { re: /^\/api\/v1\/users\/[^/]+$/, methods: ['DELETE'], label: 'حذف مستخدم', kind: 'user', id: seg('users') },
    { re: /^\/api\/v1\/support\/feedback$/, methods: ['POST'], label: 'إرسال ملاحظات للدعم', kind: 'support-feedback', id: null, creates: true },
    { re: /^\/api\/v1\/support\/messages\/[^/]+\/status$/, methods: ['PUT'], label: 'تغيير حالة رسالة دعم', kind: 'support-message', id: seg('messages') },
    { re: /^\/api\/v1\/support\/messages\/[^/]+$/, methods: ['DELETE'], label: 'حذف رسالة دعم', kind: 'support-message', id: seg('messages') },
    { re: /^\/api\/v1\/workflow-templates$/, methods: ['POST'], label: 'إنشاء قالب سير عمل', kind: 'workflow-template', id: null, creates: true },
    { re: /^\/api\/v1\/workflow-templates\/[^/]+\/status$/, methods: ['PATCH'], label: 'تغيير حالة قالب سير عمل', kind: 'workflow-template', id: seg('workflow-templates') },
    { re: /^\/api\/v1\/workflow-templates\/[^/]+$/, methods: ['PUT'], label: 'تعديل قالب سير عمل', kind: 'workflow-template', id: seg('workflow-templates') },
    { re: /^\/api\/v1\/admin\/subscriptions\/plans$/, methods: ['POST'], label: 'إنشاء خطة اشتراك', kind: 'subscription-plan', id: null, creates: true },
    { re: /^\/api\/v1\/admin\/subscriptions\/plans\/[^/]+$/, methods: ['PUT'], label: 'تعديل خطة اشتراك', kind: 'subscription-plan', id: seg('plans') },
    { re: /^\/api\/v1\/admin\/subscriptions\/plans\/[^/]+$/, methods: ['DELETE'], label: 'حذف خطة اشتراك', kind: 'subscription-plan', id: seg('plans') },
    { re: /^\/api\/v1\/admin\/subscriptions\/payments$/, methods: ['POST'], label: 'تسجيل دفعة اشتراك', kind: 'subscription-payment', id: null, creates: true },
    { re: /^\/api\/v1\/admin\/subscriptions\/payments\/[^/]+$/, methods: ['DELETE'], label: 'حذف دفعة اشتراك', kind: 'subscription-payment', id: seg('payments') },
];

export function describeWrite(method, url, body) {
    const path = (url || '').split('?')[0];
    const m = (method || '').toUpperCase();
    for (const rule of LABEL_RULES) {
        if (rule.methods && !rule.methods.includes(m)) continue;
        if (!rule.re.test(path)) continue;
        return {
            label: rule.label,
            entityKind: rule.kind,
            entityId: rule.id ? rule.id(path, body) : null,
            createsEntity: rule.creates === true,
        };
    }
    return { label: `تغيير معلّق (${m} ${path})`, entityKind: 'unknown', entityId: null, createsEntity: false };
}

/** Patient id from a `/patients/{id}/…` URL segment (number when numeric, raw string otherwise). */
export function patientIdFromUrl(url = '') {
    const match = (url || '').match(/\/patients\/([^/?#]+)/);
    if (!match) return null;
    const raw = decodeURIComponent(match[1]);
    const numeric = Number(raw);
    return raw.trim() !== '' && Number.isInteger(numeric) ? numeric : raw;
}

/**
 * Patient id for an outbox item: from the URL first, else from a
 * `patient_id` body field (creates such as payments, prescriptions,
 * lab orders and treatments carry it in the body).
 */
export function patientIdForItem(url = '', body = null) {
    const fromUrl = patientIdFromUrl(url);
    if (fromUrl !== null && fromUrl !== undefined) return fromUrl;
    if (body && typeof body === 'object' && !Array.isArray(body) && body.patient_id !== undefined && body.patient_id !== null) {
        return body.patient_id;
    }
    return null;
}

/**
 * Build the outbox item for a request config. Returns null when the
 * request must NOT be queued (see classifyWrite reason codes).
 * `headers` carried over are replay headers only — Authorization is
 * stripped here AND re-attached at replay by the interceptor.
 *
 * Extra Phase B fields:
 *   params    — serialised axios params (some mutations, e.g. salary
 *               payments, carry their payload in params, not the body).
 *   tempId    — `offline:<queueId>` for creates; the local id screens
 *               use until sync confirms the real server id.
 *   dependsOn — queue ids of still-queued creates this write
 *               references (temp ids in URL, body or params), as an
 *               ARRAY (PR #391 H6: a single id dropped a second temp-id
 *               dependency); [] when independent. A write is never sent
 *               while any of its prerequisites is still queued.
 *   patientId — patient scope when the URL or body carries one.
 *   tenantId / userId — the active session's identity when the item was
 *               queued (PR #391 C1). The sync engine refuses to replay
 *               an item whose stamp does not match the active session;
 *               see sessionScope.js. Null when no identity was recorded
 *               at queue time — such items are refused at flush
 *               (fail-closed 'mismatch'), never adopted.
 *   mirrorBefore — set later by applyQueuedWriteToMirror (the mirror
 *               snapshot before this write, for exact revert on
 *               discard/collapse); undefined until applied.
 */
export function buildOutboxItem(config, { id, createdAt = Date.now() } = {}) {
    const classification = classifyWrite(config);
    if (!classification.queueable) return null;
    const method = (config.method || 'get').toUpperCase();
    const url = config.url || '';
    const itemId = id ?? newOutboxId();
    const { label, entityKind, entityId, createsEntity } = describeWrite(method, url, classification.body);
    const headers = { ...(config.headers || {}) };
    delete headers.Authorization;
    delete headers.authorization;
    const tempId = createsEntity && method === 'POST' ? tempIdFor(itemId) : null;
    // Dependencies: EVERY temp id this write mentions, except its own.
    // An array, not a single id (PR #391 H6): a write chaining two
    // offline creates (e.g. a payment for a patient created offline
    // that also references a queued lab order) used to record only the
    // first dependency and could replay while the second prerequisite
    // was still queued.
    const referenced = new Set([
        ...collectTempQueueIds(url),
        ...collectTempQueueIds(classification.body),
        ...collectTempQueueIds(classification.params),
    ]);
    referenced.delete(itemId);
    const dependsOn = [...referenced];
    // C1 — stamp the active session identity on the item so the sync
    // engine can refuse a cross-tenant/user replay later.
    const identity = getOfflineIdentity();
    return {
        id: itemId,
        createdAt,
        method,
        url,
        headers,
        body: classification.body,
        bodyKind: classification.bodyKind,
        params: classification.params,
        label,
        entityKind,
        entityId: tempId ?? entityId,
        patientId: patientIdForItem(url, classification.body),
        tempId,
        dependsOn,
        tenantId: identity?.tenantId ?? null,
        userId: identity?.userId ?? null,
        mirrorBefore: undefined,
        status: 'pending',
        retryCount: 0,
        lastError: null,
        failedAt: null,
    };
}

/**
 * The 202 pseudo-response the interceptor resolves with when a write is
 * queued. Shape: a normal axios response object, so `api.post(...)`
 * resolves (not rejects) and React Query onSuccess runs — with
 * `data._offlineQueued === true` so handlers can tell "saved locally"
 * apart from "saved on the server". Deliberately NOT the server envelope
 * ({success, data}), so the response interceptor's unwrap passes it
 * through unchanged. `data.tempId` is the local id of a queued create;
 * `data.collapsed` is true when a delete collapsed a still-queued
 * create (nothing was sent or queued).
 */
export function createQueuedResponse(item, config, { collapsed = false } = {}) {
    return {
        data: {
            _offlineQueued: true,
            queueId: item.id,
            tempId: item.tempId || null,
            label: item.label,
            queuedAt: item.createdAt,
            method: item.method,
            url: item.url,
            collapsed,
        },
        status: 202,
        statusText: 'Accepted — queued offline',
        headers: {},
        config,
    };
}

export function isQueuedResponse(response) {
    return Boolean(response?.data?._offlineQueued);
}

export function dispatchOfflineQueued(item) {
    if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
    window.dispatchEvent(new CustomEvent(OFFLINE_QUEUED_EVENT, { detail: { item } }));
    window.dispatchEvent(new CustomEvent(OFFLINE_QUEUE_CHANGED_EVENT, { detail: { item, change: 'enqueued' } }));
}

export function dispatchOfflineQueueChanged(item, change) {
    if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
    window.dispatchEvent(new CustomEvent(OFFLINE_QUEUE_CHANGED_EVENT, { detail: { item, change } }));
}

/** Error for a write whose prerequisite queued create no longer exists. */
export function createOrphanedWriteError(missingQueueId = null) {
    const error = new Error('OFFLINE_ORPHANED_WRITE');
    error.code = 'OFFLINE_ORPHANED_WRITE';
    error.isOfflineOrphanedWrite = true;
    error.missingQueueId = missingQueueId;
    return error;
}

// ---------------------------------------------------------------------------
// Async outbox operations (need the store; see the header comment).
// ---------------------------------------------------------------------------

/**
 * Collapse/merge a new outbox item against the items already queued.
 * Returns one of:
 *   { action: 'enqueue', item }   — queue it as-is.
 *   { action: 'merged', item }    — the item was a PUT/PATCH of a
 *       still-queued create: its body was merged into that create item
 *       (already persisted via updateOutbox); `item` is the merged
 *       create item — enqueue nothing more.
 *   { action: 'collapsed', item, removed } — the item was a DELETE of
 *       a still-queued create (or of a temp id whose create is already
 *       gone): the create and everything depending on it were removed
 *       from the outbox and their pending mirror records reverted;
 *       `item` is the removed create (or the delete item itself when
 *       there was nothing to remove).
 *   { action: 'orphaned', item, missingQueueId } — the item references
 *       a temp id whose create is gone and the write would change
 *       server state: do NOT queue it; the caller must reject loudly
 *       (OFFLINE_ORPHANED_WRITE), never send a bogus id.
 */
export async function collapseEnqueue(store, item) {
    const items = await store.listOutbox();
    const byId = new Map(items.map((entry) => [entry.id, entry]));

    // H3 — collapse/merge ONLY when the URL addresses the created
    // entity itself (temp id is the last path segment) and the kinds
    // match. A sub-resource write (…/offline:q1/care-sessions/…) must
    // NOT touch the parent create. Exception: when the last segment IS
    // this item's own queue id, the temp id names the entity this write
    // itself addresses (the parent create it depends on sits earlier in
    // the path) — it is not a queued create to merge into, so fall
    // through to the dependency check below.
    const urlTempQueueId = tempQueueIdForExactEntity(item.url);
    if (urlTempQueueId && urlTempQueueId !== item.id) {
        const create = byId.get(urlTempQueueId);
        if (!create) {
            if (item.method === 'DELETE') {
                // The record is already gone locally; the delete is a no-op.
                return { action: 'collapsed', item, removed: [] };
            }
            return { action: 'orphaned', item, missingQueueId: urlTempQueueId };
        }
        if (item.entityKind && create.entityKind && item.entityKind !== create.entityKind) {
            // Same temp id, different entity kind: never merge or
            // collapse across kinds — queue it and let the flush fail
            // loudly instead of deleting/merging the wrong record.
            return { action: 'enqueue', item };
        }
        if (item.method === 'DELETE') {
            const removed = [create];
            const dependents = items.filter((entry) => (entry.dependsOn || []).includes(create.id));
            for (const dependent of dependents) {
                await store.removeOutbox(dependent.id);
                await removePendingMirrorForQueue(store, dependent.id);
                removed.push(dependent);
            }
            await store.removeOutbox(create.id);
            // Revert from the pre-write snapshot when one exists (the
            // adapter persists it); otherwise fall back to dropping
            // every mirror trace tagged with the create's queue id.
            const reverted = await revertPendingMirrorWrite(store, create);
            if (!reverted) await removePendingMirrorForQueue(store, create.id);
            return { action: 'collapsed', item: create, removed };
        }
        if ((item.method === 'PUT' || item.method === 'PATCH')
            && item.bodyKind === 'json' && create.bodyKind === 'json'
            && item.body && typeof item.body === 'object' && !Array.isArray(item.body)
            && create.body && typeof create.body === 'object' && !Array.isArray(create.body)) {
            const mergedBody = { ...create.body, ...item.body };
            const merged = { ...create, body: mergedBody };
            await store.updateOutbox(create.id, { body: mergedBody });
            return { action: 'merged', item: merged };
        }
        // Any other method on a temp entity (e.g. a POST action on a
        // still-queued create) stays a dependent item; the flush
        // rewrites its temp references once the create confirms.
        return { action: 'enqueue', item };
    }

    const missingDependency = (item.dependsOn || []).find((queueId) => !byId.has(queueId));
    if (missingDependency) {
        return { action: 'orphaned', item, missingQueueId: missingDependency };
    }
    return { action: 'enqueue', item };
}

/**
 * After a queued create confirms (2xx), rewrite every still-queued
 * item that depended on it: temp references in URL, body and params
 * become the real server id and dependsOn is cleared, so the dependent
 * replays against a server id that exists. Returns
 * { resolved, serverId } — when the server response carries no usable
 * id (bulk creates, empty responses) nothing is rewritten and the
 * dependents fail loudly at flush time instead of being sent with a
 * temp id. Never throws.
 */
export async function resolveDependentsAfterConfirm(store, confirmedItem, serverData) {
    try {
        const serverId = extractServerId(serverData);
        if (serverId === null || serverId === undefined) return { resolved: 0, serverId: null };
        const realId = String(serverId);
        const tempId = confirmedItem.tempId || tempIdFor(confirmedItem.id);
        const items = await store.listOutbox();
        let resolved = 0;
        for (const item of items) {
            if (!(item.dependsOn || []).includes(confirmedItem.id)) continue;
            const remaining = (item.dependsOn || []).filter((queueId) => queueId !== confirmedItem.id);
            await store.updateOutbox(item.id, {
                url: rewriteTempReferences(item.url, tempId, realId),
                body: rewriteTempReferences(item.body, tempId, realId),
                params: rewriteTempReferences(item.params ?? null, tempId, realId),
                dependsOn: remaining,
            });
            resolved += 1;
        }
        return { resolved, serverId: realId };
    } catch {
        return { resolved: 0, serverId: null };
    }
}

/**
 * Discard one queued item at the user's explicit request (the
 * pending-sync panel's delete button). Removes the item from the outbox
 * AND reverts its pending mirror record from the snapshot taken when
 * the write was applied (mirrorBefore) — a discarded update restores
 * the previous values, a discarded create removes the temp record, a
 * discarded delete restores the record (and clears its tombstone).
 * When another queued item still targets the same entity, the mirror
 * is left alone — that item's pending state still applies. Returns
 * false when the item was not in the outbox. Never throws.
 */
export async function discardOutboxItem(store, id) {
    try {
        const item = await store.getOutbox(id);
        if (!item) return false;
        await store.removeOutbox(id);
        const remaining = await store.listOutbox();
        const siblingTargetsSameEntity = remaining.some(
            (other) => other.entityKind === item.entityKind
                && other.entityId != null
                && other.entityId === item.entityId,
        );
        if (!siblingTargetsSameEntity) {
            await revertPendingMirrorWrite(store, item);
            await removePendingMirrorForQueue(store, id);
        }
        dispatchOfflineQueueChanged(item, 'discarded');
        return true;
    } catch {
        return false;
    }
}
