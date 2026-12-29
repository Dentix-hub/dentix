import { describe, it, expect, vi, beforeEach } from 'vitest';

const { post } = vi.hoisted(() => ({ post: vi.fn() }));

vi.mock('./apiClient', () => ({
    api: { post },
}));

import { previewClinicRestore, previewDriveBackup } from './admin';

describe('previewClinicRestore', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        post.mockResolvedValue({ data: {} });
    });

    it('passes optional start query params while preserving the raw archive body', async () => {
        const file = new File(['raw-archive-body'], 'clinic.dentix', { type: 'application/octet-stream' });

        await previewClinicRestore(file, {
            explicit_file_floor: 700,
            explicit_receipt_floor: 800,
        });

        expect(post).toHaveBeenCalledWith('/api/v1/settings/backup/preview', file, {
            headers: { 'Content-Type': 'application/octet-stream' },
            params: { explicit_file_floor: 700, explicit_receipt_floor: 800 },
        });
    });

    it('omits query params when start numbers are blank and preserves JSON content type', async () => {
        const file = new File(['{"legacy":true}'], 'legacy.json', { type: 'application/json' });

        await previewClinicRestore(file);

        expect(post).toHaveBeenCalledWith('/api/v1/settings/backup/preview', file, {
            headers: { 'Content-Type': 'application/json' },
        });
    });

    it('supports camelCase options and ignores empty values', async () => {
        const file = new File(['raw-archive-body'], 'clinic.dentix');

        await previewClinicRestore(file, {
            explicitFileFloor: 700,
            explicitReceiptFloor: '',
        });

        expect(post).toHaveBeenCalledWith('/api/v1/settings/backup/preview', file, {
            headers: { 'Content-Type': 'application/octet-stream' },
            params: { explicit_file_floor: 700 },
        });
    });
});

describe('previewDriveBackup', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        post.mockResolvedValue({ data: {} });
    });

    it('passes optional start query params with no file body and encodes file id', async () => {
        await previewDriveBackup('drive/file 123', {
            explicit_file_floor: 700,
            explicit_receipt_floor: 800,
        });

        expect(post).toHaveBeenCalledWith(
            '/api/v1/settings/drive/backups/drive%2Ffile%20123/preview',
            null,
            { params: { explicit_file_floor: 700, explicit_receipt_floor: 800 } },
        );
    });

    it('omits query params and body when start numbers are blank', async () => {
        await previewDriveBackup('drive-file-1');
        await previewDriveBackup('drive-file-2', {
            explicit_file_floor: null,
            explicit_receipt_floor: '',
        });

        expect(post).toHaveBeenNthCalledWith(1, '/api/v1/settings/drive/backups/drive-file-1/preview');
        expect(post).toHaveBeenNthCalledWith(2, '/api/v1/settings/drive/backups/drive-file-2/preview');
    });

    it('supports camelCase options and ignores empty values', async () => {
        await previewDriveBackup('drive-file-3', {
            explicitFileFloor: '',
            explicitReceiptFloor: 850,
        });

        expect(post).toHaveBeenCalledWith(
            '/api/v1/settings/drive/backups/drive-file-3/preview',
            null,
            { params: { explicit_receipt_floor: 850 } },
        );
    });
});
