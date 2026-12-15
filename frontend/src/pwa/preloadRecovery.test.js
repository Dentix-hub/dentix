import { afterEach, describe, expect, it, vi } from 'vitest';
import { installPreloadRecovery } from './preloadRecovery';

describe('installPreloadRecovery', () => {
    afterEach(() => {
        window.sessionStorage.clear();
    });

    it('prevents the stale chunk error and reloads at most once per cooldown', () => {
        let now = 1_000;
        const reload = vi.fn();
        const cleanup = installPreloadRecovery(window, {
            now: () => now,
            reload,
            storage: window.sessionStorage,
            cooldownMs: 30_000,
        });

        const firstError = new Event('vite:preloadError', { cancelable: true });
        window.dispatchEvent(firstError);
        expect(firstError.defaultPrevented).toBe(true);
        expect(reload).toHaveBeenCalledTimes(1);

        const suppressedError = new Event('vite:preloadError', { cancelable: true });
        window.dispatchEvent(suppressedError);
        expect(suppressedError.defaultPrevented).toBe(false);
        expect(reload).toHaveBeenCalledTimes(1);

        now += 30_001;
        const afterCooldown = new Event('vite:preloadError', { cancelable: true });
        window.dispatchEvent(afterCooldown);
        expect(afterCooldown.defaultPrevented).toBe(true);
        expect(reload).toHaveBeenCalledTimes(2);

        cleanup();
        const afterCleanup = new Event('vite:preloadError', { cancelable: true });
        window.dispatchEvent(afterCleanup);
        expect(afterCleanup.defaultPrevented).toBe(false);
    });

    it('recovers from dynamic import unhandledrejection with the same cooldown', () => {
        let now = 5_000;
        const reload = vi.fn();
        const cleanup = installPreloadRecovery(window, {
            now: () => now,
            reload,
            storage: window.sessionStorage,
            cooldownMs: 30_000,
        });

        const chunkFailure = new Event('unhandledrejection', { cancelable: true });
        chunkFailure.reason = new Error('Failed to fetch dynamically imported module: https://app/assets/old.js');
        window.dispatchEvent(chunkFailure);
        expect(chunkFailure.defaultPrevented).toBe(true);
        expect(reload).toHaveBeenCalledTimes(1);

        const ignored = new Event('unhandledrejection', { cancelable: true });
        ignored.reason = new Error('ordinary runtime failure');
        window.dispatchEvent(ignored);
        expect(ignored.defaultPrevented).toBe(false);
        expect(reload).toHaveBeenCalledTimes(1);

        now += 30_001;
        const chunkLoadError = new Event('unhandledrejection', { cancelable: true });
        chunkLoadError.reason = Object.assign(new Error('loading chunk 12 failed'), { name: 'ChunkLoadError' });
        window.dispatchEvent(chunkLoadError);
        expect(chunkLoadError.defaultPrevented).toBe(true);
        expect(reload).toHaveBeenCalledTimes(2);

        cleanup();
    });
});
