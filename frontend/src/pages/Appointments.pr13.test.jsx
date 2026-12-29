import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, renderHook, screen, act, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import * as dateTimeUtils from '@/utils/dateTime';
import {
    appointmentOverlapsBusinessDate,
    computeWallClockEndIso,
    msUntilNextClinicMidnight,
    selectAppointmentsForBusinessDate,
} from '@/utils/dateTime';
import { fetchAppointmentsRangeAll } from '@/api/appointments';
import { ProceduresProvider, useProcedures } from '@/shared/context/ProceduresContext';
import { useNextVisitRequests } from '@/hooks/useAppointments';

const mockGetAppointments = vi.fn();
const mockGetProcedures = vi.fn();
const mockGetReceptionNvr = vi.fn();
const mockGetDoctors = vi.fn(() => Promise.resolve({ data: [] }));

const searchParamsState = vi.hoisted(() => ({
    current: new URLSearchParams('view=calendar'),
    setSearchParams: vi.fn(),
}));
const calendarProbe = vi.hoisted(() => ({ props: null }));

vi.mock('react-i18next', () => {
    const t = (key, fallback) => fallback || key;
    const i18n = { language: 'en', resolvedLanguage: 'en', changeLanguage: vi.fn() };
    return {
        useTranslation: () => ({ t, i18n }),
    };
});

vi.mock('react-router-dom', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        useSearchParams: () => [searchParamsState.current, searchParamsState.setSearchParams],
    };
});

vi.mock('@/store/tenant.store', () => ({
    useTenantStore: (selector) => selector({ tenant: { timezone: 'Africa/Cairo' } }),
}));

vi.mock('@/api/admin', () => ({
    getDoctors: (...args) => mockGetDoctors(...args),
}));

vi.mock('@/features/appointments/FollowUpDashboard', () => ({
    default: () => <div data-testid="follow-up-dashboard" />,
}));

vi.mock('@/features/appointments/components/NextVisitQueue', () => ({
    default: () => <div data-testid="next-visit-queue" />,
}));

vi.mock('@/features/ai/AssistantLauncherButton', () => ({
    default: () => null,
}));

vi.mock('@/shared/ui/WeeklyCalendar', () => ({
    default: (props) => {
        calendarProbe.props = props;
        return (
            <div
                data-testid="weekly-calendar-probe"
                data-clinic-today={props.clinicToday || ''}
                data-clinic-timezone={props.clinicTimeZone || ''}
            />
        );
    },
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

vi.mock('@/hooks/useUpcomingLabAlerts', () => ({
    useUpcomingLabAlerts: () => ({ alertsByAppointmentId: new Map(), alerts: [] }),
}));

vi.mock('@/hooks/usePatients', () => ({
    usePatients: () => ({ data: [], isLoading: false, refetch: vi.fn() }),
    useCreatePatient: () => ({ mutateAsync: vi.fn(), isPending: false }),
}));

vi.mock('@/hooks/useAppointments', async (importOriginal) => {
    const actual = await importOriginal();
    const { useQuery } = await import('@tanstack/react-query');
    const { fetchAppointmentsRangeAll: fetchRangeAll } = await import('@/api/appointments');
    const { queryKeys } = await import('@/lib/queryClient');
    return {
        ...actual,
        useAppointments: () => useQuery({
            queryKey: queryKeys.appointments,
            queryFn: () => fetchRangeAll({ limit: 100 }),
            retry: false,
        }),
        useUpdateAppointmentStatus: () => ({ mutateAsync: vi.fn(), isPending: false }),
        useUpdateAppointment: () => ({ mutateAsync: vi.fn(), isPending: false }),
        useScheduleNextVisitRequest: () => ({ mutateAsync: vi.fn(), isPending: false }),
        useCancelNextVisitRequest: () => ({ mutateAsync: vi.fn(), isPending: false }),
    };
});

import Appointments from '@/pages/Appointments';

vi.mock('@/api/apiClient', () => ({
    api: {
        get: (...args) => mockGetAppointments(...args),
        post: vi.fn(),
        put: vi.fn(),
        delete: vi.fn(),
    },
}));

vi.mock('@/api', () => ({
    getProcedures: (...args) => mockGetProcedures(...args),
    getAppointments: (...args) => mockGetAppointments(...args),
    createAppointment: vi.fn(),
    updateAppointmentStatus: vi.fn(),
    updateAppointment: vi.fn(),
    deleteAppointment: vi.fn(),
    getReceptionNextVisitRequests: (...args) => mockGetReceptionNvr(...args),
    scheduleNextVisitRequest: vi.fn(),
    cancelNextVisitRequest: vi.fn(),
}));

vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({ user: { id: 1, tenant_id: 7, role: 'admin' } }),
}));

