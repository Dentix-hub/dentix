import axios from 'axios';
import { setupApiPerfInterceptor } from '../utils/perfDiagnostics';
import { logger } from '../utils/logger';
import { useAuthStore } from '../store/auth.store';
import { queryClient } from '../lib/queryClient';
import { resolveApiBaseUrl, shouldUseSameOriginApi } from './apiOrigin';
import { clearSessionCookieHint } from './authSession';
import {
    CONNECTION_STATES,
    useConnectivityStore,
} from '../pwa/connectivity/connectivityStore';

const getApiUrl = () => {
    const hostname = window.location.hostname;
    const configuredBaseUrl = import.meta.env.VITE_API_BASE_URL;

    // Vercel provides environment-specific /api rewrites. Keeping browser
    // requests on this origin also keeps HttpOnly session cookies available
    // to protected <img> and document requests.
    if (shouldUseSameOriginApi(hostname)) return '';
    if (configuredBaseUrl) return resolveApiBaseUrl(configuredBaseUrl, window.location);

    return resolveApiBaseUrl(undefined, window.location);
};

export const API_URL = getApiUrl();

if (import.meta.env.DEV) {
    logger.log(`%c[API_DIAGNOSTIC] Active API URL: ${API_URL || 'Same Origin (' + window.location.origin + ')'}`, 'color: #00ff00; font-weight: bold;');
}

// withCredentials: true ensures httpOnly cookies are sent/received automatically
export const api = axios.create({
    baseURL: API_URL,
    timeout: 30000,
    withCredentials: true,
});

setupApiPerfInterceptor(api);

// CSRF Token handling - read from cookie and add to state-changing requests
function getCsrfTokenFromCookie() {
    const name = 'csrf_token=';
    const decodedCookie = decodeURIComponent(document.cookie);
    const ca = decodedCookie.split(';');
    for (let i = 0; i < ca.length; i++) {
        let c = ca[i];
        while (c.charAt(0) === ' ') {
            c = c.substring(1);
        }
        if (c.indexOf(name) === 0) {
            return c.substring(name.length, c.length);
        }
    }
    return null;
}

// Offline write safety (plan §10.4): while the backend is confirmed
// unreachable, state-changing requests fail immediately with a clear error
// instead of hanging or appearing to succeed. Form state is preserved because
// mutations simply reject; nothing is ever queued for silent replay.
export const OFFLINE_WRITE_BLOCKED_EVENT = 'dentix:offline-write-blocked';
export const CLIENT_UPGRADE_REQUIRED_EVENT = 'dentix:client-upgrade-required';
export const CLIENT_CONTRACT_VERSION = '2';

export function createOfflineWriteError() {
    const error = new Error('OFFLINE_WRITE_BLOCKED');
    error.code = 'OFFLINE_WRITE_BLOCKED';
    error.isOfflineWriteBlock = true;
    return error;
}

const OFFLINE_EXEMPT_PATHS = [
    '/api/v1/auth/token',
    '/api/v1/auth/refresh',
    '/api/v1/auth/logout',
    '/api/v1/auth/login/2fa',
];

