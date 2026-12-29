import { describe, it, expect, vi, beforeEach } from 'vitest';

const { mockGetAppointments } = vi.hoisted(() => ({
    mockGetAppointments: vi.fn(),
}));

vi.mock('@/api/apiClient', () => ({
    api: {
        get: (...args) => mockGetAppointments(...args),
        post: vi.fn(),
        put: vi.fn(),
        delete: vi.fn(),
    },
}));

import { fetchAppointmentsRangeAll } from '@/api/appointments';

function makePage(items, pagination) {
    const page = [...items];
    if (pagination !== undefined) {
        Object.defineProperty(page, '_pagination', {
            value: pagination,
            enumerable: false,
            configurable: true,
        });
    }
    return { data: page };
}

function makeAxiosError(status, message = 'Request failed') {
    const error = new Error(message);
    error.response = { status, data: { detail: message } };
    return error;
}

async function captureError(promise) {
    try {
        await promise;
    } catch (err) {
        return err;
    }
    throw new Error('Expected promise to reject');
}

describe('R-015 follow-up appointment cursor pagination', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('loads all 5001 distinct appointments with valid cursors at the default bound', async () => {
        const total = 5001;
        const limit = 100;

        mockGetAppointments.mockImplementation(async (_url, { params }) => {
            const pageNumber = params.cursor
                ? Number(String(params.cursor).replace('cur-', ''))
                : 1;
            const start = (pageNumber - 1) * limit;
            const count = Math.max(0, Math.min(limit, total - start));
            const items = Array.from({ length: count }, (_, i) => ({ id: start + i + 1 }));
            const hasMore = start + count < total;
            return makePage(items, {
                has_more: hasMore,
                next_cursor: hasMore ? `cur-${pageNumber + 1}` : null,
                limit,
            });
        });

        const result = await fetchAppointmentsRangeAll({ limit });

        expect(result).toHaveLength(total);
        expect(result[0].id).toBe(1);
        expect(result[total - 1].id).toBe(total);
        expect(mockGetAppointments).toHaveBeenCalledTimes(51);
        expect(mockGetAppointments.mock.calls[0][1]).toEqual({
            params: { limit, include_overlapping: true },
        });
        expect(mockGetAppointments.mock.calls[50][1].params.cursor).toBe('cur-51');
    });

    it('throws a structured incomplete error with partialItems when an explicit maxPages bound is reached', async () => {
        mockGetAppointments.mockImplementation(async (_url, { params }) => {
            const pageNumber = params.cursor
                ? Number(String(params.cursor).replace('cur-', ''))
                : 1;
            const start = (pageNumber - 1) * 2;
            const items = [
                { id: start + 1 },
                { id: start + 2 },
            ];
            return makePage(items, {
                has_more: true,
                next_cursor: `cur-${pageNumber + 1}`,
                limit: 2,
            });
        });

        const err = await captureError(
            fetchAppointmentsRangeAll({ limit: 2, maxPages: 2 }),
        );

        expect(err.code).toBe('APPOINTMENTS_RANGE_INCOMPLETE');
        expect(err.failedPage).toBe(2);
        expect(err.reason).toBe('max_pages_exceeded');
        expect(err.partialItems.map((item) => item.id)).toEqual([1, 2, 3, 4]);
        expect(mockGetAppointments).toHaveBeenCalledTimes(2);
    });

    it.each([
        ['missing', undefined],
        ['null', null],
        ['empty', ''],
        ['blank', '   '],
        ['non-string', 42],
    ])('rejects a %s next_cursor when has_more is true', async (_label, nextCursor) => {
        mockGetAppointments.mockResolvedValue(
            makePage([{ id: 1 }, { id: 2 }], {
                has_more: true,
                next_cursor: nextCursor,
                limit: 2,
            }),
        );

        const err = await captureError(fetchAppointmentsRangeAll({ limit: 2 }));

        expect(err.code).toBe('APPOINTMENTS_RANGE_INCOMPLETE');
        expect(err.failedPage).toBe(1);
        expect(err.reason).toBe('invalid_cursor');
        expect(err.partialItems).toEqual([{ id: 1 }, { id: 2 }]);
        expect(mockGetAppointments).toHaveBeenCalledTimes(1);
    });

    it('rejects a repeated cursor without looping', async () => {
        mockGetAppointments.mockImplementation(async (_url, { params }) => {
            if (!params.cursor) {
                return makePage([{ id: 1 }, { id: 2 }], {
                    has_more: true,
                    next_cursor: 'cur-1',
                    limit: 2,
                });
            }
            return makePage([{ id: 3 }, { id: 4 }], {
                has_more: true,
                next_cursor: 'cur-1',
                limit: 2,
            });
        });

        const err = await captureError(fetchAppointmentsRangeAll({ limit: 2 }));

        expect(err.code).toBe('APPOINTMENTS_RANGE_INCOMPLETE');
        expect(err.failedPage).toBe(2);
        expect(err.reason).toBe('repeated_cursor');
        expect(err.partialItems.map((item) => item.id)).toEqual([1, 2, 3, 4]);
        expect(mockGetAppointments).toHaveBeenCalledTimes(2);
    });

    it('rejects an empty stalled page when has_more is true', async () => {
        mockGetAppointments.mockResolvedValueOnce(
            makePage([], { has_more: true, next_cursor: 'cur-2', limit: 100 }),
        );

        const err = await captureError(fetchAppointmentsRangeAll({ limit: 100 }));

        expect(err.code).toBe('APPOINTMENTS_RANGE_INCOMPLETE');
        expect(err.failedPage).toBe(1);
        expect(err.reason).toBe('stalled_page');
        expect(err.partialItems).toEqual([]);
        expect(mockGetAppointments).toHaveBeenCalledTimes(1);
    });

    it('rejects a duplicate-only stalled page when has_more is true', async () => {
        mockGetAppointments.mockImplementation(async (_url, { params }) => {
            if (!params.cursor) {
                return makePage([{ id: 1 }, { id: 2 }], {
                    has_more: true,
                    next_cursor: 'cur-2',
                    limit: 2,
                });
            }
            return makePage([{ id: 1 }, { id: 2 }], {
                has_more: true,
                next_cursor: 'cur-3',
                limit: 2,
            });
        });

        const err = await captureError(fetchAppointmentsRangeAll({ limit: 2 }));

        expect(err.code).toBe('APPOINTMENTS_RANGE_INCOMPLETE');
        expect(err.failedPage).toBe(2);
        expect(err.reason).toBe('stalled_page');
        expect(err.partialItems).toEqual([{ id: 1 }, { id: 2 }]);
        expect(mockGetAppointments).toHaveBeenCalledTimes(2);
    });

    it('keeps legacy array responses without pagination as a successful single load', async () => {
        mockGetAppointments.mockResolvedValueOnce({
            data: [{ id: 10 }, { id: 11 }],
        });

        const result = await fetchAppointmentsRangeAll({ limit: 100 });

        expect(result).toEqual([{ id: 10 }, { id: 11 }]);
        expect(mockGetAppointments).toHaveBeenCalledTimes(1);
    });

    it('preserves structured HTTP failure semantics and partialItems on a later page', async () => {
        mockGetAppointments
            .mockResolvedValueOnce(
                makePage([{ id: 1 }, { id: 2 }], {
                    has_more: true,
                    next_cursor: 'cur-2',
                    limit: 2,
                }),
            )
            .mockRejectedValueOnce(makeAxiosError(503, 'Transient page-2 error'));

        const err = await captureError(fetchAppointmentsRangeAll({ limit: 2 }));

        expect(err.code).toBe('APPOINTMENTS_RANGE_INCOMPLETE');
        expect(err.failedPage).toBe(2);
        expect(err.partialItems).toEqual([{ id: 1 }, { id: 2 }]);
        expect(err.status).toBe(503);
        expect(err.response?.status).toBe(503);
        expect(err.cause).toBeInstanceOf(Error);
        expect(mockGetAppointments).toHaveBeenCalledTimes(2);
    });
});
