import { webcrypto } from 'node:crypto';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import TenantsPage from './TenantsPage';
import UsersPage from './UsersPage';
import { api } from '@/api';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => fallback || key,
        i18n: { language: 'ar' },
    }),
}));

vi.mock('@/api', () => ({
    api: {
        get: vi.fn(),
        post: vi.fn(),
        delete: vi.fn(),
    },
}));

vi.mock('@/utils/logger', () => {
    const logger = { error: vi.fn(), log: vi.fn(), warn: vi.fn() };
    return { default: logger, logger };
});

Object.defineProperty(globalThis.crypto, 'subtle', { value: webcrypto.subtle, configurable: true });

describe('Tenants and Users UI Consistency MS-30', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    describe('TenantsPage & TenantsManager', () => {
        it('renders tenants and handles archive and permanent delete confirmations safely', async () => {
            api.get.mockImplementation((url) => {
                if (url.includes('/admin/tenants')) {
                    return Promise.resolve({
                        data: [
                            { id: 1, name: 'عيادة الأمل', domain: 'alamal', plan: 'pro', is_active: true, is_deleted: false, total_revenue: 1000 },
                            { id: 2, name: 'عيادة الشفاء', domain: null, plan: 'basic', is_active: false, is_deleted: true, total_revenue: 0 },
                        ],
                    });
                }
                if (url.includes('/admin/subscriptions/plans')) {
                    return Promise.resolve({
                        data: [
                            { id: 10, name: 'Pro Plan', display_name_ar: 'الخطة المتقدمة', duration_days: 30 },
                        ],
                    });
                }
                return Promise.resolve({ data: [] });
            });

            render(
                <MemoryRouter>
                    <TenantsPage />
                </MemoryRouter>
            );

            expect(await screen.findByText('عيادة الأمل')).toBeInTheDocument();
            expect(screen.getByText('alamal.dentix.com')).toBeInTheDocument();
            expect(screen.getByText('عيادة الشفاء')).toBeInTheDocument();

            // 1. Test Archive Trigger
            const archiveBtn = screen.getByTitle('أرشفة العيادة (قابلة للاستعادة)');
            fireEvent.click(archiveBtn);

            expect(screen.getByText('أرشفة العيادة')).toBeInTheDocument();
            expect(screen.getByText('هل أنت متأكد من أرشفة هذه العيادة؟ يمكنك استعادتها وتفعيلها لاحقاً.')).toBeInTheDocument();

            api.delete.mockResolvedValue({ message: 'Archived' });
            const confirmArchiveBtn = screen.getByRole('button', { name: 'أرشفة' });
            fireEvent.click(confirmArchiveBtn);

            await waitFor(() => {
                expect(api.delete).toHaveBeenCalledWith('/api/v1/admin/tenants/1');
            });
        });

        it('handles manual renewal with internal auto-generated idempotency key without raw input', async () => {
            api.get.mockImplementation((url) => {
                if (url.includes('/admin/tenants')) {
                    return Promise.resolve({
                        data: [
                            { id: 5, name: 'عيادة الابتسامة', plan_id: 10, is_active: true, is_deleted: false },
                        ],
                    });
                }
                if (url.includes('/admin/subscriptions/plans')) {
                    return Promise.resolve({
                        data: [
                            { id: 10, name: 'Pro Plan', display_name_ar: 'الخطة المتقدمة', duration_days: 30 },
                        ],
                    });
                }
                return Promise.resolve({ data: [] });
            });

            render(
                <MemoryRouter>
                    <TenantsPage />
                </MemoryRouter>
            );

            const renewBtn = await screen.findByTitle('تجديد اشتراك يدوي');
            fireEvent.click(renewBtn);

            expect(screen.getByText('تجديد اشتراك يدوي موثق')).toBeInTheDocument();

            // Verify idempotency key input is NOT shown to the user
            expect(screen.queryByText('مفتاح عدم التكرار (Idempotency Key)')).not.toBeInTheDocument();

            api.post.mockResolvedValueOnce({ data: { previous_end_date: '2027-01-31T10:00:00', subscription_end_date: '2027-03-02T10:00:00', preview_marker: 'a'.repeat(64), preview_at: '2027-01-30T10:00:00' } }).mockResolvedValueOnce({ message: 'Renewed successfully' });
            fireEvent.change(screen.getByPlaceholderText('super_admin.tenants.extension_reason_required'), { target: { value: 'Synthetic support reason' } });
            const submitBtn = screen.getByRole('button', { name: 'تأكيد وتوثيق التجديد' });
            fireEvent.click(submitBtn);
            fireEvent.click(await screen.findByRole('button', { name: 'common.confirm' }));

            await waitFor(() => {
                expect(api.post).toHaveBeenCalledWith(
                    '/api/v1/admin/tenants/5/renew',
                    expect.objectContaining({
                        plan_id: 10,
                        extension_days: 30,
                        idempotency_key: expect.stringMatching(/^manual_renew_5_\d+_/),
                    })
                );
            });
        });
        it('searches tenants server-side and loads next page when initial page returns 50 items', async () => {
            api.get.mockReset();
            const firstPage = Array.from({ length: 50 }, (_, idx) => ({
                id: idx + 1,
                name: `Clinic ${idx + 1}`,
                domain: `clinic${idx + 1}`,
                plan: 'pro',
                is_active: true,
                is_deleted: false,
                total_revenue: 100,
            }));
            api.get.mockImplementation((url, config) => {
                if (url === '/api/v1/admin/subscriptions/plans') {
                    return Promise.resolve({ data: [] });
                }
                if (url === '/api/v1/admin/tenants') {
                    const params = config?.params || {};
                    if (params.search === 'test') {
                        return Promise.resolve({
                            data: [{ id: 105, name: 'test', domain: 'test', plan: 'vip', is_active: true, is_deleted: false }],
                        });
                    }
                    if (params.skip === 50) {
                        return Promise.resolve({
                            data: [{ id: 51, name: 'Clinic 51', domain: 'clinic51', plan: 'pro', is_active: true, is_deleted: false }],
                        });
                    }
                    return Promise.resolve({ data: firstPage });
                }
                return Promise.resolve({ data: [] });
            });

            render(
                <MemoryRouter>
                    <TenantsPage />
                </MemoryRouter>
            );

            expect(await screen.findByText('Clinic 1')).toBeInTheDocument();
            const loadMoreBtn = screen.getByRole('button', { name: 'common.load_more' });
            fireEvent.click(loadMoreBtn);

            await waitFor(() => {
                expect(api.get).toHaveBeenCalledWith('/api/v1/admin/tenants', {
                    params: { skip: 50, limit: 50 },
                });
                expect(screen.getByText('Clinic 51')).toBeInTheDocument();
            });
            expect(screen.queryByRole('button', { name: 'common.load_more' })).not.toBeInTheDocument();

            const searchInput = screen.getByPlaceholderText('ابحث باسم العيادة أو النطاق أو الهاتف...');
            fireEvent.change(searchInput, { target: { value: 'test' } });
            fireEvent.click(screen.getByRole('button', { name: 'بحث' }));

            await waitFor(() => {
                expect(api.get).toHaveBeenCalledWith('/api/v1/admin/tenants', {
                    params: { skip: 0, limit: 50, search: 'test' },
                });
                expect(screen.getByText('test')).toBeInTheDocument();
            });
        }, 15000);
    });

    describe('UsersPage & UsersManager', () => {
        it('searches users with Axios params and toggles status with ConfirmDialog', async () => {
            api.get.mockResolvedValue({
                data: [
                    { id: 20, username: 'dr_sarah', email: 'sarah@dentix.com', role: 'doctor', is_active: true, tenant_name: 'Al-Amal' },
                ],
            });

            render(
                <MemoryRouter>
                    <UsersPage />
                </MemoryRouter>
            );

            expect(await screen.findByText('dr_sarah')).toBeInTheDocument();
            expect(screen.getByText('طبيب')).toBeInTheDocument();

            // Search with term
            const searchInput = screen.getByPlaceholderText('البحث بالاسم أو البريد الإلكتروني...');
            fireEvent.change(searchInput, { target: { value: 'sarah' } });
            const searchBtn = screen.getByRole('button', { name: 'بحث' });
            fireEvent.click(searchBtn);

            await waitFor(() => {
                expect(api.get).toHaveBeenCalledWith('/api/v1/admin/users', {
                    params: { search_query: 'sarah' },
                });
            });

            // Toggle status confirmation
            const toggleBtn = screen.getByRole('button', { name: 'تعطيل' });
            fireEvent.click(toggleBtn);

            expect(screen.getByText('تغيير حالة المستخدم')).toBeInTheDocument();

            api.post.mockResolvedValue({ message: 'Status toggled' });
            const confirmToggleBtn = screen.getByRole('button', { name: 'تعطيل' });
            fireEvent.click(confirmToggleBtn);

            await waitFor(() => {
                expect(api.post).toHaveBeenCalledWith('/api/v1/admin/users/20/toggle-status');
            });
        });

        it('loads next page of global users when initial page returns 50 items', async () => {
            api.get.mockReset();
            const firstPage = Array.from({ length: 50 }, (_, idx) => ({
                id: idx + 1,
                username: `global_user_${idx + 1}`,
                email: `u${idx + 1}@dentix.com`,
                role: 'doctor',
                is_active: true,
                tenant_name: 'Al-Amal',
            }));
            api.get
                .mockResolvedValueOnce({ data: firstPage })
                .mockResolvedValueOnce({
                    data: [
                        {
                            id: 51,
                            username: 'global_user_51',
                            email: 'u51@dentix.com',
                            role: 'doctor',
                            is_active: true,
                            tenant_name: 'Al-Amal',
                        },
                    ],
                });

            render(
                <MemoryRouter>
                    <UsersPage />
                </MemoryRouter>
            );

            expect(await screen.findByText('global_user_1')).toBeInTheDocument();
            const loadMoreBtn = screen.getByRole('button', { name: 'common.load_more' });
            fireEvent.click(loadMoreBtn);

            await waitFor(() => {
                expect(api.get).toHaveBeenCalledWith('/api/v1/admin/users', {
                    params: { skip: 50, limit: 50 },
                });
                expect(screen.getByText('global_user_51')).toBeInTheDocument();
            });
            expect(screen.queryByRole('button', { name: 'common.load_more' })).not.toBeInTheDocument();
        }, 15000);

        it('applies initial ?search= query parameter on mount for command-palette user links', async () => {
            api.get.mockReset();
            api.get.mockResolvedValue({
                data: [
                    { id: 77, username: 'test', email: 'test@example.com', role: 'receptionist', is_active: true, tenant_name: 'test' },
                ],
            });

            render(
                <MemoryRouter initialEntries={['/admin/users?search=test']}>
                    <UsersPage />
                </MemoryRouter>
            );

            await waitFor(() => {
                expect(api.get).toHaveBeenCalledWith('/api/v1/admin/users', {
                    params: { search_query: 'test' },
                });
            });
            expect(screen.getByPlaceholderText('البحث بالاسم أو البريد الإلكتروني...')).toHaveValue('test');
        });
    });
});
