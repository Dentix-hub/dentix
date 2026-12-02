// Cached reads — stale-but-usable GET data while offline (Capacitor only).
//
// WHAT IS CACHED (and nothing else — deliberately narrow, to limit PHI
// held on the device beyond the server):
//   * patients-list    GET /api/v1/patients and /api/v1/patients/directory
//                      (the daily patients list / directory)
//   * appointments-list GET /api/v1/appointments (today's appointments
//                      are filtered client-side from this list)
//   * dashboard-stats  GET /api/v1/stats/dashboard (dashboard summary)
// NOT cached: single-patient details, clinical workspaces, teeth,
// prescriptions, payments detail, invoices, attachments/files, search
// results, admin data, or any other GET. If a screen needs data beyond
// these three lists while offline, it shows the offline banner, not
// stale data.
//
// CONFLICT RULE: server-wins for reads. Every successful GET overwrites
// its cache entry; on sync, React Query is invalidated (see
// useOfflineSync) so the server response replaces the cached render.
// Cache entries are ALWAYS labelled stale in the UI when served offline
// (PendingSyncBadge / the cached-data note the patch adds to the three
// screens) — a cached list is never presented as live data.
// Entries expire after READ_CACHE_TTL_MS (24h); expired entries are
// treated as absent.

export const READ_CACHE_TTL_MS = 24 * 60 * 60 * 1000;

/**
 * Registry of cacheable GETs. `keyFor(url, params)` returns the stable
 * cache key or null when the request must not be cached.
 * Params are folded into the key (sorted) so a filtered directory page
 * does not overwrite the unfiltered list.
 */
export function cacheKeyForGet(url = '', params = undefined) {
    const path = (url || '').split('?')[0];
    let base = null;
    if (path === '/api/v1/patients' || path === '/api/v1/patients/directory') {
        base = 'patients-list';
    } else if (path === '/api/v1/appointments') {
        base = 'appointments-list';
    } else if (path === '/api/v1/stats/dashboard') {
        base = 'dashboard-stats';
    }
    if (!base) return null;
    if (params && typeof params === 'object' && Object.keys(params).length > 0) {
        const query = Object.keys(params)
            .sort()
            .filter((key) => params[key] !== undefined && params[key] !== null && params[key] !== '')
            .map((key) => `${encodeURIComponent(key)}=${encodeURIComponent(String(params[key]))}`)
            .join('&');
        return query ? `${base}?${query}` : base;
    }
    return base;
}

export function isReadCacheStale(entry, now = Date.now()) {
    if (!entry) return true;
    return now - (entry.cachedAt || 0) > READ_CACHE_TTL_MS;
}

/**
 * Store a successful GET response in the read cache (Capacitor only —
 * callers gate on isCapacitorNative(); this helper itself stays pure so
 * the apiClient patch can call it unconditionally after the gate).
 * `data` is the UNWRAPPED response data (what api.get resolves to).
 * Only JSON-safe data is stored; anything else is skipped, never thrown.
 */
export async function storeGetResponse(store, config, data) {
    if (!store) return false;
    const key = cacheKeyForGet(config?.url, config?.params);
    if (!key) return false;
    try {
        const serialised = JSON.parse(JSON.stringify(data ?? null));
        await store.putReadCache({ key, url: config.url, data: serialised, cachedAt: Date.now() });
        return true;
    } catch {
        return false;
    }
}

/**
 * Build the axios-shaped response for a cached entry, preserving the
 * response's data SHAPE. This matters: the three cached lists are all
 * arrays (the backend returns a list envelope which the apiClient
 * unwraps to an array), and the old code did `{ ...entry.data }` — which
 * spreads an array into a plain object with numeric keys. Consumers
 * expect an array (`res.data || []`, `pages.flatMap(page => page.items)`),
 * so the old fallback could never render a cached list: the Patients
 * screen would get one broken "patient" (the object itself) instead of
 * the list. Arrays are therefore copied as arrays, with the
 * offline flags attached non-enumerably (so `JSON.stringify`, spreads
 * and `.map`/`.flatMap` treat the value as a plain list, while
 * `res.data._offlineCached` still reads true). Objects are spread as
 * before. `_pagination` is non-enumerable on the live array and is lost
 * in the cache's JSON round-trip, so a cached page reports "no more
 * pages" — acceptable: the cached first page is what we can show.
 */
export function toCachedResponse(entry) {
    if (!entry) return null;
    let data;
    if (Array.isArray(entry.data)) {
        data = [...entry.data];
        Object.defineProperty(data, '_offlineCached', { value: true, enumerable: false });
        Object.defineProperty(data, '_cachedAt', { value: entry.cachedAt, enumerable: false });
    } else if (entry.data && typeof entry.data === 'object') {
        data = { ...entry.data, _offlineCached: true, _cachedAt: entry.cachedAt };
    } else {
        data = entry.data;
    }
    return { data, _offlineCached: true, _cachedAt: entry.cachedAt };
}

/** Read a cached GET. Returns the entry ({key, url, data, cachedAt}) or null. */
export async function getCachedRead(store, url, params) {
    if (!store) return null;
    const key = cacheKeyForGet(url, params);
    if (!key) return null;
    try {
        return await store.getReadCache(key);
    } catch {
        return null;
    }
}
