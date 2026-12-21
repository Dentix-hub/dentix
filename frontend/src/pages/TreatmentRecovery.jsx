import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
    CalendarPlus,
    CheckCircle2,
    Home,
    MessageCircle,
    TrendingUp,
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

function renderTemplate(template, item) {
    return String(template || '')
        .replaceAll('{patient_name}', item.patient_name || '')
        .replaceAll('{procedure}', item.procedure_code || '');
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

export default function TreatmentRecovery() {
    const { t, i18n } = useTranslation();
    const uiLanguage = i18n?.resolvedLanguage || i18n?.language || 'ar';
    const isArabic = String(uiLanguage).toLowerCase().startsWith('ar');

    const [ruleFilter, setRuleFilter] = useState('all');
    const [statusFilter, setStatusFilter] = useState('active');
    const [template, setTemplate] = useState(() =>
        isArabic ? DEFAULT_TEMPLATE_AR : DEFAULT_TEMPLATE_EN,
    );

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

    const formatMoney = (value) => formatDashboardCurrency(value || 0, uiLanguage);

    const handleMarkStatus = async (item, nextStatus) => {
        try {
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
                        <label
                            htmlFor="mining-wa-template"
                            className="block text-xs font-semibold text-text-primary"
                        >
                            {t('mining.template.label', 'قالب رسالة واتساب (قابل للتعديل)')}
                        </label>
                        <textarea
                            id="mining-wa-template"
                            rows={2}
                            value={template}
                            onChange={(e) => setTemplate(e.target.value)}
                            className="w-full rounded-control border border-border bg-input p-2.5 text-sm text-text-primary outline-none focus:border-focus focus:ring-1 focus:ring-focus"
                        />
                        <p className="text-xs text-text-muted">
                            {t(
                                'mining.template.placeholders',
                                'المتغيرات المتاحة: {patient_name} و {procedure}',
                            )}
                        </p>
                    </Card>

                    <div className="flex flex-wrap items-center justify-between gap-3">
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

                    {candidates.length === 0 ? (
                        <EmptyState
                            title={t('mining.page.empty_title', 'لا توجد حالات مطابقة حالياً')}
                            description={t(
                                'mining.page.empty_desc',
                                'جرّب تغيير الفلتر أو مراجعة المدة الزمنية المحددة.',
                            )}
                            icon={CheckCircle2}
                        />
                    ) : (
                        <div className="space-y-2.5" data-testid="mining-candidates-list">
                            {candidates.map((item) => {
                                const renderedMessage = renderTemplate(template, item);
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
                                                <span className="rounded-control border border-border bg-surface-subtle px-2 py-0.5 text-xs font-medium text-text-secondary">
                                                    {t(`mining.rules.${item.rule_key}`, item.rule_key)}
                                                </span>
                                            </div>
                                            <p className="flex flex-wrap items-center gap-x-3 gap-y-0.5 text-xs text-text-secondary">
                                                <span dir="auto">{item.procedure_code}</span>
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
                                            {waHref && (
                                                <a
                                                    href={waHref}
                                                    target="_blank"
                                                    rel="noopener noreferrer"
                                                    className="inline-flex min-h-9 items-center gap-1.5 rounded-control border border-emerald-300 bg-emerald-50 px-3 py-1.5 text-xs font-semibold text-emerald-800 transition-colors hover:bg-emerald-100 dark:border-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-200"
                                                >
                                                    <MessageCircle size={14} aria-hidden="true" />
                                                    <span>{t('mining.actions.whatsapp', 'واتساب')}</span>
                                                </a>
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
