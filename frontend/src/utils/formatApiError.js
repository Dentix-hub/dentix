/**
 * Safely extracts a human-readable string from an Axios / FastAPI error response.
 * Prevents structured validation details (e.g. FastAPI 422 array of objects or dict details)
 * from being passed directly into React children or toast notifications.
 */
function extractDetailText(detail) {
    if (!detail) return '';
    if (typeof detail === 'string') return detail.trim();
    if (Array.isArray(detail)) {
        const parts = [];
        for (const item of detail) {
            const text = extractDetailText(item);
            if (text && !parts.includes(text)) {
                parts.push(text);
            }
        }
        return parts.join('; ');
    }
    if (typeof detail === 'object') {
        const candidate = detail.msg ?? detail.message ?? detail.detail ?? detail.error;
        if (candidate) {
            return extractDetailText(candidate);
        }
        return '';
    }
    if (typeof detail === 'number' || typeof detail === 'boolean') {
        return String(detail);
    }
    return '';
}

export function formatApiError(error, fallback = 'Request failed') {
    const safeFallback = typeof fallback === 'string' && fallback.trim() ? fallback.trim() : 'Request failed';
    if (!error) return safeFallback;
    if (typeof error === 'string') return error.trim() || safeFallback;

    const isRtl =
        typeof document !== 'undefined' &&
        (document.documentElement?.dir === 'rtl' || document.documentElement?.lang?.startsWith('ar'));

    const errorOperation = error?.financialOperation ?? error?.unresolvedOperation?.operation ?? null;
    const isPaymentCreateError = errorOperation === 'payment.create';

    if (error?.isOfflineWriteBlock === true || error?.code === 'OFFLINE_WRITE_BLOCKED') {
        if (isPaymentCreateError) {
            return isRtl
                ? 'لا يوجد اتصال بالإنترنت — لم تُرسل الدفعة. تم الاحتفاظ بالبيانات ويمكنك إعادة الإرسال يدويًا بعد عودة الاتصال.'
                : 'You are offline — the payment was not sent. Your inputs were preserved so you can submit manually after reconnecting.';
        }
        return isRtl
            ? 'لا يوجد اتصال بالإنترنت — لم يتم إرسال التغييرات ولم يتم فقدان بياناتك. أعد المحاولة بعد عودة الاتصال.'
            : 'You are offline — your change was not sent and no data was lost. Retry once the connection returns.';
    }

    if (error?.isPaymentRetryPayloadMismatch === true || error?.code === 'payment_retry_payload_mismatch') {
        return isRtl
            ? 'لا يمكن تعديل بيانات دفعة نتيجتها غير مؤكدة تحت نفس مفتاح الإرسال — أعد المحاولة بنفس البيانات الأصلية أو راجع سجل الإيصالات أولاً.'
            : 'Cannot change details while retrying an uncertain payment under the same Idempotency-Key — retry with the exact original details or check receipts first.';
    }

    if (isPaymentCreateError && error?.outcomeUncertain === true) {
        return isRtl
            ? 'نتيجة التحصيل غير مؤكدة — قد تكون الدفعة سُجّلت على الخادم. تحقق من السجل أو أعد المحاولة بنفس البيانات دون إنشاء دفعة مكررة.'
            : 'Payment outcome is uncertain — the payment may already have been recorded on the server. Check the receipts or retry with the same details without creating a duplicate.';
    }

    if (error?.isRestoreEpochUnavailable || error?.code === 'restore_epoch_unavailable') {
        return isRtl
            ? 'تعذّر التحقق من نسخة بيانات العيادة من الخادم — يرجى تحديث الصفحة والمحاولة مرة أخرى.'
            : 'Unable to verify the clinic restore epoch from the server — please refresh and try again.';
    }

    if (error?.isFencedOperationError || error?.code === 'operation_fenced_reconciliation_required') {
        return isRtl
            ? 'توجد عملية مالية سابقة موقوفة للمراجعة بعد استعادة بيانات العيادة — يرجى مراجعتها وتأكيد تنفيذ عملية جديدة.'
            : 'A previous financial operation is fenced for reconciliation after a clinic restore — please review and confirm before submitting a new one.';
    }

    if (error?.isRecoveryStorageError || error?.code === 'recovery_storage_unavailable') {
        return isRtl
            ? 'تعذّر حفظ بيانات تتبّع العملية في مساحة التخزين بالمتصفح — تم إيقاف الإرسال قبل تنفيذ أي عملية مالية. يرجى تحرير مساحة التخزين أو تمكينها والمحاولة مرة أخرى.'
            : 'Unable to persist recovery metadata in browser storage — the request was stopped before sending any financial operation. Please free or enable browser storage and try again.';
    }

    if (error?.isOperationRecoveryConflictError || error?.code === 'operation_recovery_conflict') {
        return isRtl
            ? 'يوجد تعارض مع عملية مالية محفوظة مسبقاً — يرجى مراجعة السجلات وعدم إعادة استخدام مفتاح عملية قديمة.'
            : 'This request conflicts with an existing tracked or fenced financial operation — please review the records before retrying.';
    }

    if (error?.response?.status === 409 && error?.response?.data?.detail?.code === 'financial_intent_payload_conflict') {
        return isRtl
            ? 'تعارض في بيانات العملية لنفس مفتاح التكرار — تم حفظ العملية للمراجعة اليدوية دون حذفها.'
            : 'Payload conflict for this Idempotency-Key — the operation was fenced for manual reconciliation without deleting it.';
    }

    if (error?.response?.status === 409 && error?.response?.data?.detail?.code === 'financial_intent_reconciliation_required') {
        return isRtl
            ? 'تعذّرت مطابقة السجل المالي الأصلي لمفتاح التكرار — تم إيقاف العملية للمراجعة اليدوية دون حذف المفتاح أو إعادة التنفيذ.'
            : 'Original financial record for this Idempotency-Key could not be reconciled — the operation was fenced for manual review without deleting the key or re-executing.';
    }

    if (error?.response?.status === 409 && error?.response?.data?.detail?.code === 'payment_period_closed') {
        return isRtl
            ? 'تاريخ الدفعة في فترة مقفولة. اختر تاريخًا في فترة مفتوحة لتسجيل الدفعة.'
            : 'Payment date falls in a closed period. Choose a date in an open period.';
    }

    if (error?.response?.status === 409 && error?.response?.data?.detail?.code === 'restore_epoch_mismatch') {
        return isRtl
            ? 'تمت استعادة بيانات العيادة — تم حفظ العملية السابقة للمراجعة دون إعادة إرسالها تلقائياً. يرجى التحقق قبل تسجيل عملية جديدة.'
            : 'Clinic data was restored — the previous operation was fenced for review without auto-retrying. Please verify before submitting a new operation.';
    }

    const isNetworkOrTimeout =
        !error?.response &&
        (error?.code === 'ERR_NETWORK' ||
            error?.code === 'ECONNABORTED' ||
            (Boolean(error?.isAxiosError) &&
                (error?.message === 'Network Error' || /timeout/i.test(String(error?.message || '')))));
    if (isNetworkOrTimeout) {
        return isRtl
            ? 'تعذر الاتصال بالخادم — يرجى التحقق من الإنترنت أو إعادة المحاولة'
            : 'Unable to reach the server — please check your connection and try again.';
    }

    const responseData = error?.response?.data;
    const candidates = [
        responseData?.detail,
        responseData?.error?.details?.message,
        responseData?.error?.message,
        responseData?.message,
        error?.message,
    ];

    for (const candidate of candidates) {
        const text = extractDetailText(candidate);
        if (text) return text;
    }

    return safeFallback;
}
