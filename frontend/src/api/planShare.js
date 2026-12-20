import { api } from './apiClient';

export const createPlanShareLink = (planId, payload) =>
    api.post(`/api/v1/plan-share/plans/${planId}`, payload).then((res) => res.data);

export const getPlanShareLinks = (planId) =>
    api.get(`/api/v1/plan-share/plans/${planId}`).then((res) => res.data);

export const revokePlanShareLink = (linkId) =>
    api.post(`/api/v1/plan-share/${linkId}/revoke`).then((res) => res.data);

export const getPublicSharedPlan = (token, phoneLast4 = '') =>
    api
        .get(`/api/v1/public/plan-share/${encodeURIComponent(token)}`, {
            headers: phoneLast4 ? { 'X-Share-Phone-Last4': phoneLast4 } : undefined,
        })
        .then((res) => res.data);

export const approvePublicSharedPlan = (token, phoneLast4 = '') =>
    api
        .post(`/api/v1/public/plan-share/${encodeURIComponent(token)}/approve`, {
            phone_last4: phoneLast4 || null,
        })
        .then((res) => res.data);
