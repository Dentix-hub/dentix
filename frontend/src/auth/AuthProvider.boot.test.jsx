import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';

// Boot tests for AuthProvider in Capacitor mode: the prime suspect for
// "login required every time" was initAuth's catch calling
// clearLocalSession() unconditionally, which wiped the stored tokens on
// ANY boot failure — including a network error / HF cold start. These
// tests render the real AuthProvider against a mocked axios client and
// a mocked native Preferences store (separate from localStorage).
const axiosState = vi.hoisted(() => ({
    clientGet: vi.fn(),
    clientPost: vi.fn(),
}));

const mocks = vi.hoisted(() => ({
    prefStore: new Map(),
}));

vi.mock('axios', () => {
    const client = Object.assign(vi.fn(), {
        get: axiosState.clientGet,
        post: axiosState.clientPost,
    });
    client.interceptors = {
        request: { use: vi.fn() },
        response: { use: vi.fn() },
    };

    return {
        default: {
            create: vi.fn(() => client),
            post: axiosState.clientPost,
        },
    };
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

async function renderProvider() {
    const { default: AuthProvider } = await import('@/auth/AuthProvider.jsx');
    render(
        <AuthProvider>
            <div>booted-child</div>
        </AuthProvider>,
    );
    // Splash unmounts once initAuth settles (loading -> false).
    await waitFor(() => expect(screen.getByText('booted-child')).toBeInTheDocument());
}

describe('AuthProvider boot (Capacitor mode)', () => {
    beforeEach(() => {
        vi.resetModules();
        mocks.prefStore.clear();
        window.localStorage.clear();
        axiosState.clientGet.mockReset();
        axiosState.clientPost.mockReset();
    });

    it('keeps stored tokens when boot validation fails with a network error', async () => {
        mocks.prefStore.set(ACCESS_KEY, 'acc-boot');
        mocks.prefStore.set(REFRESH_KEY, 'ref-boot');
        axiosState.clientGet.mockRejectedValue(new Error('Network Error'));

        await renderProvider();

        // Boot actually attempted the session validation (hint was true).
        expect(axiosState.clientGet).toHaveBeenCalledWith(
            '/api/auth/session',
            expect.objectContaining({ _silentAuth: true }),
        );
        // This launch is signed out, but the stored session survives so
        // the next launch can still refresh it.
        const { useAuthStore } = await import('@/store/auth.store');
        expect(useAuthStore.getState().user).toBeNull();
        expect(mocks.prefStore.get(ACCESS_KEY)).toBe('acc-boot');
        expect(mocks.prefStore.get(REFRESH_KEY)).toBe('ref-boot');
        const capacitorAuth = await import('@/api/capacitorAuth');
        expect(capacitorAuth.getCapacitorRefreshToken()).toBe('ref-boot');
    });

    it('clears stored tokens when boot validation is rejected with 401', async () => {
        mocks.prefStore.set(ACCESS_KEY, 'acc-boot');
        mocks.prefStore.set(REFRESH_KEY, 'ref-boot');
        axiosState.clientGet.mockRejectedValue({
            response: { status: 401 },
            config: { url: '/api/auth/session', _silentAuth: true },
        });

        await renderProvider();

        expect(mocks.prefStore.has(ACCESS_KEY)).toBe(false);
        expect(mocks.prefStore.has(REFRESH_KEY)).toBe(false);
        const capacitorAuth = await import('@/api/capacitorAuth');
        expect(capacitorAuth.getCapacitorAccessToken()).toBeNull();
        expect(capacitorAuth.getCapacitorRefreshToken()).toBeNull();
    });

    it('migrates legacy localStorage tokens on boot and keeps them after a network error', async () => {
        window.localStorage.setItem(ACCESS_KEY, 'legacy-acc');
        window.localStorage.setItem(REFRESH_KEY, 'legacy-ref');
        axiosState.clientGet.mockRejectedValue(new Error('Network Error'));

        await renderProvider();

        expect(mocks.prefStore.get(ACCESS_KEY)).toBe('legacy-acc');
        expect(mocks.prefStore.get(REFRESH_KEY)).toBe('legacy-ref');
        expect(window.localStorage.getItem(ACCESS_KEY)).toBeNull();
        expect(window.localStorage.getItem(REFRESH_KEY)).toBeNull();
    });

    it('does not probe the session when no tokens are stored', async () => {
        await renderProvider();

        expect(axiosState.clientGet).not.toHaveBeenCalled();
        const { useAuthStore } = await import('@/store/auth.store');
        expect(useAuthStore.getState().user).toBeNull();
    });
});
