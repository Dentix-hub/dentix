import logger from '@/utils/logger';

/**
 * T032 — truthful read formatting.
 *
 * Money is never formatted with `toFixed` on a string or a missing value.  A
 * backend `display` envelope is preferred; it carries an explicit state so a
 * legitimate zero, an exact decimal string, a missing value, an unavailable
 * source, a permission-redacted field and an ambiguous identity stay distinct.
 * Provenance is emitted both as plain text (so restored history, which keeps
 * only message content, stays truthful) and as a structured object for the
 * scoped panel to render.
 */
const READ_LABELS = {
    ar: {
        source: 'المصدر',
        policy: 'السياسة',
        period: 'الفترة',
        retrievedAt: 'وقت الجلب',
        refs: 'مراجع',
        missing: 'مفقود',
        unavailable: 'غير متاح',
        redacted: 'محجوب بصلاحية',
        unknown: 'غير معروف',
        ambiguous: 'يحتاج تحديد',
        zero: 'صفر',
        currency: 'جنيه',
        outstanding: 'إجمالي المستحق',
        debtors: 'المرضى المدينون',
        needsSelection: 'لم يتم تحديد مريض واحد؛ لا يوجد ملخص مؤكد.',
        notReport: 'تحليل أولي من الإملاء؛ ليس تقريراً سريرياً معتمداً.',
    },
    en: {
        source: 'Source',
        policy: 'Policy',
        period: 'Period',
        retrievedAt: 'Retrieved at',
        refs: 'Refs',
        missing: 'Missing',
        unavailable: 'Unavailable',
        redacted: 'Permission-redacted',
        unknown: 'Unknown',
        ambiguous: 'Needs selection',
        zero: 'zero',
        currency: 'EGP',
        outstanding: 'Total outstanding',
        debtors: 'Patients with a balance',
        needsSelection: 'No single patient selected; there is no confirmed summary.',
        notReport: 'Draft dictation analysis only; not a verified clinical report.',
    },
};

const normalizeLocale = (locale) => (String(locale).toLowerCase().startsWith('en') ? 'en' : 'ar');

const labelsFor = (locale) => READ_LABELS[normalizeLocale(locale)];

/** Exact decimal string without float parsing.  Returns null when not numeric. */
export const toExactDecimalString = (value) => {
    if (value === null || value === undefined || typeof value === 'boolean') return null;
    if (typeof value === 'number') {
        if (!Number.isFinite(value)) return null;
        value = String(value);
    }
    if (typeof value !== 'string') return null;
    const trimmed = value.trim();
    if (!/^[+-]?\d+(?:\.\d+)?$/.test(trimmed)) return null;
    const negative = trimmed.startsWith('-');
    const digits = trimmed.replace(/^[+-]/, '');
    const [whole, fraction = ''] = digits.split('.');
    const padded = fraction.length === 0 ? `${whole}.00` : fraction.length === 1 ? `${whole}.${fraction}0` : `${whole}.${fraction}`;
    return `${negative ? '-' : ''}${padded}`;
};

/** Format a backend display envelope (or a raw legacy value) truthfully. */
export const formatReadValue = (envelope, locale = 'ar', withCurrency = true) => {
    const labels = labelsFor(locale);
    let state = 'ok';
    let value = envelope;
    if (envelope && typeof envelope === 'object' && typeof envelope.state === 'string') {
        state = envelope.state;
        value = envelope.value;
    } else if (envelope === null || envelope === undefined || envelope === '') {
        state = 'missing';
        value = null;
    }
    const exact = toExactDecimalString(value);
    if (state === 'redacted' || state === 'permission_redacted') return labels.redacted;
    if (state === 'unavailable') return labels.unavailable;
    if (state === 'unknown') return labels.unknown;
    if (state === 'ambiguous') return labels.ambiguous;
    if (state === 'missing' || (value === null && exact === null)) return labels.missing;
    if (exact === null) return labels.unknown;
    const suffix = withCurrency ? ` ${labels.currency}` : '';
    const zeroMarker = state === 'zero' || Number(exact) === 0 ? ` (${labels.zero})` : '';
    return `${exact}${zeroMarker}${suffix}`;
};

