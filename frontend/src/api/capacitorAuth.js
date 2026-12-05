// Capacitor (native Android app) auth mode.
//
// WHY THIS FILE EXISTS
// The web app authenticates with httpOnly cookies. That only works
// same-origin: the auth cookies are SameSite=Lax
// (backend/routers/auth/login.py:44), so a page running inside the native
// shell never sends them back to dentix-dentix.hf.space on XHR/fetch, and
// the CSRF double-submit cookie cannot be read via document.cookie
// cross-origin either. Result on a real phone: the login POST succeeds,
// the next API call gets 401, refresh fails too, and the app bounces
// straight back to the login screen.
//
// The backend already has a designed escape hatch for native clients
// ("Mobile contract (HIGH-07)" in backend/routers/auth/login.py): the
// login and refresh responses ALSO return access_token / refresh_token in
// the JSON body, the auth dependency accepts `Authorization: Bearer ...`
// (backend/routers/auth/dependencies.py:42-49), and the CSRF middleware
// explicitly skips Bearer requests (backend/main.py,
// csrf_protection_middleware). So inside the Capacitor app we use Bearer
// tokens instead of cookies.
//
// SCOPE: every helper here is gated on isCapacitorNative(). The web build
// is completely untouched — no behaviour change on dentixs.app / the HF
// Space.
//
// HOW NATIVE IS DETECTED — READ THIS BEFORE "SIMPLIFYING" IT
// The first version of this file checked
// `window.location.protocol === 'capacitor:'`. That is WRONG on Android
// and is why login still failed on Eslam's phone after the Bearer fix:
// Capacitor 9 serves the bundled web app from `https://localhost` on
// Android (CapConfig.java: `androidScheme = CAPACITOR_HTTPS_SCHEME` with
// `CAPACITOR_HTTPS_SCHEME = "https"`; no `server.androidScheme` override
// in capacitor.config.json). `capacitor://` is the iOS scheme ONLY. So on
// Android the protocol check was always false, the entire Bearer fix
// silently never activated (no token stored, no Authorization header,
// cookie refresh with no cookie), and the post-login tenant fetch 401'd
// straight into purgeSessionAndRedirect('session_expired') — exactly the
// red banner Eslam screenshotted. Detection MUST use Capacitor's own
// runtime bridge (`Capacitor.isNativePlatform()`), which is true on both
// Android and iOS native shells and false on the plain web. The
// `capacitor:` protocol check survives only as a fallback.
//
// WHERE TOKENS LIVE — AND WHY LOCALSTORAGE ALONE WAS NOT ENOUGH
// Tokens used to live only in localStorage. That mostly survives Android
// restarts, but it is WebView storage: it is the first thing to go when
// the WebView data is cleared, and — worse — every boot/login failure
// path in the app called clearCapacitorTokens() unconditionally, so a
// single cold-start timeout or HF Space wake-up permanently deleted a
// still-valid 7-day refresh token (see AuthProvider.initAuth and the
// 401-refresh handler in apiClient.js).
//
// Tokens now live in @capacitor/preferences (SharedPreferences on
// Android — native storage outside the WebView, provably surviving app
// restarts) with an in-memory cache on top, because the apiClient
// request interceptor reads the access token synchronously. The cache
// MUST be populated by restoreCapacitorTokens() before AuthProvider's
// boot validation runs; AuthProvider awaits it first thing.
//
// localStorage still has three narrow, synchronous jobs in native mode —
// it never holds the authoritative copy any more:
//   1. Migration source: installs of the previous trial APK stored
//      tokens under the same keys in localStorage. On first restore,
//      if Preferences is empty, those tokens are copied into
//      Preferences (once) and then removed from localStorage.
//   2. Write-ahead copy: storeCapacitorTokens() writes the tokens to
//      localStorage synchronously and removes that copy as soon as the
//      async Preferences.set() confirms, so killing the app in the
//      milliseconds between login and the native write cannot lose
//      the session; the next restore migrates the copy instead.
//   3. Logout tombstone: clearCapacitorTokens() sets a synchronous
//      `dentix_cap_logged_out=1` flag in localStorage. The native
//      Preferences.remove() is async and a logout-triggered page
//      reload can land before it completes; on the next restore a
//      set tombstone means "these Preferences tokens are dead" even
//      if the remove never landed. storeCapacitorTokens() clears the
//      flag synchronously on the next login.
// If Preferences itself throws (plugin missing, bridge error), every
// operation falls back to localStorage so login keeps working instead
// of breaking outright.
//
// SECURITY NOTE (trial): tokens in Preferences are readable by any
// script running in the WebView — weaker than httpOnly cookies. That is
// the standard tradeoff the backend's mobile contract anticipates for
// native clients, and it is acceptable for this trial. Production
// hardening would move them to encrypted secure storage.
// Tokens are never logged.
//
// PRE-PRODUCTION FOLLOW-UP (PR #391 C4): move tokens to Keystore-backed
// encrypted storage (e.g. @capacitor/secure-storage-plugin or an
// EncryptedSharedPreferences bridge) before any store release, and keep
// android:allowBackup="false" (see AndroidManifest.xml) so Auto Backup
// / adb backup can never extract plaintext tokens or the IndexedDB
// mirror. This PR deliberately does NOT invent a keystore
// implementation — it only closes the backup hole and records the
// follow-up here.
//
// KNOWN LIMITATION (PR #391 M2, documented not fixed): reopening the
// app while offline still kicks the user to the login screen, because
// there is no offline session snapshot — the app cannot prove who the
// user is without reaching the server, and the refresh token alone is
// not trusted as an offline identity. A snapshot is only safe if it is
// tenant/user-scoped, short-lived, and wiped on logout; building that
// (and its expiry/rotation rules) is a separate slice, not part of this
// PR. Until then, offline use requires the app to have been opened
// online at least once per session.

