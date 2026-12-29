/**
 * Minimal non-PII unresolved financial operation recovery store (PR-10 / R-006).
 *
 * Only non-sensitive operation references are persisted so a tab that loses
 * connectivity after server commit can safely replay the exact same
 * Idempotency-Key after reload without storing patient names, phones, notes,
 * medical history, file numbers, or amounts in browser storage.
 *
 * Cross-restore & conflict safety:
 * - Entries are scoped strictly by (tenantId, userId), carry a stable
 *   logicalOperationId decoupled from the unique storage entryKey, and are
 *   indexed with restoreEpoch.
 * - Entries from an older, unknown, or unscoped restore context are FENCED
 *   (never deleted, never reassigned to another scope, and never auto-replayed
 *   or relabeled to a newer epoch).
 * - Storage read/write failures fail closed pre-flight before dispatching a
 *   financial HTTP mutation, without evicting unresolved or fenced entries.
 */
import { useAuthStore } from '../store/auth.store';
import { useTenantStore } from '../store/tenant.store';

const STORAGE_KEY = 'dentix:v2:unresolved-ops';
const ALLOWED_KEYS = new Set([
    'entryKey',
    'logicalOperationId',
    'operationId',
    'idempotencyKey',
    'operation',
    'targetId',
    'restoreEpoch',
    'tenantId',
    'userId',
    'status',
    'reconciliationRequired',
    'fencedReason',
    'fencedByEpoch',
    'createdAt',
    'fencedAt',
    'attemptCount',
    'outcomeUncertain',
    'lastAttemptId',
]);

const listeners = new Set();
let storageListenerBound = false;

export class FencedOperationError extends Error {
    constructor(message = 'A previous operation requires manual reconciliation before starting a new one.', fencedOperations = []) {
        super(message);
        this.name = 'FencedOperationError';
        this.code = 'operation_fenced_reconciliation_required';
        this.isFencedOperationError = true;
        this.fencedOperations = fencedOperations;
    }
}

export class RecoveryStorageError extends Error {
    constructor(message = 'Unable to access durable browser recovery storage. Financial operation aborted before sending.') {
        super(message);
        this.name = 'RecoveryStorageError';
        this.code = 'recovery_storage_unavailable';
        this.isRecoveryStorageError = true;
    }
}

export class OperationRecoveryConflictError extends Error {
    constructor(message = 'Financial operation conflicts with an existing tracked or fenced recovery record.') {
        super(message);
        this.name = 'OperationRecoveryConflictError';
        this.code = 'operation_recovery_conflict';
        this.isOperationRecoveryConflictError = true;
    }
}

function isValidRestoreEpoch(value) {
    return typeof value === 'number' && Number.isInteger(value) && value >= 0;
}

function normalizeScopeId(value) {
    if (value === null || value === undefined || value === '') return null;
    return String(value);
}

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

function getCurrentAuthScope(explicitScope = null) {
    if (explicitScope && typeof explicitScope === 'object') {
        return {
            tenantId: normalizeScopeId(explicitScope.tenantId),
            userId: normalizeScopeId(explicitScope.userId),
        };
    }
    let user = null;
    let tenant = null;
    try {
        user = typeof useAuthStore?.getState === 'function' ? useAuthStore.getState()?.user : null;
    } catch {
        user = null;
    }
    try {
        tenant = typeof useTenantStore?.getState === 'function' ? useTenantStore.getState()?.tenant : null;
    } catch {
        tenant = null;
    }
    return {
        tenantId: normalizeScopeId(tenant?.id ?? tenant?.tenant_id ?? user?.tenant_id ?? null),
        userId: normalizeScopeId(user?.id ?? null),
    };
}

function makeEntryKey(scope, restoreEpoch, logicalOperationId) {
    const t = scope?.tenantId ?? 'anon';
    const u = scope?.userId ?? 'anon';
    const e = isValidRestoreEpoch(restoreEpoch) ? String(restoreEpoch) : 'unknown';
    return `t:${t}:u:${u}::e${e}::${logicalOperationId}`;
}

function matchesScope(entry, scope) {
    return (
        normalizeScopeId(entry?.tenantId) === scope.tenantId
        && normalizeScopeId(entry?.userId) === scope.userId
    );
}

