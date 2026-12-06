import { describe, expect, it, beforeEach, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, options) => (typeof options === 'string' ? options : options?.defaultValue || key),
        i18n: { language: 'ar', dir: () => 'rtl', changeLanguage: vi.fn() },
    }),
}));

vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({
        user: { id: 1, role: 'admin', full_name: 'Dr Owner', username: 'owner' },
        login: vi.fn(),
        verify2FA: vi.fn(),
        logout: vi.fn(),
    }),
}));

vi.mock('@/store/ui.store', () => ({
    useUIStore: () => ({ sidebarOpen: false, setSidebarOpen: vi.fn(), darkMode: false, toggleDarkMode: vi.fn() }),
}));
vi.mock('@/shared/ui/GlobalSearch', () => ({ default: () => null }));
vi.mock('@/shared/ui/NotificationBell', () => ({ default: () => null }));
vi.mock('@/shared/ui/GlobalBanner', () => ({ default: () => null }));
vi.mock('@/shared/ui/SubscriptionBanner', () => ({ default: () => <div data-testid="subscription-banner" /> }));
vi.mock('@/shared/ui/CommandPalette', () => ({ default: () => null }));
vi.mock('@/features/admin/SuperAdmin/SuperAdminCommandPalette', () => ({ default: () => null }));
vi.mock('@/shared/ui/modals/KeyboardShortcutsModal', () => ({ default: () => null }));
vi.mock('@/features/ai/AIChat', () => ({ default: () => <div data-testid="ai-chat" /> }));
vi.mock('@/features/ai/AssistantRouteContextSync', () => ({ default: () => <div data-testid="ai-route-sync" /> }));
vi.mock('@/hooks/usePatients', () => ({ usePatients: () => ({ data: [] }), usePrefetchPatients: () => vi.fn() }));
vi.mock('@/hooks/useAppointments', () => ({ useAppointments: () => ({ data: [] }), usePrefetchAppointments: () => vi.fn() }));
vi.mock('@/hooks/useDashboard', () => ({ usePrefetchDashboard: () => vi.fn() }));

import Login from '@/pages/Login';
import Layout from '@/layouts/Layout';
import PatientTable from '@/features/patients/PatientTable';
import { useEditionStore } from '@/store/edition.store';
import { useTenantStore } from '@/store/tenant.store';

describe('L2b edition cloud-feature gating', () => {
    beforeEach(() => {
        useEditionStore.getState().setEditionInfo({
            edition: 'local',
            capabilities: {
                super_admin: false,
                billing_subscriptions: false,
                ai_assistant: false,
                ocr: false,
                google_drive: false,
                web_push: false,
                whatsapp_api: false,
                forgot_password_email: false,
                self_registration: false,
            },
        });
        useTenantStore.setState({
            tenant: { id: 1, name: 'Local Clinic', plan: 'trial' },
            features: { AI_ASSISTANT: true },
        });
    });

    it('hides forgot-password and clinic registration links on Login in local mode', () => {
        render(
            <MemoryRouter>
                <Login isDarkMode={false} toggleDarkMode={vi.fn()} />
            </MemoryRouter>
        );
        expect(screen.queryByText('auth.login.forgot_password')).not.toBeInTheDocument();
        expect(screen.queryByText('auth.login.register_new')).not.toBeInTheDocument();
    });

    it('hides SubscriptionBanner and AI Assistant in Layout even if tenant features carry AI_ASSISTANT', () => {
        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        render(
            <QueryClientProvider client={qc}>
                <MemoryRouter>
                    <Layout />
                </MemoryRouter>
            </QueryClientProvider>
        );
        expect(screen.queryByTestId('subscription-banner')).not.toBeInTheDocument();
        expect(screen.queryByTestId('ai-chat')).not.toBeInTheDocument();
        expect(screen.queryByTestId('ai-route-sync')).not.toBeInTheDocument();
    });

    it('preserves patient wa.me links in PatientTable in local mode', () => {
        render(
            <MemoryRouter>
                <PatientTable
                    patients={[{ id: 10, name: 'أحمد', phone: '01012345678', age: 30 }]}
                    onDelete={vi.fn()}
                    onSort={vi.fn()}
                />
            </MemoryRouter>
        );
        const waLinks = document.querySelectorAll('a[href^="https://wa.me/"]');
        expect(waLinks.length).toBeGreaterThan(0);
        expect(waLinks[0].getAttribute('href')).toBe('https://wa.me/201012345678');
    });
});
