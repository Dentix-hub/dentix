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

function headerErrorCode(error) {
    const headers = error?.response?.headers;
    if (!headers) return undefined;
    if (typeof headers.get === 'function') {
        return headers.get('X-Dentix-Error-Code') ?? headers.get('x-dentix-error-code') ?? undefined;
    }
    return headers['x-dentix-error-code'] ?? headers['X-Dentix-Error-Code'];
}

function errorCode(error) {
    const payload = errorPayload(error);
    return payload?.data?.safe_error_code ?? payload?.data?.outcome_code
        ?? payload?.safe_error_code ?? payload?.outcome_code ?? payload?.error ?? payload?.error_code
        ?? headerErrorCode(error);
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

const ROLLOUT_ERROR_MAP = {
    ai_emergency_disabled: [
        'ai_chat.rollout.globally_disabled',
        'المساعد الذكي معطل مؤقتاً من إدارة المنصة. / AI Assistant is temporarily disabled for maintenance.',
    ],
    emergency_restriction_active: [
        'ai_chat.rollout.globally_disabled',
        'المساعد الذكي معطل مؤقتاً من إدارة المنصة. / AI Assistant is temporarily disabled for maintenance.',
    ],
    ai_disabled: [
        'ai_chat.rollout.globally_disabled',
        'المساعد الذكي معطل مؤقتاً من إدارة المنصة. / AI Assistant is temporarily disabled for maintenance.',
    ],
    read_only_mode: [
        'ai_chat.rollout.read_only',
        'المساعد في وضع القراءة فقط حالياً. / AI Assistant is currently in read-only mode.',
    ],
    assistant_writers_disabled: [
        'ai_chat.rollout.writers_paused',
        'تنفيذ الإجراءات عبر المساعد متوقف مؤقتاً؛ يمكنك استخدام المسارات اليدوية. / Assistant write actions are paused; please use manual workflows.',
    ],
    assistant_rollout_disabled: [
        'ai_chat.rollout.rollout_disabled',
        'المساعد الذكي غير مفعّل لهذه العيادة في مرحلة الإطلاق الحالية. / AI Assistant is not enabled for this clinic in the current rollout.',
    ],
    rollout_restricted: [
        'ai_chat.rollout.clinical_rollout_disabled',
        'هذه الميزة غير مفعلة في مرحلة الإطلاق الحالية للعيادة. / This capability is not enabled for the clinic in the current rollout.',
    ],
    rollout_check_failed: [
        'ai_chat.rollout.check_failed',
        'تعذر التحقق من حالة إتاحة المساعد الذكي. / Unable to verify AI Assistant rollout availability.',
    ],
};

export function isRolloutControlError(error) {
    return Object.prototype.hasOwnProperty.call(ROLLOUT_ERROR_MAP, errorCode(error));
}

const ASSISTANT_ERROR_MAP = {
    ai_egress_denied: [
        'ai_chat.errors.ai_egress_denied',
        'تم رفض إرسال البيانات للذكاء الاصطناعي لحماية الخصوصية. / AI request was blocked by the privacy egress policy.',
    ],
    provider_denied: [
        'ai_chat.errors.provider_denied',
        'رفض مزود الذكاء الاصطناعي الطلب. / The AI provider denied this request.',
    ],
    ASSISTANT_RESTORE_GATE_CLOSED: [
        'ai_chat.errors.restore_gate_closed',
        'استعادة جلسة المساعد متوقفة مؤقتاً. ابدأ محادثة جديدة. / Assistant session restore is temporarily unavailable. Please start a new chat.',
    ],
};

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
    const code = errorCode(error);
    if (code === 'plan_restricted') return t('ai_chat.quota_unavailable');
    const rolloutEntry = ROLLOUT_ERROR_MAP[code];
    if (rolloutEntry) {
        return t(rolloutEntry[0], { defaultValue: rolloutEntry[1] });
    }
    const assistantErrorEntry = ASSISTANT_ERROR_MAP[code];
    if (assistantErrorEntry) {
        return t(assistantErrorEntry[0], { defaultValue: assistantErrorEntry[1] });
    }
    const payload = errorPayload(error);
    const status = payload?.data?.state ?? payload?.request_status ?? payload?.state;
    if (status === 'denied' || payload?.data?.request_status === 'denied') {
        return t('ai_chat.errors.request_denied', {
            defaultValue: 'تم رفض الطلب. / This request was denied.',
        });
    }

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
    if (error?.response?.status === 503) {
        return t('ai_chat.errors.service_unavailable', {
            defaultValue: 'خدمة الذكاء الاصطناعي غير متاحة مؤقتاً. حاول مرة أخرى بعد قليل. / AI service is temporarily unavailable. Please try again shortly.',
        });
    }
    return t(fallbackKey);
}
