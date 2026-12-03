import axios from 'axios';
import { setupApiPerfInterceptor } from '../utils/perfDiagnostics';
import { logger } from '../utils/logger';
import { useAuthStore } from '../store/auth.store';
import { queryClient } from '../lib/queryClient';
import { resolveApiBaseUrl, shouldUseSameOriginApi } from './apiOrigin';
import { clearSessionCookieHint } from './authSession';
import {
    isCapacitorNative,
    getCapacitorAccessToken,
    getCapacitorRefreshToken,
    storeCapacitorTokens,
    clearCapacitorTokens,
} from './capacitorAuth';
import {
    CONNECTION_STATES,
    useConnectivityStore,
} from '../pwa/connectivity/connectivityStore';
import {
    AUTH_REFRESHED_EVENT,
    buildOutboxItem,
    collapseEnqueue,
    createOrphanedWriteError,
    createQueuedResponse,
    dispatchOfflineQueued,
    dispatchOfflineQueueChanged,
    isAuthExempt,
} from '../pwa/offline/queueable';
import { getOfflineStore } from '../pwa/offline/offlineDb';
import { applyQueuedWriteToMirror } from '../pwa/offline/mirror';
import { storeGetResponse } from '../pwa/offline/readCache';
import { mirrorGetResponse } from '../pwa/offline/mirror';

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
// Capacitor mode: the HF Space cold-starts — the first request after idle
// can take 30-60s+ while the container wakes up, so a 30s timeout would
// kill the login POST itself on a cold backend. 90s rides out a cold start.
export const api = axios.create({
    baseURL: API_URL,
    timeout: isCapacitorNative() ? 90000 : 30000,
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

    // Offline writes (plan §10.4, extended for Capacitor offline-first):
    // replays (_offlineReplay) and explicitly allowed requests bypass the
    // guard entirely. Otherwise, while OFFLINE (or DEGRADED in Capacitor
    // mode only — web keeps its old behaviour of attempting the network
    // while DEGRADED):
    //   * WEB: unchanged — reject immediately with OFFLINE_WRITE_BLOCKED.
    //   * CAPACITOR: queue the write in the durable outbox (IndexedDB)
    //     when it is queueable (non-auth, serialisable, no file upload),
    //     and resolve with a 202 pseudo-response marked
    //     `data._offlineQueued === true`. Non-queueable writes (auth,
    //     file uploads, unserialisable bodies) keep the web behaviour:
    //     reject with OFFLINE_WRITE_BLOCKED.
    if (['POST', 'PUT', 'DELETE', 'PATCH'].includes(method)
        && !config._allowOffline
        && !config._offlineReplay
        && (useConnectivityStore.getState().state === CONNECTION_STATES.OFFLINE
            || (isCapacitorNative() && useConnectivityStore.getState().state === CONNECTION_STATES.DEGRADED))) {
        const url = config.url || '';
        const isExempt = OFFLINE_EXEMPT_PATHS.some(p => url.includes(p)) || isAuthExempt(url);
        if (!isExempt) {
            if (isCapacitorNative()) {
                const item = buildOutboxItem(config);
                if (item) {
                    // Phase B: collapse/merge against the items already
                    // queued, then persist durably (IndexedDB outbox)
                    // and reflect the write in the local mirror so the
                    // user sees their own change immediately. The
                    // adapter resolves only after the item is durably
                    // stored. If the store itself fails, fall through
                    // to the reject below so the write is never
                    // silently "queued" nowhere. A mirror failure must
                    // never lose the queued write.
                    config.adapter = async () => {
                        const store = await getOfflineStore();
                        const outcome = await collapseEnqueue(store, item);
                        if (outcome.action === 'orphaned') {
                            // The write references a queued create that
                            // no longer exists: fail loudly, never send
                            // a request with a bogus server id.
                            throw createOrphanedWriteError(outcome.missingQueueId);
                        }
                        if (outcome.action === 'collapsed') {
                            // A delete collapsed a still-queued create:
                            // nothing to send or queue; the record is
                            // already gone locally.
                            dispatchOfflineQueueChanged(outcome.item, 'collapsed');
                            return createQueuedResponse(outcome.item, config, { collapsed: true });
                        }
                        const saved = outcome.action === 'merged'
                            ? outcome.item
                            : await store.enqueueOutbox(item);
                        try {
                            const applied = await applyQueuedWriteToMirror(store, saved);
                            if (applied && applied.mirrorBefore !== undefined) {
                                await store.updateOutbox(saved.id, { mirrorBefore: applied.mirrorBefore });
                            }
                        } catch {
                            // mirror failure must never lose the queued write
                        }
                        dispatchOfflineQueued(saved);
                        return createQueuedResponse(saved, config);
                    };
                    // Skip the rest of the interceptor chain for this
                    // config (no CSRF/Bearer needed for a local queue);
                    // the adapter short-circuits the request.
                    return config;
                }
                logger.warn('[API] Write not queueable while offline:', method, url);
            } else {
                logger.warn('[API] Write blocked while offline:', method, url);
            }
            // The user-facing toast is shown by the globally mounted
            // NetworkStatusBanner (keeps i18n out of the api import chain).
            window.dispatchEvent(new CustomEvent(OFFLINE_WRITE_BLOCKED_EVENT));
            return Promise.reject(createOfflineWriteError());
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
            '/api/v1/upload',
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

    // M4 (PR #391): the impersonation token is checked BEFORE the
    // Capacitor Bearer token — an active impersonation session must win
    // over the admin's own token (the old order attached the Bearer
    // token first and the impersonation guard `!Authorization` then
    // never fired). Each block only attaches when no Authorization is
    // set yet, so the two never stack.
    const impersonationToken = typeof window !== 'undefined' && window.sessionStorage
        ? window.sessionStorage.getItem('dentix_impersonation_token') || window.sessionStorage.getItem('admin_token')
        : null;

    if (impersonationToken && impersonationToken !== 'impersonating' && !config.headers?.Authorization) {
        config.headers = config.headers || {};
        config.headers['Authorization'] = `Bearer ${impersonationToken}`;
    }

    // Capacitor native app: cookie auth cannot work here. The auth cookies
    // are SameSite=Lax, so a capacitor://localhost page never sends them
    // back to the API on XHR, and the CSRF cookie cannot be read via
    // document.cookie cross-origin. The backend's mobile contract (HIGH-07)
    // returns the JWTs in the login/refresh response bodies, accepts
    // Authorization: Bearer, and skips CSRF for Bearer requests — so use
    // Bearer tokens instead of cookies. withCredentials is turned off too:
    // no cookies are needed, which also drops the CORS allow-credentials
    // requirement for the Capacitor origin.
    if (isCapacitorNative()) {
        config.withCredentials = false;
        const bearerToken = getCapacitorAccessToken();
        if (bearerToken && !config.headers?.Authorization) {
            config.headers = config.headers || {};
            config.headers.Authorization = `Bearer ${bearerToken}`;
        }
    }

    return config;
});

// Sign out for this launch only: drop every in-memory trace of the
// session (cached queries, tenant, auth store) WITHOUT touching durable
// credentials. Used when a Capacitor refresh fails transiently (network
// error, timeout, 5xx, HF cold start): the stored 7-day refresh token
// is probably still valid and must survive for the next launch, which
// can then refresh it. The user sees the login screen this launch
// (ProtectedRoute redirects once the auth store is empty); nothing is
// deleted and no redirect is forced here.
async function clearInMemorySession() {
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

    useAuthStore.getState().clearAuth();
}

export async function purgeSessionAndRedirect(reason = 'session_expired', { redirect = true } = {}) {
    await clearInMemorySession();

    clearSessionCookieHint();
    // M4 (PR #391): await the native token removal before redirecting —
    // the old fire-and-forget call could lose the race with the reload
    // (the tombstone covers it, but awaiting is the correct order).
    await clearCapacitorTokens();

    if (redirect && typeof window !== 'undefined' && window.location) {
        window.location.replace(`/login?reason=${encodeURIComponent(reason)}`);
    }
}

let isRefreshing = false;
let failedQueue = [];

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
    async response => {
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

        // Offline read cache + local data mirror (Capacitor only):
        // remember the last good response for the three daily lists (read
        // cache) and mirror its records into the per-collection stores
        // (mirror.js) so mirrored screens can read offline. Fire-and-
        // forget; never breaks the response.
        if (isCapacitorNative() && response.config?.method === 'get') {
            try {
                const store = await getOfflineStore();
                await storeGetResponse(store, response.config, response.data);
                await mirrorGetResponse(store, response.config, response.data);
            } catch {
                // cache failure must never fail a good response
            }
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

        // Handle 403 - CSRF token validation failed
        if (error.response?.status === 403 && error.response?.data?.detail?.includes?.('CSRF')) {
            logger.warn('[API] CSRF token validation failed, CSRF token may have expired');
            // Could attempt to refresh the page or get a new CSRF token
            // For now, just reject and let the UI handle it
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
                }).then((newToken) => {
                    // C2 (PR #391): the retried request must carry the
                    // FRESH token. The request interceptor attached the
                    // (now expired) token when this request first ran,
                    // and nothing updated it on retry — so the retry
                    // 401d again and purgeSessionAndRedirect wiped the
                    // fresh tokens. processQueue resolves with the new
                    // access token; attach it here — Capacitor ONLY.
                    // The backend also returns access_token in JSON for
                    // the plain web (login.py refresh), so a bare
                    // `if (newToken)` would leak an Authorization:
                    // Bearer header onto web retries and change web
                    // behaviour on concurrent requests after a 401.
                    // Web/cookie mode keeps cookie behaviour.
                    if (isCapacitorNative() && newToken) {
                        originalRequest.headers = originalRequest.headers || {};
                        originalRequest.headers.Authorization = `Bearer ${newToken}`;
                    }
                    return api(originalRequest);
                }).catch(err => {
                    return Promise.reject(err);
                });
            }

            originalRequest._retry = true;
            isRefreshing = true;

            // Declared outside the try so the catch below can tell "no
            // refresh token existed at all" (unrecoverable — nothing to
            // preserve) apart from "the refresh request itself failed"
            // (often transient — the token is probably still valid).
            let storedRefreshToken = null;
            try {
                let response;
                if (isCapacitorNative()) {
                    // No refresh cookie exists in the Capacitor app: send the
                    // stored refresh token as a form field instead (the
                    // backend accepts `refresh_token` from form data as well
                    // as from the cookie) and persist the rotated tokens
                    // from the response body.
                    logger.log('[API] Attempting token refresh via stored Bearer refresh token...');
                    storedRefreshToken = getCapacitorRefreshToken();
                    if (!storedRefreshToken) {
                        throw new Error('No stored refresh token (Capacitor mode)');
                    }
                    const refreshForm = new FormData();
                    refreshForm.append('refresh_token', storedRefreshToken);
                    // Capacitor mode: the refresh can also hit a cold HF Space;
                    // 10s is too short for a waking container, and 30s is
                    // still shorter than a 30-60s+ cold start — a refresh
                    // that times out would discard a valid 7-day session
                    // (see session-persistence fix). Match the 90s boot
                    // timeout. Web keeps the original 10s.
                    response = await axios.post(`${API_URL}/api/v1/auth/refresh`, refreshForm, {
                        timeout: isCapacitorNative() ? 90000 : 10000
                    });
                    storeCapacitorTokens(response.data.access_token, response.data.refresh_token);
                    // Phase C: a sync blocked by 401 resumes on this
                    // event (see useOfflineSync.js). Capacitor only —
                    // the web refresh path keeps working exactly as
                    // before and has no offline sync to resume.
                    try {
                        window.dispatchEvent(new CustomEvent(AUTH_REFRESHED_EVENT));
                    } catch {
                        // a broken listener must never break auth
                    }
                } else {
                    logger.log('[API] Attempting token refresh via httpOnly cookie...');
                    // Backend reads refresh_token from httpOnly cookie automatically
                    response = await axios.post(`${API_URL}/api/v1/auth/refresh`, null, {
                        withCredentials: true,
                        timeout: 10000
                    });

                    // New access_token is set via httpOnly cookie by backend
                    // No need to call setToken - cookies handle it
                }

                processQueue(null, response.data.access_token);
                // C2 (PR #391): same fix as the queued-request path —
                // the retried request must carry the FRESH token, not
                // the expired one the interceptor attached originally.
                if (isCapacitorNative() && response.data?.access_token) {
                    originalRequest.headers = originalRequest.headers || {};
                    originalRequest.headers.Authorization = `Bearer ${response.data.access_token}`;
                }
                return api(originalRequest);
            } catch (err) {
                processQueue(err, null);

                const errorDetail = err.response?.data?.detail;
                if (errorDetail && typeof errorDetail === 'string' && (errorDetail.includes('جهاز آخر') || errorDetail.includes('Session Mismatch'))) {
                    useAuthStore.getState().setLoading(true);

                    try {
                        const logoutConfig = isCapacitorNative()
                            ? {
                                timeout: 5000,
                                headers: { Authorization: `Bearer ${getCapacitorAccessToken() || ''}` },
                            }
                            : { withCredentials: true, timeout: 5000 };
                        await axios.post(`${API_URL}/api/v1/auth/logout`, null, logoutConfig);
                    } catch (logoutError) {
                        logger.warn('[API] Best-effort logout failed after session mismatch', logoutError);
                    }

                    await purgeSessionAndRedirect('session_mismatch');
                    return Promise.reject(err);
                }

                // The in-memory user can outlive expired/revoked httpOnly cookies.
                // Clear it immediately so authenticated polling components unmount
                // instead of continuing to send requests with a stale session.
                //
                // Capacitor mode — only purge on a DEFINITIVE auth rejection:
                // the server answered 401/403 to the refresh, so the refresh
                // token is expired/revoked, or no refresh token existed at
                // all (nothing recoverable). A refresh that fails with NO
                // response (network error, timeout, HF cold start) or a 5xx
                // must NOT delete the stored tokens: the 7-day refresh token
                // is probably still valid, and wiping it here is exactly how
                // "login required every time" happened — one slow cold start
                // permanently destroyed a good session. In that case sign
                // out for this launch only (clearInMemorySession) and keep
                // the tokens so the next launch can still refresh.
                // Web behaviour is unchanged: it always purges here.
                const definitiveAuthRejection = err?.response?.status === 401
                    || err?.response?.status === 403;
                const unrecoverable = isCapacitorNative() && !storedRefreshToken;
                if (!isCapacitorNative() || definitiveAuthRejection || unrecoverable) {
                    await purgeSessionAndRedirect('session_expired', { redirect: !originalRequest._silentAuth });
                    return Promise.reject(err);
                }

                await clearInMemorySession();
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

        if (error.response?.status === 500) {
            logger.error('[API] Server Error:', error.response?.data?.detail || 'Internal Server Error');
        }

        return Promise.reject(error);
    }
);

export default api;

