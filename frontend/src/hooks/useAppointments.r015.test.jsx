import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const mockGetAppointments = vi.fn();

vi.mock('@/api/apiClient', () => ({
    api: {
        get: (...args) => mockGetAppointments(...args),
        post: vi.fn(),
        put: vi.fn(),
        delete: vi.fn(),
    },
}));

vi.mock('@/api', async () => {
    const actual = await vi.importActual('@/api/appointments');
    return {
        ...actual,
        getAppointments: (...args) => mockGetAppointments(...args),
        createAppointment: vi.fn(),
        updateAppointmentStatus: vi.fn(),
        updateAppointment: vi.fn(),
        deleteAppointment: vi.fn(),
        getReceptionNextVisitRequests: vi.fn(),
        scheduleNextVisitRequest: vi.fn(),
        cancelNextVisitRequest: vi.fn(),
    };
});

vi.mock('@/hooks/usePatientDetails', () => ({
    useTenantFeatures: () => ({ data: [] }),
}));

import { useAppointments } from '@/hooks/useAppointments';

function makePage(items, pagination) {
    const page = [...items];
    Object.defineProperty(page, '_pagination', {
        value: pagination,
        enumerable: false,
        configurable: true,
    });
    return { data: page };
}

function makeAxiosError(status, message = 'Request failed') {
    const error = new Error(message);
    error.response = { status, data: { detail: message } };
    return error;
}

function createWrapper() {
    const client = new QueryClient({
        defaultOptions: {
            queries: {
                retry: 1,
                retryDelay: 0,
            },
        },
    });
    return function Wrapper({ children }) {
        return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
    };
}

describe('R-015 useAppointments complete cursor pagination', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('exhausts cursor pages, deduplicates ids, and returns the complete range', async () => {
        mockGetAppointments
            .mockResolvedValueOnce(makePage([{ id: 1 }, { id: 2 }], { has_more: true, next_cursor: 'cur-2', limit: 2 }))
            .mockResolvedValueOnce(makePage([{ id: 2 }, { id: 3 }], { has_more: true, next_cursor: 'cur-3', limit: 2 }))
            .mockResolvedValueOnce(makePage([{ id: 4 }], { has_more: false, next_cursor: null, limit: 2 }));

        const { result } = renderHook(() => useAppointments(), { wrapper: createWrapper() });

        await waitFor(() => expect(result.current.isSuccess).toBe(true));
        expect(result.current.data.map((item) => item.id)).toEqual([1, 2, 3, 4]);
        expect(mockGetAppointments).toHaveBeenCalledTimes(3);
        expect(mockGetAppointments.mock.calls[0][0]).toBe('/api/v1/appointments');
        expect(mockGetAppointments.mock.calls[0][1]).toEqual({
            params: { limit: 100, include_overlapping: true },
        });
        expect(mockGetAppointments.mock.calls[1][1].params.cursor).toBe('cur-2');
        expect(mockGetAppointments.mock.calls[2][1].params.cursor).toBe('cur-3');
    });

    it('surfaces an incomplete range error with partial items and does not auto-retry a failed page 2', async () => {
        mockGetAppointments
            .mockResolvedValueOnce(makePage([{ id: 1 }, { id: 2 }], { has_more: true, next_cursor: 'cur-2', limit: 2 }))
            .mockRejectedValueOnce(makeAxiosError(503, 'Transient page-2 error'));

        const { result } = renderHook(() => useAppointments(), { wrapper: createWrapper() });

        await waitFor(() => expect(result.current.isError).toBe(true));
        expect(result.current.error.code).toBe('APPOINTMENTS_RANGE_INCOMPLETE');
        expect(result.current.error.failedPage).toBe(2);
        expect(result.current.error.partialItems).toEqual([{ id: 1 }, { id: 2 }]);
        expect(result.current.error.status).toBe(503);
        expect(result.current.error.response?.status).toBe(503);

        await new Promise((resolve) => setTimeout(resolve, 60));
        expect(mockGetAppointments).toHaveBeenCalledTimes(2);
    });

    it('preserves authorization status on a page-1 failure for dashboard auth handling', async () => {
        mockGetAppointments.mockRejectedValue(makeAxiosError(403, 'Forbidden'));

        const { result } = renderHook(() => useAppointments(), { wrapper: createWrapper() });

        await waitFor(() => expect(result.current.isError).toBe(true), { timeout: 3000 });
        expect(result.current.error.code).toBe('APPOINTMENTS_RANGE_INCOMPLETE');
        expect(result.current.error.failedPage).toBe(1);
        expect(result.current.error.partialItems).toEqual([]);
        expect(result.current.error.status).toBe(403);
        expect(result.current.error.response?.status).toBe(403);
    });
});
