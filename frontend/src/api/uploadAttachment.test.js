import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./apiClient', () => ({
    api: {
        get: vi.fn(),
        post: vi.fn(),
        put: vi.fn(),
        patch: vi.fn(),
        delete: vi.fn(),
    },
}));

import { api } from './apiClient';
import { uploadAttachment } from './patients';
import { useAuthStore } from '../store/auth.store';
import { useTenantStore } from '../store/tenant.store';

const makeFile = (content, name = 'scan.png', options = {}) => new File(
    [content],
    name,
    { type: 'image/png', ...options },
);

const sentKeyAt = (callIndex) => api.post.mock.calls[callIndex]?.[2]?.headers?.['Idempotency-Key'];

describe('uploadAttachment idempotency and concurrency', () => {
    beforeEach(() => {
        vi.resetAllMocks();
        window.localStorage.clear();
        window.sessionStorage.clear();
        useAuthStore.setState({ user: { id: 11, tenant_id: 101 } });
        useTenantStore.setState({ tenant: { id: 101 } });
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    it('reuses the same Idempotency-Key on manual retry after ambiguous network failure even with a new File instance, without auto-retry or persisted PHI', async () => {
        const localSetSpy = vi.spyOn(Storage.prototype, 'setItem');
        api.post
            .mockRejectedValueOnce(new Error('Network Error'))
            .mockResolvedValueOnce({ data: { id: 700, filename: 'pano.png' } });

        const firstSelection = makeFile('synthetic-xray-bytes-1', 'pano.png', { lastModified: 1000 });
        await expect(uploadAttachment(42, firstSelection)).rejects.toThrow('Network Error');

        // Must NOT auto-retry on network failure.
        expect(api.post).toHaveBeenCalledTimes(1);
        const firstKey = sentKeyAt(0);
        expect(typeof firstKey).toBe('string');
        expect(firstKey.length).toBeGreaterThanOrEqual(8);

        // User re-selects the exact same file after input cleared (new File instance, different lastModified).
        const reselectedFile = makeFile('synthetic-xray-bytes-1', 'pano.png', { lastModified: 9000 });
        const result = await uploadAttachment(42, reselectedFile);

        expect(result).toEqual({ data: { id: 700, filename: 'pano.png' } });
        expect(api.post).toHaveBeenCalledTimes(2);
        expect(sentKeyAt(1)).toBe(firstKey);
        expect(api.post.mock.calls[1][0]).toBe('/api/v1/upload');
        expect(api.post.mock.calls[1][1]).toBeInstanceOf(FormData);
        expect(api.post.mock.calls[1][2]).toEqual({
            params: { patient_id: 42 },
            headers: {
                'Content-Type': 'multipart/form-data',
                'Idempotency-Key': firstKey,
            },
        });

        // No PHI or idempotency metadata persisted in browser storage.
        expect(localSetSpy).not.toHaveBeenCalled();
        expect(window.localStorage.length).toBe(0);
        expect(window.sessionStorage.length).toBe(0);
    });

    it('reuses the same Idempotency-Key when retrying with the exact same File instance after ambiguous 5xx failure', async () => {
        const file = makeFile('same-instance-bytes', 'bitewing.png');
        api.post
            .mockRejectedValueOnce({ response: { status: 503, data: { detail: 'Service Unavailable' } } })
            .mockResolvedValueOnce({ data: { id: 701 } });

        await expect(uploadAttachment(43, file)).rejects.toMatchObject({ response: { status: 503 } });
        expect(api.post).toHaveBeenCalledTimes(1);

        await uploadAttachment(43, file);
        expect(api.post).toHaveBeenCalledTimes(2);
        expect(sentKeyAt(1)).toBe(sentKeyAt(0));
    });

    it('prevents concurrent duplicate requests for the same payload across same or distinct File instances', async () => {
        let resolveUpload;
        const deferred = new Promise((resolve) => {
            resolveUpload = resolve;
        });
        api.post.mockReturnValueOnce(deferred);

        const fileA = makeFile('concurrent-bytes', 'cbct.png');
        const fileB = makeFile('concurrent-bytes', 'cbct.png');

        const p1 = uploadAttachment(44, fileA);
        const p2 = uploadAttachment(44, fileB);
        const p3 = uploadAttachment(44, fileA);

        await vi.waitFor(() => {
            expect(api.post).toHaveBeenCalledTimes(1);
        });
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(api.post).toHaveBeenCalledTimes(1);

        resolveUpload({ data: { id: 702 } });
        const [r1, r2, r3] = await Promise.all([p1, p2, p3]);

        expect(api.post).toHaveBeenCalledTimes(1);
        expect(r1).toEqual({ data: { id: 702 } });
        expect(r2).toEqual({ data: { id: 702 } });
        expect(r3).toEqual({ data: { id: 702 } });
    });

    it('clears the key on definitive 2xx success so a subsequent intentional upload mints a fresh key', async () => {
        api.post
            .mockResolvedValueOnce({ data: { id: 703 } })
            .mockResolvedValueOnce({ data: { id: 704 } })
            .mockResolvedValueOnce({ data: { id: 705 } });

        const file1 = makeFile('definitive-success-bytes', 'periapical.png');
        await uploadAttachment(45, file1);

        const file2 = makeFile('definitive-success-bytes', 'periapical.png');
        await uploadAttachment(45, file2);

        // Even reusing the exact same File instance after definitive success gets a fresh key.
        await uploadAttachment(45, file1);

        expect(api.post).toHaveBeenCalledTimes(3);
        const key1 = sentKeyAt(0);
        const key2 = sentKeyAt(1);
        const key3 = sentKeyAt(2);
        expect(key2).not.toBe(key1);
        expect(key3).not.toBe(key1);
        expect(key3).not.toBe(key2);
    });

    it('clears the key on definitive 4xx validation error, but preserves an already-ambiguous key across offline block', async () => {
        api.post
            .mockRejectedValueOnce({ response: { status: 422, data: { detail: 'Invalid image' } } })
            .mockResolvedValueOnce({ data: { id: 706 } });

        const file422a = makeFile('bad-image-bytes', 'invalid.png');
        await expect(uploadAttachment(46, file422a)).rejects.toMatchObject({ response: { status: 422 } });

        const file422b = makeFile('bad-image-bytes', 'invalid.png');
        await uploadAttachment(46, file422b);
        expect(sentKeyAt(1)).not.toBe(sentKeyAt(0));

        // Ambiguous failure followed by offline write block preserves original ambiguous key.
        api.post
            .mockRejectedValueOnce(new Error('Network Error'))
            .mockRejectedValueOnce(Object.assign(new Error('Offline'), { isOfflineWriteBlock: true }))
            .mockResolvedValueOnce({ data: { id: 707 } });

        const f1 = makeFile('offline-after-ambiguous', 'offline-retry.png');
        await expect(uploadAttachment(47, f1)).rejects.toThrow('Network Error');
        const ambiguousKey = sentKeyAt(2);

        const f2 = makeFile('offline-after-ambiguous', 'offline-retry.png');
        await expect(uploadAttachment(47, f2)).rejects.toMatchObject({ isOfflineWriteBlock: true });
        expect(sentKeyAt(3)).toBe(ambiguousKey);

        const f3 = makeFile('offline-after-ambiguous', 'offline-retry.png');
        await uploadAttachment(47, f3);
        expect(sentKeyAt(4)).toBe(ambiguousKey);
    });

    it('keeps different content, filename, patient, actor, and tenant payloads independent', async () => {
        api.post.mockRejectedValue(new Error('Network Error'));

        const baseFile = makeFile('payload-A', 'shared.png');
        await expect(uploadAttachment(50, baseFile)).rejects.toThrow('Network Error');
        const baseKey = sentKeyAt(0);

        // 1. Different content, same filename/patient/actor/tenant
        await expect(uploadAttachment(50, makeFile('payload-B', 'shared.png'))).rejects.toThrow('Network Error');
        expect(sentKeyAt(1)).not.toBe(baseKey);

        // 2. Same content, different filename
        await expect(uploadAttachment(50, makeFile('payload-A', 'other.png'))).rejects.toThrow('Network Error');
        expect(sentKeyAt(2)).not.toBe(baseKey);

        // 3. Same content & filename, different patient
        await expect(uploadAttachment(51, makeFile('payload-A', 'shared.png'))).rejects.toThrow('Network Error');
        expect(sentKeyAt(3)).not.toBe(baseKey);

        // 4. Same content, filename, patient, tenant, different actor
        useAuthStore.setState({ user: { id: 22, tenant_id: 101 } });
        await expect(uploadAttachment(50, makeFile('payload-A', 'shared.png'))).rejects.toThrow('Network Error');
        expect(sentKeyAt(4)).not.toBe(baseKey);

        // 5. Same content, filename, patient, actor, different tenant
        useAuthStore.setState({ user: { id: 11, tenant_id: 202 } });
        useTenantStore.setState({ tenant: { id: 202 } });
        await expect(uploadAttachment(50, makeFile('payload-A', 'shared.png'))).rejects.toThrow('Network Error');
        expect(sentKeyAt(5)).not.toBe(baseKey);

        // Clean up by restoring original scope and verifying baseKey is still intact for original scope.
        useAuthStore.setState({ user: { id: 11, tenant_id: 101 } });
        useTenantStore.setState({ tenant: { id: 101 } });
        api.post.mockResolvedValueOnce({ data: { id: 708 } });
        await uploadAttachment(50, makeFile('payload-A', 'shared.png'));
        expect(sentKeyAt(6)).toBe(baseKey);
    });

    it('works when WebCrypto subtle digest and file.arrayBuffer are unavailable', async () => {
        const originalCrypto = globalThis.crypto;
        Object.defineProperty(globalThis, 'crypto', {
            configurable: true,
            value: {
                randomUUID: originalCrypto.randomUUID.bind(originalCrypto),
                subtle: undefined,
            },
        });

        try {
            api.post
                .mockRejectedValueOnce(new Error('Network Error'))
                .mockResolvedValueOnce({ data: { id: 709 } });

            const file1 = makeFile('fallback-bytes', 'legacy.png');
            const file2 = makeFile('fallback-bytes', 'legacy.png');
            Object.defineProperty(file1, 'arrayBuffer', { value: undefined });
            Object.defineProperty(file2, 'arrayBuffer', { value: undefined });

            await expect(uploadAttachment(60, file1)).rejects.toThrow('Network Error');
            await uploadAttachment(60, file2);

            expect(api.post).toHaveBeenCalledTimes(2);
            expect(sentKeyAt(1)).toBe(sentKeyAt(0));
        } finally {
            Object.defineProperty(globalThis, 'crypto', {
                configurable: true,
                value: originalCrypto,
            });
        }
    });

    it('keeps concurrent duplicate callers on one request across ambiguous failure and reuses the key on manual retry', async () => {
        let rejectUpload;
        const deferred = new Promise((_, reject) => {
            rejectUpload = reject;
        });
        api.post
            .mockReturnValueOnce(deferred)
            .mockResolvedValueOnce({ data: { id: 710 } });

        const p1 = uploadAttachment(61, makeFile('concurrent-fail', 'pano-retry.png'));
        const p2 = uploadAttachment(61, makeFile('concurrent-fail', 'pano-retry.png'));

        await vi.waitFor(() => {
            expect(api.post).toHaveBeenCalledTimes(1);
        });
        await new Promise((resolve) => setTimeout(resolve, 0));
        expect(api.post).toHaveBeenCalledTimes(1);

        rejectUpload(new Error('Network Error'));
        const results = await Promise.allSettled([p1, p2]);
        expect(results.every((r) => r.status === 'rejected')).toBe(true);
        expect(api.post).toHaveBeenCalledTimes(1);

        await uploadAttachment(61, makeFile('concurrent-fail', 'pano-retry.png'));
        expect(api.post).toHaveBeenCalledTimes(2);
        expect(sentKeyAt(1)).toBe(sentKeyAt(0));
    });

    it('preserves exact same object fallback semantics for non-Blob file mocks scoped by patient/actor/tenant', async () => {
        const fakeFile = { name: 'mock-file.png' };
        api.post
            .mockRejectedValueOnce(new Error('Network Error'))
            .mockResolvedValueOnce({ data: { id: 711 } })
            .mockResolvedValueOnce({ data: { id: 712 } });

        await expect(uploadAttachment(62, fakeFile)).rejects.toThrow('Network Error');
        const firstKey = sentKeyAt(0);

        // Same object + same scope reuses key after ambiguity, then clears on success.
        await uploadAttachment(62, fakeFile);
        expect(sentKeyAt(1)).toBe(firstKey);

        // After definitive success, same object gets a fresh key.
        await uploadAttachment(62, fakeFile);
        expect(sentKeyAt(2)).not.toBe(firstKey);
    });
});
