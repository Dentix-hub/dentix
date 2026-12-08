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

    it('renders Step 1 in Arabic RTL and shows the streamlined 2-step progress bar', async () => {
        mockGet.mockResolvedValueOnce({
            data: { data: { setup_completed: false, current_step: 1 } },
        });

        render(
            <MemoryRouter>
                <SetupWizardPage />
            </MemoryRouter>
        );

        expect(await screen.findByText(/الخطوة 1: بيانات العيادة وحساب المدير/)).toBeInTheDocument();
        expect(screen.getByText(/1\. بيانات العيادة والمدير/)).toBeInTheDocument();
        expect(screen.getByText(/2\. تفعيل الترخيص/)).toBeInTheDocument();
        expect(screen.queryByText(/3\./)).not.toBeInTheDocument();
    });

    it('activates license on Step 2 and completes setup directly without Steps 3-4', async () => {
        mockGet
            .mockResolvedValueOnce({
                data: { data: { setup_completed: false, current_step: 2 } },
            })
            .mockResolvedValueOnce({
                data: {
                    data: {
                        request_code: 'DNTX1-TEST-REQ',
                        whatsapp_url: 'https://wa.me/201010285288',
                        qr_svg: 'data:image/svg+xml;base64,PHN2Zy8+',
                        license_status: { can_write: false },
                    },
                },
            });
        mockPost
            .mockResolvedValueOnce({ data: { data: { state: 'active', can_write: true, tier: 'clinic' } } })
            .mockResolvedValueOnce({ data: { data: { setup_completed: true } } });

        const { container } = render(
            <MemoryRouter>
                <SetupWizardPage />
            </MemoryRouter>
        );

        expect(await screen.findByText('DNTX1-TEST-REQ')).toBeInTheDocument();
        const fileInput = container.querySelector('input[type="file"]');
        const file = new File(['{}'], 'license.dlic', { type: 'application/json' });
        fireEvent.change(fileInput, { target: { files: [file] } });

        await waitFor(() => {
            expect(mockPost).toHaveBeenCalledWith(
                '/api/v1/local/setup/activate',
                expect.any(FormData),
                expect.any(Object)
            );
            expect(mockPost).toHaveBeenCalledWith('/api/v1/local/setup/complete');
        });
        expect(await screen.findByText(/تم إعداد العيادة بنجاح!/)).toBeInTheDocument();
    });

    it('activates license on Step 2 by pasting a compact DLIC1 text code', async () => {
        mockGet
            .mockResolvedValueOnce({
                data: { data: { setup_completed: false, current_step: 2 } },
            })
            .mockResolvedValueOnce({
                data: {
                    data: {
                        request_code: 'DNTX1-TEST-REQ',
                        whatsapp_url: 'https://wa.me/201010285288',
                        qr_svg: 'data:image/svg+xml;base64,PHN2Zy8+',
                        license_status: { can_write: false },
                    },
                },
            });
        mockPost
            .mockResolvedValueOnce({ data: { data: { state: 'active', can_write: true, tier: 'clinic' } } })
            .mockResolvedValueOnce({ data: { data: { setup_completed: true } } });

        render(
            <MemoryRouter>
                <SetupWizardPage />
            </MemoryRouter>
        );

        const textarea = await screen.findByPlaceholderText('DLIC1-...');
        fireEvent.change(textarea, { target: { value: 'DLIC1-SampleCompactCode123' } });
        fireEvent.click(screen.getByRole('button', { name: 'تفعيل النسخة الآن' }));

        await waitFor(() => {
            expect(mockPost).toHaveBeenCalledWith('/api/v1/local/setup/activate-code', {
                activation_code: 'DLIC1-SampleCompactCode123',
            });
            expect(mockPost).toHaveBeenCalledWith('/api/v1/local/setup/complete');
        });
        expect(await screen.findByText(/تم إعداد العيادة بنجاح!/)).toBeInTheDocument();
    });
});
