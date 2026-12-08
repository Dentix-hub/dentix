import { render, screen, fireEvent } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import TenantDetailPanel from './TenantDetailPanel';

const apiMocks = vi.hoisted(() => ({
    apiGet: vi.fn(),
    apiPost: vi.fn(),
}));

vi.mock('@/api', () => ({
    api: {
        get: apiMocks.apiGet,
        post: apiMocks.apiPost,
    },
}));

vi.mock('@/utils/logger', () => ({ default: { error: vi.fn() } }));
vi.mock('@/shared/ui', () => ({
    DentixDrawer: ({ open, title, children }) => (
        open ? <div role="dialog" aria-label={title}>{children}</div> : null
    ),
    Modal: ({ isOpen, title, children }) => (
        isOpen ? <div role="dialog" aria-label={typeof title === 'string' ? title : 'modal'}>{children}</div> : null
    ),
}));
vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, options) => {
            const fallbacks = {
                'super_admin.tenant_detail.title': 'تفاصيل العيادة',
                'super_admin.tenant_detail.subtitle': 'إدارة بيانات وموارد المستأجر',
                'super_admin.tenant_detail.reason_placeholder': 'سبب الدخول (5 أحرف على الأقل)',
                'super_admin.tenant_detail.readonly_scope': 'نطاق الجلسة: قراءة فقط (Read-Only)',
                'super_admin.tenant_detail.min_reason': 'الحد الأدنى 5 أحرف',
                'super_admin.tenant_detail.start_impersonation': 'دخول مؤقت للنظام',
                'super_admin.tenant_detail.unnamed': 'بدون اسم',
                'super_admin.tenant_detail.unavailable': 'غير متوفر',
                'super_admin.tenant_detail.no_activity': 'لا يوجد',
            };
            if (key === 'super_admin.tenant_detail.clinic_number') return `عيادة #${options?.id}`;
            if (fallbacks[key]) return fallbacks[key];
            if (typeof options === 'string') return options;
            return key;
        },
        i18n: { language: 'ar' },
    }),
}));

