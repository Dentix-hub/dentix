import { api } from './apiClient';
import { executeFinancialOperation, extractFinancialOpOptions } from './billing';
import {
    AI_FINANCIAL_OP_OPTIONS,
    AI_PAYMENT_CONFIRM_OPERATION,
    buildAiPaymentOperationId,
    parseAiPaymentOperationId,
} from '../features/ai/safeAssistantErrors';

export {
    AI_PAYMENT_CONFIRM_OPERATION,
    buildAiPaymentOperationId,
    parseAiPaymentOperationId,
};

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

export const confirmActionDraft = (actionId, payload, options = {}) => {
    const aiAttached = payload && typeof payload === 'object' ? payload[AI_FINANCIAL_OP_OPTIONS] : undefined;
    const baseOptions = extractFinancialOpOptions(payload, options);
    const opOptions = aiAttached ? { ...aiAttached, ...baseOptions } : baseOptions;
    const isFinancial = opOptions.toolName === 'create_payment' || opOptions.financial === true;
    if (!isFinancial) {
        return api.post(`/api/v1/ai/actions/${encodeURIComponent(actionId)}/confirm`, payload);
    }

    const operationId = opOptions.operationId || buildAiPaymentOperationId({
        actionId,
        draftId: opOptions.draftId ?? null,
        version: payload?.version ?? 1,
        payloadDigest: opOptions.payloadDigest ?? null,
    });
    const targetId = opOptions.targetId ?? opOptions.patientId ?? actionId;

    return executeFinancialOperation({
        operation: AI_PAYMENT_CONFIRM_OPERATION,
        targetId,
        operationId,
        idempotencyKey: opOptions.idempotencyKey ?? null,
        restoreEpoch: opOptions.restoreEpoch,
        confirmNewAfterFenced: Boolean(opOptions.confirmNewAfterFenced),
        requestFn: (headers, ref) => api.post(
            `/api/v1/ai/actions/${encodeURIComponent(actionId)}/confirm`,
            {
                ...payload,
                idempotency_key: ref.idempotencyKey,
            },
            { headers },
        ),
    });
};

export const cancelActionDraft = (actionId, payload = {}) =>
    api.post(`/api/v1/ai/actions/${encodeURIComponent(actionId)}/cancel`, payload);

// T030 — owner-scoped conversation endpoints (T015/T020). These use the
// standard response envelope, which apiClient unwraps to `response.data`.
export const listConversations = ({ kind, patientId, limit = 50, offset = 0 } = {}) => {
    const params = { limit, offset };
    if (kind) params.kind = kind;
    if (patientId != null) params.patient_id = patientId;
    return api.get('/api/v1/ai/conversations', { params });
};

export const createConversation = (payload, config) =>
    api.post('/api/v1/ai/conversations', payload, config);

export const getConversation = (conversationId) =>
    api.get(`/api/v1/ai/conversations/${encodeURIComponent(conversationId)}`);

export const sendConversationMessage = (conversationId, payload, config) =>
    api.post(`/api/v1/ai/conversations/${encodeURIComponent(conversationId)}/send`, payload, config);

export const deleteConversation = (conversationId) =>
    api.delete(`/api/v1/ai/conversations/${encodeURIComponent(conversationId)}`);
