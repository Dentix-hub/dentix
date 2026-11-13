import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import Layout from '@/layouts/Layout';
import { useTenantStore } from '@/store/tenant.store';
import { getTenantEntitlements } from '@/api/settings';

vi.mock('@/api/settings', () => ({
    getTenantEntitlements: vi.fn(),
}));
vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({ user: { role: 'doctor', full_name: 'Dr Test', username: 'dr_test' }, logout: vi.fn() }),
}));
vi.mock('@/store/ui.store', () => ({
    useUIStore: () => ({ sidebarOpen: false, setSidebarOpen: vi.fn(), darkMode: false, toggleDarkMode: vi.fn() }),
}));
vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, options) => (typeof options === 'string' ? options : options?.defaultValue || key),
        i18n: { language: 'ar', dir: () => 'rtl', changeLanguage: vi.fn() },
    }),
}));
vi.mock('@/shared/ui/GlobalSearch', () => ({ default: () => <div data-testid="global-search" /> }));
vi.mock('@/shared/ui/NotificationBell', () => ({ default: () => <div data-testid="notification-bell" /> }));
vi.mock('@/shared/ui/GlobalBanner', () => ({ default: () => null }));
vi.mock('@/shared/ui/SubscriptionBanner', () => ({ default: () => null }));
vi.mock('@/shared/ui/CommandPalette', () => ({ default: () => null }));
vi.mock('@/features/admin/SuperAdmin/SuperAdminCommandPalette', () => ({ default: () => null }));
vi.mock('@/shared/ui/modals/KeyboardShortcutsModal', () => ({ default: () => null }));
vi.mock('@/hooks/usePatients', () => ({ usePatients: () => ({ data: [] }), usePrefetchPatients: () => vi.fn() }));
vi.mock('@/hooks/useAppointments', () => ({ useAppointments: () => ({ data: [] }), usePrefetchAppointments: () => vi.fn() }));
vi.mock('@/hooks/useDashboard', () => ({ usePrefetchDashboard: () => vi.fn() }));
vi.mock('@/hooks/useVoiceInput', () => ({
    useVoiceInput: () => ({ isListening: false, stopListening: vi.fn(), startListening: vi.fn(), toggleListening: vi.fn(), speechSupported: false }),
}));
vi.mock('@/hooks/useTextToSpeech', () => ({
    useTextToSpeech: () => ({ ttsEnabled: false, setTtsEnabled: vi.fn(), speakText: vi.fn() }),
}));

function renderLayout() {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false } },
    });
    return render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter>
                <Layout />
            </MemoryRouter>
        </QueryClientProvider>
    );
}

const canonicalBaseSnapshot = {
    tenant_id: 201,
    tenant_name: 'Nile Clinic',
    effective_subscription_status: 'active',
    can_read_clinical: true,
    can_write_clinical: true,
    can_write_billable: true,
    can_create_appointments: true,
    capacities: {
        seats: { limit: 5, used: 2, remaining: 3, is_exhausted: false },
        ai: { is_enabled: true, daily_limit: 10, remaining_quota: 7 },
    },
    capabilities: {
        billing: { key: 'billing', effective_allowed: true, reason_code: 'active_grant' },
        ai_insights: { key: 'ai_insights', effective_allowed: true, reason_code: 'active_grant' },
    },
};

describe('Layout AI Assistant button visibility via canonical server entitlements (T010)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        useTenantStore.getState().clearTenant();
    });

    it('renders the AI assistant toggle button when canonical ai_insights is allowed and is_enabled is true', async () => {
        getTenantEntitlements.mockResolvedValue({ data: { data: canonicalBaseSnapshot } });

        renderLayout();

        expect(await screen.findByRole('button', { name: /Toggle assistant/ })).toBeInTheDocument();
    });

    it('hides the AI assistant button when ai_insights is denied even if is_enabled is true', async () => {
        await import('@/features/ai/AIChat');
        getTenantEntitlements.mockResolvedValue({
            data: {
                data: {
                    ...canonicalBaseSnapshot,
                    capabilities: {
                        ...canonicalBaseSnapshot.capabilities,
                        ai_insights: { key: 'ai_insights', effective_allowed: false, reason_code: 'plan_restricted' },
                    },
                },
            },
        });

        renderLayout();

        await waitFor(() => expect(useTenantStore.getState().entitlements).not.toBeNull());
        expect(useTenantStore.getState().hasFeature('AI_ASSISTANT')).toBe(false);
        expect(screen.queryByRole('button', { name: /Toggle assistant/ })).not.toBeInTheDocument();
    });

    it('hides the AI assistant button when is_enabled is false even if ai_insights is allowed', async () => {
        await import('@/features/ai/AIChat');
        getTenantEntitlements.mockResolvedValue({
            data: {
                data: {
                    ...canonicalBaseSnapshot,
                    capacities: {
                        ...canonicalBaseSnapshot.capacities,
                        ai: { is_enabled: false, daily_limit: 0, remaining_quota: 0 },
                    },
                },
            },
        });

        renderLayout();

        await waitFor(() => expect(useTenantStore.getState().entitlements).not.toBeNull());
        expect(useTenantStore.getState().hasFeature('AI_ASSISTANT')).toBe(false);
        expect(screen.queryByRole('button', { name: /Toggle assistant/ })).not.toBeInTheDocument();
    });

    it('hides the AI assistant button when snapshot fails or is missing (fail-closed on professional plan)', async () => {
        await import('@/features/ai/AIChat');
        useTenantStore.getState().setTenant({ id: 77, name: 'Pro Clinic', plan: 'professional' });
        getTenantEntitlements.mockRejectedValue(new Error('network error'));

        renderLayout();

        await waitFor(() => expect(getTenantEntitlements).toHaveBeenCalled());
        expect(useTenantStore.getState().hasFeature('AI_ASSISTANT')).toBe(false);
        expect(screen.queryByRole('button', { name: /Toggle assistant/ })).not.toBeInTheDocument();
    });

    it('hides the AI assistant button when ai_insights key is unknown/missing in snapshot', async () => {
        await import('@/features/ai/AIChat');
        getTenantEntitlements.mockResolvedValue({
            data: {
                data: {
                    ...canonicalBaseSnapshot,
                    capabilities: { billing: { key: 'billing', effective_allowed: true, reason_code: 'active_grant' } },
                },
            },
        });

        renderLayout();

        await waitFor(() => expect(useTenantStore.getState().entitlements).not.toBeNull());
        expect(useTenantStore.getState().hasFeature('AI_ASSISTANT')).toBe(false);
        expect(screen.queryByRole('button', { name: /Toggle assistant/ })).not.toBeInTheDocument();
    });
});
