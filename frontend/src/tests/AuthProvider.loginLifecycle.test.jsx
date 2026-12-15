import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import AuthProvider from '@/auth/AuthProvider';
import { useAuth } from '@/auth/useAuth';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';

const apiLoginMock = vi.hoisted(() => vi.fn());
const getSessionSilentMock = vi.hoisted(() => vi.fn());
const hasSessionCookieHintMock = vi.hoisted(() => vi.fn());
const clearSessionCookieHintMock = vi.hoisted(() => vi.fn());

vi.mock('@/api', () => ({
    api: { post: vi.fn() },
    login: apiLoginMock,
    registerClinic: vi.fn(),
    getSessionSilent: getSessionSilentMock,
    hasSessionCookieHint: hasSessionCookieHintMock,
    clearSessionCookieHint: clearSessionCookieHintMock,
}));

vi.mock('@/utils', () => ({ logout: vi.fn() }));
vi.mock('@/utils/logger', () => ({
    logger: { log: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

function deferred() {
    let resolve;
    const promise = new Promise((resolvePromise) => {
        resolve = resolvePromise;
    });
    return { promise, resolve };
}

function LoginHarness() {
    const auth = useAuth();
    if (auth.isAuthenticated) return <div>Dashboard ready</div>;
    return (
        <button type="button" onClick={() => void auth.login('admin', 'secret')}>
            Log in
        </button>
    );
}

function SessionHarness() {
    const auth = useAuth();
    return <div>{auth.isAuthenticated ? 'Session restored' : 'Anonymous'}</div>;
}

describe('AuthProvider login lifecycle', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        hasSessionCookieHintMock.mockReturnValue(false);
        getSessionSilentMock.mockRejectedValue({ response: { status: 401 } });
        useAuthStore.setState({
            user: null,
            isAuthLoading: true,
            isAuthenticated: false,
            is2faPending: false,
            tempToken: null,
        });
        useTenantStore.getState().clearTenant();
    });

    it('does not wake the auth backend on a genuine anonymous cold start', async () => {
        render(
            <AuthProvider>
                <SessionHarness />
            </AuthProvider>
        );

        expect(await screen.findByText('Anonymous')).toBeInTheDocument();
        expect(getSessionSilentMock).not.toHaveBeenCalled();
        expect(clearSessionCookieHintMock).not.toHaveBeenCalled();
    });

    it('restores an httpOnly PWA session when the readable session hint exists', async () => {
        const fetchTenant = vi.fn().mockResolvedValue(undefined);
        useTenantStore.setState({ fetchTenant });
        hasSessionCookieHintMock.mockReturnValue(true);
        getSessionSilentMock.mockResolvedValue({
            data: { id: 8, name: 'Clinic Admin', role: 'admin', tenant_id: 44 },
        });

        render(
            <AuthProvider>
                <SessionHarness />
            </AuthProvider>
        );

        expect(await screen.findByText('Session restored')).toBeInTheDocument();
        expect(getSessionSilentMock).toHaveBeenCalledTimes(1);
        expect(fetchTenant).toHaveBeenCalledTimes(1);
        expect(clearSessionCookieHintMock).not.toHaveBeenCalled();
        expect(useAuthStore.getState().user).toMatchObject({ id: 8, tenant_id: 44 });
    });

    it('clears a stale PWA session hint after a definitive 401', async () => {
        hasSessionCookieHintMock.mockReturnValue(true);
        getSessionSilentMock.mockRejectedValue({ response: { status: 401 } });

        render(
            <AuthProvider>
                <SessionHarness />
            </AuthProvider>
        );

        expect(await screen.findByText('Anonymous')).toBeInTheDocument();
        expect(getSessionSilentMock).toHaveBeenCalledTimes(1);
        expect(clearSessionCookieHintMock).toHaveBeenCalledTimes(1);
    });

    it('keeps the PWA session hint after a transient network failure', async () => {
        hasSessionCookieHintMock.mockReturnValue(true);
        getSessionSilentMock.mockRejectedValue(new Error('network unavailable'));

        render(
            <AuthProvider>
                <SessionHarness />
            </AuthProvider>
        );

        expect(await screen.findByText('Anonymous')).toBeInTheDocument();
        expect(getSessionSilentMock).toHaveBeenCalledTimes(1);
        expect(clearSessionCookieHintMock).not.toHaveBeenCalled();
    });

    it('does not mount the authenticated dashboard before tenant hydration finishes', async () => {
        const tenantHydration = deferred();
        const fetchTenant = vi.fn(() => tenantHydration.promise);
        useTenantStore.setState({ fetchTenant });
        apiLoginMock.mockResolvedValue({
            data: {
                role: 'admin',
                user_status: 'active',
                user: { id: 7, name: 'Clinic Admin', role: 'admin', tenant_id: 44 },
            },
        });

        render(
            <AuthProvider>
                <LoginHarness />
            </AuthProvider>
        );

        const loginButton = await screen.findByRole('button', { name: 'Log in' });
        fireEvent.click(loginButton);

        await waitFor(() => expect(fetchTenant).toHaveBeenCalledTimes(1));
        expect(useAuthStore.getState().user).toBeNull();
        expect(screen.queryByText('Dashboard ready')).toBeNull();

        await act(async () => {
            tenantHydration.resolve();
            await tenantHydration.promise;
        });

        expect(await screen.findByText('Dashboard ready')).toBeInTheDocument();
        expect(useAuthStore.getState().user).toMatchObject({ id: 7, tenant_id: 44 });
    });

    it('stores the real display name from full_name for the sidebar', async () => {
        useTenantStore.setState({ fetchTenant: vi.fn().mockResolvedValue(undefined) });
        apiLoginMock.mockResolvedValue({
            data: {
                role: 'admin',
                user_status: 'active',
                user: { id: 9, full_name: 'Dr. Nadia Hassan', name: 'Nadia', username: 'nadia', role: 'admin', tenant_id: 3 },
            },
        });

        render(
            <AuthProvider>
                <LoginHarness />
            </AuthProvider>
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Log in' }));

        await waitFor(() => expect(useAuthStore.getState().user?.name).toBe('Dr. Nadia Hassan'));
    });

    it('falls back to the username instead of a generic User label', async () => {
        useTenantStore.setState({ fetchTenant: vi.fn().mockResolvedValue(undefined) });
        apiLoginMock.mockResolvedValue({
            data: {
                role: 'admin',
                user_status: 'active',
                user: { id: 10, username: 'dr_hassan', role: 'admin', tenant_id: 3 },
            },
        });

        render(
            <AuthProvider>
                <LoginHarness />
            </AuthProvider>
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Log in' }));

        await waitFor(() => expect(useAuthStore.getState().user?.name).toBe('dr_hassan'));
        expect(useAuthStore.getState().user?.name).not.toBe('User');
    });
});
