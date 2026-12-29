import { api } from './apiClient';

export const getAppointments = (params) =>
    params && Object.keys(params).length > 0
        ? api.get('/api/v1/appointments', { params })
        : api.get('/api/v1/appointments');
export const getAppointmentById = (id) => api.get(`/api/v1/appointments/${id}`);
export const getAppointmentsSummary = (params) =>
    params && Object.keys(params).length > 0
        ? api.get('/api/v1/appointments/summary', { params })
        : api.get('/api/v1/appointments/summary');

const DEFAULT_MAX_PAGES = 10000;

function incompleteRangeError({ page, partialItems, reason, detail, cause }) {
    const err = new Error('APPOINTMENTS_RANGE_INCOMPLETE');
    err.code = 'APPOINTMENTS_RANGE_INCOMPLETE';
    err.failedPage = page;
    err.partialItems = partialItems;
    err.reason = reason;
    if (detail) err.detail = detail;
    if (cause) {
        err.cause = cause;
        // Preserve HTTP/network error semantics for callers that distinguish
        // authorization failures from transient refresh failures.
        if (cause?.response) err.response = cause.response;
        const causeStatus = cause?.response?.status ?? cause?.status;
        if (typeof causeStatus === 'number') err.status = causeStatus;
    }
    return err;
}

/**
 * Exhaustively load all appointments in a visible [startDate, endDate] range
 * using composite keyset cursors. Throws a structured error with partialItems
 * if pagination fails or cannot prove completion so the UI can show an
 * incomplete-range banner instead of silently truncating results.
 */
export async function fetchAppointmentsRangeAll({
    startDate,
    endDate,
    includeOverlapping = true,
    limit = 100,
    maxPages = DEFAULT_MAX_PAGES,
} = {}) {
    const collected = [];
    const seenIds = new Set();
    const seenCursors = new Set();
    const pageBudget = Number.isFinite(maxPages) ? Math.max(0, Math.floor(maxPages)) : Infinity;
    let cursor = null;
    let page = 0;

    while (page < pageBudget) {
        page += 1;
        const params = { limit };
        if (startDate) params.start_date = startDate;
        if (endDate) params.end_date = endDate;
        if (includeOverlapping) params.include_overlapping = true;
        if (cursor) params.cursor = cursor;

        let res;
        try {
            res = await getAppointments(params);
        } catch (cause) {
            throw incompleteRangeError({
                page,
                partialItems: collected,
                reason: 'http_error',
                cause,
            });
        }

        const pageItems = Array.isArray(res?.data) ? res.data : [];
        let addedOnPage = 0;
        for (const item of pageItems) {
            if (item?.id !== undefined && seenIds.has(item.id)) continue;
            if (item?.id !== undefined) seenIds.add(item.id);
            collected.push(item);
            addedOnPage += 1;
        }

        const meta = res?.data?._pagination || res?.pagination || null;
        if (!meta?.has_more) {
            break;
        }

        const nextCursor = meta.next_cursor;
        if (typeof nextCursor !== 'string' || nextCursor.trim() === '') {
            throw incompleteRangeError({
                page,
                partialItems: collected,
                reason: 'invalid_cursor',
                detail: 'has_more was true without a non-empty string next_cursor',
            });
        }
        if (nextCursor === cursor || seenCursors.has(nextCursor)) {
            throw incompleteRangeError({
                page,
                partialItems: collected,
                reason: 'repeated_cursor',
                detail: 'Pagination cursor repeated before completion',
            });
        }
        if (pageItems.length === 0 || addedOnPage === 0) {
            throw incompleteRangeError({
                page,
                partialItems: collected,
                reason: 'stalled_page',
                detail: 'Page reported has_more without contributing any new items',
            });
        }
        if (page >= pageBudget) {
            throw incompleteRangeError({
                page,
                partialItems: collected,
                reason: 'max_pages_exceeded',
                detail: `Reached maxPages=${maxPages} before pagination completed`,
            });
        }
        seenCursors.add(nextCursor);
        cursor = nextCursor;
    }

    return collected;
}

export const createAppointment = (data) => api.post('/api/v1/appointments', data);
export const updateAppointmentStatus = (id, status) => api.put(`/api/v1/appointments/${id}/status?status=${status}`);
export const updateAppointment = (id, data) => api.put(`/api/v1/appointments/${id}`, data);
export const deleteAppointment = (id) => api.delete(`/api/v1/appointments/${id}`);

export const getReceptionNextVisitRequests = (params) => api.get('/api/v1/next-visit-requests', { params });
export const getFollowUpDashboard = (params) => api.get('/api/v1/next-visit-requests/dashboard', { params });
export const scheduleNextVisitRequest = (requestId, data) => api.post(`/api/v1/next-visit-requests/${requestId}/schedule`, data);
export const cancelNextVisitRequest = (requestId, data) => api.post(`/api/v1/next-visit-requests/${requestId}/cancel`, data);
