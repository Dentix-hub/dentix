/**
 * Minimal non-PII unresolved financial operation recovery store (PR-10 / T-030).
 *
 * Only non-sensitive operation references are persisted so a tab that loses
 * connectivity after server commit can safely replay the exact same
 * Idempotency-Key after reload without storing patient names, phones, notes,
 * medical history, or amounts in browser storage.
 */

const STORAGE_KEY = 'dentix:v2:unresolved-ops';
const ALLOWED_KEYS = new Set([
    'operationId',
    'idempotencyKey',
    'operation',
    'targetId',
    'restoreEpoch',
    'createdAt',
]);

function getStorage() {
    try {
        if (typeof window !== 'undefined' && window.localStorage) {
            return window.localStorage;
        }
    } catch {
        return null;
    }
    return null;
}

function sanitizeRef(entry) {
    if (!entry || typeof entry !== 'object') return null;
    const clean = {};
    for (const key of ALLOWED_KEYS) {
        if (entry[key] !== undefined && entry[key] !== null) {
            clean[key] = entry[key];
        }
    }
    if (!clean.operationId || !clean.idempotencyKey || !clean.operation) {
        return null;
    }
    return clean;
}

function readAll() {
    const storage = getStorage();
    if (!storage) return {};
    try {
        const raw = storage.getItem(STORAGE_KEY);
        if (!raw) return {};
        const parsed = JSON.parse(raw);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
            return {};
        }
        const sanitized = {};
        for (const [opId, entry] of Object.entries(parsed)) {
            const clean = sanitizeRef(entry);
            if (clean) sanitized[opId] = clean;
        }
        return sanitized;
    } catch {
        return {};
    }
}

function writeAll(map) {
    const storage = getStorage();
    if (!storage) return;
    try {
        if (!map || Object.keys(map).length === 0) {
            storage.removeItem(STORAGE_KEY);
        } else {
            storage.setItem(STORAGE_KEY, JSON.stringify(map));
        }
    } catch {
        // Storage quota/privacy failures must never crash financial flows.
    }
}

export function generateIdempotencyKey(prefix = 'op') {
    const rand = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
        ? crypto.randomUUID()
        : `${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
    return `${prefix}-${rand}`;
}

export function beginUnresolvedOperation({
    operationId,
    idempotencyKey,
    operation,
    targetId = null,
    restoreEpoch = 0,
}) {
    const opKey = operationId || `${operation}:${targetId ?? 'global'}`;
    const all = readAll();
    const existing = all[opKey];
    if (existing && Number(existing.restoreEpoch ?? 0) === Number(restoreEpoch ?? 0)) {
        return existing;
    }
    const ref = sanitizeRef({
        operationId: opKey,
        idempotencyKey: idempotencyKey || generateIdempotencyKey(operation.replace(/[^a-z0-9]/gi, '_')),
        operation: String(operation),
        targetId: targetId === null || targetId === undefined ? null : String(targetId),
        restoreEpoch: Number(restoreEpoch ?? 0),
        createdAt: new Date().toISOString(),
    });
    if (ref) {
        all[opKey] = ref;
        writeAll(all);
    }
    return ref;
}

export function getUnresolvedOperation(operationId) {
    const all = readAll();
    return all[operationId] || null;
}

export function markOperationResolved(operationId) {
    if (!operationId) return;
    const all = readAll();
    if (operationId in all) {
        delete all[operationId];
        writeAll(all);
    }
}

export function listUnresolvedOperations() {
    return Object.values(readAll());
}

/**
 * Invalidate stale unresolved operation references when the server reports
 * a newer tenant restore epoch (prevents replaying pre-restore intents).
 */
export function reconcileRestoreEpoch(currentRestoreEpoch) {
    const targetEpoch = Number(currentRestoreEpoch ?? 0);
    const all = readAll();
    let removed = 0;
    for (const [opId, entry] of Object.entries(all)) {
        if (Number(entry.restoreEpoch ?? 0) !== targetEpoch) {
            delete all[opId];
            removed += 1;
        }
    }
    if (removed > 0) {
        writeAll(all);
    }
    return removed;
}
