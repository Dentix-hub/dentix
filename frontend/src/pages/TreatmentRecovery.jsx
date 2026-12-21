import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
    CalendarPlus,
    CheckCircle2,
    Home,
    MessageCircle,
    RotateCcw,
    Search,
    TrendingUp,
    Users,
    X,
} from 'lucide-react';
import {
    useRecordTreatmentOutreach,
    useTreatmentMiningCandidates,
    useUpdateTreatmentOutreach,
} from '@/hooks/useTreatmentMining';
import { formatDashboardCurrency } from '@/features/dashboard/dashboardDataState';
import { buildWhatsAppHref } from '@/utils/whatsapp';
import { Badge, Button, Card, EmptyState, PageHeader, SkeletonBox, toast } from '@/shared/ui';

const RULE_FILTERS = [
    'all',
    'rct_no_crown',
    'stale_plan_item',
    'started_no_next_visit',
];

const STATUS_FILTERS = ['active', 'contacted', 'booked', 'converted', 'dismissed', 'all'];

const DEFAULT_TEMPLATE_AR = 'أهلاً {patient_name}، نود الاطمئنان عليك ومتابعة خطة العلاج ({procedure}). هل يناسبك حجز موعد هذا الأسبوع؟';
const DEFAULT_TEMPLATE_EN = 'Hello {patient_name}, we are checking in to follow up on your treatment ({procedure}). Would you like to book a visit this week?';

const PROCEDURE_FALLBACK_AR = {
    PROS_CROWN: 'تركيبة / طربوش',
    PROS_BRIDGE: 'جسر ثابت',
    ENDO_RCT: 'علاج عصب',
    REST_COMPOSITE: 'حشو تجميلي',
    IMPLANT_FIXTURE: 'زراعة سن',
    IMPLANT_CROWN: 'تركيبة فوق زراعة',
    SURG_EXTRACTION: 'خلع',
    PROS_DENTURE: 'طقم أسنان',
};

const PROCEDURE_FALLBACK_EN = {
    PROS_CROWN: 'Crown Restoration',
    PROS_BRIDGE: 'Fixed Bridge',
    ENDO_RCT: 'Root Canal Treatment',
    REST_COMPOSITE: 'Composite Restoration',
    IMPLANT_FIXTURE: 'Implant Fixture',
    IMPLANT_CROWN: 'Implant Crown',
    SURG_EXTRACTION: 'Extraction',
    PROS_DENTURE: 'Removable Denture',
};

function getTemplateStorageKey(isArabic) {
    return `dentix_recovery_wa_template_${isArabic ? 'ar' : 'en'}`;
}

function readStoredTemplate(isArabic, fallback) {
    try {
        const stored = window.localStorage.getItem(getTemplateStorageKey(isArabic));
        return stored !== null && stored.trim().length > 0 ? stored : fallback;
    } catch {
        return fallback;
    }
}

function writeStoredTemplate(isArabic, value) {
    try {
        window.localStorage.setItem(getTemplateStorageKey(isArabic), value);
    } catch {
        // Ignore storage quota/privacy mode errors cleanly.
    }
}

function getProcedureLabel(item, isArabic) {
    const apiLabel = isArabic ? item?.procedure_label_ar : item?.procedure_label_en;
    if (apiLabel && String(apiLabel).trim()) {
        return String(apiLabel).trim();
    }
    const rawCode = String(item?.procedure_code || '').trim();
    if (!rawCode) {
        return isArabic ? 'إجراء علاجي' : 'Dental Procedure';
    }
    const map = isArabic ? PROCEDURE_FALLBACK_AR : PROCEDURE_FALLBACK_EN;
    return map[rawCode.toUpperCase()] || rawCode;
}

function renderTemplate(template, patientName, procedureText) {
    return String(template || '')
        .replaceAll('{patient_name}', patientName || '')
        .replaceAll('{procedure}', procedureText || '');
}

function getStatusVariant(status) {
    switch (status) {
        case 'converted':
            return 'success';
        case 'booked':
            return 'info';
        case 'contacted':
            return 'warning';
        case 'dismissed':
            return 'secondary';
        default:
            return 'primary';
    }
}

function getPriorityVariant(tier) {
    switch (tier) {
        case 'high':
            return 'danger';
        case 'medium':
            return 'warning';
        default:
            return 'secondary';
    }
}