/** Human-readable value for non-money fields, keeping missing/redacted distinct. */
const formatTextValue = (envelope, locale = 'ar') => {
    const labels = labelsFor(locale);
    if (envelope && typeof envelope === 'object' && typeof envelope.state === 'string') {
        if (envelope.state === 'redacted' || envelope.state === 'permission_redacted') return labels.redacted;
        if (envelope.state === 'missing' || envelope.value === null) return labels.missing;
        if (envelope.state === 'unknown') return labels.unknown;
        return String(envelope.value ?? labels.missing);
    }
    return envelope === null || envelope === undefined || envelope === '' ? labels.missing : String(envelope);
};

/** Build a typed provenance object from the server-owned data payload. */
const extractProvenance = (data, freshness) => {
    const prov = data && typeof data.provenance === 'object' ? data.provenance : null;
    if (prov) return prov;
    if (freshness && typeof freshness === 'object') {
        return {
            source: freshness.source_service || freshness.source,
            definition_version: freshness.definition_version,
            policy: freshness.policy,
            period: freshness.source_period || (freshness.period ? { period: freshness.period } : null),
            retrieved_at: freshness.fetched_at,
            status: freshness.status,
            source_refs: freshness.source_refs || [],
            unavailable: freshness.unavailable,
        };
    }
    return null;
};

const provenanceToStructured = (prov) => {
    if (!prov) return null;
    return {
        source: prov.source || null,
        definitionVersion: prov.definition_version || null,
        policy: prov.policy || null,
        period: prov.period || null,
        retrievedAt: prov.retrieved_at || null,
        status: prov.status || (prov.unavailable ? 'unavailable' : null),
        sourceRefs: Array.isArray(prov.source_refs) ? prov.source_refs : [],
        missing: Array.isArray(prov.missing_fields) ? prov.missing_fields : [],
        redacted: Array.isArray(prov.redacted_fields) ? prov.redacted_fields : [],
        unavailable: Array.isArray(prov.unavailable_fields) ? prov.unavailable_fields : [],
    };
};

/** Append a compact provenance line to content so restored history stays truthful. */
const withProvenance = (content, data, freshness, locale = 'ar') => {
    const labels = labelsFor(locale);
    const prov = extractProvenance(data, freshness);
    if (!prov) return { content, provenance: null };
    const parts = [];
    if (prov.source) parts.push(`${labels.source}: ${prov.source}`);
    if (prov.period) {
        const period = typeof prov.period === 'string'
            ? prov.period
            : [prov.period.scope, prov.period.period, prov.period.date, prov.period.start, prov.period.end]
                .filter(Boolean).join(' / ');
        if (period) parts.push(`${labels.period}: ${period}`);
    }
    if (prov.policy) parts.push(`${labels.policy}: ${prov.policy}`);
    if (prov.retrieved_at) parts.push(`${labels.retrievedAt}: ${prov.retrieved_at}`);
    const flags = [];
    if (prov.unavailable || prov.status === 'unavailable') flags.push(labels.unavailable);
    if (prov.status === 'permission_redacted' || (prov.redacted_fields || []).length) flags.push(labels.redacted);
    if ((prov.missing_fields || []).length) flags.push(`${labels.missing}: ${prov.missing_fields.join(', ')}`);
    if (prov.status === 'ambiguous') flags.push(labels.ambiguous);
    if (flags.length) parts.push(flags.join(' · '));
    const line = parts.length ? `\n\n— ${parts.join(' · ')}` : '';
    return { content: `${content}${line}`, provenance: provenanceToStructured(prov) };
};

const finalizeRead = (message, data, freshness, locale) => {
    const { content, provenance } = withProvenance(message.content, data, freshness, locale);
    // Keep the self-contained text for plain-text consumers. The chat and
    // speech surfaces use the body and never append raw source metadata.
    return { ...message, body: message.content, content, provenance };
};

const isReadTool = (tool) => [
    'get_patient_file', 'get_financial_record', 'get_patients_with_balance',
    'get_appointments', 'get_dashboard_stats', 'get_subscription_info',
    'get_clinic_info', 'get_users_list', 'get_today_payments', 'get_expenses',
    'get_lab_orders', 'get_recent_treatments', 'get_procedures_list',
    'get_procedure_price', 'find_available_slots', 'get_doctor_ranking',
    'compare_periods', 'get_top_procedures', 'get_revenue_trend',
    'get_ai_stats', 'summarize_patient', 'list_my_knowledge',
].includes(tool);