// Request interceptor: Add CSRF token to state-changing requests
api.interceptors.request.use(config => {
    const method = (config.method || 'get').toUpperCase();

    const isBrowserOffline = typeof navigator !== 'undefined' && navigator.onLine === false;
    if (['POST', 'PUT', 'DELETE', 'PATCH'].includes(method)
        && (useConnectivityStore.getState().state === CONNECTION_STATES.OFFLINE || isBrowserOffline)
        && !config._allowOffline) {
        const url = config.url || '';
        const isExempt = OFFLINE_EXEMPT_PATHS.some(p => url.includes(p));
        if (!isExempt) {
            logger.warn('[API] Write blocked while offline:', method, url);
            // The user-facing toast is shown by the globally mounted
            // NetworkStatusBanner (keeps i18n out of the api import chain).
            window.dispatchEvent(new CustomEvent(OFFLINE_WRITE_BLOCKED_EVENT));
            return Promise.reject(createOfflineWriteError());
        }
    }

    // Attach v2 client contract version header to all state-changing requests.
    if (['POST', 'PUT', 'DELETE', 'PATCH'].includes(method)) {
        config.headers = config.headers || {};
        if (!config.headers['X-Client-Contract-Version']) {
            config.headers['X-Client-Contract-Version'] = CLIENT_CONTRACT_VERSION;
        }
    }

    // Only add CSRF token for state-changing methods
    if (['POST', 'PUT', 'DELETE', 'PATCH'].includes(method)) {
        // Skip for auth endpoints (they are exempted on backend)
        const url = config.url || '';
        const exemptPaths = [
            '/api/v1/auth/token',
            '/api/v1/auth/refresh',
            '/api/v1/auth/logout',
            '/api/v1/auth/login/2fa',
            '/api/v1/auth/register',
            '/api/v1/auth/forgot-password',
            '/api/v1/auth/reset-password',
            '/api/v1/auth/verify-reset-token',
        ];
        const isExempt = exemptPaths.some(p => url.includes(p));

        if (!isExempt) {
            const csrfToken = getCsrfTokenFromCookie();
            if (csrfToken) {
                config.headers = config.headers || {};
                config.headers['X-CSRF-Token'] = csrfToken;
            }
        }
    }

    // Attach temporary Impersonation Bearer token when active
    const impersonationToken = typeof window !== 'undefined' && window.sessionStorage
        ? window.sessionStorage.getItem('dentix_impersonation_token') || window.sessionStorage.getItem('admin_token')
        : null;

    if (impersonationToken && impersonationToken !== 'impersonating' && !config.headers?.Authorization) {
        config.headers = config.headers || {};
        config.headers['Authorization'] = `Bearer ${impersonationToken}`;
    }

    return config;
});

export async function purgeSessionAndRedirect(reason = 'session_expired', { redirect = true } = {}) {
    try {
        await queryClient.cancelQueries();
    } catch (queryCancellationError) {
        logger.warn('[API] Query cancellation failed during session cleanup', queryCancellationError);
    }
    queryClient.clear();

    try {
        const { useTenantStore } = await import('../store/tenant.store');
        useTenantStore.getState().clearTenant?.();
    } catch (tenantCleanupError) {
        logger.warn('[API] Tenant cleanup failed during session cleanup', tenantCleanupError);
    }

    try {
        sessionStorage.removeItem('dentix_impersonation_token');
        sessionStorage.removeItem('dentix_impersonation_tenant');
        sessionStorage.removeItem('dentix_impersonation_user');
        sessionStorage.removeItem('dentix_impersonation_scope');
        sessionStorage.removeItem('admin_token');
        sessionStorage.removeItem('print_rx_data');
    } catch (storageError) {
        logger.warn('[API] Session storage cleanup failed', storageError);
    }

    clearSessionCookieHint();
    useAuthStore.getState().clearAuth();

    if (redirect && typeof window !== 'undefined' && window.location) {
        window.location.replace(`/login?reason=${encodeURIComponent(reason)}`);
    }
}

let isRefreshing = false;
let failedQueue = [];

const clearStaleCsrfHeader = (config) => {
    if (!config?.headers) return;
    if (typeof config.headers.delete === 'function') {
        config.headers.delete('X-CSRF-Token');
    } else {
        delete config.headers['X-CSRF-Token'];
    }
};

const processQueue = (error, token = null) => {
    failedQueue.forEach(prom => {
        if (error) {
            prom.reject(error);
        } else {
            prom.resolve(token);
        }
    });

    failedQueue = [];
};

