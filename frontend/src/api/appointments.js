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

/**
 * Exhaustively load all appointments in a visible [startDate, endDate] range
 * using composite keyset cursors. Throws a structured error with partialItems
 * if a subsequent page fails so the UI can show an incomplete-range banner.
 */
export async function fetchAppointmentsRangeAll({
    startDate,
    endDate,
    includeOverlapping = true,
    limit = 100,
    maxPages = 50,
} = {}) {
    const collected = [];
    const seenIds = new Set();
    let cursor = null;
    let page = 0;

    while (page < maxPages) {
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
            const err = new Error('APPOINTMENTS_RANGE_INCOMPLETE');
            err.code = 'APPOINTMENTS_RANGE_INCOMPLETE';
            err.failedPage = page;
            err.partialItems = collected;
            err.cause = cause;
            throw err;
        }

        const pageItems = Array.isArray(res?.data) ? res.data : [];
        for (const item of pageItems) {
            if (item?.id !== undefined && seenIds.has(item.id)) continue;
            if (item?.id !== undefined) seenIds.add(item.id);
            collected.push(item);
        }

        const meta = res?.data?._pagination || res?.pagination || null;
        if (!meta?.has_more || !meta?.next_cursor) {
            break;
        }
        cursor = meta.next_cursor;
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
