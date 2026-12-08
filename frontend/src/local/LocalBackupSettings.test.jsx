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
        const sentFormData = mockPost.mock.calls.find(
            ([url]) => url === '/api/v1/local/migrations/import'
        )[1];
        expect(sentFormData.get('preserve_local_admin')).toBe('true');
        expect(await screen.findByRole('button', { name: 'تسجيل الدخول بحساب العيادة المستورد' })).toBeInTheDocument();
    });

    it('shows dashboard return button when relogin_required is false and allows unchecking preserve_local_admin', async () => {
        mockPost
            .mockResolvedValueOnce({
                data: {
                    data: {
                        clinic_name: 'عيادة الدلتا',
                        counts: { patients: 12, treatments: 30, payments: 15 },
                        attachments_summary: { total: 0, downloaded: 0, missing: 0, skipped: 0 },
                        seat_warning: null,
                    },
                },
            })
            .mockResolvedValueOnce({
                data: {
                    data: {
                        clinic_name: 'عيادة الدلتا',
                        counts: { patients: 12 },
                        attachments_restored: 0,
                        relogin_required: false,
                        preserved_local_admin: true,
                    },
                },
            })
            .mockResolvedValueOnce({
                data: {
                    data: {
                        clinic_name: 'عيادة الدلتا',
                        counts: { patients: 12, treatments: 30, payments: 15 },
                        attachments_summary: { total: 0, downloaded: 0, missing: 0, skipped: 0 },
                        seat_warning: null,
                    },
                },
            })
            .mockResolvedValueOnce({
                data: {
                    data: {
                        clinic_name: 'عيادة الدلتا',
                        counts: { patients: 12 },
                        attachments_restored: 0,
                        relogin_required: true,
                        preserved_local_admin: false,
                    },
                },
            });

        const { container } = render(<LocalBackupSettings setMessage={vi.fn()} />);
        const fileInput = container.querySelector('input[accept=".dmig"]');
        const migFile = new File(['DMIG'], 'clinic.dmig', { type: 'application/octet-stream' });
        fireEvent.change(fileInput, { target: { files: [migFile] } });
        fireEvent.change(screen.getByPlaceholderText('مفتاح النقل (Transfer Key)'), {
            target: { value: 'KEY_1' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'فحص ملف النقل (معاينة)' }));

        await screen.findByText('معاينة العيادة: عيادة الدلتا');
        const checkbox = screen.getByRole('checkbox');
        expect(checkbox).toBeChecked();

        fireEvent.change(screen.getByPlaceholderText('كلمة مرور المدير المحلي الحالية'), {
            target: { value: 'LocalAdmin99!' },
        });
        fireEvent.change(screen.getByPlaceholderText('اكتب: استيراد أو IMPORT'), {
            target: { value: 'استيراد' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'تأكيد واستيراد كل البيانات الآن' }));

        expect(await screen.findByRole('button', { name: 'العودة للوحة التحكم وتحديث البيانات' })).toBeInTheDocument();

        // Re-preview and uncheck preserve_local_admin
        fireEvent.click(screen.getByRole('button', { name: 'فحص ملف النقل (معاينة)' }));
        await screen.findByText('معاينة العيادة: عيادة الدلتا');
        fireEvent.click(screen.getByRole('checkbox'));
        expect(screen.getByRole('checkbox')).not.toBeChecked();
        fireEvent.change(screen.getByPlaceholderText('كلمة مرور المدير المحلي الحالية'), {
            target: { value: 'LocalAdmin99!' },
        });
        fireEvent.change(screen.getByPlaceholderText('اكتب: استيراد أو IMPORT'), {
            target: { value: 'IMPORT' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'تأكيد واستيراد كل البيانات الآن' }));

        await waitFor(() => expect(mockPost).toHaveBeenCalledTimes(4));
        expect(mockPost.mock.calls[3][1].get('preserve_local_admin')).toBe('false');
        expect(await screen.findByRole('button', { name: 'تسجيل الدخول بحساب العيادة المستورد' })).toBeInTheDocument();
    });
});