function isLegacyUnscoped(entry) {
    return normalizeScopeId(entry?.tenantId) === null || normalizeScopeId(entry?.userId) === null;
}

function sanitizeRef(entry) {
    if (!entry || typeof entry !== 'object') return null;
    const clean = {};
    for (const key of ALLOWED_KEYS) {
        if (entry[key] !== undefined && entry[key] !== null) {
            clean[key] = entry[key];
        }
    }
    const rawLogicalId = clean.logicalOperationId || clean.operationId;
    if (!rawLogicalId || !clean.idempotencyKey || !clean.operation) {
        return null;
    }
    clean.logicalOperationId = String(rawLogicalId);
    clean.operationId = String(clean.operationId || rawLogicalId);

    // Preserve explicit null for legacy/unknown restore epochs (never coerce to 0).
    const rawEpoch = entry.restoreEpoch;
    const hasValidEpoch = isValidRestoreEpoch(rawEpoch);
    clean.restoreEpoch = hasValidEpoch ? rawEpoch : null;
    clean.tenantId = normalizeScopeId(entry.tenantId);
    clean.userId = normalizeScopeId(entry.userId);
    clean.targetId = entry.targetId === null || entry.targetId === undefined ? null : String(entry.targetId);

    const hasPartialScope = (clean.tenantId === null) !== (clean.userId === null);

    if (!hasValidEpoch) {
        clean.status = 'fenced';
        clean.reconciliationRequired = true;
        clean.fencedReason = clean.fencedReason || 'unknown_restore_epoch';
    } else if (hasPartialScope) {
        clean.status = 'fenced';
        clean.reconciliationRequired = true;
        clean.fencedReason = clean.fencedReason || 'unknown_scope';
    } else if (clean.status === 'fenced') {
        clean.reconciliationRequired = true;
    } else if (clean.status === 'completed' || clean.status === 'resolved') {
        clean.reconciliationRequired = false;
    } else {
        clean.status = 'unresolved';
        clean.reconciliationRequired = false;
    }

    if (clean.fencedByEpoch !== undefined && !isValidRestoreEpoch(clean.fencedByEpoch)) {
        delete clean.fencedByEpoch;
    }

    clean.attemptCount = Number.isInteger(entry.attemptCount) && entry.attemptCount >= 1
        ? entry.attemptCount
        : 1;
    // Conservative default for pre-existing/legacy entries lacking explicit dispatch tracking.
    clean.outcomeUncertain = typeof entry.outcomeUncertain === 'boolean'
        ? entry.outcomeUncertain
        : true;
    if (typeof entry.lastAttemptId === 'string' && entry.lastAttemptId.trim() !== '') {
        clean.lastAttemptId = entry.lastAttemptId;
    } else {
        delete clean.lastAttemptId;
    }

    clean.entryKey = entry.entryKey || makeEntryKey(
        { tenantId: clean.tenantId, userId: clean.userId },
        clean.restoreEpoch,
        clean.logicalOperationId,
    );
    return clean;
}

function readAll({ strict = false } = {}) {
    const storage = getStorage();
    if (!storage) {
        if (strict) {
            throw new RecoveryStorageError('Browser storage is unavailable. Financial operation aborted before sending.');
        }
        return {};
    }
    let raw;
    try {
        raw = storage.getItem(STORAGE_KEY);
    } catch {
        if (strict) {
            throw new RecoveryStorageError('Unable to read recovery storage. Financial operation aborted before sending.');
        }
        return {};
    }
    if (!raw) return {};

    let parsed;
    try {
        parsed = JSON.parse(raw);
    } catch {
        if (strict) {
            throw new RecoveryStorageError('Recovery storage data is unreadable or corrupted. Financial operation aborted before sending.');
        }
        return {};
    }
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
        if (strict) {
            throw new RecoveryStorageError('Recovery storage structure is invalid. Financial operation aborted before sending.');
        }
        return {};
    }

    const sanitized = {};
    for (const [storageKey, entry] of Object.entries(parsed)) {
        const clean = sanitizeRef(entry);
        if (!clean) continue;
        let resolvedKey = storageKey.startsWith('t:') ? storageKey : (entry?.entryKey || storageKey || clean.entryKey);
        if (sanitized[resolvedKey]) {
            resolvedKey = storageKey;
        }
        clean.entryKey = resolvedKey;
        sanitized[resolvedKey] = clean;
    }
    return sanitized;
}

