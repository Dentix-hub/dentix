import { describe, expect, it, beforeEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

const mockGet = vi.fn();
const mockPost = vi.fn();

vi.mock('@/api', () => ({
    api: {
        get: (...args) => mockGet(...args),
        post: (...args) => mockPost(...args),
        put: vi.fn(),
    },
}));

import LocalBackupSettings from '@/local/LocalBackupSettings';

describe('LocalBackupSettings Cloud -> Local migration UI', () => {
    beforeEach(() => {
        mockGet.mockReset();
        mockPost.mockReset();
        mockGet.mockResolvedValue({
            data: {
                data: {
                    backups: [],
                    output_dir: 'C:/ProgramData/DENTIX/backups/local',
                    schedule_time: '02:00',
                    offdisk: {},
                    pending_restore: false,
                },
            },
        });
    });

    it('previews a .dmig bundle and imports clinic data upon confirmation', async () => {
        mockPost
            .mockResolvedValueOnce({
                data: {
                    data: {
                        clinic_name: 'عيادة النور الأونلاين',
                        counts: { patients: 85, treatments: 210, payments: 95 },
                        attachments_summary: { total: 14, downloaded: 14, missing: 0, skipped: 0 },
                        seat_warning: null,
                    },
                },
            })
            .mockResolvedValueOnce({
                data: {
                    data: {
                        clinic_name: 'عيادة النور الأونلاين',
                        counts: { patients: 85 },
                        attachments_restored: 14,
                        relogin_required: true,
                    },
                    message: 'تم استيراد بيانات العيادة بنجاح',
                },
            });

        const setMessage = vi.fn();
        const { container } = render(<LocalBackupSettings setMessage={setMessage} />);

        await screen.findByText('نقل بيانات عيادة من النسخة الأونلاين (.dmig)');

        const fileInput = container.querySelector('input[accept=".dmig"]');
        const migFile = new File(['DMIG'], 'clinic.dmig', { type: 'application/octet-stream' });
        fireEvent.change(fileInput, { target: { files: [migFile] } });

        fireEvent.change(screen.getByPlaceholderText('مفتاح النقل (Transfer Key)'), {
            target: { value: 'TEST_TRANSFER_KEY_123' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'فحص ملف النقل (معاينة)' }));

        expect(await screen.findByText('معاينة العيادة: عيادة النور الأونلاين')).toBeInTheDocument();
        expect(screen.getByText('14 / 14')).toBeInTheDocument();

        fireEvent.change(screen.getByPlaceholderText('كلمة مرور المدير المحلي الحالية'), {
            target: { value: 'LocalAdmin99!' },
        });
        fireEvent.change(screen.getByPlaceholderText('اكتب: استيراد أو IMPORT'), {
            target: { value: 'استيراد' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'تأكيد واستيراد كل البيانات الآن' }));

        await waitFor(() => {
            expect(mockPost).toHaveBeenCalledWith(
                '/api/v1/local/migrations/import',
                expect.any(FormData),
                expect.any(Object)
            );
        });
        expect(await screen.findByRole('button', { name: 'تسجيل الدخول بحساب العيادة المستورد' })).toBeInTheDocument();
    });
});
