import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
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
        queryClient = new QueryClient({
            defaultOptions: { queries: { retry: false } },
        });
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
