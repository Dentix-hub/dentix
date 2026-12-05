import { describe, expect, it } from 'vitest';
import { createOfflineStore, MemoryOfflineBackend } from './offlineDb';
import {
    cacheKeyForGet,
    storeGetResponse,
    getCachedRead,
    isReadCacheStale,
    toCachedResponse,
    READ_CACHE_TTL_MS,
} from './readCache';

describe('cacheKeyForGet — only the three daily lists are cached', () => {
    it('caches the patients list, appointments list and dashboard stats', () => {
        expect(cacheKeyForGet('/api/v1/patients')).toBe('patients-list');
        expect(cacheKeyForGet('/api/v1/patients/directory', { q: 'ahmed' })).toBe('patients-list?q=ahmed');
        expect(cacheKeyForGet('/api/v1/appointments')).toBe('appointments-list');
        expect(cacheKeyForGet('/api/v1/stats/dashboard')).toBe('dashboard-stats');
    });

    it('does NOT cache anything else (no PHI beyond the three lists)', () => {
        expect(cacheKeyForGet('/api/v1/patients/42')).toBeNull();
        expect(cacheKeyForGet('/api/v1/patients/42/clinical-workspace')).toBeNull();
        expect(cacheKeyForGet('/api/v1/patients/42/payments')).toBeNull();
        expect(cacheKeyForGet('/api/v1/payments')).toBeNull();
        expect(cacheKeyForGet('/api/v1/prescriptions/3/print')).toBeNull();
        expect(cacheKeyForGet('/api/v1/auth/session')).toBeNull();
        expect(cacheKeyForGet('/api/v1/patients/search', { q: 'x' })).toBeNull();
    });

    it('folds params into the key so filtered pages do not clobber the list', () => {
        expect(cacheKeyForGet('/api/v1/patients/directory', { limit: 30, q: 'a' }))
            .toBe('patients-list?limit=30&q=a');
        expect(cacheKeyForGet('/api/v1/patients/directory', { q: 'a', limit: 30 }))
            .toBe('patients-list?limit=30&q=a');
        expect(cacheKeyForGet('/api/v1/patients/directory', {})).toBe('patients-list');
    });
});

describe('cached reads round-trip', () => {
    it('stores a GET response and returns it for the same request', async () => {
        const store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        const stored = await storeGetResponse(store, { url: '/api/v1/appointments' }, [{ id: 1 }]);
        expect(stored).toBe(true);
        const entry = await getCachedRead(store, '/api/v1/appointments');
        expect(entry.data).toEqual([{ id: 1 }]);
        expect(entry.cachedAt).toBeGreaterThan(0);
        expect(isReadCacheStale(entry)).toBe(false);
    });

    it('returns null for uncached URLs and never stores them', async () => {
        const store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        expect(await storeGetResponse(store, { url: '/api/v1/patients/42' }, { id: 42 })).toBe(false);
        expect(await getCachedRead(store, '/api/v1/patients/42')).toBeNull();
    });

    it('treats entries older than the TTL as stale', () => {
        const fresh = { cachedAt: Date.now() };
        const old = { cachedAt: Date.now() - READ_CACHE_TTL_MS - 1000 };
        expect(isReadCacheStale(fresh)).toBe(false);
        expect(isReadCacheStale(old)).toBe(true);
        expect(isReadCacheStale(null)).toBe(true);
    });
});

describe('toCachedResponse — the fallback must preserve the data shape', () => {
    it('returns arrays as arrays (never spread into an object)', () => {
        const res = toCachedResponse({ key: 'patients-list', data: [{ id: 1 }, { id: 2 }], cachedAt: 123 });
        expect(Array.isArray(res.data)).toBe(true);
        expect(res.data).toEqual([{ id: 1 }, { id: 2 }]);
        expect(res.data._offlineCached).toBe(true);
        expect(res.data._cachedAt).toBe(123);
        // Flags are non-enumerable: the value still behaves as a plain list
        // for JSON.stringify, spreads and .map/.flatMap.
        expect(JSON.stringify(res.data)).toBe('[{"id":1},{"id":2}]');
        expect(res.data.map((p) => p.id)).toEqual([1, 2]);
        expect(res._offlineCached).toBe(true);
        expect(res._cachedAt).toBe(123);
    });

    it('returns objects as objects with the flags enumerable', () => {
        const res = toCachedResponse({ key: 'dashboard-stats', data: { total_patients: 5 }, cachedAt: 456 });
        expect(res.data).toEqual({ total_patients: 5, _offlineCached: true, _cachedAt: 456 });
    });

    it('returns null for a missing entry', () => {
        expect(toCachedResponse(null)).toBeNull();
    });

    it('a cached directory array round-trips through the store and stays an array', async () => {
        const store = await createOfflineStore({ backend: new MemoryOfflineBackend() });
        await storeGetResponse(store, { url: '/api/v1/patients/directory', params: { limit: 30, scope: 'all' } }, [{ id: 7 }]);
        const entry = await getCachedRead(store, '/api/v1/patients/directory', { limit: 30, scope: 'all' });
        const res = toCachedResponse(entry);
        expect(Array.isArray(res.data)).toBe(true);
        expect(res.data).toEqual([{ id: 7 }]);
    });
});