describe('TenantDetailPanel impersonation contract and UI safety', () => {
    const mockOnImpersonate = vi.fn();
    const mockOnClose = vi.fn();

    beforeEach(() => {
        vi.clearAllMocks();
        apiMocks.apiGet.mockImplementation((url) => {
            if (url.includes('/details')) {
                return Promise.resolve({
                    data: {
                        tenant: { id: 10, name: 'Dental Plus', domain: 'plus', plan: 'pro' },
                        stats: { patients_count: 50, appointments_count: 100, total_revenue: 15000 },
                    },
                });
            }
            if (url.includes('/users')) {
                return Promise.resolve({
                    data: {
                        users: [
                            { id: 1, username: 'dr_sarah', email: 'sarah@plus.com', role: 'doctor', is_active: true },
                        ],
                    },
                });
            }
            return Promise.resolve({ data: {} });
        });
    });

    it('uses the canonical shared drawer and disables impersonation for a short reason', async () => {
        render(<TenantDetailPanel tenantId={10} onClose={mockOnClose} onImpersonate={mockOnImpersonate} />);

        expect(await screen.findByText('Dental Plus')).toBeInTheDocument();
        expect(screen.getByRole('dialog', { name: 'تفاصيل العيادة' })).toBeInTheDocument();

        const button = screen.getByRole('button', { name: 'دخول مؤقت للنظام' });
        expect(button).toBeDisabled();

        const input = screen.getByLabelText('سبب الدخول (5 أحرف على الأقل)');
        fireEvent.change(input, { target: { value: 'help' } });

        expect(button).toBeDisabled();
        expect(screen.getByText('الحد الأدنى 5 أحرف')).toBeInTheDocument();
    });

    it('enables button and triggers onImpersonate with reason and read_only scope on valid input', async () => {
        render(<TenantDetailPanel tenantId={10} onClose={mockOnClose} onImpersonate={mockOnImpersonate} />);

        expect(await screen.findByText('Dental Plus')).toBeInTheDocument();

        const input = screen.getByLabelText('سبب الدخول (5 أحرف على الأقل)');
        fireEvent.change(input, { target: { value: 'استكشاف مشكلة في المواعيد' } });

        const button = screen.getByRole('button', { name: 'دخول مؤقت للنظام' });
        expect(button).not.toBeDisabled();

        fireEvent.click(button);

        expect(mockOnImpersonate).toHaveBeenCalledWith(
            10,
            '',
            'استكشاف مشكلة في المواعيد',
            'read_only',
        );
    });

    it('does not render dead ExternalLink affordances', async () => {
        render(<TenantDetailPanel tenantId={10} onClose={mockOnClose} onImpersonate={mockOnImpersonate} />);

        await screen.findByText('Dental Plus');
        expect(screen.queryByTestId('external-link')).not.toBeInTheDocument();
    });

    it('renders commercial entitlements and capacity diagnostics when entitlements endpoint succeeds', async () => {
        apiMocks.apiGet.mockImplementation((url) => {
            if (url.includes('/details')) {
                return Promise.resolve({
                    data: {
                        tenant: { id: 10, name: 'Dental Plus', domain: 'plus', plan: 'pro', plan_id: 2 },
                        stats: { patients_count: 50, appointments_count: 100, total_revenue: 15000 },
                    },
                });
            }
            if (url.includes('/users')) {
                return Promise.resolve({
                    data: { users: [{ id: 1, username: 'dr_sarah', is_active: true, role: 'doctor' }] },
                });
            }
            if (url.includes('/entitlements')) {
                return Promise.resolve({
                    data: {
                        tenant_id: 10,
                        plan_id: 2,
                        plan_name: 'professional',
                        plan_display_name_ar: 'الباقة الاحترافية',
                        plan_display_name_en: 'Professional',
                        effective_subscription_status: 'active',
                        enforcement_mode: 'observe',
                        is_hard_disabled: false,
                        capacities: {
                            seats: { limit: 5, used: 2, remaining: 3, is_exhausted: false },
                            ai: { daily_limit: 10, historical_diagnostic_count: 3 },
                        },
                        capabilities: {
                            clinical: {
                                key: 'clinical',
                                display_name_ar: 'السجلات الطبية والمواعيد',
                                display_name_en: 'Clinical Records & Appointments',
                                is_sellable: true,
                                effective_allowed: true,
                                enforcement_status: 'observe_only',
                            },
                        },
                    },
                });
            }
            return Promise.resolve({ data: {} });
        });

        render(<TenantDetailPanel tenantId={10} onClose={mockOnClose} onImpersonate={mockOnImpersonate} />);

        expect(await screen.findByText('الاستحقاقات التجارية والاشتراك')).toBeInTheDocument();
        expect(screen.getByText('الباقة الاحترافية')).toBeInTheDocument();
        expect(screen.getByText('مراقبة فقط')).toBeInTheDocument();
        expect(screen.getByText((_, element) => element?.textContent === '2 / 5')).toBeInTheDocument();
        expect(screen.getByText('السجلات الطبية والمواعيد')).toBeInTheDocument();
    });

    it('renders commercial control buttons for suspension, security disable, and downgrade scheduling', async () => {
        render(<TenantDetailPanel tenantId={10} onClose={mockOnClose} onImpersonate={mockOnImpersonate} />);

        expect(await screen.findByText('التحكم الإداري والتجاري')).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'إيقاف تجاري' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'تعطيل أمني' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'جدولة' })).toBeInTheDocument();
    });

    it('exports a Cloud-to-Local .dmig bundle and displays the one-time transfer key', async () => {
        const summaryB64 = btoa(
            JSON.stringify({
                counts: { patients: 42, treatments: 95, payments: 31, users: 4 },
                attachments_summary: { total: 5, downloaded: 5, missing: 0, skipped: 0 },
            })
        );
        apiMocks.apiPost.mockResolvedValueOnce({
            data: new Blob(['DMIG'], { type: 'application/octet-stream' }),
            headers: {
                'x-dentix-transfer-key': 'TEST_TRANSFER_KEY_ABC123',
                'x-dentix-migration-summary': summaryB64,
            },
        });

        render(<TenantDetailPanel tenantId={10} onClose={mockOnClose} onImpersonate={mockOnImpersonate} />);
        await screen.findByText('Dental Plus');

        fireEvent.click(screen.getByRole('button', { name: 'تصدير بيانات العيادة للأوفلاين' }));
        const pwdInput = await screen.findByLabelText('كلمة مرور المدير العام (للتأكيد الأمني)');
        fireEvent.change(pwdInput, { target: { value: 'superpass123' } });
        fireEvent.click(screen.getByRole('button', { name: 'إنشاء وتنزيل ملف النقل (.dmig)' }));

        expect(await screen.findByText('TEST_TRANSFER_KEY_ABC123')).toBeInTheDocument();
        expect(apiMocks.apiPost).toHaveBeenCalledWith(
            '/api/v1/admin/tenants/10/export-for-local',
            { password: 'superpass123', include_attachments: true },
            { responseType: 'blob' }
        );
        expect(screen.getByText('42')).toBeInTheDocument();
        expect(screen.getByText('5 / 5')).toBeInTheDocument();
    });
});