function buildPatientGroups(items, isArabic) {
    const map = new Map();
    for (const item of items) {
        const key = String(item.patient_id);
        const procLabel = getProcedureLabel(item, isArabic);
        const score = Number(item.priority_score ?? 0);
        const value = Number(item.estimated_value || 0);
        const existing = map.get(key);
        if (!existing) {
            map.set(key, {
                groupKey: `patient-${key}`,
                patient_id: item.patient_id,
                patient_name: item.patient_name,
                patient_phone: item.patient_phone,
                items: [item],
                labels: [procLabel],
                ruleKeys: [item.rule_key],
                teeth: item.tooth_key ? [item.tooth_key] : [],
                totalValue: value,
                maxDaysElapsed: Number(item.days_elapsed || 0),
                priority_score: score,
                priority_tier: item.priority_tier || null,
            });
        } else {
            existing.items.push(item);
            if (!existing.labels.includes(procLabel)) {
                existing.labels.push(procLabel);
            }
            if (!existing.ruleKeys.includes(item.rule_key)) {
                existing.ruleKeys.push(item.rule_key);
            }
            if (item.tooth_key && !existing.teeth.includes(item.tooth_key)) {
                existing.teeth.push(item.tooth_key);
            }
            existing.totalValue += value;
            existing.maxDaysElapsed = Math.max(existing.maxDaysElapsed, Number(item.days_elapsed || 0));
            if (score > existing.priority_score) {
                existing.priority_score = score;
                existing.priority_tier = item.priority_tier || existing.priority_tier;
            }
        }
    }
    return Array.from(map.values());
}

