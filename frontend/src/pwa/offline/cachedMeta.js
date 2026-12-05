// Offline-flag reader shared by CachedDataNote and the hooks that
// surface fromCache/cachedAt (usePayments, useExpenses).
//
// The offline flags travel on the served data itself: arrays carry
// `_offlineCached` / `_cachedAt` non-enumerably (see readCache.js
// toCachedResponse), objects carry them enumerably. Kept in its own
// module (not in CachedDataNote.jsx) so that file only exports a
// component (react-refresh rule).
export function getCachedMeta(data) {
    if (!data || typeof data !== 'object') return { fromCache: false, cachedAt: null };
    return {
        fromCache: data._offlineCached === true,
        cachedAt: data._cachedAt ?? null,
    };
}
