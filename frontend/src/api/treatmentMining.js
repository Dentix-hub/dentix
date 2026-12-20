import { api } from './apiClient';

export const getTreatmentMiningSummary = (params = {}) =>
    api.get('/api/v1/treatment-mining/summary', { params });

export const getTreatmentMiningCandidates = (params = {}) =>
    api.get('/api/v1/treatment-mining/candidates', { params });

export const recordTreatmentMiningOutreach = (data) =>
    api.post('/api/v1/treatment-mining/outreach', data);

export const updateTreatmentMiningOutreach = (outreachId, data) =>
    api.patch(`/api/v1/treatment-mining/outreach/${outreachId}`, data);