function notifyListeners() {
    for (const listener of listeners) {
        try {
            listener();
        } catch {
            // Listener failures must never break financial operation persistence.
        }
    }
}

function pruneCompletedEntries(map) {
    if (!map || typeof map !== 'object') return { pruned: {}, removedCount: 0 };
    const pruned = {};
    let removedCount = 0;
    for (const [key, entry] of Object.entries(map)) {
        if (entry?.status === 'completed' || entry?.status === 'resolved') {
            removedCount += 1;
            continue;
        }
        pruned[key] = entry;
    }
    return { pruned, removedCount };
}

function writeAll(map, { strict = false } = {}) {
    const storage = getStorage();
    if (!storage) {
        notifyListeners();
        if (strict) {
            throw new RecoveryStorageError('Browser storage is unavailable. Financial operation aborted before sending.');
        }
        console.warn('[operationRecoveryStore] Recovery storage unavailable; unable to persist state update.');
        return false;
    }

    const attemptPersist = (targetMap) => {
        if (!targetMap || Object.keys(targetMap).length === 0) {
            storage.removeItem(STORAGE_KEY);
        } else {
            storage.setItem(STORAGE_KEY, JSON.stringify(targetMap));
        }
    };

    try {
        attemptPersist(map);
        notifyListeners();
        return true;
    } catch {
        const { pruned, removedCount } = pruneCompletedEntries(map);
        if (removedCount > 0) {
            try {
                attemptPersist(pruned);
                notifyListeners();
                return true;
            } catch {
                // Fall through to strict throw or non-strict warning.
            }
        }
        notifyListeners();
        if (strict) {
            throw new RecoveryStorageError('Unable to persist recovery metadata in browser storage. Financial operation aborted before sending.');
        }
        console.warn('[operationRecoveryStore] Unable to persist post-response recovery update in browser storage.');
        return false;
    }
}

function bindCrossTabStorageListener() {
    if (storageListenerBound || typeof window === 'undefined' || typeof window.addEventListener !== 'function') {
        return;
    }
    storageListenerBound = true;
    window.addEventListener('storage', (event) => {
        if (event?.key === STORAGE_KEY || event?.key === null) {
            notifyListeners();
        }
    });
}

function shortRandomSuffix() {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
        return crypto.randomUUID().slice(0, 8);
    }
    return Math.random().toString(36).slice(2, 10);
}