import { Capacitor } from '@capacitor/core';
import { Preferences } from '@capacitor/preferences';

const ACCESS_KEY = 'dentix_cap_access_token';
const REFRESH_KEY = 'dentix_cap_refresh_token';
// Synchronous localStorage flag only — never a token. See header note (3).
const LOGGED_OUT_KEY = 'dentix_cap_logged_out';

/**
 * True only inside the Capacitor native shell (Android or iOS).
 * Uses Capacitor's own runtime detection: on Android the app is served
 * from https://localhost (NOT capacitor://), so a protocol check alone
 * is false there and the Bearer auth below would silently never run.
 * On the plain web (HF Space, dentixs.app, dev server) this is false.
 */
export const isCapacitorNative = () => {
    try {
        if (typeof Capacitor !== 'undefined' && typeof Capacitor.isNativePlatform === 'function' && Capacitor.isNativePlatform()) {
            return true;
        }
    } catch {
        // Fall through to the protocol fallback below.
    }
    return typeof window !== 'undefined'
        && typeof window.location !== 'undefined'
        && window.location.protocol === 'capacitor:';
};

// ---- In-memory cache (synchronous reads for the apiClient interceptor) ----
let cachedAccessToken = null;
let cachedRefreshToken = null;
let tokensLoaded = false;
let restorePromise = null;

/** Test-only: drop the in-memory cache so a test can re-run restore. */
export const __resetCapacitorTokenCacheForTests = () => {
    cachedAccessToken = null;
    cachedRefreshToken = null;
    tokensLoaded = false;
    restorePromise = null;
};

export const areCapacitorTokensRestored = () => tokensLoaded;

function safeGet(key) {
    try {
        return window.localStorage.getItem(key);
    } catch {
        return null;
    }
}

function safeSet(key, value) {
    try {
        if (value) window.localStorage.setItem(key, value);
    } catch {
        // Storage unavailable (private mode, quota) — auth simply won't persist.
    }
}

function safeRemove(key) {
    try {
        window.localStorage.removeItem(key);
    } catch {
        // ignore
    }
}

async function nativeGet(key) {
    try {
        const { value } = await Preferences.get({ key });
        return typeof value === 'string' ? value : null;
    } catch {
        return null;
    }
}

async function nativeSet(key, value) {
    await Preferences.set({ key, value });
}

async function nativeRemove(key) {
    try {
        await Preferences.remove({ key });
    } catch {
        // Best effort — the logout tombstone (below) covers a missed remove.
    }
}

/**
 * Synchronous read for the apiClient request interceptor and the boot
 * hint. Prefers the in-memory cache; before restore has run, falls back
 * to the localStorage copy (migration source / write-ahead copy) so a
 * request issued before boot restore still carries a token. After
 * restore, the cache is authoritative and localStorage is not consulted.
 */
function cachedOrLegacy(key, cachedValue) {
    if (cachedValue !== null) return cachedValue;
    if (tokensLoaded) return null;
    return safeGet(key);
}

export const getCapacitorAccessToken = () => cachedOrLegacy(ACCESS_KEY, cachedAccessToken);
export const getCapacitorRefreshToken = () => cachedOrLegacy(REFRESH_KEY, cachedRefreshToken);

/**
 * Persist tokens. Updates the in-memory cache synchronously so the next
 * request already carries the new access token, then writes them to
 * durable native storage. Returns a promise that resolves once the
 * native write confirms (callers that navigate away, e.g. logout flows,
 * should await it where they can). In native mode a synchronous
 * localStorage copy is written first and removed after the native write
 * confirms — see header note (2). On the web this is unchanged
 * localStorage-only behaviour.
 */
