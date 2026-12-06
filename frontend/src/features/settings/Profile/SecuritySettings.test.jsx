import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import SecuritySettings from './SecuritySettings';
import { api } from '@/api';
import { toast } from '@/shared/ui';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, params) => (params?.id ? `${key}:${params.id}` : key),
        i18n: { language: 'en' },
    }),
}));

vi.mock('@/api', () => ({
    api: {
        get: vi.fn(),
        post: vi.fn(),
        delete: vi.fn(),
    },
}));

vi.mock('@/shared/ui', async () => {
    const actual = await vi.importActual('@/shared/ui');
    return {
        ...actual,
        toast: {
            success: vi.fn(),
            error: vi.fn(),
            info: vi.fn(),
        },
    };
});

describe('SecuritySettings (PR-7)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('unwraps StandardResponse payloads and renders real TwoFactorSetup + sessions', async () => {
        api.get.mockImplementation((url) => {
            if (url === '/api/v1/users/me') {
                return Promise.resolve({
                    data: { success: true, data: { id: 10, is_2fa_enabled: false } },
                });
            }
            if (url === '/api/v1/auth/sessions') {
                return Promise.resolve({
                    data: {
                        success: true,
                        data: [
                            {
                                id: 42,
                                ip_address: '10.0.0.5',
                                last_active_at: '2026-12-06T12:00:00Z',
                                user_agent: 'Mozilla/5.0',
                                device_info: 'Desktop',
                            },
                        ],
                    },
                });
            }
            return Promise.resolve({ data: {} });
        });

        render(<SecuritySettings />);

        expect(await screen.findByText('super_admin.two_factor.title')).toBeInTheDocument();
        expect(screen.getByText('super_admin.two_factor.start_setup')).toBeInTheDocument();
        expect(screen.queryByText(/محاكاة/)).not.toBeInTheDocument();
        expect(screen.getByText('10.0.0.5')).toBeInTheDocument();
        expect(screen.getByText(/settings\.security\.session_id:42/)).toBeInTheDocument();
    });

    it('revokes an active session using ConfirmDialog without window.confirm/alert', async () => {
        const confirmSpy = vi.spyOn(window, 'confirm');
        const alertSpy = vi.spyOn(window, 'alert');

        api.get.mockImplementation((url) => {
            if (url === '/api/v1/users/me') {
                return Promise.resolve({ data: { id: 10, is_2fa_enabled: true } });
            }
            if (url === '/api/v1/auth/sessions') {
                return Promise.resolve({
                    data: [
                        {
                            id: 77,
                            ip_address: '192.168.1.9',
                            last_active_at: '2026-12-06T12:00:00Z',
                            user_agent: 'Safari Mobile',
                            device_info: 'Mobile',
                        },
                    ],
                });
            }
            return Promise.resolve({ data: {} });
        });
        api.delete.mockResolvedValueOnce({ data: { success: true } });

        render(<SecuritySettings />);

        fireEvent.click(await screen.findByRole('button', { name: 'settings.security.logout_device' }));
        expect(screen.getByText('settings.security.revoke_confirm_title')).toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'settings.security.revoke_confirm_btn' }));

        await waitFor(() => {
            expect(api.delete).toHaveBeenCalledWith('/api/v1/auth/sessions/77');
            expect(toast.success).toHaveBeenCalledWith('settings.security.revoke_success');
            expect(screen.getByText('settings.security.no_sessions')).toBeInTheDocument();
        });

        expect(confirmSpy).not.toHaveBeenCalled();
        expect(alertSpy).not.toHaveBeenCalled();
        confirmSpy.mockRestore();
        alertSpy.mockRestore();
    });

    it('renders localized error and retry button when loading fails without crashing', async () => {
        api.get.mockRejectedValueOnce(new Error('Network error'));

        render(<SecuritySettings />);

        expect(await screen.findByText('settings.security.load_error')).toBeInTheDocument();
        const retryBtn = screen.getByRole('button', { name: 'settings.security.retry' });
        expect(retryBtn).toBeInTheDocument();

        api.get.mockImplementation((url) => {
            if (url === '/api/v1/users/me') {
                return Promise.resolve({ data: { id: 10, is_2fa_enabled: false } });
            }
            return Promise.resolve({ data: [] });
        });

        fireEvent.click(retryBtn);

        expect(await screen.findByText('super_admin.two_factor.title')).toBeInTheDocument();
        expect(screen.getByText('settings.security.no_sessions')).toBeInTheDocument();
    });
});
