import { beforeEach, describe, expect, it, vi } from 'vitest';

// The mocked Preferences store stands in for Android SharedPreferences:
// it is deliberately a SEPARATE store from localStorage, so these tests
// can prove the migration / restore behaviour instead of passing
// trivially because both backends share jsdom localStorage.
const mocks = vi.hoisted(() => ({
    prefStore: new Map(),
    native: true,
}));

vi.mock('@capacitor/core', () => ({
    Capacitor: { isNativePlatform: () => mocks.native },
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
const LOGGED_OUT_KEY = 'dentix_cap_logged_out';

describe('Capacitor token storage (native mode)', () => {
    let capacitorAuth;

    beforeEach(async () => {
        vi.resetModules();
        mocks.prefStore.clear();
        mocks.native = true;
        window.localStorage.clear();
        capacitorAuth = await import('./capacitorAuth');
    });

    it('restores tokens from Preferences into the synchronous cache', async () => {
        mocks.prefStore.set(ACCESS_KEY, 'acc-1');
        mocks.prefStore.set(REFRESH_KEY, 'ref-1');

        // Before restore the synchronous getters see nothing durable.
        expect(capacitorAuth.getCapacitorAccessToken()).toBeNull();

        await capacitorAuth.restoreCapacitorTokens();

        expect(capacitorAuth.areCapacitorTokensRestored()).toBe(true);
        expect(capacitorAuth.getCapacitorAccessToken()).toBe('acc-1');
        expect(capacitorAuth.getCapacitorRefreshToken()).toBe('ref-1');
    });

    it('migrates previous-APK localStorage tokens into Preferences once', async () => {
        window.localStorage.setItem(ACCESS_KEY, 'legacy-acc');
        window.localStorage.setItem(REFRESH_KEY, 'legacy-ref');

        await capacitorAuth.restoreCapacitorTokens();

        expect(mocks.prefStore.get(ACCESS_KEY)).toBe('legacy-acc');
        expect(mocks.prefStore.get(REFRESH_KEY)).toBe('legacy-ref');
        expect(window.localStorage.getItem(ACCESS_KEY)).toBeNull();
        expect(window.localStorage.getItem(REFRESH_KEY)).toBeNull();
        expect(capacitorAuth.getCapacitorAccessToken()).toBe('legacy-acc');
        expect(capacitorAuth.getCapacitorRefreshToken()).toBe('legacy-ref');
    });

    it('prefers Preferences over a stale localStorage copy', async () => {
        mocks.prefStore.set(ACCESS_KEY, 'pref-acc');
        mocks.prefStore.set(REFRESH_KEY, 'pref-ref');
        window.localStorage.setItem(ACCESS_KEY, 'stale-acc');
        window.localStorage.setItem(REFRESH_KEY, 'stale-ref');

        await capacitorAuth.restoreCapacitorTokens();

        expect(capacitorAuth.getCapacitorAccessToken()).toBe('pref-acc');
        expect(capacitorAuth.getCapacitorRefreshToken()).toBe('pref-ref');
    });

    it('stores tokens in Preferences and makes them synchronously readable', async () => {
        await capacitorAuth.storeCapacitorTokens('new-acc', 'new-ref');

        expect(capacitorAuth.getCapacitorAccessToken()).toBe('new-acc');
        expect(capacitorAuth.getCapacitorRefreshToken()).toBe('new-ref');
        expect(mocks.prefStore.get(ACCESS_KEY)).toBe('new-acc');
        expect(mocks.prefStore.get(REFRESH_KEY)).toBe('new-ref');
        // The synchronous localStorage copy is removed once the native
        // write confirms — tokens must not linger there.
        expect(window.localStorage.getItem(ACCESS_KEY)).toBeNull();
        expect(window.localStorage.getItem(REFRESH_KEY)).toBeNull();
    });

    it('restores a just-stored session after a cache reset (app restart)', async () => {
        await capacitorAuth.storeCapacitorTokens('acc-2', 'ref-2');

        capacitorAuth.__resetCapacitorTokenCacheForTests();
        expect(capacitorAuth.getCapacitorAccessToken()).toBeNull();

        await capacitorAuth.restoreCapacitorTokens();

        expect(capacitorAuth.getCapacitorAccessToken()).toBe('acc-2');
        expect(capacitorAuth.getCapacitorRefreshToken()).toBe('ref-2');
    });

    it('clears tokens from Preferences and the cache', async () => {
        await capacitorAuth.storeCapacitorTokens('acc-3', 'ref-3');

        await capacitorAuth.clearCapacitorTokens();

        expect(mocks.prefStore.has(ACCESS_KEY)).toBe(false);
        expect(mocks.prefStore.has(REFRESH_KEY)).toBe(false);
        expect(capacitorAuth.getCapacitorAccessToken()).toBeNull();
        expect(capacitorAuth.getCapacitorRefreshToken()).toBeNull();
    });

    it('honours the logout tombstone when the native remove was interrupted', async () => {
        // Simulate: logout set the tombstone synchronously, but the
        // async Preferences.remove() never landed before a reload.
        mocks.prefStore.set(ACCESS_KEY, 'orphaned-acc');
        mocks.prefStore.set(REFRESH_KEY, 'orphaned-ref');
        window.localStorage.setItem(LOGGED_OUT_KEY, '1');

        await capacitorAuth.restoreCapacitorTokens();

        expect(capacitorAuth.getCapacitorAccessToken()).toBeNull();
        expect(capacitorAuth.getCapacitorRefreshToken()).toBeNull();
        expect(mocks.prefStore.has(ACCESS_KEY)).toBe(false);
        expect(mocks.prefStore.has(REFRESH_KEY)).toBe(false);
    });

    it('a fresh login after logout clears the tombstone and restores', async () => {
        await capacitorAuth.storeCapacitorTokens('acc-4', 'ref-4');
        await capacitorAuth.clearCapacitorTokens();
        expect(window.localStorage.getItem(LOGGED_OUT_KEY)).toBe('1');

        await capacitorAuth.storeCapacitorTokens('acc-5', 'ref-5');
        expect(window.localStorage.getItem(LOGGED_OUT_KEY)).toBeNull();

        capacitorAuth.__resetCapacitorTokenCacheForTests();
        await capacitorAuth.restoreCapacitorTokens();

        expect(capacitorAuth.getCapacitorAccessToken()).toBe('acc-5');
        expect(capacitorAuth.getCapacitorRefreshToken()).toBe('ref-5');
    });

    it('a refresh token alone counts as a session hint', async () => {
        mocks.prefStore.set(REFRESH_KEY, 'ref-only');
        const { hasSessionCookieHint } = await import('./authSession');

        await capacitorAuth.restoreCapacitorTokens();

        expect(hasSessionCookieHint()).toBe(true);
    });

    it('no stored token means no session hint', async () => {
        const { hasSessionCookieHint } = await import('./authSession');

        await capacitorAuth.restoreCapacitorTokens();

        expect(hasSessionCookieHint()).toBe(false);
    });
});

describe('Capacitor token storage (web mode)', () => {
    let capacitorAuth;

    beforeEach(async () => {
        vi.resetModules();
        mocks.prefStore.clear();
        mocks.native = false;
        window.localStorage.clear();
        capacitorAuth = await import('./capacitorAuth');
    });

    it('keeps the unchanged localStorage behaviour and never touches Preferences', async () => {
        await capacitorAuth.storeCapacitorTokens('web-acc', 'web-ref');

        expect(window.localStorage.getItem(ACCESS_KEY)).toBe('web-acc');
        expect(window.localStorage.getItem(REFRESH_KEY)).toBe('web-ref');
        expect(mocks.prefStore.size).toBe(0);

        capacitorAuth.__resetCapacitorTokenCacheForTests();
        await capacitorAuth.restoreCapacitorTokens();

        expect(capacitorAuth.getCapacitorAccessToken()).toBe('web-acc');
        expect(capacitorAuth.getCapacitorRefreshToken()).toBe('web-ref');
        expect(mocks.prefStore.size).toBe(0);
    });
});
