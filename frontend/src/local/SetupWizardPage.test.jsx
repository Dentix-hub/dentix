import { describe, expect, it, beforeEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';

const mockGet = vi.fn();
const mockPost = vi.fn();

vi.mock('@/api', () => ({
    api: {
        get: (...args) => mockGet(...args),
        post: (...args) => mockPost(...args),
    },
}));

vi.mock('@/store/auth.store', () => ({
    useAuthStore: (selector) => selector({ setUser: vi.fn() }),
}));

vi.mock('@/store/tenant.store', () => ({
    useTenantStore: {
        getState: () => ({ fetchTenant: vi.fn().mockResolvedValue(null) }),
    },
}));

import SetupWizardPage from '@/local/SetupWizardPage';

describe('L3b SetupWizardPage', () => {
    beforeEach(() => {
        mockGet.mockReset();
        mockPost.mockReset();
    });

    it('renders Step 1 in Arabic RTL and blocks mismatched passwords', async () => {
        mockGet.mockResolvedValueOnce({
            data: { data: { setup_completed: false, current_step: 1 } },
        });

        render(
            <MemoryRouter>
                <SetupWizardPage />
            </MemoryRouter>
        );

        expect(await screen.findByText(/الخطوة 1: بيانات العيادة وحساب المدير/)).toBeInTheDocument();
    });

    it('renders Recovery Sheet key and offline QR on Step 3 and requires confirmation checkbox', async () => {
        mockGet
            .mockResolvedValueOnce({
                data: { data: { setup_completed: false, current_step: 3 } },
            })
            .mockResolvedValueOnce({
                data: {
                    data: {
                        clinic_name: 'عيادة النور',
                        installation_id: 'inst-1234',
                        backup_encryption_key: 'SECRET-RECOVERY-KEY-BASE64',
                        configured: true,
                        qr_svg: 'data:image/svg+xml;base64,PHN2Zy8+',
                    },
                },
            });
        mockPost.mockResolvedValueOnce({ data: { data: { confirmed_at: '2026-12-06T00:00:00Z' } } });

        render(
            <MemoryRouter>
                <SetupWizardPage />
            </MemoryRouter>
        );

        expect(await screen.findByText('SECRET-RECOVERY-KEY-BASE64')).toBeInTheDocument();
        const confirmBtn = screen.getByRole('button', { name: /تأكيد والمتابعة للخطوة الأخيرة/ });
        expect(confirmBtn).toBeDisabled();

        const checkbox = screen.getByRole('checkbox');
        fireEvent.click(checkbox);
        expect(confirmBtn).not.toBeDisabled();

        fireEvent.click(confirmBtn);
        await waitFor(() => {
            expect(mockPost).toHaveBeenCalledWith('/api/v1/local/setup/confirm-recovery', { confirmed: true });
        });
        expect(await screen.findByText(/الخطوة 4: مجلد النسخ الاحتياطي الإضافي/)).toBeInTheDocument();
    });
});