export default function TreatmentRecovery() {
    const { t, i18n } = useTranslation();
    const uiLanguage = i18n?.resolvedLanguage || i18n?.language || 'ar';
    const isArabic = String(uiLanguage).toLowerCase().startsWith('ar');
    const defaultTemplate = isArabic ? DEFAULT_TEMPLATE_AR : DEFAULT_TEMPLATE_EN;

    const [ruleFilter, setRuleFilter] = useState('all');
    const [statusFilter, setStatusFilter] = useState('active');
    const [searchTerm, setSearchTerm] = useState('');
    const [groupByPatient, setGroupByPatient] = useState(true);
    const [template, setTemplate] = useState(() => readStoredTemplate(isArabic, defaultTemplate));

    useEffect(() => {
        setTemplate(readStoredTemplate(isArabic, defaultTemplate));
    }, [isArabic, defaultTemplate]);

    const handleTemplateChange = (nextVal) => {
        setTemplate(nextVal);
        writeStoredTemplate(isArabic, nextVal);
    };

    const handleResetTemplate = () => {
        setTemplate(defaultTemplate);
        writeStoredTemplate(isArabic, defaultTemplate);
    };

    const { data, isLoading, isError, refetch } = useTreatmentMiningCandidates({
        ruleKey: ruleFilter,
        status: statusFilter,
    });
    const recordMutation = useRecordTreatmentOutreach();
    const updateMutation = useUpdateTreatmentOutreach();

    const summary = data?.summary;
    const candidates = useMemo(
        () => (Array.isArray(data?.candidates) ? data.candidates : []),
        [data?.candidates],
    );

    const filteredCandidates = useMemo(() => {
        const q = searchTerm.trim().toLowerCase();
        if (!q) return candidates;
        return candidates.filter((item) => {
            const labelAr = String(getProcedureLabel(item, true)).toLowerCase();
            const labelEn = String(getProcedureLabel(item, false)).toLowerCase();
            const haystack = [
                item.patient_name,
                item.patient_phone,
                item.procedure_code,
                item.tooth_key,
                labelAr,
                labelEn,
            ]
                .filter(Boolean)
                .join(' ')
                .toLowerCase();
            return haystack.includes(q);
        });
    }, [candidates, searchTerm]);

    const patientGroups = useMemo(
        () => (groupByPatient ? buildPatientGroups(filteredCandidates, isArabic) : []),
        [filteredCandidates, groupByPatient, isArabic],
    );

    const formatMoney = (value) => formatDashboardCurrency(value || 0, uiLanguage);

    const persistOutreachStatus = async (item, nextStatus) => {
        if (item.outreach?.id && item.outreach.status !== 'converted') {
            await updateMutation.mutateAsync({
                outreachId: item.outreach.id,
                data: { status: nextStatus },
            });
        } else {
            await recordMutation.mutateAsync({
                patient_id: item.patient_id,
                rule_key: item.rule_key,
                target_key: item.target_key,
                work_item_id: item.work_item_id ?? null,
                legacy_treatment_id: item.legacy_treatment_id ?? null,
                estimated_value: item.estimated_value,
                status: nextStatus,
            });
        }
    };

    const handleMarkStatus = async (item, nextStatus) => {
        try {
            await persistOutreachStatus(item, nextStatus);
            toast.success(
                nextStatus === 'contacted'
                    ? t('mining.messages.marked_contacted', 'تم تسجيل التواصل مع المريض')
                    : t('mining.messages.updated', 'تم تحديث حالة المتابعة'),
            );
        } catch {
            toast.error(t('mining.messages.error', 'تعذر تحديث حالة المتابعة'));
        }
    };

    const handleMarkGroupStatus = async (groupItems, nextStatus) => {
        const targets = nextStatus === 'contacted'
            ? groupItems.filter((it) => it.outreach_status === 'pending')
            : groupItems.filter((it) => it.outreach_status !== 'dismissed' && it.outreach_status !== 'converted');
        if (targets.length === 0) return;
        try {
            for (const target of targets) {
                await persistOutreachStatus(target, nextStatus);
            }
            toast.success(
                nextStatus === 'contacted'
                    ? t('mining.messages.marked_contacted', 'تم تسجيل التواصل مع المريض')
                    : t('mining.messages.updated', 'تم تحديث حالة المتابعة'),
            );
        } catch {
            toast.error(t('mining.messages.error', 'تعذر تحديث حالة المتابعة'));
        }
    };

    const isPending = recordMutation.isPending || updateMutation.isPending;
    const isListEmpty = groupByPatient ? patientGroups.length === 0 : filteredCandidates.length === 0;
    const separator = isArabic ? '، ' : ', ';

    return (
        <div className="min-w-0 space-y-5 pb-8 sm:space-y-6 sm:pb-12">
            <PageHeader
                title={t('mining.page.title', 'قائمة متابعة العلاجات المتوقفة')}
                subtitle={t('mining.page.subtitle', 'حالات مؤهلة للمتابعة بدون ذكاء اصطناعي خارجي')}
                breadcrumbs={[
                    { label: t('nav.home', 'الرئيسية'), icon: Home, path: '/' },
                    { label: t('mining.page.title', 'قائمة متابعة العلاجات المتوقفة') },
                ]}
            />

            {isLoading ? (
                <div className="space-y-4">
                    <SkeletonBox className="h-24 w-full rounded-card" />
                    <SkeletonBox className="h-64 w-full rounded-card" />
                </div>
            ) : isError ? (
                <EmptyState
                    title={t('mining.page.error_title', 'تعذر تحميل قائمة العلاجات المتوقفة')}
                    description={t(
                        'mining.page.error_desc',
                        'حدث خطأ مؤقت أثناء جلب البيانات. حاول مرة أخرى.',
                    )}
                    icon={TrendingUp}
                    action={(
                        <Button type="button" onClick={() => refetch()}>
                            {t('common.retry', 'إعادة المحاولة')}
                        </Button>
                    )}
                />
            ) : !summary?.enabled ? (
                <EmptyState
                    title={t('mining.page.disabled_title', 'محرك العلاجات المتوقفة غير مفعّل')}
                    description={t(
                        'mining.page.disabled_desc',
                        'يمكن تفعيل الميزة لكل عيادة عبر إعدادات الخصائص.',
                    )}
                    icon={TrendingUp}
                />
            ) : (
                <>
                    {summary.is_approximate && (
                        <div
                            role="note"
                            data-testid="mining-approximate-banner"
                            className="rounded-card border border-amber-200 bg-amber-50 p-3.5 text-xs text-amber-900 dark:border-amber-800/60 dark:bg-amber-950/40 dark:text-amber-200"
                        >
                            {t(
                                'mining.page.approximate_notice',
                                'تعتمد العيادة حالياً على السجل القديم فقط، لذا قد تكون الأرقام تقريبية وأقل من الواقع لأن الحالة الافتراضية للعلاج هي مكتمل.',
                            )}
                        </div>
                    )}

                    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                        <Card className="p-4">
                            <p className="text-xs font-medium text-text-secondary">
                                {t('mining.kpi.parked_value', 'قيمة متوقفة')}
                            </p>
                            <p className="mt-1 text-xl font-bold text-text-primary tabular-nums">
                                {formatMoney(summary.parked_value_egp)}
                            </p>
                        </Card>
                        <Card className="p-4">
                            <p className="text-xs font-medium text-text-secondary">
                                {t('mining.kpi.patients_count', 'عدد المرضى')}
                            </p>
                            <p className="mt-1 text-xl font-bold text-text-primary tabular-nums">
                                {summary.patients_count}
                            </p>
                        </Card>
                        <Card className="p-4">
                            <p className="text-xs font-medium text-text-secondary">
                                {t('mining.kpi.contacted_count', 'تم التواصل معهم')}
                            </p>
                            <p className="mt-1 text-xl font-bold text-text-primary tabular-nums">
                                {summary.contacted_count}
                            </p>
                        </Card>
                        <Card className="p-4">
                            <p className="text-xs font-medium text-text-secondary">
                                {t('mining.kpi.attributed_revenue', {
                                    days: summary.attribution_window_days,
                                    defaultValue: `إيراد منسوب (${summary.attribution_window_days} يوماً)`,
                                })}
                            </p>
                            <p className="mt-1 text-xl font-bold text-emerald-700 tabular-nums dark:text-emerald-400">
                                {formatMoney(summary.attributed_revenue_egp)}
                            </p>
                            <p className="mt-0.5 text-xs text-text-muted">
                                {t('mining.kpi.attributed_note', 'منسوب للإجراء المستهدف وليس مسبباً تلقائياً.')}
                            </p>
                        </Card>
                    </div>

                    <Card className="space-y-3 p-4">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <label
                                htmlFor="mining-wa-template"
                                className="block text-xs font-semibold text-text-primary"
                            >
                                {t('mining.template.label', 'قالب رسالة واتساب (قابل للتعديل)')}
                            </label>
                            {template !== defaultTemplate && (
                                <Button
                                    type="button"
                                    variant="ghost"
                                    size="sm"
                                    icon={RotateCcw}
                                    data-testid="reset-wa-template"
                                    onClick={handleResetTemplate}
                                >
                                    {t('mining.template.reset_default', 'استعادة الافتراضي')}
                                </Button>
                            )}
                        </div>
                        <textarea
                            id="mining-wa-template"
                            rows={2}
                            value={template}
                            onChange={(e) => handleTemplateChange(e.target.value)}
                            className="w-full rounded-control border border-border bg-input p-2.5 text-sm text-text-primary outline-none focus:border-focus focus:ring-1 focus:ring-focus"
                        />
                        <p className="text-xs text-text-muted">
                            {t(
                                'mining.template.placeholders',
                                'المتغيرات المتاحة: {patient_name} و {procedure}',
                            )}
                        </p>
                    </Card>

                    <div className="space-y-3">
                        <div className="flex flex-wrap items-center gap-2.5">
                            <div className="relative min-w-[200px] flex-1">
                                <Search
                                    size={15}
                                    className="pointer-events-none absolute start-3 top-1/2 -translate-y-1/2 text-text-muted"
                                    aria-hidden="true"
                                />
                                <input
                                    type="search"
                                    value={searchTerm}
                                    onChange={(e) => setSearchTerm(e.target.value)}
                                    data-testid="mining-search-input"
                                    placeholder={t('mining.filters.search_placeholder', 'ابحث باسم المريض أو الهاتف أو الإجراء...')}
                                    aria-label={t('mining.filters.search_placeholder', 'ابحث باسم المريض أو الهاتف أو الإجراء...')}
                                    className="min-h-9 w-full rounded-control border border-border bg-input py-1.5 ps-9 pe-3 text-xs text-text-primary outline-none focus:border-focus focus:ring-1 focus:ring-focus"
                                />
                            </div>

                            <Button
                                type="button"
                                variant={groupByPatient ? 'secondary' : 'ghost'}
                                size="sm"
                                icon={Users}
                                data-testid="toggle-group-by-patient"
                                aria-pressed={groupByPatient}
                                onClick={() => setGroupByPatient((prev) => !prev)}
                            >
                                {groupByPatient
                                    ? t('mining.filters.group_by_patient', 'تجميع حسب المريض')
                                    : t('mining.filters.show_individual', 'عرض كل إجراء منفصل')}
                            </Button>

                            <select
                                value={statusFilter}
                                onChange={(e) => setStatusFilter(e.target.value)}
                                aria-label={t('mining.filters.status', 'حالة المتابعة')}
                                className="min-h-9 rounded-control border border-border bg-input px-3 py-1.5 text-xs font-semibold text-text-primary outline-none focus:border-focus focus:ring-1 focus:ring-focus"
                            >
                                {STATUS_FILTERS.map((st) => (
                                    <option key={st} value={st}>
                                        {t(`mining.status.${st}`, st)}
                                    </option>
                                ))}
                            </select>
                        </div>

                        <div className="flex flex-wrap items-center gap-2" role="group" aria-label={t('mining.filters.rules', 'تصفية حسب القاعدة')}>
                            {(summary.mode === 'legacy_fallback' ? ['all'] : RULE_FILTERS).map((key) => {
                                const active = ruleFilter === key;
                                return (
                                    <button
                                        key={key}
                                        type="button"
                                        aria-pressed={active}
                                        onClick={() => setRuleFilter(key)}
                                        className={`min-h-9 rounded-control border px-3 py-1.5 text-xs font-semibold transition-colors ${
                                            active
                                                ? 'border-primary-700 bg-primary-700 text-white'
                                                : 'border-border bg-surface text-text-secondary hover:bg-surface-hover hover:text-text-primary'
                                        }`}
                                    >
                                        {t(`mining.rules.${key}`, key)}
                                    </button>
                                );
                            })}
                        </div>
                    </div>

                    {isListEmpty ? (
                        <EmptyState
                            title={t('mining.page.empty_title', 'لا توجد حالات مطابقة حالياً')}
                            description={t(
                                'mining.page.empty_desc',
                                'جرّب تغيير الفلتر أو مراجعة المدة الزمنية المحددة.',
                            )}
                            icon={CheckCircle2}
                        />
                    ) : groupByPatient ? (
                        <div className="space-y-2.5" data-testid="mining-candidates-list">
                            {patientGroups.map((group) => {
                                const combinedProcedures = group.labels.join(separator);
                                const renderedMessage = renderTemplate(template, group.patient_name, combinedProcedures);
                                const waHref = buildWhatsAppHref(group.patient_phone, renderedMessage);
                                const hasPending = group.items.some((it) => it.outreach_status === 'pending');
                                const hasDismissable = group.items.some(
                                    (it) => it.outreach_status !== 'dismissed' && it.outreach_status !== 'converted',
                                );
                                const representativeStatus = hasPending
                                    ? 'pending'
                                    : group.items[0]?.outreach_status || 'pending';

                                return (
                                    <article
                                        key={group.groupKey}
                                        className="flex min-w-0 flex-wrap items-center justify-between gap-3 rounded-card border border-border bg-surface p-4 shadow-low"
                                    >
                                        <div className="min-w-0 flex-1 space-y-1">
                                            <div className="flex flex-wrap items-center gap-2">
                                                <Link
                                                    to={`/patients/${group.patient_id}`}
                                                    className="truncate text-sm font-semibold text-text-primary hover:text-primary-700 hover:underline dark:hover:text-primary-300"
                                                    dir="auto"
                                                >
                                                    {group.patient_name}
                                                </Link>
                                                <Badge size="xs" variant={getStatusVariant(representativeStatus)}>
                                                    {t(`mining.status.${representativeStatus}`, representativeStatus)}
                                                </Badge>
                                                {group.priority_tier && (
                                                    <Badge size="xs" variant={getPriorityVariant(group.priority_tier)}>
                                                        {t(`mining.priority.${group.priority_tier}`, group.priority_tier)}
                                                    </Badge>
                                                )}
                                                {group.items.length > 1 && (
                                                    <span className="rounded-control border border-border bg-surface-subtle px-2 py-0.5 text-xs font-semibold text-text-secondary tabular-nums">
                                                        {t('mining.row.items_count', {
                                                            count: group.items.length,
                                                            defaultValue: `${group.items.length} إجراءات`,
                                                        })}
                                                    </span>
                                                )}
                                                {group.ruleKeys.map((rk) => (
                                                    <span
                                                        key={rk}
                                                        className="rounded-control border border-border bg-surface-subtle px-2 py-0.5 text-xs font-medium text-text-secondary"
                                                    >
                                                        {t(`mining.rules.${rk}`, rk)}
                                                    </span>
                                                ))}
                                            </div>
                                            <p className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-text-secondary">
                                                <span dir="auto">{combinedProcedures}</span>
                                                {group.teeth.length > 0 && (
                                                    <span className="tabular-nums">
                                                        {t('mining.row.tooth', {
                                                            tooth: group.teeth.join(separator),
                                                            defaultValue: `سن ${group.teeth.join(separator)}`,
                                                        })}
                                                    </span>
                                                )}
                                                <span className="tabular-nums">
                                                    {t('mining.row.days_elapsed', {
                                                        days: group.maxDaysElapsed,
                                                        defaultValue: `منذ ${group.maxDaysElapsed} يوم`,
                                                    })}
                                                </span>
                                            </p>
                                        </div>

                                        <div className="flex shrink-0 flex-wrap items-center gap-2">
                                            <span className="me-1 text-sm font-bold text-text-primary tabular-nums" dir="auto">
                                                {formatMoney(group.totalValue)}
                                            </span>
                                            {waHref ? (
                                                <a
                                                    href={waHref}
                                                    target="_blank"
                                                    rel="noopener noreferrer"
                                                    className="inline-flex min-h-9 items-center gap-1.5 rounded-control border border-emerald-300 bg-emerald-50 px-3 py-1.5 text-xs font-semibold text-emerald-800 transition-colors hover:bg-emerald-100 dark:border-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-200"
                                                >
                                                    <MessageCircle size={14} aria-hidden="true" />
                                                    <span>{t('mining.actions.whatsapp', 'واتساب')}</span>
                                                </a>
                                            ) : (
                                                <span className="rounded-control border border-border bg-surface-subtle px-2.5 py-1.5 text-xs text-text-muted">
                                                    {t('mining.row.no_phone', 'بدون رقم هاتف')}
                                                </span>
                                            )}
                                            {hasPending && (
                                                <Button
                                                    type="button"
                                                    size="sm"
                                                    disabled={isPending}
                                                    onClick={() => handleMarkGroupStatus(group.items, 'contacted')}
                                                >
                                                    {t('mining.actions.mark_contacted', 'تم التواصل')}
                                                </Button>
                                            )}
                                            <Link
                                                to={`/appointments?patient_id=${group.patient_id}&action=new`}
                                                className="inline-flex min-h-9 items-center gap-1 rounded-control border border-border bg-surface-subtle px-2.5 py-1.5 text-xs font-medium text-text-primary transition-colors hover:bg-surface-hover"
                                            >
                                                <CalendarPlus size={14} aria-hidden="true" />
                                                <span>{t('mining.actions.book', 'حجز')}</span>
                                            </Link>
                                            {hasDismissable && (
                                                <button
                                                    type="button"
                                                    disabled={isPending}
                                                    onClick={() => handleMarkGroupStatus(group.items, 'dismissed')}
                                                    title={t('mining.actions.dismiss', 'استبعاد')}
                                                    aria-label={t('mining.actions.dismiss', 'استبعاد')}
                                                    className="inline-flex h-9 w-9 items-center justify-center rounded-control border border-border text-text-muted transition-colors hover:bg-red-50 hover:text-red-700 dark:hover:bg-red-950/30"
                                                >
                                                    <X size={14} aria-hidden="true" />
                                                </button>
                                            )}
                                        </div>
                                    </article>
                                );
                            })}
                        </div>
                    ) : (
                        <div className="space-y-2.5" data-testid="mining-candidates-list">
                            {filteredCandidates.map((item) => {
                                const procedureLabel = getProcedureLabel(item, isArabic);
                                const renderedMessage = renderTemplate(template, item.patient_name, procedureLabel);
                                const waHref = buildWhatsAppHref(item.patient_phone, renderedMessage);
                                return (
                                    <article
                                        key={`${item.rule_key}-${item.target_key}`}
                                        className="flex min-w-0 flex-wrap items-center justify-between gap-3 rounded-card border border-border bg-surface p-4 shadow-low"
                                    >
                                        <div className="min-w-0 flex-1 space-y-1">
                                            <div className="flex flex-wrap items-center gap-2">
                                                <Link
                                                    to={`/patients/${item.patient_id}`}
                                                    className="truncate text-sm font-semibold text-text-primary hover:text-primary-700 hover:underline dark:hover:text-primary-300"
                                                    dir="auto"
                                                >
                                                    {item.patient_name}
                                                </Link>
                                                <Badge size="xs" variant={getStatusVariant(item.outreach_status)}>
                                                    {t(`mining.status.${item.outreach_status}`, item.outreach_status)}
                                                </Badge>
                                                {item.priority_tier && (
                                                    <Badge size="xs" variant={getPriorityVariant(item.priority_tier)}>
                                                        {t(`mining.priority.${item.priority_tier}`, item.priority_tier)}
                                                    </Badge>
                                                )}
                                                <span className="rounded-control border border-border bg-surface-subtle px-2 py-0.5 text-xs font-medium text-text-secondary">
                                                    {t(`mining.rules.${item.rule_key}`, item.rule_key)}
                                                </span>
                                            </div>
                                            <p className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-text-secondary">
                                                <span dir="auto">{procedureLabel}</span>
                                                {item.tooth_key && (
                                                    <span className="tabular-nums">
                                                        {t('mining.row.tooth', {
                                                            tooth: item.tooth_key,
                                                            defaultValue: `سن ${item.tooth_key}`,
                                                        })}
                                                    </span>
                                                )}
                                                <span className="tabular-nums">
                                                    {t('mining.row.days_elapsed', {
                                                        days: item.days_elapsed,
                                                        defaultValue: `منذ ${item.days_elapsed} يوم`,
                                                    })}
                                                </span>
                                            </p>
                                        </div>

                                        <div className="flex shrink-0 flex-wrap items-center gap-2">
                                            <span className="me-1 text-sm font-bold text-text-primary tabular-nums" dir="auto">
                                                {formatMoney(item.estimated_value)}
                                            </span>
                                            {waHref ? (
                                                <a
                                                    href={waHref}
                                                    target="_blank"
                                                    rel="noopener noreferrer"
                                                    className="inline-flex min-h-9 items-center gap-1.5 rounded-control border border-emerald-300 bg-emerald-50 px-3 py-1.5 text-xs font-semibold text-emerald-800 transition-colors hover:bg-emerald-100 dark:border-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-200"
                                                >
                                                    <MessageCircle size={14} aria-hidden="true" />
                                                    <span>{t('mining.actions.whatsapp', 'واتساب')}</span>
                                                </a>
                                            ) : (
                                                <span className="rounded-control border border-border bg-surface-subtle px-2.5 py-1.5 text-xs text-text-muted">
                                                    {t('mining.row.no_phone', 'بدون رقم هاتف')}
                                                </span>
                                            )}
                                            {item.outreach_status === 'pending' && (
                                                <Button
                                                    type="button"
                                                    size="sm"
                                                    disabled={isPending}
                                                    onClick={() => handleMarkStatus(item, 'contacted')}
                                                >
                                                    {t('mining.actions.mark_contacted', 'تم التواصل')}
                                                </Button>
                                            )}
                                            <Link
                                                to={`/appointments?patient_id=${item.patient_id}&action=new`}
                                                className="inline-flex min-h-9 items-center gap-1 rounded-control border border-border bg-surface-subtle px-2.5 py-1.5 text-xs font-medium text-text-primary transition-colors hover:bg-surface-hover"
                                            >
                                                <CalendarPlus size={14} aria-hidden="true" />
                                                <span>{t('mining.actions.book', 'حجز')}</span>
                                            </Link>
                                            {item.outreach_status !== 'dismissed' && item.outreach_status !== 'converted' && (
                                                <button
                                                    type="button"
                                                    disabled={isPending}
                                                    onClick={() => handleMarkStatus(item, 'dismissed')}
                                                    title={t('mining.actions.dismiss', 'استبعاد')}
                                                    aria-label={t('mining.actions.dismiss', 'استبعاد')}
                                                    className="inline-flex h-9 w-9 items-center justify-center rounded-control border border-border text-text-muted transition-colors hover:bg-red-50 hover:text-red-700 dark:hover:bg-red-950/30"
                                                >
                                                    <X size={14} aria-hidden="true" />
                                                </button>
                                            )}
                                        </div>
                                    </article>
                                );
                            })}
                        </div>
                    )}
                </>
            )}
        </div>
    );
}
