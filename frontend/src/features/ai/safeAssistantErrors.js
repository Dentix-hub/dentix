// Older assistant endpoints send only a detail string. Display only fixed,
// known messages from that contract. Treat other details as private.
const PUBLIC_DETAILS = new Set([
    'Patient access is no longer available.',
    'Book failed with a slot conflict',
    'تم التحقق من التأكيد؛ المنفذ غير مفعّل بعد.',
    'تعذر حجز الموعد لوجود تعارض مع موعد آخر في نفس التوقيت.',
]);

export function safeVisibleDetail(detail) {
    return PUBLIC_DETAILS.has(detail) ? detail : null;
}

function errorPayload(error) {
    return error?.response?.data ?? error;
}

function errorCode(error) {
    const payload = errorPayload(error);
    return payload?.data?.safe_error_code ?? payload?.data?.outcome_code
        ?? payload?.safe_error_code ?? payload?.outcome_code ?? payload?.error ?? payload?.error_code;
}

function isClinicQuotaError(error) {
    if (errorCode(error) === 'limit_exceeded') return true;
    const status = error?.response?.status;
    const detail = errorPayload(error)?.detail;
    return (status === 403 || status === 429)
        && typeof detail === 'string'
        && /^Daily quota (?:fully consumed|exhausted)\b/i.test(detail);
}

export function isCommercialDenial(error) {
    return errorCode(error) === 'plan_restricted' || isClinicQuotaError(error);
}

export function isProviderCapacityError(error) {
    return errorCode(error) === 'provider_capacity_unavailable'
        || errorPayload(error)?.request_status === 'capacity_blocked';
}

export function visibleAssistantErrorMessage(error, t, fallbackKey = 'ai_chat.chat.connection_error') {
    if (isProviderCapacityError(error)) {
        return t('ai_chat.provider_capacity_unavailable', {
            defaultValue: 'Provider temporarily unavailable. Please try again shortly.',
        });
    }
    if (isClinicQuotaError(error)) {
        return t('ai_chat.quota_exhausted', {
            timezone: 'Africa/Cairo',
            defaultValue: 'Daily quota fully consumed. Resets automatically at midnight.',
        });
    }
    if (errorCode(error) === 'plan_restricted') return t('ai_chat.quota_unavailable');
    const payload = errorPayload(error);
    const status = payload?.data?.state ?? payload?.request_status ?? payload?.state;

    // Prefer a specific message for terminal outcomes when the server supplies
    // a stable code even if the response body contains untrusted prose.
    const detail = safeVisibleDetail(payload?.detail ?? payload?.message);
    if (detail) return detail;
    if (errorCode(error) === 'slot_conflict') return t('ai_chat.slot_conflict');
    if (status === 'pending') return t('ai_chat.request_pending');
    if (payload?.execution_status === 'execution_deferred') {
        return t('ai_chat.action_draft.states.execution_deferred');
    }
    if (['failed', 'uncertain', 'expired', 'cancelled', 'superseded', 'executing', 'execution_deferred'].includes(status)) {
        return t(`ai_chat.action_draft.states.${status}`);
    }
    return t(fallbackKey);
}