vi.mock('@/hooks/usePatientDetails', () => ({
    useTenantFeatures: () => ({ data: ['clinical_vnext_native_writes'] }),
}));

describe('PR-13 calendar, midnight overlap, range errors & unbounded paging (T-038..T-041)', () => {
    let queryClient;

    beforeEach(() => {
        vi.clearAllMocks();
        calendarProbe.props = null;
        searchParamsState.current = new URLSearchParams('view=calendar');
        mockGetAppointments.mockReset();
        mockGetProcedures.mockReset();
        mockGetReceptionNvr.mockReset();
        queryClient = new QueryClient({
            defaultOptions: { queries: { retry: false } },
        });
    });

    afterEach(() => {
        vi.useRealTimers();
    });

    it('T-038: selects exact today IDs, ignores stale Waiting, and groups status aliases', () => {
        const yesterday = { id: 1, date_time: '2027-05-09T14:00:00', status: 'Waiting', patient_name: 'Old Wait' };
        const future = Array.from({ length: 120 }, (_, i) => ({
            id: 100 + i,
            date_time: '2027-06-01T09:00:00',
            status: 'Scheduled',
            patient_name: `Future ${i}`,
        }));
        const today = [
            { id: 10, date_time: '2027-05-10T09:00:00', status: 'Waiting', patient_name: 'DTO Patient A' },
            { id: 11, date_time: '2027-05-10T09:30:00', status: 'Arrived', patient_name: 'DTO Patient B' },
            { id: 12, date_time: '2027-05-10T10:00:00', status: 'In-Chair', patient_name: 'DTO Patient C' },
            { id: 13, date_time: '2027-05-10T10:30:00', status: 'In Progress', patient_name: 'DTO Patient D' },
            ...Array.from({ length: 11 }, (_, i) => ({
                id: 20 + i,
                date_time: '2027-05-10T11:00:00',
                status: 'Scheduled',
                patient_name: `Today ${i}`,
            })),
        ];
        const all = [yesterday, ...today, ...future];
        const todayOnly = selectAppointmentsForBusinessDate(all, '2027-05-10');
        expect(todayOnly).toHaveLength(15);
        expect(todayOnly.filter((a) => a.status === 'Waiting' || a.status === 'Arrived')).toHaveLength(2);
        expect(todayOnly.filter((a) => a.status === 'In-Chair' || a.status === 'In Progress')).toHaveLength(2);
        expect(todayOnly[0].patient_name).toBe('DTO Patient A');
    });

    it('T-039: computes 23:30-00:30 wall-clock overlap across midnight without browser TZ drift', () => {
        const appt = { id: 77, date_time: '2027-05-10T23:30:00', duration_minutes: 60 };
        expect(computeWallClockEndIso(appt.date_time, appt.duration_minutes)).toBe('2027-05-11T00:30:00');
        expect(appointmentOverlapsBusinessDate(appt, '2027-05-10')).toBe(true);
        expect(appointmentOverlapsBusinessDate(appt, '2027-05-11')).toBe(true);
        expect(appointmentOverlapsBusinessDate(appt, '2027-05-12')).toBe(false);

        // Count strictly on start date once.
        expect(selectAppointmentsForBusinessDate([appt], '2027-05-10')).toHaveLength(1);
        expect(selectAppointmentsForBusinessDate([appt], '2027-05-11')).toHaveLength(0);

        // Clinic midnight countdown stays positive and <= 24h + grace.
        const ms = msUntilNextClinicMidnight('Africa/Cairo', new Date('2027-05-10T21:59:00Z'));
        expect(ms).toBeGreaterThan(0);
        expect(ms).toBeLessThanOrEqual(24 * 60 * 60 * 1000 + 1000);
    });

    it('T-039b: exposes Cairo clinic wall clock at 23:30 and 00:30 while a New York viewer is on the same day', () => {
        expect(dateTimeUtils.getClinicWallClockIso('Africa/Cairo', new Date('2027-01-15T21:30:00Z')))
            .toBe('2027-01-15T23:30:00');
        expect(dateTimeUtils.getClinicWallClockIso('Africa/Cairo', new Date('2027-01-15T22:30:00Z')))
            .toBe('2027-01-16T00:30:00');
        expect(dateTimeUtils.getDateInTimeZone('America/New_York', new Date('2027-01-15T22:30:00Z')))
            .toBe('2027-01-15');
    });

    it('T-039c: automatically rolls clinic date, refreshes appointments, and invalidates dashboard at Cairo midnight without reload', async () => {
        vi.useFakeTimers();
        vi.setSystemTime(new Date('2027-01-15T21:59:00Z')); // Cairo 2027-01-15 23:59:00
        const appt = {
            id: 501,
            patient_id: 1,
            patient_name: 'Midnight Patient',
            date_time: '2027-01-15T23:30:00',
            duration_minutes: 60,
            status: 'Scheduled',
        };
        mockGetAppointments.mockResolvedValue({ data: [appt] });
        const localClient = new QueryClient({
            defaultOptions: { queries: { retry: false } },
        });
        const invalidateSpy = vi.spyOn(localClient, 'invalidateQueries');

        render(
            <QueryClientProvider client={localClient}>
                <Appointments />
            </QueryClientProvider>,
        );

        await act(async () => {
            await vi.advanceTimersByTimeAsync(0);
        });

        expect(screen.getByTestId('weekly-calendar-probe')).toBeInTheDocument();
        expect(calendarProbe.props.clinicToday).toBe('2027-01-15');
        expect(calendarProbe.props.clinicTimeZone).toBe('Africa/Cairo');
        const fetchesBeforeMidnight = mockGetAppointments.mock.calls.length;
        expect(fetchesBeforeMidnight).toBeGreaterThan(0);

        await act(async () => {
            await vi.advanceTimersByTimeAsync(61000);
        });

        expect(calendarProbe.props.clinicToday).toBe('2027-01-16');
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['appointments'] });
        expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['dashboard', 'stats'] });

        await act(async () => {
            await vi.advanceTimersByTimeAsync(0);
        });
        expect(mockGetAppointments.mock.calls.length).toBeGreaterThan(fetchesBeforeMidnight);
    });

    it('T-040: throws structured incomplete-range error carrying partialItems when page 2 fails', async () => {
        const page1 = [{ id: 1 }, { id: 2 }];
        Object.defineProperty(page1, '_pagination', {
            value: { has_more: true, next_cursor: 'cur-page-2', limit: 2 },
            enumerable: false,
        });
        mockGetAppointments
            .mockResolvedValueOnce({ data: page1 })
            .mockRejectedValueOnce(new Error('Network timeout on page 2'));

        let caught = null;
        try {
            await fetchAppointmentsRangeAll({ startDate: '2027-05-01', endDate: '2027-05-31', limit: 2 });
        } catch (err) {
            caught = err;
        }
        expect(caught).not.toBeNull();
        expect(caught.code).toBe('APPOINTMENTS_RANGE_INCOMPLETE');
        expect(caught.failedPage).toBe(2);
        expect(caught.partialItems).toHaveLength(2);
    });

    it('T-041: pages procedures (150 items) and next-visit requests (51 items) to completion', async () => {
        const procPage1 = Array.from({ length: 100 }, (_, i) => ({ id: i + 1, name: `Proc ${i + 1}` }));
        const procPage2 = Array.from({ length: 50 }, (_, i) => ({ id: 101 + i, name: `Proc ${101 + i}` }));
        mockGetProcedures
            .mockResolvedValueOnce({ data: procPage1 })
            .mockResolvedValueOnce({ data: procPage2 });

        const procWrapper = ({ children }) => (
            <QueryClientProvider client={queryClient}>
                <ProceduresProvider>{children}</ProceduresProvider>
            </QueryClientProvider>
        );
        const { result: procResult } = renderHook(() => useProcedures(), { wrapper: procWrapper });
        await waitFor(() => expect(procResult.current.procedures).toHaveLength(150));
        expect(procResult.current.procedures[149].id).toBe(150);

        const nvrPage1 = Array.from({ length: 50 }, (_, i) => ({ id: i + 1, status: 'requested' }));
        const nvrPage2 = [{ id: 51, status: 'requested' }];
        mockGetReceptionNvr
            .mockResolvedValueOnce({ data: nvrPage1 })
            .mockResolvedValueOnce({ data: nvrPage2 });

        const nvrWrapper = ({ children }) => (
            <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
        );
        const { result: nvrResult } = renderHook(() => useNextVisitRequests({ status: 'requested' }), { wrapper: nvrWrapper });
        await waitFor(() => expect(nvrResult.current.data).toHaveLength(51));
        expect(nvrResult.current.data[50].id).toBe(51);
    });
});
