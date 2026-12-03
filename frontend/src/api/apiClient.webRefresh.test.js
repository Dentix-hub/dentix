import { beforeEach, describe, expect, it, vi } from 'vitest';

// Plain-web refresh tests: the 401 interceptor must NEVER attach an
// `Authorization: Bearer` header on the web. The backend returns
// access_token in the refresh JSON body for the web too (login.py), so
// processQueue resolves queued requests with a token — but on the web
// that token must stay in the httpOnly cookie, never in a header.
// (PR #391 C2 follow-up: the failedQueue retry used to attach it
// unconditionally, leaking Bearer auth onto plain-web retries.)

const axiosState = vi.hoisted(() => ({
    responseErrorHandler: null,
    post: vi.fn(),
    client: null,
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

// Plain web: NOT a native platform.
vi.mock('@capacitor/core', () => ({
    Capacitor: { isNativePlatform: () => false },
}));

vi.mock('@capacitor/preferences', () => ({
    Preferences: {
        get: vi.fn(async () => ({ value: null })),
        set: vi.fn(async () => {}),
        remove: vi.fn(async () => {}),
    },
}));

describe('API client plain-web token refresh', () => {
    let authStore;

    beforeEach(async () => {
        vi.resetModules();
        window.localStorage.clear();
        axiosState.responseErrorHandler = null;
        axiosState.post.mockReset();
        axiosState.client?.mockReset();
        axiosState.client?.mockResolvedValue({ data: {} });
        ({ useAuthStore: authStore } = await import('@/store/auth.store'));
        authStore.getState().clearAuth();
        authStore.getState().setUser({ id: 2, role: 'admin', tenant_id: 7 });
        await import('./apiClient');
    });

    it('refreshes via the cookie path (no Bearer form field)', async () => {
        axiosState.post.mockResolvedValue({
            data: { access_token: 'acc-web-new', refresh_token: 'ref-web-new' },
        });

        await axiosState.responseErrorHandler({
            config: { url: '/api/v1/notifications' },
            response: { status: 401 },
        });

        expect(axiosState.post).toHaveBeenCalledWith(
            expect.stringContaining('/api/v1/auth/refresh'),
            null,
            expect.objectContaining({ withCredentials: true, timeout: 10000 }),
        );
    });

    it('does NOT attach Authorization: Bearer when retrying queued requests after a 401', async () => {
        axiosState.post.mockResolvedValue({
            data: { access_token: 'acc-web-new', refresh_token: 'ref-web-new' },
        });

        // Two concurrent 401s: the first triggers the refresh, the
        // second waits in failedQueue and is retried when the refresh
        // resolves (processQueue resolves it with 'acc-web-new').
        const first = axiosState.responseErrorHandler({
            config: { url: '/api/v1/patients' },
            response: { status: 401 },
        });
        const second = axiosState.responseErrorHandler({
            config: { url: '/api/v1/appointments' },
            response: { status: 401 },
        });
        await Promise.all([first, second]);

        // Both retries happened…
        expect(axiosState.client).toHaveBeenCalledTimes(2);
        // …and neither carried a Bearer header: on the plain web the
        // token lives in the httpOnly cookie, never in a header.
        for (const [config] of axiosState.client.mock.calls) {
            expect(config.headers?.Authorization).toBeUndefined();
        }
        expect(axiosState.client).toHaveBeenCalledWith(
            expect.objectContaining({ url: '/api/v1/patients', _retry: true }),
        );
        expect(axiosState.client).toHaveBeenCalledWith(
            expect.objectContaining({ url: '/api/v1/appointments', _retry: true }),
        );
    });
});
