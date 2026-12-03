import { isCapacitorNative, getCapacitorAccessToken, getCapacitorRefreshToken } from './capacitorAuth';

const SESSION_HINT_COOKIE = 'dentix_session_hint=';
const LEGACY_CSRF_COOKIE = 'csrf_token=';

export const hasSessionCookieHint = () => {
    // Inside the Capacitor app there are no readable session cookies at
    // all (cross-origin cookies are invisible to a capacitor:// page).
    // A stored Bearer token is the equivalent "a session may exist"
    // hint: the boot flow then validates it against the server.
    // Either token counts: an expired access token is still stored
    // alongside its refresh token, and a refresh token on its own is
    // still recoverable — boot's 401 path refreshes it. Checking only
    // the access token would let boot declare "no session" and wipe a
    // perfectly recoverable refresh token.
    if (isCapacitorNative()) return !!getCapacitorAccessToken() || !!getCapacitorRefreshToken();
    if (typeof document === 'undefined') return false;
    const cookies = document.cookie.split(';').map(cookie => cookie.trim());
    return cookies.some(cookie => cookie.startsWith(SESSION_HINT_COOKIE))
        || cookies.some(cookie => cookie.startsWith(LEGACY_CSRF_COOKIE));
};

export const clearSessionCookieHint = () => {
    if (typeof document === 'undefined') return;
    // Both cookies are non-sensitive/readable hints. Clearing the legacy CSRF
    // cookie after a confirmed 401 prevents an expired 30-day hint from forcing
    // a pointless auth/refresh round-trip on every future cold start.
    document.cookie = 'dentix_session_hint=; Max-Age=0; path=/; SameSite=Lax';
    document.cookie = 'csrf_token=; Max-Age=0; path=/; SameSite=Lax';
};
