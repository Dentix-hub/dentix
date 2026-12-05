import { beforeEach, describe, expect, it, vi } from 'vitest';

// Capacitor-mode refresh tests: the 401 interceptor must only purge the
// stored session on a DEFINITIVE auth rejection. A refresh that fails
// with no response (network error / timeout / HF cold start) or a 5xx
// must keep the stored 7-day refresh token so the next launch can
// still recover the session.
const axiosState = vi.hoisted(() => ({
    responseErrorHandler: null,
    post: vi.fn(),
    client: null,
}));

const mocks = vi.hoisted(() => ({
    prefStore: new Map(),
}));

vi.mock('axios', () => {
    const client = vi.fn();
    axiosState.client = client;
    client.interceptors = {
        request: { use: vi.fn() },
        response: {
            use: vi.fn((_success, error) => {
                axiosState.responseErrorHandler = error;
            }),
        },
    };

    const axios = {
        create: vi.fn(() => client),
        post: axiosState.post,
    };

    return { default: axios };
});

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

const ACCESS_KEY = 'dentix_cap_access_token';
const REFRESH_KEY = 'dentix_cap_refresh_token';

describe('API client Capacitor token refresh', () => {
    let authStore;
    let capacitorAuth;

    beforeEach(async () => {
        vi.resetModules();
        mocks.prefStore.clear();
        window.localStorage.clear();
        axiosState.responseErrorHandler = null;
        axiosState.post.mockReset();
        axiosState.client?.mockReset();
        axiosState.client?.mockResolvedValue({ data: {} });
        ({ useAuthStore: authStore } = await import('@/store/auth.store'));
        authStore.getState().clearAuth();
        capacitorAuth = await import('./capacitorAuth');
        await capacitorAuth.storeCapacitorTokens('acc-old', 'ref-old');
        authStore.getState().setUser({ id: 2, role: 'admin', tenant_id: 7 });
        await import('./apiClient');
    });

    it('keeps stored tokens when refresh fails with a network error (no response)', async () => {
        const networkError = new Error('Network Error');
        axiosState.post.mockRejectedValue(networkError);

        await expect(axiosState.responseErrorHandler({
            config: { url: '/api/v1/notifications' },
            response: { status: 401 },
        })).rejects.toBe(networkError);

        // Tokens survive: the next launch can still refresh.
        expect(mocks.prefStore.get(REFRESH_KEY)).toBe('ref-old');
        expect(mocks.prefStore.get(ACCESS_KEY)).toBe('acc-old');
        expect(capacitorAuth.getCapacitorRefreshToken()).toBe('ref-old');
        // But this launch is signed out: authenticated polling stops and
        // the login screen shows.
        expect(authStore.getState().user).toBeNull();
        expect(authStore.getState().isAuthenticated).toBe(false);
    });

    it('keeps stored tokens when refresh fails with a 500', async () => {
        const serverError = {
            response: { status: 500, data: { detail: 'Internal Server Error' } },
        };
        axiosState.post.mockRejectedValue(serverError);

        await expect(axiosState.responseErrorHandler({
            config: { url: '/api/v1/notifications' },
            response: { status: 401 },
        })).rejects.toBe(serverError);

        expect(mocks.prefStore.get(REFRESH_KEY)).toBe('ref-old');
        expect(capacitorAuth.getCapacitorRefreshToken()).toBe('ref-old');
        expect(authStore.getState().user).toBeNull();
    });

    it('clears stored tokens and redirects when refresh is rejected with 401', async () => {
        const replace = vi.fn();
        vi.stubGlobal('location', { replace, href: '' });
        const refreshError = {
            response: { status: 401, data: { detail: 'Invalid refresh token' } },
        };
        axiosState.post.mockRejectedValue(refreshError);

        await expect(axiosState.responseErrorHandler({
            config: { url: '/api/v1/notifications' },
            response: { status: 401 },
        })).rejects.toBe(refreshError);

        expect(mocks.prefStore.has(ACCESS_KEY)).toBe(false);
        expect(mocks.prefStore.has(REFRESH_KEY)).toBe(false);
        expect(capacitorAuth.getCapacitorAccessToken()).toBeNull();
        expect(capacitorAuth.getCapacitorRefreshToken()).toBeNull();
        expect(authStore.getState().user).toBeNull();
        expect(replace).toHaveBeenCalledWith('/login?reason=session_expired');
        vi.unstubAllGlobals();
    });

    it('rotates and persists tokens when refresh succeeds', async () => {
        axiosState.post.mockResolvedValue({
            data: { access_token: 'acc-new', refresh_token: 'ref-new' },
        });

        await axiosState.responseErrorHandler({
            config: { url: '/api/v1/notifications' },
            response: { status: 401 },
        });

        expect(axiosState.post).toHaveBeenCalledWith(
            expect.stringContaining('/api/v1/auth/refresh'),
            expect.any(FormData),
            // 90s (not 30s): the refresh must survive an HF Space cold
            // start (30-60s+) or a valid 7-day session is discarded.
            expect.objectContaining({ timeout: 90000 }),
        );
        const sentForm = axiosState.post.mock.calls[0][1];
        expect(sentForm.get('refresh_token')).toBe('ref-old');
        expect(mocks.prefStore.get(ACCESS_KEY)).toBe('acc-new');
        expect(mocks.prefStore.get(REFRESH_KEY)).toBe('ref-new');
        expect(capacitorAuth.getCapacitorAccessToken()).toBe('acc-new');
        expect(axiosState.client).toHaveBeenCalledWith(
            expect.objectContaining({ url: '/api/v1/notifications', _retry: true }),
        );
    });
});
