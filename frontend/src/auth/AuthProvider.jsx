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
import { isCapacitorNative, storeCapacitorTokens, clearCapacitorTokens, restoreCapacitorTokens } from '@/api/capacitorAuth';
import { getOfflineStore } from '@/pwa/offline/offlineDb';
import {
    rotateOfflineIdentityIfChanged,
    wipeOfflineData,
    clearOfflineIdentity,
} from '@/pwa/offline/sessionScope';
import AuthContext from './useAuth';
import { useTenantStore } from '@/store/tenant.store';
import { useAuthStore } from '@/store/auth.store';

export default function AuthProvider({ children }) {
    const user = useAuthStore((state) => state.user);
    const isAuthLoading = useAuthStore((state) => state.isAuthLoading);
    const setUser = useAuthStore((state) => state.setUser);
    const setLoading = useAuthStore((state) => state.setLoading);
    const clearAuth = useAuthStore((state) => state.clearAuth);

    // Drops the in-memory session (user, cached queries, tenant). Stored
    // Capacitor tokens are cleared too — UNLESS options.clearTokens is
    // false. That exception is the session-persistence fix: a transient
    // boot/login failure (network error, timeout, 5xx, HF cold start)
    // must NOT delete the stored 7-day refresh token, or the next launch
    // can never recover the session. Only a definitive auth rejection
    // (401/403) or an explicit logout clears the stored tokens.
    const clearLocalSession = useCallback(({ clearTokens = true } = {}) => {
        // Purge any PHI cached for print flows before the session ends.
        sessionStorage.removeItem('print_rx_data');
        queryClient.clear();
        clearAuth();
        if (clearTokens) {
            clearCapacitorTokens();
        }
        useTenantStore.getState().clearTenant();
    }, [clearAuth]);

    const finishAuthentication = useCallback(async (userData) => {
        // The authenticated application reads tenant configuration during its
        // first render. Keep the splash screen mounted until that configuration
        // has finished loading so the dashboard cannot render against stale or
        // incomplete tenant state immediately after login.
        useTenantStore.getState().clearTenant();
        await useTenantStore.getState().fetchTenant();
        // C1 (PR #391): scope the offline data to this session BEFORE
        // setUser flips isAuthenticated to true. setUser first would
        // mount the authenticated screens and trigger warmReadCache()
        // and OfflineStatusBar while the previous account's IndexedDB
        // wipe is still running — the new session could read the old
        // account's data. On a different user/tenant signing in, the
        // previous account's offline data (outbox + read cache +
        // mirror) is wiped first — it could never sync under the new
        // account, and keeping another clinic's PHI on a shared device
        // is the worse failure. Same identity: no wipe, the cache is
        // reused. Web is unaffected (wipeOfflineData only touches the
        // Capacitor offline store, and rotation is a no-op there — but
        // the call is still gated on native below to keep web
        // byte-for-byte).
        if (isCapacitorNative()) {
            try {
                const tenantId = useTenantStore.getState().tenant?.id ?? userData?.tenant_id ?? null;
                await rotateOfflineIdentityIfChanged(
                    await getOfflineStore(),
                    tenantId,
                    userData?.id ?? null,
                );
            } catch {
                // identity rotation must never break login
            }
        }
        setUser(userData);
    }, [setUser]);

    useEffect(() => {
        const initAuth = async () => {
            const startTime = performance.now();
            logger.log('[AUTH] Starting initialization...');

            try {
                // Capacitor mode: tokens live in native Preferences and are
                // only visible to the synchronous getters after restore.
                // Without this await the hint below reads an empty cache
                // and boot looks anonymous even with a valid stored
                // session. Web is untouched (restore is a localStorage
                // read there and is equally harmless).
                await restoreCapacitorTokens();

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
                const userData = sessionRes.data;
                await finishAuthentication(userData);

                logger.log(`[AUTH] Boot successful (${Math.round(performance.now() - startTime)}ms)`);
            } catch (err) {
                const status = err?.response?.status;
                // Definitive auth rejection (401/403): the stored session
                // is really dead — clear the hint AND the stored tokens.
                // Anything else (no response = network error/timeout/HF
                // cold start, 5xx, or a transient fetchTenant failure
                // after a successful session check) keeps the stored
                // tokens: the user is signed out for this launch only
                // and the next launch can still refresh. The old code
                // called clearLocalSession() unconditionally here, so
                // one slow cold start permanently deleted a valid
                // 7-day refresh token — the "login required every time"
                // bug. (The old comment claimed transient failures
                // "intentionally keep the hint", but the hint is
                // token-derived in Capacitor mode, so wiping the tokens
                // wiped the hint with them.)
                const definitiveAuthRejection = status === 401 || status === 403;
                if (definitiveAuthRejection) {
                    clearSessionCookieHint();
                }
                logger.info('[AUTH] No active session found (Unauthenticated start)', err);
                clearLocalSession({ clearTokens: definitiveAuthRejection });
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

            // Capacitor app: persist the Bearer tokens from the login
            // response body — cookie auth cannot work cross-origin here
            // (see src/api/capacitorAuth.js). Web is untouched.
            if (isCapacitorNative()) {
                storeCapacitorTokens(res.data.access_token, res.data.refresh_token);
            }

            setLoading(true);
            const { user } = res.data;

            const userData = {
                id: user.id,
                username: user.name || user.email,
                role: user.role,
                tenant_id: user.tenant_id
            };
            await finishAuthentication(userData);

            return res.data;
        } catch (err) {
            // Same rule as boot: only a definitive auth rejection clears
            // the stored tokens. A transient failure of
            // finishAuthentication (tenant fetch) after the tokens were
            // just stored must NOT wipe them, or the login this user
            // just completed is lost.
            const status = err?.response?.status;
            clearLocalSession({ clearTokens: status === 401 || status === 403 });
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

            // Capacitor app: persist the Bearer tokens from the 2FA
            // response body (same reason as in login() above).
            if (isCapacitorNative()) {
                storeCapacitorTokens(res.data.access_token, res.data.refresh_token);
            }

            const userData = {
                id: user.id,
                username: user.name || user.email,
                role: user.role,
                tenant_id: user.tenant_id
            };
            await finishAuthentication(userData);
            return res.data;
        } catch (err) {
            // Same rule as boot/login: only a definitive auth rejection
            // clears the stored tokens; a transient fetchTenant failure
            // after the tokens were just stored must NOT wipe them.
            const status = err?.response?.status;
            clearLocalSession({ clearTokens: status === 401 || status === 403 });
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
            // M4 (PR #391): await the native token removal explicitly
            // before clearing the session — the old fire-and-forget
            // call raced the reload/redirect and could leave the
            // tokens behind. clearLocalSession is called with
            // clearTokens: false so the tokens are not cleared a
            // second time (unawaited) inside it.
            await clearCapacitorTokens();
            // C1 (PR #391): explicit logout wipes the device's offline
            // data (queued writes, cached lists, mirror) and forgets
            // the session identity, so the next user on this device
            // starts clean. Best-effort — logout must never fail
            // because the wipe did.
            if (isCapacitorNative()) {
                try {
                    await wipeOfflineData(await getOfflineStore());
                } catch {
                    // ignore — logout proceeds
                }
                clearOfflineIdentity();
            }
            clearLocalSession({ clearTokens: false });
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
