// PR #391 C2 — the 401-refresh retry must carry the FRESH token.
//
// Unlike apiClient.capacitorRefresh.test.js (which mocks axios.create,
// so the request/response interceptors NEVER run), this file drives the
// REAL `api` axios instance end to end: a custom adapter plays the
// server (401 with the old token, then 200), and the refresh POST is
// the only mocked call (vi.spyOn on the real axios). If the retry
// re-sent the expired token, the adapter would 401 again and the test
// would see it — that is exactly the bug this fix closes.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';

const mocks = vi.hoisted(() => ({
    prefStore: new Map(),
}));

vi.mock('@capacitor/core', () => ({
    Capacitor: { isNativePlatform: () => true },
}));

vi.mock('@capacitor/preferences', () => ({
    Preferences: {
        get: vi.fn(async ({ key }) => ({
            value: mocks.prefStore.has(key) ? mocks.prefStore.get(key) : null,
        })),
        set: vi.fn(async ({ key, value }) => {
            mocks.prefStore.set(key, value);
        }),
        remove: vi.fn(async ({ key }) => {
            mocks.prefStore.delete(key);
        }),
    },
}));

function http401(config) {
    const error = new Error('Request failed with status code 401');
    error.config = config;
    error.response = { status: 401, data: { detail: 'Token expired' } };
    return error;
}

describe('API client 401-refresh retry carries the fresh token (real interceptors)', () => {
    let api;
    let capacitorAuth;
    let postSpy;
    let seenAuthorizations;
    let originalAdapter;

    beforeEach(async () => {
        mocks.prefStore.clear();
        window.localStorage.clear();
        window.sessionStorage.clear();
        seenAuthorizations = [];
        ({ api } = await import('./apiClient'));
        originalAdapter = api.defaults.adapter;
        capacitorAuth = await import('./capacitorAuth');
        await capacitorAuth.storeCapacitorTokens('acc-old', 'ref-old');
        // The refresh POST is the only mocked network call; everything
        // else goes through the adapter below.
        postSpy = vi.spyOn(axios, 'post').mockResolvedValue({
            data: { access_token: 'acc-new', refresh_token: 'ref-new' },
        });
        // Adapter: first attempt of any request 401s (expired token);
        // every later attempt succeeds and records the Authorization
        // header it actually received.
        const attempts = new Map();
        api.defaults.adapter = async (config) => {
            const key = `${config.method}:${config.url}`;
            const count = (attempts.get(key) || 0) + 1;
            attempts.set(key, count);
            seenAuthorizations.push(config.headers?.Authorization ?? null);
            if (count === 1) throw http401(config);
            return {
                data: { ok: true },
                status: 200,
                statusText: 'OK',
                headers: {},
                config,
            };
        };
    });

    afterEach(() => {
        postSpy.mockRestore();
        api.defaults.adapter = originalAdapter;
    });

    it('retries with Bearer acc-new after a successful refresh (not the expired acc-old)', async () => {
        const res = await api.get('/api/v1/patients');
        expect(res.data).toEqual({ ok: true });
        // First attempt carried the expired token; the retry carried the fresh one.
        expect(seenAuthorizations[0]).toBe('Bearer acc-old');
        expect(seenAuthorizations[1]).toBe('Bearer acc-new');
        expect(postSpy).toHaveBeenCalledTimes(1);
        expect(capacitorAuth.getCapacitorAccessToken()).toBe('acc-new');
        expect(capacitorAuth.getCapacitorRefreshToken()).toBe('ref-new');
    });

    it('a concurrent request queued during the refresh also retries with the fresh token', async () => {
        const [first, second] = await Promise.all([
            api.get('/api/v1/patients'),
            api.get('/api/v1/appointments'),
        ]);
        expect(first.data).toEqual({ ok: true });
        expect(second.data).toEqual({ ok: true });
        // Exactly one refresh for both requests…
        expect(postSpy).toHaveBeenCalledTimes(1);
        // …and both retries carried the fresh token (both first attempts
        // carried the expired one).
        const retries = seenAuthorizations.filter((h) => h === 'Bearer acc-new');
        expect(retries).toHaveLength(2);
        expect(seenAuthorizations.filter((h) => h === 'Bearer acc-old')).toHaveLength(2);
    });
});
