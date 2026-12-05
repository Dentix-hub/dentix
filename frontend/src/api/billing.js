import { api } from './apiClient';
import { isCapacitorNative } from './capacitorAuth';
import { getOfflineStore } from '../pwa/offline/offlineDb';
import { getCachedRead, isReadCacheStale, toCachedResponse } from '../pwa/offline/readCache';
import { isTransientReadError, queryMirrorPayments, queryMirrorExpenses } from '../pwa/offline/mirror';

// Capacitor-only mirror fallback: serve the request from the local data
// mirror when the server read failed; rethrow the original error when
// the mirror has nothing usable (never seeded, or stale).
async function mirrorFallback(error, read) {
    // C3 (PR #391): fall back to cached/mirrored data ONLY on
    // network/unreachable/5xx errors. A 4xx (401/403/404) is the server
    // refusing — rethrow it, never serve cached PHI as if success.
    if (!isTransientReadError(error)) throw error;
    const res = await read(await getOfflineStore());
    if (!res) throw error;
    return res;
}

export const createPayment = (data) => api.post('/api/v1/payments', data);
export const getPayments = async (params) => {
    try {
        // NOTE: the api.get calls MUST be awaited here — a merely-returned
        // (not awaited) rejected promise escapes this try/catch.
        return params && Object.keys(params).length > 0 ? await api.get('/api/v1/payments', { params }) : await api.get('/api/v1/payments');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => queryMirrorPayments(store, params || {}));
    }
};
export const getAllPayments = async (params) => {
    try {
        return params && Object.keys(params).length > 0 ? await api.get('/api/v1/payments', { params }) : await api.get('/api/v1/payments');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => queryMirrorPayments(store, params || {}));
    }
};
export const getFinancialStats = () => api.get('/api/v1/expenses/stats');
export const getDashboardStats = async () => {
    try {
        return await api.get('/api/v1/stats/dashboard');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        // H5: dashboard aggregates are NOT mirrored, so the read cache
        // stays the only fallback here. C3: a 4xx rethrows immediately.
        if (!isTransientReadError(error)) throw error;
        const store = await getOfflineStore();
        const entry = await getCachedRead(store, '/api/v1/stats/dashboard');
        if (!entry || isReadCacheStale(entry)) throw error;
        return toCachedResponse(entry);
    }
};
export const getTodayPayments = () => api.get('/api/v1/payments/today/payments');
export const getTodayDebtors = () => api.get('/api/v1/payments/today/debtors');
export const deletePayment = (id) => api.delete(`/api/v1/payments/${id}`);

export const getExpenses = async (params) => {
    try {
        return params && Object.keys(params).length > 0 ? await api.get('/api/v1/expenses', { params }) : await api.get('/api/v1/expenses');
    } catch (error) {
        if (!isCapacitorNative()) throw error;
        return mirrorFallback(error, (store) => queryMirrorExpenses(store, params || {}));
    }
};
export const createExpense = (data) => api.post('/api/v1/expenses', data);
export const deleteExpense = (id) => api.delete(`/api/v1/expenses/${id}`);
