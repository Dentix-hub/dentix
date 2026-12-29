import { useCallback, useEffect } from 'react';
import {
    login as apiLogin,
    registerClinic,
    getSessionSilent,
    hasSessionCookieHint,
    clearSessionCookieHint,
    api,
} from '@/api';
import { logout as apiLogout } from '@/utils';
import { logger } from '@/utils/logger';
import { queryClient } from '@/lib/queryClient';
import AuthContext from './useAuth';
import { useTenantStore } from '@/store/tenant.store';
import { useAuthStore } from '@/store/auth.store';
import { resetRestoreEpochDiscovery } from '@/pwa/restoreEpoch';

function pickPermissionFields(source) {
    if (!source || typeof source !== 'object') return {};
    const fields = {};
    if (source.permissions !== undefined) fields.permissions = source.permissions;
    if (source.effective_permissions !== undefined) fields.effective_permissions = source.effective_permissions;
    if (source.module_access !== undefined) fields.module_access = source.module_access;
    return fields;
}

function displayNameOf(source) {
    if (!source || typeof source !== 'object') return '';
    return source.full_name || source.name || source.username || '';
}

export default function AuthProvider({ children }) {
    const user = useAuthStore((state) => state.user);
    const isAuthLoading = useAuthStore((state) => state.isAuthLoading);
    const setUser = useAuthStore((state) => state.setUser);
    const setLoading = useAuthStore((state) => state.setLoading);
    const clearAuth = useAuthStore((state) => state.clearAuth);

    const clearLocalSession = useCallback(() => {
        // Purge any PHI cached for print flows before the session ends.
        sessionStorage.removeItem('print_rx_data');
        resetRestoreEpochDiscovery();
        queryClient.clear();
        clearAuth();
        useTenantStore.getState().clearTenant();
    }, [clearAuth]);

    const finishAuthentication = useCallback(async (userData) => {
        // The authenticated application reads tenant configuration during its
        // first render. Keep the splash screen mounted until that configuration
        // has finished loading so the dashboard cannot render against stale or
        // incomplete tenant state immediately after login.
        resetRestoreEpochDiscovery();
        useTenantStore.getState().clearTenant();
        await useTenantStore.getState().fetchTenant();
        setUser(userData);
        const tenantState = useTenantStore.getState();
        const effectiveEpoch = (
            typeof userData?.restore_epoch === 'number'
            && Number.isInteger(userData.restore_epoch)
            && userData.restore_epoch >= 0
        )
            ? userData.restore_epoch
            : tenantState?.restoreEpoch;
        if (
            typeof effectiveEpoch === 'number'
            && Number.isInteger(effectiveEpoch)
            && effectiveEpoch >= 0
        ) {
            tenantState?.setRestoreEpoch?.(
                effectiveEpoch,
                userData?.tenant_id ?? tenantState?.tenant?.id ?? null,
                userData?.id ?? null,
            );
        }
    }, [setUser]);

    useEffect(() => {
        const initAuth = async () => {
            const startTime = performance.now();
            logger.log('[AUTH] Starting initialization...');

            try {
                // access_token and refresh_token are httpOnly and therefore cannot
                // be inspected from JavaScript. A short-lived readable hint mirrors
                // the refresh lifetime and prevents genuine anonymous starts from
                // waiting on a sleeping backend. Legacy csrf_token remains accepted
                // as a migration hint for sessions created before this hotfix.
                if (!hasSessionCookieHint()) {
                    logger.info('[AUTH] No server-session hint found');
                    clearLocalSession();
                    return;
                }

                // The backend remains authoritative. If the access cookie expired,
                // apiClient performs exactly one refresh and retries this request.
                logger.log('[AUTH] Validating server session...');
                const sessionRes = await getSessionSilent();
                const sessionPayload = sessionRes.data?.user ?? sessionRes.data;
                const userData = {
                    ...sessionPayload,
                    name: displayNameOf(sessionPayload),
                    ...pickPermissionFields(sessionPayload),
                };
                await finishAuthentication(userData);

                logger.log(`[AUTH] Boot successful (${Math.round(performance.now() - startTime)}ms)`);
            } catch (err) {
                const status = err?.response?.status;
                if (status === 401) {
                    // A definitive auth rejection means the readable hint is stale.
                    // Network/timeout/5xx failures intentionally keep the hint so a
                    // later PWA start can retry the still-possibly-valid session.
                    clearSessionCookieHint();
                }
                logger.info('[AUTH] No active session found (Unauthenticated start)', err);
                clearLocalSession();
            } finally {
                // Do not use a second, independent 5s timer here. Axios already has
                // bounded request timeouts, and forcing isAuthLoading=false while a
                // cold-start session/refresh request is still in flight creates a
                // race where the login screen briefly mounts before recovery finishes.
                setLoading(false);
            }
        };

        initAuth();
    }, [clearLocalSession, finishAuthentication, setLoading]);

    const login = async (username, password, rememberMe = false) => {
        try {
            const res = await apiLogin(username, password, rememberMe);

            // Check for 2FA requirement
            if (res.data.user_status === '2fa_required') {
                return res.data; // Return early, don't set user
            }

            setLoading(true);
            const { user } = res.data;

            const userData = {
                id: user.id,
                name: displayNameOf(user),
                username: user.name || user.email,
                role: user.role,
                tenant_id: user.tenant_id,
                ...(user.restore_epoch !== undefined ? { restore_epoch: user.restore_epoch } : {}),
                ...pickPermissionFields(user),
            };
            await finishAuthentication(userData);

            return res.data;
        } catch (err) {
            clearLocalSession();
            throw err;
        }
    };

    const verify2FA = async (code, tempToken) => {
        try {
            const res = await api.post('/api/v1/auth/login/2fa', `code=${code}`, {
                headers: {
                    'Authorization': `Bearer ${tempToken}`,
                    'Content-Type': 'application/x-www-form-urlencoded'
                }
            });

            setLoading(true);
            const { user } = res.data;

            const userData = {
                id: user.id,
                name: displayNameOf(user),
                username: user.name || user.email,
                role: user.role,
                tenant_id: user.tenant_id,
                ...(user.restore_epoch !== undefined ? { restore_epoch: user.restore_epoch } : {}),
                ...pickPermissionFields(user),
            };
            await finishAuthentication(userData);
            return res.data;
        } catch (err) {
            clearLocalSession();
            throw err;
        }
    };

    const logout = async () => {
        try {
            await apiLogout();
        } catch (err) {
            logger.error('[AUTH] Logout api failed:', err);
        } finally {
            // Never let a stale readable hint make the next PWA boot look signed in
            // after the user explicitly requested logout.
            clearSessionCookieHint();
            clearLocalSession();
        }
    };

    const register = async (data) => {
        return registerClinic(data);
    };

    const value = {
        user,
        loading: isAuthLoading,
        isBooting: isAuthLoading,
        login,
        verify2FA,
        logout,
        register,
        isAuthenticated: !!user
    };

    // Global Splash Loading Screen
    if (isAuthLoading) {
        return (
            <div className="fixed inset-0 flex flex-col items-center justify-center bg-slate-50 dark:bg-slate-950 z-50 transition-all duration-300">
                <div className="flex flex-col items-center justify-center gap-6">
                    {/* Pulsing Branded Logo */}
                    <div className="relative">
                        <div className="absolute inset-0 rounded-full bg-primary/10 animate-ping" style={{ animationDuration: '2s' }} />
                        <div className="relative w-20 h-20 bg-gradient-to-br from-primary/15 to-primary/5 dark:from-primary/25 dark:to-primary/10 rounded-3xl flex items-center justify-center shadow-xl shadow-primary/5">
                            <svg
                                viewBox="0 0 24 24"
                                fill="none"
                                className="w-10 h-10 text-primary animate-pulse"
                                style={{ animationDuration: '1.5s' }}
                            >
                                <path
                                    d="M12 2C9.5 2 7.5 3.5 7 5.5C6.5 7.5 5 8 4 9.5C3 11 3.5 13 4.5 14.5C5.5 16 6 18 6.5 19.5C7 21 8 22 9 22C10 22 10.5 21 11 19.5C11.3 18.5 11.6 17.5 12 17.5C12.4 17.5 12.7 18.5 13 19.5C13.5 21 14 22 15 22C16 22 17 21 17.5 19.5C18 18 18.5 16 19.5 14.5C20.5 13 21 11 20 9.5C19 8 17.5 7.5 17 5.5C16.5 3.5 14.5 2 12 2Z"
                                    fill="currentColor"
                                    fillOpacity="0.2"
                                    stroke="currentColor"
                                    strokeWidth="1.5"
                                    strokeLinecap="round"
                                    strokeLinejoin="round"
                                />
                            </svg>
                        </div>
                    </div>
                    {/* Brand Name */}
                    <h1 className="text-2xl font-bold tracking-wider text-slate-800 dark:text-slate-100 font-sans">
                        DENTIX
                    </h1>
                    {/* Micro-animated Pulse Loading Dots */}
                    <div className="flex gap-2">
                        {[0, 1, 2].map((i) => (
                            <div
                                key={i}
                                className="w-2.5 h-2.5 rounded-full bg-primary"
                                style={{
                                    animation: 'pulse 1.2s ease-in-out infinite',
                                    animationDelay: `${i * 0.15}s`,
                                }}
                            />
                        ))}
                    </div>
                </div>
            </div>
        );
    }

    return (
        <AuthContext.Provider value={value}>
            {children}
        </AuthContext.Provider>
    );
}