api.interceptors.response.use(
    response => {
        if (response.data instanceof Blob) {
            return response;
        }

        if (response.config?.skipUnwrap) {
            return response;
        }

        if (response.data && typeof response.data === 'object' && 'success' in response.data && 'data' in response.data) {
            if (response.data.pagination && response.data.data !== null && typeof response.data.data === 'object') {
                try {
                    Object.defineProperty(response.data.data, '_pagination', {
                        value: response.data.pagination,
                        writable: true,
                        enumerable: false,
                        configurable: true
                    });
                } catch (e) {
                    response.data.data._pagination = response.data.pagination;
                }
            }
            response.data = response.data.data;
        }

        return response;
    },
    async error => {
        const originalRequest = error.config;
        const isAuthRequest = originalRequest?.url?.includes('/api/v1/auth/token')
            || originalRequest?.url?.includes('/api/v1/auth/refresh');

        if (error.response) {
            logger.error('[API] Request failed:', error.response.status, originalRequest.url);
        }

        // Handle 403 - CSRF token validation failed: perform one coordinated cookie refresh and retry
        const isCsrfError =
            error.response?.status === 403 &&
            typeof error.response?.data?.detail === 'string' &&
            error.response.data.detail.includes('CSRF');
        if (isCsrfError && originalRequest && !originalRequest._csrfRetry && !isAuthRequest) {
            logger.warn('[API] CSRF token validation failed, attempting one-time cookie refresh');
            originalRequest._csrfRetry = true;
            if (isRefreshing) {
                return new Promise((resolve, reject) => {
                    failedQueue.push({ resolve, reject });
                }).then(() => {
                    clearStaleCsrfHeader(originalRequest);
                    return api(originalRequest);
                });
            }

            isRefreshing = true;
            try {
                const response = await axios.post(`${API_URL}/api/v1/auth/refresh`, null, {
                    withCredentials: true,
                    timeout: 10000,
                });
                processQueue(null, response.data?.access_token);
                clearStaleCsrfHeader(originalRequest);
                return api(originalRequest);
            } catch (refreshErr) {
                processQueue(refreshErr, null);
                return Promise.reject(error);
            } finally {
                isRefreshing = false;
            }
        }

        if (isCsrfError) {
            logger.warn('[API] CSRF token validation failed after retry');
            return Promise.reject(error);
        }

        // Handle 401 - attempt token refresh via httpOnly cookie
        if (error.response?.status === 401 && !originalRequest?._retry && !isAuthRequest) {
            if (isRefreshing) {
                // Ensure a queued request cannot start a second refresh loop if its
                // retry is also rejected after the active refresh completes.
                originalRequest._retry = true;
                return new Promise(function (resolve, reject) {
                    failedQueue.push({ resolve, reject });
                }).then(() => {
                    // Cookie will be sent automatically, just retry
                    return api(originalRequest);
                }).catch(err => {
                    return Promise.reject(err);
                });
            }

            originalRequest._retry = true;
            isRefreshing = true;

            try {
                logger.log('[API] Attempting token refresh via httpOnly cookie...');
                // Backend reads refresh_token from httpOnly cookie automatically
                const response = await axios.post(`${API_URL}/api/v1/auth/refresh`, null, {
                    withCredentials: true,
                    timeout: 10000
                });

                // New access_token is set via httpOnly cookie by backend
                // No need to call setToken - cookies handle it

                processQueue(null, response.data.access_token);
                return api(originalRequest);
            } catch (err) {
                processQueue(err, null);

                const errorDetail = err.response?.data?.detail;
                if (errorDetail && typeof errorDetail === 'string' && (errorDetail.includes('جهاز آخر') || errorDetail.includes('Session Mismatch'))) {
                    useAuthStore.getState().setLoading(true);

                    try {
                        await axios.post(`${API_URL}/api/v1/auth/logout`, null, {
                            withCredentials: true,
                            timeout: 5000,
                        });
                    } catch (logoutError) {
                        logger.warn('[API] Best-effort logout failed after session mismatch', logoutError);
                    }

                    await purgeSessionAndRedirect('session_mismatch');
                    return Promise.reject(err);
                }

                // The in-memory user can outlive expired/revoked httpOnly cookies.
                // Clear it immediately so authenticated polling components unmount
                // instead of continuing to send requests with a stale session.
                await purgeSessionAndRedirect('session_expired', { redirect: !originalRequest._silentAuth });
                return Promise.reject(err);
            } finally {
                isRefreshing = false;
            }
        }

        // A successful refresh followed by another 401 means the new cookie is
        // unusable for this session (for example, a revoked/mismatched session).
        // Stop authenticated polling instead of retrying forever while the UI
        // still believes the user is signed in.
        if (error.response?.status === 401 && originalRequest?._retry && !isAuthRequest) {
            await purgeSessionAndRedirect('session_expired', { redirect: !originalRequest._silentAuth });
        }

        if (error.response?.status === 426 && typeof window !== 'undefined') {
            window.dispatchEvent(
                new CustomEvent(CLIENT_UPGRADE_REQUIRED_EVENT, {
                    detail: error.response?.data?.detail || null,
                }),
            );
            return Promise.reject(error);
        }

        if (error.response?.status === 500) {
            logger.error('[API] Server Error:', error.response?.data?.detail || 'Internal Server Error');
        }

        return Promise.reject(error);
    }
);

export default api;