export const storeCapacitorTokens = (accessToken, refreshToken) => {
    cachedAccessToken = accessToken || null;
    cachedRefreshToken = refreshToken || null;
    tokensLoaded = true;
    // A fresh login revokes any logout tombstone (synchronous).
    safeRemove(LOGGED_OUT_KEY);

    if (!isCapacitorNative()) {
        safeSet(ACCESS_KEY, accessToken);
        safeSet(REFRESH_KEY, refreshToken);
        return Promise.resolve();
    }

    // Write-ahead copy (removed once the native write confirms).
    safeSet(ACCESS_KEY, accessToken);
    safeSet(REFRESH_KEY, refreshToken);
    const persist = (async () => {
        try {
            if (accessToken) await nativeSet(ACCESS_KEY, accessToken);
            if (refreshToken) await nativeSet(REFRESH_KEY, refreshToken);
        } catch {
            // Native write failed — keep the localStorage copy as the
            // fallback so the session still survives; restore() will
            // retry the migration on the next launch.
            return;
        }
        safeRemove(ACCESS_KEY);
        safeRemove(REFRESH_KEY);
    })();
    // Never let an un-awaited store surface an unhandled rejection.
    persist.catch(() => {});
    return persist;
};

/**
 * Clear tokens. Cache + localStorage are cleared synchronously so no
 * further request in this JS context can use them; the async native
 * removal runs in the background and a synchronous logout tombstone
 * covers the case where a page reload lands before it completes (see
 * header note (3)). Explicit logout is the only caller that should
 * clear tokens outside a definitive auth rejection.
 */
export const clearCapacitorTokens = () => {
    cachedAccessToken = null;
    cachedRefreshToken = null;
    tokensLoaded = true;
    safeRemove(ACCESS_KEY);
    safeRemove(REFRESH_KEY);

    if (!isCapacitorNative()) {
        safeRemove(LOGGED_OUT_KEY);
        return Promise.resolve();
    }

    // Tombstone first: synchronous, so it is in place before any reload.
    safeSet(LOGGED_OUT_KEY, '1');
    const removal = (async () => {
        await nativeRemove(ACCESS_KEY);
        await nativeRemove(REFRESH_KEY);
    })();
    removal.catch(() => {});
    return removal;
};

/**
 * Populate the in-memory cache from durable storage. MUST be awaited
 * before AuthProvider's boot validation (hint check + session probe) —
 * otherwise the synchronous token getters see nothing and boot looks
 * anonymous. Idempotent: concurrent callers share one restore.
 *
 * Native order per key: Preferences value wins; if absent, a
 * localStorage copy (previous-APK tokens, or a write-ahead copy from
 * an interrupted store) is migrated into Preferences once. A set
 * logout tombstone means the Preferences values are dead (logout's
 * async remove was interrupted by a reload) — they are discarded.
 * On the web this just loads the localStorage tokens into the cache;
 * behaviour is otherwise unchanged.
 */
export const restoreCapacitorTokens = () => {
    if (restorePromise) return restorePromise;
    restorePromise = (async () => {
        if (!isCapacitorNative()) {
            cachedAccessToken = safeGet(ACCESS_KEY);
            cachedRefreshToken = safeGet(REFRESH_KEY);
            tokensLoaded = true;
            return;
        }

        // Logout happened but the async native remove may have been
        // interrupted by the reload: the tombstone is authoritative.
        if (safeGet(LOGGED_OUT_KEY)) {
            cachedAccessToken = null;
            cachedRefreshToken = null;
            tokensLoaded = true;
            await nativeRemove(ACCESS_KEY);
            await nativeRemove(REFRESH_KEY);
            return;
        }

        const migrateKey = async (key) => {
            let value = null;
            try {
                value = await nativeGet(key);
            } catch {
                value = null;
            }
            if (value !== null) {
                // Durable value wins; drop any superseded localStorage
                // copy (e.g. a write-ahead copy from an earlier store)
                // so tokens never linger in two places.
                safeRemove(key);
                return value;
            }
            // No durable value — migrate a localStorage copy if one exists.
            const legacy = safeGet(key);
            if (!legacy) return null;
            try {
                await nativeSet(key, legacy);
                safeRemove(key);
            } catch {
                // Native write failed: keep the localStorage copy so the
                // next launch can retry; the cache below still gets it.
            }
            return legacy;
        };

        try {
            cachedAccessToken = await migrateKey(ACCESS_KEY);
            cachedRefreshToken = await migrateKey(REFRESH_KEY);
        } catch {
            // Never let a storage failure break boot: fall back to
            // whatever localStorage still holds.
            cachedAccessToken = safeGet(ACCESS_KEY);
            cachedRefreshToken = safeGet(REFRESH_KEY);
        }
        tokensLoaded = true;
    })().catch(() => {
        // Restore must never reject to its callers; on failure the
        // cache simply holds the localStorage fallback (or nothing).
        tokensLoaded = true;
    });
    return restorePromise;
};
