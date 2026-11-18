import { api } from './apiClient';

export const sendAIQuery = (text, options = {}) => {
    const { context = null, last_patient_name = null, scribe_mode = false } = options;
    return api.post('/api/v1/ai/query', {
        text,
        context,
        last_patient_name,
        scribe_mode
    }, { skipUnwrap: true });
};
export const getAITools = () => api.get('/api/v1/ai/tools');

export const getActionDraft = (actionId) =>
    api.get(`/api/v1/ai/actions/${encodeURIComponent(actionId)}`);

export const patchActionDraft = (actionId, payload) =>
    api.patch(`/api/v1/ai/actions/${encodeURIComponent(actionId)}`, payload);

export const confirmActionDraft = (actionId, payload) =>
    api.post(`/api/v1/ai/actions/${encodeURIComponent(actionId)}/confirm`, payload);

export const cancelActionDraft = (actionId, payload = {}) =>
    api.post(`/api/v1/ai/actions/${encodeURIComponent(actionId)}/cancel`, payload);
