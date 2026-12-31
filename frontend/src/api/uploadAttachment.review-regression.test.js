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
import { getDriveImageStatus, uploadAttachment } from './patients';
import { useAuthStore } from '../store/auth.store';
import { useTenantStore } from '../store/tenant.store';

const TEN_MIB = 10 * 1024 * 1024;

const makeLargeFile = (size, name = 'large-scan.png', options = {}) => new File(
    [new Uint8Array(size)],
    name,
    { type: 'image/png', ...options },
);

const sentKeyAt = (callIndex) => api.post.mock.calls[callIndex]?.[2]?.headers?.['Idempotency-Key'];

describe('uploadAttachment fingerprint size alignment review regressions', () => {
    beforeEach(() => {
        vi.resetAllMocks();
        useAuthStore.setState({ user: { id: 11, tenant_id: 101 } });
        useTenantStore.setState({ tenant: { id: 101 } });
    });

    afterEach(() => {
        vi.restoreAllMocks();
    });

    it('reuses the same Idempotency-Key on manual retry of a 10 MiB file with a new File instance', async () => {
        api.post
            .mockRejectedValueOnce(new Error('Network Error'))
            .mockResolvedValueOnce({ data: { id: 801, filename: 'large-scan.png' } });

        const firstSelection = makeLargeFile(TEN_MIB, 'large-scan.png', { lastModified: 1000 });
        await expect(uploadAttachment(70, firstSelection)).rejects.toThrow('Network Error');
        expect(api.post).toHaveBeenCalledTimes(1);

        const reselectedFile = makeLargeFile(TEN_MIB, 'large-scan.png', { lastModified: 9000 });
        const result = await uploadAttachment(70, reselectedFile);

        expect(result).toEqual({ data: { id: 801, filename: 'large-scan.png' } });
        expect(api.post).toHaveBeenCalledTimes(2);
        expect(sentKeyAt(1)).toBe(sentKeyAt(0));
    });

    it('fingerprints one 10 MiB file through the bounded fallback without subtle crypto', async () => {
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
                .mockResolvedValueOnce({ data: { id: 802, filename: 'no-subtle.png' } });

            const firstSelection = makeLargeFile(TEN_MIB, 'no-subtle.png', { lastModified: 1000 });
            await expect(uploadAttachment(71, firstSelection)).rejects.toThrow('Network Error');
            expect(api.post).toHaveBeenCalledTimes(1);

            const reselectedFile = makeLargeFile(TEN_MIB, 'no-subtle.png', { lastModified: 9000 });
            await uploadAttachment(71, reselectedFile);

            expect(api.post).toHaveBeenCalledTimes(2);
            expect(sentKeyAt(1)).toBe(sentKeyAt(0));
        } finally {
            Object.defineProperty(globalThis, 'crypto', {
                configurable: true,
                value: originalCrypto,
            });
        }
    });

    it('keeps oversized files above 10 MiB on the bounded object-identity fallback', async () => {
        api.post
            .mockRejectedValueOnce(new Error('Network Error'))
            .mockRejectedValueOnce(new Error('Network Error'))
            .mockResolvedValueOnce({ data: { id: 803, filename: 'oversized.png' } });

        const oversized = makeLargeFile(TEN_MIB + 1, 'oversized.png', { lastModified: 1000 });
        await expect(uploadAttachment(72, oversized)).rejects.toThrow('Network Error');
        const firstKey = sentKeyAt(0);

        // Same File object retains the ambiguous key without buffering full bytes.
        await expect(uploadAttachment(72, oversized)).rejects.toThrow('Network Error');
        expect(sentKeyAt(1)).toBe(firstKey);

        // A distinct File instance is not fingerprinted and gets an independent key.
        const reselected = makeLargeFile(TEN_MIB + 1, 'oversized.png', { lastModified: 9000 });
        await uploadAttachment(72, reselected);
        expect(api.post).toHaveBeenCalledTimes(3);
        expect(sentKeyAt(2)).not.toBe(firstKey);
    });
});

describe('getDriveImageStatus path guard', () => {
    beforeEach(() => {
        vi.resetAllMocks();
    });

    it('requests the status path for a valid drive image content path', async () => {
        api.get.mockResolvedValueOnce({ data: { status: 'ready' } });

        const response = await getDriveImageStatus(
            '/api/v1/upload/drive/123e4567-e89b-12d3-a456-426614174000/content',
        );

        expect(response).toEqual({ data: { status: 'ready' } });
        expect(api.get).toHaveBeenCalledTimes(1);
        expect(api.get).toHaveBeenCalledWith(
            '/api/v1/upload/drive/123e4567-e89b-12d3-a456-426614174000/status',
        );
    });

    it('rejects an invalid drive image path without issuing a request', () => {
        expect(() => getDriveImageStatus('/api/v1/upload/drive/../content')).toThrow('Invalid attachment path');
        expect(() => getDriveImageStatus('/api/v1/upload/drive/not-a-uuid/content')).toThrow('Invalid attachment path');
        expect(() => getDriveImageStatus('/api/v1/upload/drive/123e4567-e89b-12d3-a456-426614174000/file')).toThrow('Invalid attachment path');
        expect(api.get).not.toHaveBeenCalled();
    });
});
