import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const searchParamsState = vi.hoisted(() => ({
    current: new URLSearchParams(),
    setSearchParams: vi.fn((updater) => {
        if (typeof updater === 'function') {
            searchParamsState.current = updater(searchParamsState.current);
        } else {
            searchParamsState.current = new URLSearchParams(updater);
        }
    }),
}));

const appointmentsState = vi.hoisted(() => ({ current: {} }));
const mockRefetchAppointments = vi.fn();
const mockGetAppointmentById = vi.fn();

vi.mock('react-i18next', () => {
    const t = (key, fallback) => fallback || key;
    const i18n = { language: 'en', changeLanguage: vi.fn() };
    return {
        useTranslation: () => ({ t, i18n }),
    };
});

vi.mock('react-router-dom', () => ({
    useSearchParams: () => [searchParamsState.current, searchParamsState.setSearchParams],
}));

vi.mock('@/features/appointments/FollowUpDashboard', () => ({
    default: () => <div data-testid="follow-up-dashboard" />,
}));

vi.mock('@/features/appointments/components/NextVisitQueue', () => ({
    default: () => <div data-testid="next-visit-queue" />,
}));

vi.mock('@/api', () => ({
    createAppointment: vi.fn(),
    deleteAppointment: vi.fn(),
}));

vi.mock('@/api/appointments', () => ({
    getAppointmentById: (...args) => mockGetAppointmentById(...args),
}));

vi.mock('@/api/admin', () => ({
    getDoctors: vi.fn(() => Promise.resolve({ data: [] })),
}));

vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({ user: { id: 1, role: 'admin', tenant_id: 1 } }),
}));

vi.mock('@/shared/ui', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        toast: {
            loading: vi.fn().mockReturnValue('toast-id'),
            success: vi.fn(),
            error: vi.fn(),
        },
    };
});

vi.mock('@/shared/ui/WeeklyCalendar', () => ({
    default: ({ appointments = [] }) => (
        <div data-testid="weekly-calendar">
            {appointments.map((appt) => (
                <div key={appt.id}>{appt.patient_name}</div>
            ))}
        </div>
    ),
}));

vi.mock('@/hooks/useUpcomingLabAlerts', () => ({
    useUpcomingLabAlerts: () => ({ alertsByAppointmentId: new Map(), alerts: [] }),
}));

vi.mock('@/hooks/useAppointments', () => ({
    useAppointments: () => appointmentsState.current,
    useUpdateAppointmentStatus: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useUpdateAppointment: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useNextVisitRequests: () => ({ data: [], isLoading: false, refetch: vi.fn() }),
    useScheduleNextVisitRequest: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useCancelNextVisitRequest: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock('@/hooks/usePatients', () => ({
    usePatients: () => ({ data: [], isLoading: false, refetch: vi.fn() }),
    useSearchPatients: () => ({ data: [], isLoading: false, isFetching: false, isError: false, error: null }),
    useCreatePatient: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

import Appointments from '@/pages/Appointments';

const PAGE_1_ROW = {
    id: 1,
    patient_id: 101,
    patient_name: 'Page1 Distractor Pat',
    doctor_name: 'Dr. Smith',
    status: 'Scheduled',
    date_time: '2026-12-28T10:00:00',
    notes: 'PG1',
};
const PAGE_2_ROW = {
    id: 2,
    patient_id: 102,
    patient_name: 'Page2 Only Target PG_105',
    doctor_name: 'Dr. Smith',
    status: 'Scheduled',
    date_time: '2026-12-28T11:00:00',
    notes: 'PG_105',
};

function renderAppointments() {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false } },
    });
    return render(
        <QueryClientProvider client={queryClient}>
            <Appointments />
        </QueryClientProvider>,
    );
}

describe('R-015 Appointments incomplete range and deep link', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        searchParamsState.current = new URLSearchParams('view=list');
        mockGetAppointmentById.mockReset();
        appointmentsState.current = {
            data: undefined,
            isLoading: false,
            isError: true,
            error: {
                code: 'APPOINTMENTS_RANGE_INCOMPLETE',
                failedPage: 2,
                partialItems: [PAGE_1_ROW],
            },
            refetch: mockRefetchAppointments,
        };
    });

    it('shows partial page-1 rows with a retryable banner and hides page-2 rows until retry succeeds', async () => {
        const { rerender } = renderAppointments();

        expect(screen.getAllByText('Page1 Distractor Pat').length).toBeGreaterThan(0);
        expect(screen.queryAllByText('Page2 Only Target PG_105')).toHaveLength(0);

        const banner = screen.getByTestId('appointments-incomplete-banner');
        expect(banner).toBeVisible();
        fireEvent.click(within(banner).getByRole('button', { name: /retry/i }));
        expect(mockRefetchAppointments).toHaveBeenCalledTimes(1);

        appointmentsState.current = {
            data: [PAGE_1_ROW, PAGE_2_ROW],
            isLoading: false,
            isError: false,
            error: null,
            refetch: mockRefetchAppointments,
        };
        const queryClient = new QueryClient({
            defaultOptions: { queries: { retry: false } },
        });
        rerender(
            <QueryClientProvider client={queryClient}>
                <Appointments />
            </QueryClientProvider>,
        );

        expect(screen.getAllByText('Page2 Only Target PG_105').length).toBeGreaterThan(0);
        expect(screen.queryByTestId('appointments-incomplete-banner')).not.toBeInTheDocument();
    });

    it('opens an off-page appointment deep link via getAppointmentById when the page list omitted it', async () => {
        searchParamsState.current = new URLSearchParams('view=list&appointment=999');
        appointmentsState.current = {
            data: [PAGE_1_ROW],
            isLoading: false,
            isError: false,
            error: null,
            refetch: mockRefetchAppointments,
        };
        mockGetAppointmentById.mockResolvedValue({
            data: {
                id: 999,
                patient_id: 500,
                patient_name: 'DeepLink Unique Target',
                doctor_id: null,
                date_time: '2026-12-28T10:00:00',
                duration_minutes: 30,
                notes: 'DEEPLINK_MARKER',
                status: 'Scheduled',
            },
        });

        renderAppointments();

        const dialog = await screen.findByRole('dialog');
        await waitFor(() => {
            expect(within(dialog).getByText('DeepLink Unique Target')).toBeInTheDocument();
            expect(within(dialog).getByDisplayValue('DEEPLINK_MARKER')).toBeInTheDocument();
        });
        expect(mockGetAppointmentById).toHaveBeenCalledWith('999');
    });
});
