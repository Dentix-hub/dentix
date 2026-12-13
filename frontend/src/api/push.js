import { api } from './apiClient';

/**
 * Push subscription API (plan §12.3).
 * Identity fields are derived server-side from the authenticated session.
 */

export function registerPushSubscription(payload) {
    return api.post('/api/v1/push/subscriptions', payload);
}

export function listMyPushSubscriptions() {
    return api.get('/api/v1/push/subscriptions/me');
}

export function refreshPushSubscription(payload) {
    return api.post('/api/v1/push/subscriptions/refresh', payload);
}

export function revokePushSubscription(subscriptionId) {
    return api.delete(`/api/v1/push/subscriptions/${subscriptionId}`);
}

export function revokeAllPushSubscriptions() {
    return api.delete('/api/v1/push/subscriptions');
}