/**
 * Format AI API response into chat message structure
 */
export const formatAIResponse = (data, locale = 'ar') => {
    // Guard: Handle null/undefined response data
    if (!data) {
        return {
            role: 'assistant',
            content: '❌ **خطأ في الاتصال**\n\nلم يتم استلام رد من الخادم. يرجى المحاولة مرة أخرى.',
            type: 'error'
        };
    }
    // 1. Handle Errors
    if (!data.success) {
        const errorCode = data.error || data.error_code;
        let type = 'error';
        let content = data.message || 'حدث خطأ غير متوقع';
        let suggestions = [];

        // Error Mapping
        switch (errorCode) {
            case 'unavailable_external_integration':
                type = 'warning';
                content = `⚠️ **الخدمة غير مفعلة**\n\n${data.message}`;
                break;

            case 'patient_required':
                type = 'warning';
                content = `📝 **مسودة غير محفوظة**\n\n${data.message}`;
                suggestions = ['إضافة مريض جديد', 'البحث عن مريض'];
                break;

            case 'plan_restricted':
            case 'limit_exceeded':
                type = 'warning';
                content = `⛔ **عفواً، الخدمة غير متاحة**\n\n${data.message}`;
                suggestions = ['ترقية الباقة', 'معرفة الاستهلاك'];
                break;

            case 'validation_error':
            case 'missing_parameter':
                type = 'warning';
                content = `⚠️ **بيانات ناقصة**\n\n${data.message}`;
                break;

            case 'not_found':
            case 'patient_not_found':
                type = 'warning';
                content = `🔍 **غير موجود**\n\n${data.message}`;
                suggestions = ['إضافة مريض جديد', 'البحث مرة أخرى'];
                break;

            case 'permission_denied':
                type = 'error';
                content = `🚫 **تصريح مرفوض**\n\nليس لديك صلاحية للقيام بهذا الإجراء.`;
                break;

            case 'confirmation_failed':
                type = 'warning';
                content = `❌ **فشل التأكيد**\n\n${data.message}`;
                break;

            case 'multiple_patients':
                type = 'info';
                content = `🔍 **${data.message}**\n\nيرجى تحديد المريض الصحيح من القائمة أدناه:`;
                if (data.patients) {
                    content += '\n' + data.patients.map(p => `• ${p.name}`).join('\n');
                    suggestions = data.patients.slice(0, 3).map(p => p.name);
                }
                break;

            default:
                // Generic Error
                type = 'error';
                content = `❌ **خطأ في النظام**\n\n${data.message}`;
                if (data.data?.trace) {
                    logger.error("AI Trace:", data.data.trace);
                }
        }

        return {
            role: 'assistant',
            content,
            type,
            suggestions: suggestions.length > 0 ? suggestions : undefined,
            originalError: errorCode
        };
    }

    const tool = data.tool;
    const result = data.data || {};

    // Greeting
    if (tool === 'greeting') {
        return {
            role: 'assistant',
            content: data.message,
            type: 'greeting',
            suggestions: result.suggestions
        };
    }

    // Patient File
    if (tool === 'get_patient_file') {
        const labels = labelsFor(locale);
        if (result.multiple || (result.patients && result.patients.length > 1)) {
            // Multiple matches (Disambiguation) — never a confirmed summary.
            const patientList = (result.patients || []).map(p => `• ${p.name}`).join('\n');
            return finalizeRead({
                role: 'assistant',
                content: `🔍 **${result.message || labels.needsSelection}**\n\n${patientList}\n\n${labels.needsSelection}`,
                type: 'info',
                data: result,
                suggestions: (result.patients || []).slice(0, 3).map(p => `ملف ${p.name}`)
            }, result, data.freshness, locale);
        }
        if (result.patient) {
            const p = result.patient;
            const display = result.display || {};
            const treatments = result.recent_treatments || [];
            const costs = Array.isArray(display.treatment_costs) ? display.treatment_costs : [];
            let treatmentText = treatments.length > 0
                ? treatments.slice(0, 3).map((t, i) =>
                    `• ${t.procedure} - ${formatReadValue(costs[i] ?? t.cost, locale)}`).join('\n')
                : labels.missing;
            const age = p.age === 0 ? '0' : (p.age ?? labels.missing);
            const history = display.medical_history
                ? formatTextValue(display.medical_history, locale)
                : (p.medical_history || labels.missing);

            return finalizeRead({
                role: 'assistant',
                content: `📋 **ملف المريض: ${p.name}**\n\n👤 العمر: ${age}\n📞 الهاتف: ${p.phone || labels.missing}\n📝 التاريخ الطبي: ${history}\n\n**آخر العلاجات:**\n${treatmentText}`,
                type: 'patient',
                data: result,
                suggestions: [`${p.name} عليه كام`, `احجز موعد لـ ${p.name}`]
            }, result, data.freshness, locale);
        }
        // Success without a single patient identity: restrictive, no claimed summary.
        return finalizeRead({
            role: 'assistant',
            content: `❌ ${result.message || labels.needsSelection}`,
            type: 'warning',
            data: result
        }, result, data.freshness, locale);
    }

    // Financial Record — exact strings, explicit flags, no toFixed on strings/missing.
    if (tool === 'get_financial_record') {
        const labels = labelsFor(locale);
        const display = result.display || {};
        if (result.multiple || (result.patients && result.patients.length > 1)) {
            return finalizeRead({
                role: 'assistant',
                content: `🔍 **${result.message || labels.needsSelection}**\n\n${(result.patients || []).map(p => `• ${p.name}`).join('\n')}\n\n${labels.needsSelection}`,
                type: 'info',
                data: result,
                suggestions: (result.patients || []).slice(0, 3).map(p => `ملف ${p.name} عليه كام`)
            }, result, data.freshness, locale);
        }
        if (display.status?.state === 'redacted' || result.provenance?.status === 'permission_redacted') {
            return finalizeRead({
                role: 'assistant',
                content: `🚫 **${result.message || labels.redacted}**`,
                type: 'warning',
                data: result
            }, result, data.freshness, locale);
        }
        const invoiced = formatReadValue(display.total_invoiced ?? result.total_invoiced, locale);
        const paid = formatReadValue(display.total_paid ?? result.total_paid, locale);
        const remaining = formatReadValue(display.remaining ?? result.remaining, locale);
        // A standard positive status repeats the balance verbatim, sometimes
        // using a rounded legacy value. Keep independent status messages.
        const status = /^متبقي [\d,.]+ جنيه$/u.test(result.status)
            ? '' : `\n\n📌 الحالة: ${result.status ?? labels.unknown}`;
        const remainingOk = display.remaining?.state === 'ok' || toExactDecimalString(result.remaining) !== null;
        return finalizeRead({
            role: 'assistant',
            content: `💰 **${result.message || labels.source}**\n\n📊 إجمالي التكلفة: ${invoiced}\n✅ المدفوع: ${paid}\n💳 المتبقي: ${remaining}${status}`,
            type: remainingOk ? 'warning' : 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // Appointments
    if (tool === 'get_appointments') {
        if (!result.appointments || result.appointments.length === 0) {
            return finalizeRead({
                role: 'assistant',
                content: `📅 ${result.message}`,
                type: 'info',
                data: result
            }, result, data.freshness, locale);
        }
        const apptList = result.appointments.map(a =>
            `• ${a.time} - ${a.patient_name} (${a.status})`
        ).join('\n');

        return finalizeRead({
            role: 'assistant',
            content: `📅 **${result.message}**\n\n${apptList}`,
            type: 'appointments',
            data: result
        }, result, data.freshness, locale);
    }

    // Dashboard Stats — revenue is permission-redacted for unauthorized roles.
    if (tool === 'get_dashboard_stats') {
        const labels = labelsFor(locale);
        const revenue = result.display?.period_revenue ?? result.today_revenue ?? result.period_revenue;
        return finalizeRead({
            role: 'assistant',
            content: `**${result.message}**\n\n👥 إجمالي المرضى: ${result.total_patients ?? labels.unknown}\n📆 مواعيد اليوم: ${result.today_appointments ?? labels.unknown}\n💵 الإيرادات: ${formatReadValue(revenue, locale)}`,
            type: 'stats',
            data: result
        }, result, data.freshness, locale);
    }

    // Subscription Info
    if (tool === 'get_subscription_info') {
        const labels = labelsFor(locale);
        const sub = result.subscription || {};
        return finalizeRead({
            role: 'assistant',
            content: `📋 **معلومات الاشتراك**\n\n🎫 الخطة: ${sub.plan_name || labels.unknown}\n💰 السعر: ${formatReadValue(sub.plan_price, locale)}\n📌 الحالة: ${sub.is_active ? '✅ نشط' : '❌ غير نشط'}\n📅 تاريخ الانتهاء: ${sub.end_date || labels.missing}`,
            type: sub.is_active ? 'success' : 'warning',
            data: result
        }, result, data.freshness, locale);
    }

    // Clinic Info
    if (tool === 'get_clinic_info') {
        const labels = labelsFor(locale);
        const clinic = result.clinic || {};
        return finalizeRead({
            role: 'assistant',
            content: `🏥 **معلومات العيادة**\n\n📛 الاسم: ${clinic.name || labels.missing}\n👥 المستخدمين: ${clinic.users_count ?? 0}\n🧑‍⚕️ المرضى: ${clinic.patients_count ?? 0}\n📌 حالة الاشتراك: ${clinic.subscription_status || labels.missing}`,
            type: 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // Users List — no email or fabricated name/activity fields.
    if (tool === 'get_users_list') {
        const labels = labelsFor(locale);
        const usersList = (result.users || []).map(u =>
            `• ${u.full_name || u.username || labels.missing} (${u.role || labels.missing})`
        ).join('\n');
        return finalizeRead({
            role: 'assistant',
            content: `👥 **${result.message}**\n\n${usersList || labels.missing}`,
            type: 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // Today Payments — no green success when source/money is unavailable.
    if (tool === 'get_today_payments') {
        const labels = labelsFor(locale);
        const paymentsList = (result.payments || []).slice(0, 10).map(p =>
            `• ${p.patient_name || labels.missing}: ${formatReadValue(p.amount, locale)}`
        ).join('\n');
        return finalizeRead({
            role: 'assistant',
            content: `💰 **${result.message}**\n\n📊 عدد المدفوعات: ${result.count ?? 0}\n${paymentsList || labels.missing}`,
            type: 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // Expenses — strings are never passed to toFixed.
    if (tool === 'get_expenses') {
        const labels = labelsFor(locale);
        const expensesList = Object.entries(result.by_category || {}).map(([cat, amount]) =>
            `• ${cat}: ${formatReadValue(amount, locale)}`
        ).join('\n');
        return finalizeRead({
            role: 'assistant',
            content: `💸 **${result.message}**\n\n📊 عدد: ${result.count ?? 0}\n\n**حسب التصنيف:**\n${expensesList || labels.missing}`,
            type: 'warning',
            data: result
        }, result, data.freshness, locale);
    }

    // Lab Orders
    if (tool === 'get_lab_orders') {
        const labels = labelsFor(locale);
        const ordersList = (result.orders || []).slice(0, 10).map(o =>
            `• ${o.patient_name || labels.missing} - ${o.work_type || labels.missing} (${o.status || labels.missing})`
        ).join('\n');
        return finalizeRead({
            role: 'assistant',
            content: `🔬 **${result.message}**\n\n${ordersList || labels.missing}`,
            type: 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // Recent Treatments — per-patient cost is permission-gated server-side.
    if (tool === 'get_recent_treatments') {
        const labels = labelsFor(locale);
        const items = Array.isArray(result.display?.items) ? result.display.items : [];
        const treatmentsList = (result.treatments || []).slice(0, 10).map((t, i) =>
            `• ${t.patient_name || labels.missing} - ${t.procedure || labels.missing}: ${formatReadValue(items[i]?.cost ?? t.cost, locale)}`
        ).join('\n');
        return finalizeRead({
            role: 'assistant',
            content: `🩺 **${result.message}**\n\n${treatmentsList || labels.missing}`,
            type: 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // Procedures List
    if (tool === 'get_procedures_list') {
        const labels = labelsFor(locale);
        const procList = (result.procedures || []).slice(0, 15).map(p =>
            `• ${p.name || labels.missing}: ${formatReadValue(p.price, locale)}`
        ).join('\n');
        return finalizeRead({
            role: 'assistant',
            content: `📋 **${result.message}**\n\n${procList || labels.missing}`,
            type: 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // Procedure Price — source authority (price list) is shown, no history average.
    if (tool === 'get_procedure_price') {
        const labels = labelsFor(locale);
        if (result.multiple) {
            return finalizeRead({
                role: 'assistant',
                content: `🔍 **${result.message || labels.ambiguous}**\n\n${(result.procedures || []).map(p => `• ${p.name}`).join('\n')}`,
                type: 'info',
                data: result
            }, result, data.freshness, locale);
        }
        return finalizeRead({
            role: 'assistant',
            content: `💰 **${result.message || labels.unknown}**\n\n${labels.source}: ${formatTextValue(result.display?.price_list ?? result.data?.price_list_name, locale)}`,
            type: result.display?.price?.state === 'missing' || result.display?.price?.state === 'unavailable' ? 'warning' : 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // Patients with Balance
    if (tool === 'get_patients_with_balance') {
        const labels = labelsFor(locale);
        const display = result.display || {};
        const states = [display.status?.state, result.provenance?.status, data.freshness?.status];
        const denied = states.some(state => state === 'redacted' || state === 'permission_redacted');
        if (denied || states.includes('unavailable') || result.provenance?.unavailable) {
            return finalizeRead({
                role: 'assistant', type: 'warning',
                content: denied ? labels.redacted : labels.unavailable,
            }, result, data.freshness, locale);
        }
        // The server summary includes rounded amounts and a second copy of the
        // list. Its count covers all matches, not just the returned page.
        const count = result.count ?? result.message?.match(/المرضى المدينين\s*:\s*(\d+)/u)?.[1];
        const heading = count == null ? labels.debtors : `${labels.debtors} (${count})`;
        const total = formatReadValue('total_outstanding' in display ? display.total_outstanding : result.total_outstanding, locale);
        const rows = (result.patients || []).map((patient, index) => ({
            name: patient.name || labels.missing,
            amount: formatReadValue(Array.isArray(display.balances) ? display.balances[index] : patient.balance, locale),
        }));
        const summary = `${labels.outstanding}: ${total}`;
        return finalizeRead({
            role: 'assistant',
            content: [heading, summary, ...rows.map(row => `${row.name}: ${row.amount}`)].join('\n'),
            balanceList: { heading, total, rows },
            type: 'info',
            data: result,
        }, result, data.freshness, locale);
    }

    // Create Payment (Action)
    if (tool === 'create_payment') {
        return {
            role: 'assistant',
            content: `${result.message}`,
            type: 'success',
            data: result,
            suggestions: result.suggestions
        };
    }

    // Create Appointment (Action)
    if (tool === 'create_appointment') {
        return {
            role: 'assistant',
            content: `${result.message}`,
            type: 'success',
            data: result,
            suggestions: result.suggestions
        };
    }

    // AI Stats
    if (tool === 'get_ai_stats') {
        return finalizeRead({
            role: 'assistant',
            content: result.message,
            type: 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // Smart Scheduling - Available Slots
    if (tool === 'find_available_slots') {
        const labels = labelsFor(locale);
        const slots = (result.available_slots || []).slice(0, 8).join('، ');
        return finalizeRead({
            role: 'assistant',
            content: `📅 **${result.message}**\n\n⏰ المتاح: ${slots || labels.missing}`,
            type: 'info',
            data: result,
            suggestions: result.suggestions
        }, result, data.freshness, locale);
    }

    // Smart Booking
    if (tool === 'smart_book_appointment') {
        if (result.conflict) {
            return {
                role: 'assistant',
                content: `${result.message}\n\n💡 البدائل المتاحة: ${(result.alternatives || []).join('، ')}`,
                type: 'warning',
                data: result,
                suggestions: result.suggestions
            };
        }
        return {
            role: 'assistant',
            content: result.message,
            type: 'success',
            data: result,
            suggestions: result.suggestions
        };
    }

    // Analytics - Doctor Ranking
    if (tool === 'get_doctor_ranking') {
        return finalizeRead({
            role: 'assistant',
            content: result.message,
            type: 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // Analytics - Compare Periods
    if (tool === 'compare_periods') {
        return finalizeRead({
            role: 'assistant',
            content: result.message,
            type: result.change_percent >= 0 ? 'success' : 'warning',
            data: result
        }, result, data.freshness, locale);
    }

    // Analytics - Top Procedures
    if (tool === 'get_top_procedures') {
        return finalizeRead({
            role: 'assistant',
            content: result.message,
            type: 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // Analytics - Revenue Trend
    if (tool === 'get_revenue_trend') {
        return finalizeRead({
            role: 'assistant',
            content: result.message,
            type: 'info',
            data: result
        }, result, data.freshness, locale);
    }

    // WhatsApp - Reminders
    if (tool === 'send_appointment_reminders') {
        const isSent = result.sent === true && result.status === 'sent';
        return {
            role: 'assistant',
            content: result.message,
            type: isSent ? 'success' : 'warning',
            data: result
        };
    }

    // WhatsApp - Message
    if (tool === 'send_whatsapp_message') {
        const isSent = result.sent === true && result.status === 'sent';
        return {
            role: 'assistant',
            content: result.message,
            type: isSent ? 'success' : 'warning',
            data: result
        };
    }

    // Patient Summary — medical context is clinical, finance is permission-gated.
    if (tool === 'summarize_patient') {
        const labels = labelsFor(locale);
        if (result.multiple || (result.patients && result.patients.length > 1)) {
            return finalizeRead({
                role: 'assistant',
                content: `🔍 **${result.message || labels.ambiguous}**\n\n${labels.needsSelection}`,
                type: 'info',
                data: result
            }, result, data.freshness, locale);
        }
        const due = result.display?.total_due;
        const financeLine = due
            ? `\n\n💳 ${formatReadValue(due, locale)}`
            : '';
        return finalizeRead({
            role: 'assistant',
            content: `${result.message || ''}${financeLine}`,
            type: 'info',
            data: result,
            suggestions: result.suggestions
        }, result, data.freshness, locale);
    }

    // Medical Scribe - Record Note
    if (tool === 'record_medical_note') {
        const isSaved = data.success === true && (result.saved === true || result.action === 'note_recorded');
        return {
            role: 'assistant',
            content: result.message,
            type: isSaved ? 'success' : 'warning',
            data: result,
            suggestions: result.suggestions
        };
    }

    // Medical Scribe - Add Treatment
    if (tool === 'add_treatment_voice') {
        return {
            role: 'assistant',
            content: result.message,
            type: result.action === 'treatment_added' ? 'success' : 'warning',
            data: result,
            suggestions: result.suggestions
        };
    }

    // Medical Scribe - Parse Dictation — draft analysis, never a real report.
    if (tool === 'parse_medical_dictation') {
        const labels = labelsFor(locale);
        const note = result.display?.analysis?.note || labels.notReport;
        return finalizeRead({
            role: 'assistant',
            content: `${result.message || ''}\n\n⚠️ ${note}`,
            type: 'info',
            data: result,
            suggestions: result.suggestions
        }, result, data.freshness, locale);
    }

    // Conversational response / Scribe Unsaved Draft
    if (tool === 'response') {
        const isUnsavedDraft = (
            result.status === 'unsaved_draft' ||
            result.action === 'draft_created' ||
            result.saved === false ||
            result.scribe_blocked === true
        );
        if (isUnsavedDraft) {
            return {
                role: 'assistant',
                content: data.message || result.message || '📝 **مسودة غير محفوظة**',
                type: 'warning',
                data: result,
                suggestions: data.suggestions || result.suggestions
            };
        }
        return {
            role: 'assistant',
            content: data.message || JSON.stringify(result, null, 2),
            type: 'info',
            suggestions: data.suggestions || result.suggestions
        };
    }

    // Default — read tools still receive provenance even without a bespoke branch.
    const fallback = {
        role: 'assistant',
        content: data.message || JSON.stringify(result, null, 2),
        type: 'info',
        suggestions: result.suggestions
    };
    if (isReadTool(tool)) {
        return finalizeRead({ ...fallback, data: result }, result, data.freshness, locale);
    }
    return fallback;
};
