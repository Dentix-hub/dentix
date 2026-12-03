// Session scope for offline data — C1 (PR #391 review).
//
// PROBLEM (verified in code before this fix): the offline layer kept ONE
// shared IndexedDB database (`dentix-offline`) for every user and every
// clinic, with no tenant/user scoping at all. A second user signing in
// on the same device inherited the first user's cached patients,
// payments and queued writes, and the sync engine replayed queued
// items with the CURRENT user's Bearer token — a cross-tenant write
// injection. Logout never wiped IndexedDB either.
//
// FIX (three layers, defence in depth):
//   1. IDENTITY STAMPING — every outbox item records the tenantId +
//      userId active when it was queued (see buildOutboxItem in
//      queueable.js). The sync engine refuses to replay an item whose
//      stamp does not match the active session (see syncEngine.js).
//      FAIL-CLOSED: an item with no stamp, or a session with no
//      recorded identity, can never be proven to belong to this
//      session, so it is refused ('mismatch'), never adopted —
//      there is no "legacy" adoption path. This feature has not
//      launched, so no pre-stamping items exist in the wild to
//      migrate; refusing them is the safe default.
//   2. IDENTITY-CHANGE WIPE — when a different user/tenant signs in
//      (finishAuthentication in AuthProvider), ALL offline data
//      (outbox + readCache + every mirror store) is wiped BEFORE the
//      new identity is recorded, and an explicit logout wipes it too.
//      Unsynced changes of the previous account are discarded at that
//      point: they could never sync under a different account anyway,
//      and keeping another clinic's PHI on a shared device is the
//      worse failure. The wipe does NOT run on a 401/session-expiry
//      purge or on transient boot failures — the same user signing
//      back in reuses their cache, and a cold-start hiccup must never
//      destroy queued work.
//   3. UI GATING — the sync badge/panel and the offline status bar
//      render nothing while !isAuthenticated (see PendingSyncBadge and
//      OfflineStatusBar), and App.jsx does not mount the badge on the
//      login screens.
//
// The identity is kept in localStorage (synchronous read — the axios
// interceptor and buildOutboxItem are synchronous) under
// OFFLINE_IDENTITY_KEY, with an in-memory copy. It is NOT a credential:
// it is just (tenantId, userId) and is only used to scope local data.
//
// PRE-PRODUCTION FOLLOW-UP (not in this PR): move Bearer tokens out of
// Preferences/localStorage into Keystore-backed secure storage; see
// capacitorAuth.js header and AndroidManifest allowBackup="false".
import { MIRROR_STORES } from './offlineDb';

export const OFFLINE_IDENTITY_KEY = 'dentix_offline_identity';

let cachedIdentity = null;
let cachedIdentityLoaded = false;

function readStoredIdentity() {
    if (cachedIdentityLoaded) return cachedIdentity;
    cachedIdentityLoaded = true;
    try {
        const raw = typeof localStorage !== 'undefined' ? localStorage.getItem(OFFLINE_IDENTITY_KEY) : null;
        cachedIdentity = raw ? JSON.parse(raw) : null;
    } catch {
        cachedIdentity = null;
    }
    return cachedIdentity;
}

/**
 * The (tenantId, userId) the offline data currently belongs to, or null
 * when no identity has been recorded yet (fresh install / pre-fix data).
 * Ids are returned as stored (numbers or strings); comparisons elsewhere
 * always go through String() so `7` and `'7'` match.
 */
export function getOfflineIdentity() {
    return readStoredIdentity();
}

/** Record the active identity (called on login / boot authentication). */
export function setOfflineIdentity(tenantId, userId) {
    const identity = {
        tenantId: tenantId ?? null,
        userId: userId ?? null,
    };
    cachedIdentity = identity;
    cachedIdentityLoaded = true;
    try {
        if (typeof localStorage !== 'undefined') {
            localStorage.setItem(OFFLINE_IDENTITY_KEY, JSON.stringify(identity));
        }
    } catch {
        // storage failure must never break login; the memory copy still applies
    }
    return identity;
}

/** Forget the recorded identity (called on explicit logout). */
export function clearOfflineIdentity() {
    cachedIdentity = null;
    cachedIdentityLoaded = true;
    try {
        if (typeof localStorage !== 'undefined') {
            localStorage.removeItem(OFFLINE_IDENTITY_KEY);
        }
    } catch {
        // ignore
    }
}

/** Test-only: drop the in-memory copy so the next read re-reads storage. */
export function resetOfflineIdentityForTests() {
    cachedIdentity = null;
    cachedIdentityLoaded = false;
}

function sameId(a, b) {
    if (a === null || a === undefined || b === null || b === undefined) return false;
    return String(a) === String(b);
}

/**
 * Classify an outbox item against the active identity. FAIL-CLOSED:
 *   'ok'       — the item's stamp matches the active session exactly
 *                (both tenantId and userId, compared as strings).
 *   'mismatch' — anything else: a different tenant/user, an unstamped
 *                item (tenantId/userId null), no recorded session
 *                identity at all, or a session whose tenantId is null
 *                (e.g. super_admin — no tenant to match against).
 *                A 'mismatch' item must NEVER be replayed under this
 *                session; the sync engine marks it FAILED instead.
 * There is no 'legacy' adoption: an item that cannot be proven to
 * belong to this session is refused, not stamped-and-replayed.
 */
export function checkOutboxItemIdentity(item, identity = getOfflineIdentity()) {
    const itemTenant = item?.tenantId ?? null;
    const itemUser = item?.userId ?? null;
    if (!identity) return 'mismatch';
    if (itemTenant === null || itemUser === null) return 'mismatch';
    return sameId(itemTenant, identity.tenantId) && sameId(itemUser, identity.userId)
        ? 'ok'
        : 'mismatch';
}

/**
 * Wipe ALL offline data for the current device: the outbox, the read
 * cache and every mirror store (including mirrorMeta). Best-effort and
 * never throws — a wipe failure must never break login/logout.
 * Callers: explicit logout and account/tenant switch (see the header).
 */
export async function wipeOfflineData(store) {
    if (!store) return false;
    try {
        await store.clearOutbox();
    } catch {
        // keep wiping the rest
    }
    try {
        await store.clearReadCache();
    } catch {
        // keep wiping the rest
    }
    for (const storeName of MIRROR_STORES) {
        try {
            await store.clearMirror(storeName);
        } catch {
            // keep wiping the rest
        }
    }
    return true;
}

/**
 * Rotate the recorded offline identity to (tenantId, userId). When a
 * previous identity was recorded and the new one differs (a different
 * user or clinic signed in on this device), the previous account's
 * offline data is wiped first (see the header — it can never sync
 * under the new account). Returns true when a wipe ran.
 */
export async function rotateOfflineIdentityIfChanged(store, tenantId, userId) {
    const previous = getOfflineIdentity();
    const next = { tenantId: tenantId ?? null, userId: userId ?? null };
    const changed = previous !== null
        && (previous.tenantId !== null || previous.userId !== null)
        && (!sameId(previous.tenantId, next.tenantId) || !sameId(previous.userId, next.userId));
    if (changed) {
        await wipeOfflineData(store);
    }
    setOfflineIdentity(next.tenantId, next.userId);
    return changed;
}
