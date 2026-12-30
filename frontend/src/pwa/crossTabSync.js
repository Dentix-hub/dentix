import { financeKeys } from '@/features/finance/queryKeys';
import { queryKeys } from '@/lib/queryClient';

export const SYNC_CHANNEL_NAME = 'dentix:v2:sync';
export const SYNC_STORAGE_KEY = 'dentix:v2:sync-event';

const TAB_SENDER_ID = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

export function getInvalidationKeysForScope(scope, patientId = null) {
    if (scope === 'payment' || scope === 'finance') {
        const keys = [
            financeKeys.receivablesRoot(),
            financeKeys.summaryRoot(),
            financeKeys.paymentsRoot(),
            financeKeys.activityRoot(),
            queryKeys.allPayments,
            queryKeys.financialStats,
            queryKeys.dashboardStats,
            queryKeys.todayPayments,
            queryKeys.todayDebtors,
            ['installments-due'],
        ];
        if (patientId !== null && patientId !== undefined) {
            // queryKeys.patient(id) is a prefix of patientPayments(id) and
            // patient account adjustments/summary, so invalidating it refetches
            // patient details, payments, and summary without duplication.
            // Router params are strings, while API payment payloads use integers.
            const ids = new Set([patientId, String(patientId)]);
            if (/^[1-9]\d*$/.test(String(patientId))) ids.add(Number(patientId));
            for (const id of ids) keys.push(queryKeys.patient(id));
            keys.push(['patient-installments', String(patientId)]);
        } else {
            // Void / installment / un-targeted finance events carry no patient ID.
            keys.push(['patient']);
            keys.push(['patient-installments']);
        }
        return keys;
    }
    if (scope === 'patient' && patientId !== null && patientId !== undefined) {
        return [queryKeys.patient(patientId), queryKeys.patients];
    }
    return [queryKeys.dashboardStats, queryKeys.financialStats];
}

export function applyDomainInvalidation(queryClient, event) {
    if (!queryClient || !event || typeof event !== 'object') return;
    const keys = getInvalidationKeysForScope(event.scope, event.patientId ?? null);
    for (const queryKey of keys) {
        queryClient.invalidateQueries({ queryKey }).catch(() => {});
    }
}

export function publishDomainInvalidation(
    { scope, patientId = null, tenantId = null, restoreEpoch = null },
    options = {},
) {
    const win = options.windowObj ?? (typeof window !== 'undefined' ? window : null);
    const senderId = options.senderId ?? TAB_SENDER_ID;
    const payload = {
        type: 'domain_invalidation',
        scope,
        patientId,
        tenantId,
        restoreEpoch,
        senderId,
        ts: Date.now(),
    };

    try {
        const ChannelCtor = options.BroadcastChannelCtor ?? win?.BroadcastChannel ?? (typeof BroadcastChannel !== 'undefined' ? BroadcastChannel : null);
        if (ChannelCtor) {
            const channel = new ChannelCtor(SYNC_CHANNEL_NAME);
            channel.postMessage(payload);
            channel.close?.();
        }
    } catch {
        // Ignore unavailable/restricted BroadcastChannel environments.
    }

    try {
        const storage = options.storage ?? win?.localStorage;
        if (storage) {
            storage.setItem(SYNC_STORAGE_KEY, JSON.stringify(payload));
        }
    } catch {
        // Ignore storage quota/privacy failures.
    }

    return payload;
}

export function subscribeCrossTabSync(queryClient, options = {}) {
    const win = options.windowObj ?? (typeof window !== 'undefined' ? window : null);
    const ownSenderId = options.senderId ?? TAB_SENDER_ID;
    const cleanups = [];

    const handlePayload = (payload) => {
        if (!payload || payload.type !== 'domain_invalidation') return;
        if (payload.senderId === ownSenderId) return;
        applyDomainInvalidation(queryClient, payload);
    };

    try {
        const ChannelCtor = options.BroadcastChannelCtor ?? win?.BroadcastChannel ?? (typeof BroadcastChannel !== 'undefined' ? BroadcastChannel : null);
        if (ChannelCtor) {
            const channel = new ChannelCtor(SYNC_CHANNEL_NAME);
            const onMessage = (ev) => handlePayload(ev?.data);
            channel.onmessage = onMessage;
            cleanups.push(() => {
                channel.onmessage = null;
                channel.close?.();
            });
        }
    } catch {
        // Ignore unavailable BroadcastChannel.
    }

    if (win && typeof win.addEventListener === 'function') {
        const onStorage = (ev) => {
            if (ev?.key !== SYNC_STORAGE_KEY || !ev?.newValue) return;
            try {
                handlePayload(JSON.parse(ev.newValue));
            } catch {
                // Ignore malformed storage entries.
            }
        };
        win.addEventListener('storage', onStorage);
        cleanups.push(() => win.removeEventListener('storage', onStorage));
    }

    return () => {
        for (const fn of cleanups) {
            try {
                fn();
            } catch {
                // Best-effort cleanup.
            }
        }
    };
}

export function refetchAuthoritativeOnFocus(queryClient) {
    if (!queryClient) return Promise.resolve();
    return queryClient.invalidateQueries({ type: 'active' }).catch(() => {});
}
