import { act, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { I18nextProvider } from 'react-i18next';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import i18n from '@/i18n';
import { api } from '@/api/apiClient';
import AuthContext from '@/auth/useAuth';
import { useTenantStore } from '@/store/tenant.store';
import Dashboard from '@/pages/Dashboard';

vi.mock('@/features/patients/modals/PatientModal.jsx', () => ({
    default: () => null,
}));

function normalizeText(value) {
    return String(value).replace(/\s+/g, ' ').trim();
}

function formatExpectedEgp(amount, locale) {
    return normalizeText(
        new Intl.NumberFormat(locale, {
            style: 'currency',
            currency: 'EGP',
            minimumFractionDigits: 0,
            maximumFractionDigits: 2,
        }).format(amount),
    );
}

const CANONICAL_STATS = {
    new_patients_today: 3,
    total_appointments_today: 1,
    today_received: 400,
    today_outstanding: 1600,
    outstanding: 1600,
    gross_receivables: 1600,
    patient_credit_liabilities: 400,
    net_position: 1200,
    revenue_chart: [],
    business_date: '2026-12-28',
    tenant_timezone: 'UTC',
};

function renderDashboardForRole(role, statsPayload = CANONICAL_STATS, extraUser = {}) {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false } },
    });
    const tenant = { id: 42, name: 'R012 Clinic', plan: 'business' };
    useTenantStore.setState({ tenant });

    vi.spyOn(api, 'get').mockImplementation(async (url) => {
        if (url === '/api/v1/stats/dashboard') return { data: statsPayload };
        if (url === '/api/v1/appointments') return { data: [] };
        return { data: [] };
    });

    const user = {
        id: 100,
        username: `user_${role}`,
        role,
        tenant_id: 42,
        ...extraUser,
    };
    const authValue = {
        user,
        loading: false,
        isBooting: false,
        isAuthenticated: true,
        login: vi.fn(),
        verify2FA: vi.fn(),
        logout: vi.fn(),
        register: vi.fn(),
    };

    return render(
        <QueryClientProvider client={queryClient}>
            <AuthContext.Provider value={authValue}>
                <I18nextProvider i18n={i18n}>
                    <MemoryRouter>
                        <Dashboard />
                    </MemoryRouter>
                </I18nextProvider>
            </AuthContext.Provider>
        </QueryClientProvider>,
    );
}

describe('R012 Dashboard patient position balances', () => {
    beforeEach(async () => {
        await i18n.changeLanguage('en');
        sessionStorage.clear();
        useTenantStore.getState().clearTenant();
    });

    afterEach(() => {
        vi.restoreAllMocks();
        sessionStorage.clear();
    });

    it('renders canonical 1600 / 400 / 1200 separately in English and Arabic for admin', async () => {
        renderDashboardForRole('admin');

        await waitFor(() => {
            expect(screen.getByTestId('dashboard-patient-position-card')).toBeInTheDocument();
        });

        expect(normalizeText(screen.getByTestId('dashboard-patient-position-gross-receivables').textContent))
            .toContain(formatExpectedEgp(1600, 'en-EG'));
        expect(normalizeText(screen.getByTestId('dashboard-patient-position-credit-liabilities').textContent))
            .toContain(formatExpectedEgp(400, 'en-EG'));
        expect(normalizeText(screen.getByTestId('dashboard-patient-position-net-position').textContent))
            .toContain(formatExpectedEgp(1200, 'en-EG'));
        expect(screen.getByRole('button', { name: /Patient Accounts/i })).toBeInTheDocument();

        await act(async () => {
            await i18n.changeLanguage('ar');
        });

        await waitFor(() => {
            expect(normalizeText(screen.getByTestId('dashboard-patient-position-gross-receivables').textContent))
                .toContain(formatExpectedEgp(1600, 'ar-EG'));
        });
        expect(normalizeText(screen.getByTestId('dashboard-patient-position-credit-liabilities').textContent))
            .toContain(formatExpectedEgp(400, 'ar-EG'));
        expect(normalizeText(screen.getByTestId('dashboard-patient-position-net-position').textContent))
            .toContain(formatExpectedEgp(1200, 'ar-EG'));
    });

    it('preserves negative net position and fractional cents without rounding loss', async () => {
        renderDashboardForRole('accountant', {
            ...CANONICAL_STATS,
            gross_receivables: 200.25,
            patient_credit_liabilities: 700.5,
            net_position: -500.25,
        });

        await waitFor(() => {
            expect(screen.getByTestId('dashboard-patient-position-card')).toBeInTheDocument();
        });

        expect(normalizeText(screen.getByTestId('dashboard-patient-position-gross-receivables').textContent))
            .toContain(formatExpectedEgp(200.25, 'en-EG'));
        expect(normalizeText(screen.getByTestId('dashboard-patient-position-credit-liabilities').textContent))
            .toContain(formatExpectedEgp(700.5, 'en-EG'));
        expect(normalizeText(screen.getByTestId('dashboard-patient-position-net-position').textContent))
            .toContain(formatExpectedEgp(-500.25, 'en-EG'));
    });

    it('shows position card to doctor without exposing Patient Accounts button', async () => {
        renderDashboardForRole('doctor');

        await waitFor(() => {
            expect(screen.getByTestId('dashboard-patient-position-card')).toBeInTheDocument();
        });
        expect(screen.queryByRole('button', { name: /Patient Accounts/i })).not.toBeInTheDocument();
    });

    it.each(['receptionist', 'nurse', 'assistant'])('hides patient position card for %s', async (role) => {
        renderDashboardForRole(role, {
            ...CANONICAL_STATS,
            outstanding: 0,
            gross_receivables: 0,
            patient_credit_liabilities: 0,
            net_position: 0,
        });

        await waitFor(() => {
            expect(screen.getByText('1')).toBeInTheDocument();
        });
        expect(screen.queryByTestId('dashboard-patient-position-card')).not.toBeInTheDocument();
    });

    it('does not fabricate zeros when position fields are absent from payload', async () => {
        renderDashboardForRole('admin', {
            new_patients_today: 0,
            total_appointments_today: 0,
            today_received: 0,
            today_outstanding: 0,
            revenue_chart: [],
            business_date: '2026-12-28',
            tenant_timezone: 'UTC',
        });

        await waitFor(() => {
            expect(screen.getByText('0 Appointments')).toBeInTheDocument();
        });
        expect(screen.queryByTestId('dashboard-patient-position-card')).not.toBeInTheDocument();
    });
});