function generateAttemptId() {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
        return crypto.randomUUID();
    }
    return `att-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function fenceEntryObject(entry, { reason, currentRestoreEpoch = null }) {
    const now = new Date().toISOString();
    const alreadyFenced = entry?.status === 'fenced';
    const updated = {
        ...entry,
        status: 'fenced',
        reconciliationRequired: true,
        fencedReason: (alreadyFenced && entry?.fencedReason)
            ? entry.fencedReason
            : (reason || entry?.fencedReason || 'restore_epoch_advanced'),
        fencedAt: entry?.fencedAt || now,
    };
    const existingByEpoch = isValidRestoreEpoch(entry?.fencedByEpoch) ? entry.fencedByEpoch : null;
    const incomingByEpoch = isValidRestoreEpoch(currentRestoreEpoch) ? currentRestoreEpoch : null;
    if (existingByEpoch !== null && incomingByEpoch !== null) {
        updated.fencedByEpoch = Math.max(existingByEpoch, incomingByEpoch);
    } else if (existingByEpoch !== null) {
        updated.fencedByEpoch = existingByEpoch;
    } else if (incomingByEpoch !== null) {
        updated.fencedByEpoch = incomingByEpoch;
    }
    return sanitizeRef(updated);
}

export function subscribeOperationRecovery(listener) {
    if (typeof listener !== 'function') return () => {};
    bindCrossTabStorageListener();
    listeners.add(listener);
    return () => {
        listeners.delete(listener);
    };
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
    restoreEpoch,
    scope = null,
    confirmNewAfterFenced = false,
}) {
    if (!isValidRestoreEpoch(restoreEpoch)) {
        throw new Error('Authoritative restoreEpoch (non-negative integer) is required before starting a financial operation.');
    }

    const activeScope = getCurrentAuthScope(scope);
    const hasExplicitOpId = Boolean(operationId);
    const opName = String(operation);
    const normalizedTarget = targetId === null || targetId === undefined ? null : String(targetId);
    const logicalOperationId = hasExplicitOpId
        ? String(operationId)
        : `${opName}:${normalizedTarget ?? 'global'}`;
    const isAuthenticatedScope = activeScope.tenantId !== null || activeScope.userId !== null;
    const explicitKey = idempotencyKey !== null && idempotencyKey !== undefined && String(idempotencyKey).trim() !== ''
        ? String(idempotencyKey).trim()
        : null;

    const all = readAll({ strict: true });
    let changed = false;

    const matchingFenced = [];
    let sameEpochUnresolved = null;

    for (const [key, entry] of Object.entries(all)) {
        // Freeze legacy unscoped unresolved entries in place without reassigning scope.
        if (isAuthenticatedScope && isLegacyUnscoped(entry)) {
            if (entry.status === 'unresolved') {
                all[key] = fenceEntryObject(entry, { reason: 'unknown_scope' });
                changed = true;
            }
            if (explicitKey && entry.idempotencyKey === explicitKey) {
                if (changed) writeAll(all, { strict: true });
                throw new OperationRecoveryConflictError(
                    'Supplied Idempotency-Key belongs to an existing legacy or unscoped recovery record and cannot be reused.',
                );
            }
            continue;
        }

        if (!matchesScope(entry, activeScope)) {
            if (explicitKey && entry.idempotencyKey === explicitKey) {
                if (changed) writeAll(all, { strict: true });
                throw new OperationRecoveryConflictError(
                    'Supplied Idempotency-Key belongs to another user or tenant scope and cannot be reused.',
                );
            }
            continue;
        }

        const isSameLogicalId = (
            entry.logicalOperationId === logicalOperationId
            || entry.operationId === logicalOperationId
        );
        const isSameOpAndTarget = (
            entry.operation === opName
            && entry.targetId === normalizedTarget
        );

        // Reject explicit key reuse across fenced, prior-epoch, or distinct logical records.
        if (explicitKey && entry.idempotencyKey === explicitKey) {
            const isExactSameActive = (
                entry.status === 'unresolved'
                && entry.restoreEpoch === restoreEpoch
                && isSameLogicalId
                && isSameOpAndTarget
            );
            if (!isExactSameActive) {
                if (changed) writeAll(all, { strict: true });
                throw new OperationRecoveryConflictError(
                    'Supplied Idempotency-Key belongs to a different, prior-epoch, or fenced operation and cannot be reused.',
                );
            }
        }

        const matchesOperation = hasExplicitOpId
            ? isSameLogicalId
            : (isSameLogicalId || isSameOpAndTarget);

        if (!matchesOperation) continue;

        if (entry.status === 'fenced') {
            matchingFenced.push(entry);
            continue;
        }

        if (entry.status !== 'unresolved') {
            continue;
        }

        if (entry.restoreEpoch === restoreEpoch) {
            if (hasExplicitOpId && isSameLogicalId) {
                if (!isSameOpAndTarget) {
                    if (changed) writeAll(all, { strict: true });
                    throw new OperationRecoveryConflictError(
                        'An unresolved operation with the same logical operationId exists for a different operation or target.',
                    );
                }
                sameEpochUnresolved = entry;
                continue;
            }
            if (!hasExplicitOpId && isSameLogicalId && isSameOpAndTarget) {
                sameEpochUnresolved = entry;
                continue;
            }
            continue;
        }

        // Never fence or downgrade a genuine newer-epoch unresolved entry from a stale call.
        if (entry.restoreEpoch !== null && entry.restoreEpoch > restoreEpoch) {
            if (changed) writeAll(all, { strict: true });
            throw new OperationRecoveryConflictError(
                'Cannot start an operation with a stale restoreEpoch older than an existing pending operation.',
            );
        }

        // Prior/unknown epoch unresolved entry: freeze it without deleting or relabeling.
        const fenced = fenceEntryObject(entry, {
            reason: entry.restoreEpoch === null ? 'unknown_restore_epoch' : 'restore_epoch_advanced',
            currentRestoreEpoch: restoreEpoch,
        });
        all[key] = fenced;
        matchingFenced.push(fenced);
        changed = true;
    }

    if (changed) {
        writeAll(all, { strict: true });
    }

    if (sameEpochUnresolved) {
        if (explicitKey && explicitKey !== sameEpochUnresolved.idempotencyKey) {
            throw new OperationRecoveryConflictError(
                'An unresolved operation with a different Idempotency-Key already exists for this logical operation and epoch.',
            );
        }
        const updatedSameEpoch = sanitizeRef({
            ...sameEpochUnresolved,
            attemptCount: Math.max(1, Number(sameEpochUnresolved.attemptCount) || 1) + 1,
            outcomeUncertain: true,
            lastAttemptId: generateAttemptId(),
        });
        all[sameEpochUnresolved.entryKey] = updatedSameEpoch;
        writeAll(all, { strict: true });
        return updatedSameEpoch;
    }

    if (matchingFenced.length > 0 && !confirmNewAfterFenced) {
        throw new FencedOperationError(
            'A previous financial operation for this record was fenced due to a clinic restore. Review and confirm before submitting a new operation.',
            matchingFenced,
        );
    }

    const usedKeys = new Set(Object.values(all).map((e) => e.idempotencyKey));
    let nextIdempotencyKey = explicitKey || generateIdempotencyKey(opName.replace(/[^a-z0-9]/gi, '_'));
    while (!explicitKey && usedKeys.has(nextIdempotencyKey)) {
        nextIdempotencyKey = generateIdempotencyKey(opName.replace(/[^a-z0-9]/gi, '_'));
    }

    let entryKey = makeEntryKey(activeScope, restoreEpoch, logicalOperationId);
    while (all[entryKey]) {
        entryKey = `${makeEntryKey(activeScope, restoreEpoch, logicalOperationId)}::${shortRandomSuffix()}`;
    }

    const ref = sanitizeRef({
        entryKey,
        logicalOperationId,
        operationId: logicalOperationId,
        idempotencyKey: nextIdempotencyKey,
        operation: opName,
        targetId: normalizedTarget,
        restoreEpoch,
        tenantId: activeScope.tenantId,
        userId: activeScope.userId,
        status: 'unresolved',
        reconciliationRequired: false,
        createdAt: new Date().toISOString(),
        attemptCount: 1,
        outcomeUncertain: false,
        lastAttemptId: generateAttemptId(),
    });
    if (!ref) {
        throw new RecoveryStorageError('Unable to construct durable financial operation recovery metadata.');
    }
    all[ref.entryKey] = ref;
    writeAll(all, { strict: true });
    return ref;
}

export function getUnresolvedOperation(operationId, { includeFenced = false, scope = null } = {}) {
    if (!operationId) return null;
    const activeScope = getCurrentAuthScope(scope);
    const all = readAll();

    const byKey = all[operationId];
    if (byKey && matchesScope(byKey, activeScope)) {
        if (includeFenced || byKey.status === 'unresolved') return byKey;
    }

    const matches = Object.values(all).filter(
        (entry) => (
            matchesScope(entry, activeScope)
            && (entry.logicalOperationId === operationId || entry.operationId === operationId)
            && (includeFenced || entry.status === 'unresolved')
        ),
    );
    if (matches.length === 0) return null;
    return matches[0];
}

export function markOperationUncertain(
    entryKeyOrOpId,
    { scope = null, idempotencyKey = null, restoreEpoch = undefined } = {},
) {
    if (!entryKeyOrOpId) return null;
    const activeScope = getCurrentAuthScope(scope);
    const hasExactKey = idempotencyKey !== null && idempotencyKey !== undefined;
    const hasExactEpoch = restoreEpoch !== undefined && restoreEpoch !== null;
    const all = readAll();

    const matchesEntry = (entry) => {
        if (!matchesScope(entry, activeScope)) return false;
        if (entry.status !== 'unresolved') return false;
        if (hasExactKey && entry.idempotencyKey !== String(idempotencyKey)) return false;
        if (hasExactEpoch && entry.restoreEpoch !== restoreEpoch) return false;
        return true;
    };

    const byKey = all[entryKeyOrOpId];
    if (byKey && matchesEntry(byKey)) {
        const updated = sanitizeRef({ ...byKey, outcomeUncertain: true });
        all[entryKeyOrOpId] = updated;
        writeAll(all);
        return updated;
    }

    let updatedRef = null;
    for (const [key, entry] of Object.entries(all)) {
        if (!matchesEntry(entry)) continue;
        const matched = hasExactKey
            ? entry.idempotencyKey === String(idempotencyKey)
            : (key === entryKeyOrOpId || entry.operationId === entryKeyOrOpId || entry.logicalOperationId === entryKeyOrOpId);
        if (matched) {
            updatedRef = sanitizeRef({ ...entry, outcomeUncertain: true });
            all[key] = updatedRef;
        }
    }
    if (updatedRef) {
        writeAll(all);
    }
    return updatedRef;
}

export function markOperationResolved(
    entryKeyOrOpId,
    {
        scope = null,
        idempotencyKey = null,
        restoreEpoch = undefined,
        onlyIfFreshAttemptId = null,
    } = {},
) {
    if (!entryKeyOrOpId) return false;
    const activeScope = getCurrentAuthScope(scope);
    const hasExactKey = idempotencyKey !== null && idempotencyKey !== undefined;
    const hasExactEpoch = restoreEpoch !== undefined && restoreEpoch !== null;
    const hasFreshGuard = onlyIfFreshAttemptId !== null && onlyIfFreshAttemptId !== undefined;
    const all = readAll();

    const matchesDeleteCriteria = (entry) => {
        if (!matchesScope(entry, activeScope)) return false;
        if (entry.status !== 'unresolved') return false;
        if (hasExactKey && entry.idempotencyKey !== String(idempotencyKey)) return false;
        if (hasExactEpoch && entry.restoreEpoch !== restoreEpoch) return false;
        if (hasFreshGuard) {
            if (
                entry.outcomeUncertain === true
                || (entry.attemptCount || 1) !== 1
                || entry.lastAttemptId !== String(onlyIfFreshAttemptId)
            ) {
                return false;
            }
        }
        return true;
    };

    if (hasExactKey) {
        const byKey = all[entryKeyOrOpId];
        if (byKey && matchesDeleteCriteria(byKey)) {
            delete all[entryKeyOrOpId];
            return writeAll(all);
        }
        let removed = false;
        for (const [key, entry] of Object.entries(all)) {
            if (matchesDeleteCriteria(entry)) {
                delete all[key];
                removed = true;
            }
        }
        if (removed) {
            return writeAll(all);
        }
        return false;
    }

    let removed = false;
    for (const [key, entry] of Object.entries(all)) {
        if (!matchesDeleteCriteria(entry)) continue;
        if (
            key === entryKeyOrOpId
            || entry.operationId === entryKeyOrOpId
            || entry.logicalOperationId === entryKeyOrOpId
        ) {
            delete all[key];
            removed = true;
        }
    }
    if (removed) {
        return writeAll(all);
    }
    return false;
}

export function fenceOperation(
    entryKeyOrOpId,
    {
        reason = 'restore_epoch_mismatch',
        currentRestoreEpoch = null,
        scope = null,
        idempotencyKey = null,
        restoreEpoch = undefined,
    } = {},
) {
    if (!entryKeyOrOpId) return null;
    const activeScope = getCurrentAuthScope(scope);
    const hasExactKey = idempotencyKey !== null && idempotencyKey !== undefined;
    const hasExactEpoch = restoreEpoch !== undefined && restoreEpoch !== null;
    const all = readAll();

    const matchesFenceCriteria = (entry) => {
        if (!matchesScope(entry, activeScope)) return false;
        if (hasExactKey && entry.idempotencyKey !== String(idempotencyKey)) return false;
        if (hasExactEpoch && entry.restoreEpoch !== restoreEpoch) return false;
        return true;
    };

    if (all[entryKeyOrOpId] && matchesFenceCriteria(all[entryKeyOrOpId])) {
        const updatedRef = fenceEntryObject(all[entryKeyOrOpId], { reason, currentRestoreEpoch });
        all[entryKeyOrOpId] = updatedRef;
        writeAll(all);
        return updatedRef;
    }

    if (hasExactKey) {
        let updatedRef = null;
        for (const [key, entry] of Object.entries(all)) {
            if (matchesFenceCriteria(entry)) {
                updatedRef = fenceEntryObject(entry, { reason, currentRestoreEpoch });
                all[key] = updatedRef;
            }
        }
        if (updatedRef) {
            writeAll(all);
        }
        return updatedRef;
    }

    let updatedRef = null;
    for (const [key, entry] of Object.entries(all)) {
        if (!matchesFenceCriteria(entry)) continue;
        if (entry.operationId === entryKeyOrOpId || entry.logicalOperationId === entryKeyOrOpId) {
            updatedRef = fenceEntryObject(entry, { reason, currentRestoreEpoch });
            all[key] = updatedRef;
        }
    }
    if (updatedRef) {
        writeAll(all);
    }
    return updatedRef;
}

export function acknowledgeFencedOperation(entryKeyOrOpId, { scope = null } = {}) {
    if (!entryKeyOrOpId) return false;
    const activeScope = getCurrentAuthScope(scope);
    const all = readAll();
    let removed = false;

    if (all[entryKeyOrOpId] && matchesScope(all[entryKeyOrOpId], activeScope) && all[entryKeyOrOpId].status === 'fenced') {
        delete all[entryKeyOrOpId];
        return writeAll(all);
    }

    for (const [key, entry] of Object.entries(all)) {
        if (!matchesScope(entry, activeScope)) continue;
        if (entry.status !== 'fenced') continue;
        if (entry.operationId === entryKeyOrOpId || entry.logicalOperationId === entryKeyOrOpId) {
            delete all[key];
            removed = true;
        }
    }
    if (removed) {
        return writeAll(all);
    }
    return false;
}

export function listUnresolvedOperations({ includeFenced = false, scope = null } = {}) {
    const activeScope = getCurrentAuthScope(scope);
    return Object.values(readAll()).filter(
        (entry) => matchesScope(entry, activeScope) && (includeFenced || entry.status === 'unresolved'),
    );
}

export function listFencedOperations({ operation = null, targetId = null, scope = null } = {}) {
    const activeScope = getCurrentAuthScope(scope);
    const normalizedTarget = targetId === null || targetId === undefined ? null : String(targetId);
    return Object.values(readAll()).filter((entry) => {
        if (!matchesScope(entry, activeScope)) return false;
        if (entry.status !== 'fenced') return false;
        if (operation && entry.operation !== String(operation)) return false;
        if (normalizedTarget !== null && entry.targetId !== normalizedTarget) return false;
        return true;
    });
}

/**
 * Fence unresolved operation references when the server reports a different
 * tenant restore epoch (never deletes or relabels pre-restore/unknown intents).
 * Legacy unscoped unresolved records are frozen in place without reassigning scope.
 */
export function reconcileRestoreEpoch(currentRestoreEpoch, { scope = null } = {}) {
    if (!isValidRestoreEpoch(currentRestoreEpoch)) {
        return 0;
    }
    const activeScope = getCurrentAuthScope(scope);
    const isAuthenticatedScope = activeScope.tenantId !== null || activeScope.userId !== null;
    const all = readAll();
    let fencedCount = 0;
    let legacyFenced = false;

    for (const [key, entry] of Object.entries(all)) {
        if (isAuthenticatedScope && isLegacyUnscoped(entry)) {
            if (entry.status === 'unresolved') {
                all[key] = fenceEntryObject(entry, { reason: 'unknown_scope' });
                legacyFenced = true;
            }
            continue;
        }
        if (!matchesScope(entry, activeScope)) continue;
        if (entry.status !== 'unresolved') continue;
        if (entry.restoreEpoch === null || entry.restoreEpoch < currentRestoreEpoch) {
            all[key] = fenceEntryObject(entry, {
                reason: entry.restoreEpoch === null ? 'unknown_restore_epoch' : 'restore_epoch_advanced',
                currentRestoreEpoch,
            });
            fencedCount += 1;
        }
    }
    if (fencedCount > 0 || legacyFenced) {
        writeAll(all);
    }
    return fencedCount;
}
