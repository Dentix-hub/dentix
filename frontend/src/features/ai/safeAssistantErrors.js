export const AI_PAYMENT_CONFIRM_OPERATION = 'ai_action.create_payment';
export const AI_FINANCIAL_OP_OPTIONS = Symbol.for('dentix.aiFinancialOpOptions');

export function attachAiFinancialOpOptions(payload, options) {
    if (!payload || typeof payload !== 'object' || !options || typeof options !== 'object') {
        return payload;
    }
    Object.defineProperty(payload, AI_FINANCIAL_OP_OPTIONS, {
        value: options,
        enumerable: false,
        configurable: true,
        writable: true,
    });
    return payload;
}

export function buildAiPaymentOperationId({
    actionId,
    draftId = null,
    version = 1,
    payloadDigest = null,
} = {}) {
    const cleanAction = encodeURIComponent(String(actionId || '').trim());
    const cleanDraft = draftId ? encodeURIComponent(String(draftId).trim()) : 'draft';
    const cleanVersion = Number.isInteger(Number(version)) && Number(version) >= 1 ? Number(version) : 1;
    const rawDigest = typeof payloadDigest === 'string' ? payloadDigest.replace(/[^A-Za-z0-9]/g, '').slice(0, 16) : '';
    const cleanDigest = rawDigest || 'nodigest';
    return `${AI_PAYMENT_CONFIRM_OPERATION}:${cleanAction}:${cleanDraft}:v${cleanVersion}:${cleanDigest}`;
}

export function parseAiPaymentOperationId(operationId) {
    if (typeof operationId !== 'string' || !operationId.startsWith(`${AI_PAYMENT_CONFIRM_OPERATION}:`)) {
        return null;
    }
    const rest = operationId.slice(AI_PAYMENT_CONFIRM_OPERATION.length + 1);
    const parts = rest.split(':');
    if (parts.length < 4) return null;
    const [rawAction, rawDraft, rawVer, rawDigest] = parts;
    if (!rawAction || !rawVer || !rawVer.startsWith('v')) return null;
    const version = Number(rawVer.slice(1));
    if (!Number.isInteger(version) || version < 1) return null;
    try {
        return {
            actionId: decodeURIComponent(rawAction),
            draftId: rawDraft && rawDraft !== 'draft' ? decodeURIComponent(rawDraft) : null,
            version,
            payloadDigestPrefix: rawDigest && rawDigest !== 'nodigest' ? rawDigest : null,
        };
    } catch {
        return null;
    }
}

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
        ?? payload?.detail?.code ?? payload?.safe_error_code ?? payload?.outcome_code
        ?? payload?.error ?? payload?.error_code ?? error?.code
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
    restore_epoch_mismatch: [
        'ai_chat.errors.restore_epoch_mismatch',
        'تمت استعادة بيانات العيادة بعد إعداد هذه المسودة. تم إيقاف التأكيد دون إعادة إرسال تلقائي. يرجى المراجعة قبل إنشاء دفعة جديدة. / Clinic data was restored after this draft was prepared. Confirmation was stopped without auto-retry.',
    ],
    restore_epoch_unavailable: [
        'ai_chat.errors.restore_epoch_unavailable',
        'تعذر التحقق من نسخة استعادة العيادة من الخادم. تم إيقاف العملية دون إرسال. / Unable to verify the clinic restore epoch from the server. Operation aborted before sending.',
    ],
    restore_epoch_unknown: [
        'ai_chat.errors.restore_epoch_unknown',
        'تعذر التحقق من نسخة استعادة السجل السابق لهذه الدفعة. يرجى المراجعة اليدوية قبل إعادة المحاولة. / The stored confirmation record has no verified restore epoch. Please reconcile manually before retrying.',
    ],
    operation_fenced_reconciliation_required: [
        'ai_chat.errors.operation_fenced',
        'توجد محاولة دفع سابقة موقوفة للمراجعة بعد استعادة بيانات العيادة. / A previous payment attempt is fenced for manual review after a clinic restore.',
    ],
    recovery_storage_unavailable: [
        'ai_chat.errors.recovery_storage_unavailable',
        'تعذر الوصول إلى مساحة الاسترداد الآمنة في المتصفح. تم إيقاف العملية قبل الإرسال. / Browser recovery storage is unavailable. Operation aborted before sending.',
    ],
    operation_recovery_conflict: [
        'ai_chat.errors.operation_recovery_conflict',
        'تعارضت عملية الدفع مع سجل استرداد موجود. يرجى المراجعة اليدوية. / Payment confirmation conflicts with an existing recovery record.',
    ],
    client_upgrade_required: [
        'ai_chat.errors.client_upgrade_required',
        'يتطلب تأكيد الدفعة تحديث التطبيق وإرسال رقم نسخة الاستعادة ومفتاح المنع المكرر. / Payment confirmation requires an updated client with restore epoch and idempotency headers.',
    ],
    financial_intent_reconciliation_required: [
        'ai_chat.errors.reconciliation_required',
        'يتطلب سجل هذه الدفعة مراجعة يدوية قبل إعادة المحاولة. / This payment record requires manual reconciliation before retrying.',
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
    const assistantErrorEntry = ASSISTANT_ERROR_MAP[code === 'provider_http_error' ? 'provider_denied' : code];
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
    if (error?.response?.status === 426) {
        return t('ai_chat.errors.client_upgrade_required', {
            defaultValue: 'Payment confirmation requires an updated client with restore epoch and idempotency headers.',
        });
    }
    if (error?.response?.status === 503) {
        return t('ai_chat.errors.service_unavailable', {
            defaultValue: 'خدمة الذكاء الاصطناعي غير متاحة مؤقتاً. حاول مرة أخرى بعد قليل. / AI service is temporarily unavailable. Please try again shortly.',
        });
    }
    return t(fallbackKey);
}
