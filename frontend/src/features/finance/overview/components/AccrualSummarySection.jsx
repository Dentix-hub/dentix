import { useTranslation } from 'react-i18next';
import { AlertTriangle, CheckCircle2, Scale, Banknote } from 'lucide-react';
import Money from '../../components/Money';

/**
 * Displays server-owned accrual_view alongside the independent cash_view.
 * Zero financial calculations are performed in the browser.
 */
export default function AccrualSummarySection({
    accrualView = null,
    cashView = null,
    isLoading = false,
    currency = 'EGP',
}) {
    const { t } = useTranslation();

    if (isLoading) {
        return (
            <section
                aria-label={t('finance.accrual.section_title', 'نتيجة الأساس الاستحقاقي مقابل النقدي')}
                className="rounded-card border border-border bg-card p-5 animate-pulse space-y-4"
            >
                <div className="flex items-center justify-between gap-2">
                    <div className="h-5 w-52 bg-muted rounded" />
                    <div className="h-6 w-24 bg-muted rounded-full" />
                </div>
                <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
                    {Array.from({ length: 4 }).map((_, idx) => (
                        <div key={idx} className="h-16 bg-muted/60 rounded-control" />
                    ))}
                </div>
            </section>
        );
    }

    if (!accrualView) {
        return null;
    }

    const isVerified = accrualView.result_status === 'verified' && !accrualView.has_reconciliation_gaps;
    const unknownCostCount = Number(accrualView.unknown_cost_count ?? 0);
    const reconciliationGaps = Array.isArray(accrualView.reconciliation_gaps)
        ? accrualView.reconciliation_gaps
        : [];
    const showWarning = unknownCostCount > 0 || Boolean(accrualView.has_reconciliation_gaps);
    const operatingExpenses = accrualView.operating_expenses ?? accrualView.expenses ?? 0;

    return (
        <section
            aria-label={t('finance.accrual.section_title', 'نتيجة الأساس الاستحقاقي مقابل النقدي')}
            className="rounded-card border border-border bg-card p-5 space-y-5"
            data-testid="accrual-summary-section"
        >
            <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
                <div className="flex items-start gap-2.5">
                    <Scale className="w-5 h-5 text-primary-700 dark:text-primary-400 shrink-0 mt-0.5" aria-hidden="true" />
                    <div>
                        <h2 className="text-sm sm:text-base font-bold text-text-primary">
                            {t('finance.accrual.section_title', 'نتيجة الأساس الاستحقاقي مقابل النقدي')}
                        </h2>
                        <p className="text-xs text-text-secondary mt-0.5">
                            {t(
                                'finance.accrual.section_subtitle',
                                'تُعرض التكاليف الاستحقاقية (المعامل المستحقة واستهلاك المواد الفعلي) بشكل مستقل عن المدفوعات النقدية ومشتريات المخزون.',
                            )}
                        </p>
                    </div>
                </div>

                <span
                    data-testid="accrual-status-badge"
                    className={`inline-flex items-center gap-1.5 self-start sm:self-auto rounded-full px-3 py-1 text-xs font-bold border ${
                        isVerified
                            ? 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-900/60 dark:bg-emerald-950/40 dark:text-emerald-300'
                            : 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-300'
                    }`}
                >
                    {isVerified ? (
                        <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />
                    ) : (
                        <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />
                    )}
                    <span>
                        {isVerified
                            ? t('finance.accrual.status_verified', 'موثّق')
                            : t('finance.accrual.status_incomplete', 'غير مكتمل / تقديري')}
                    </span>
                </span>
            </div>

            {showWarning && (
                <div
                    role="status"
                    data-testid="accrual-reconciliation-warning"
                    className="rounded-control border border-amber-200 bg-amber-50/80 dark:border-amber-900/60 dark:bg-amber-950/30 p-3.5 flex items-start gap-2.5 text-amber-900 dark:text-amber-200"
                >
                    <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5 text-amber-600 dark:text-amber-400" aria-hidden="true" />
                    <div className="space-y-1 text-xs leading-5">
                        <p className="font-bold">
                            {t(
                                'finance.accrual.warning_title',
                                'نتيجة الاستحقاق غير مكتملة ولا تُعد موثّقة بالكامل',
                            )}
                        </p>
                        {unknownCostCount > 0 && (
                            <p>
                                {t(
                                    'finance.accrual.warning_unknown_costs',
                                    'توجد {{count}} حركة استهلاك مواد تاريخية بتكلفة وحدة غير معروفة أو نسبة تعبئة قديمة، ولم يتم تخمينها.',
                                    { count: unknownCostCount },
                                )}
                            </p>
                        )}
                        {reconciliationGaps.length > 0 && (
                            <p>
                                {t(
                                    'finance.accrual.warning_gaps',
                                    'عدد فجوات التسوية المفتوحة: {{count}}.',
                                    { count: reconciliationGaps.length },
                                )}
                            </p>
                        )}
                    </div>
                </div>
            )}

            <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-stretch">
                <div
                    data-testid="accrual-net-result"
                    className="lg:col-span-4 rounded-control border border-primary/25 bg-surface-subtle/40 p-4 flex flex-col justify-between gap-2"
                >
                    <span className="text-xs font-semibold text-text-secondary">
                        {t('finance.accrual.net_accrual_result', 'صافي النتيجة الاستحقاقية')}
                    </span>
                    <Money
                        amount={accrualView.net_accrual_result ?? 0}
                        currency={currency}
                        size="2xl"
                        colored
                        maximumFractionDigits={2}
                    />
                    <span className="text-[11px] text-text-secondary">
                        {t(
                            'finance.accrual.net_accrual_hint',
                            'صافي الإنتاج − مستحقات الأطباء والموظفين − مصروفات التشغيل − معامل مستحقة − تكلفة المواد المستهلكة',
                        )}
                    </span>
                </div>

                <div className="lg:col-span-8 grid grid-cols-2 sm:grid-cols-3 gap-3">
                    <div data-testid="accrual-net-production" className="rounded-control border border-border p-3 space-y-1">
                        <span className="block text-xs text-text-secondary">
                            {t('finance.accrual.net_production', 'صافي الإنتاج')}
                        </span>
                        <Money amount={accrualView.net_production ?? 0} currency={currency} size="md" maximumFractionDigits={2} />
                    </div>
                    <div data-testid="accrual-incurred-lab-costs" className="rounded-control border border-border p-3 space-y-1">
                        <span className="block text-xs text-text-secondary">
                            {t('finance.accrual.incurred_lab_costs', 'تكاليف معامل مستحقة')}
                        </span>
                        <Money amount={accrualView.incurred_lab_costs ?? 0} currency={currency} size="md" maximumFractionDigits={2} />
                    </div>
                    <div data-testid="accrual-material-cogs" className="rounded-control border border-border p-3 space-y-1">
                        <span className="block text-xs text-text-secondary">
                            {t('finance.accrual.material_cogs', 'تكلفة المواد المستهلكة')}
                        </span>
                        <Money amount={accrualView.material_cogs ?? 0} currency={currency} size="md" maximumFractionDigits={2} />
                    </div>
                    <div data-testid="accrual-operating-expenses" className="rounded-control border border-border p-3 space-y-1">
                        <span className="block text-xs text-text-secondary">
                            {t('finance.accrual.operating_expenses', 'مصروفات تشغيلية')}
                        </span>
                        <Money amount={operatingExpenses} currency={currency} size="md" maximumFractionDigits={2} />
                    </div>
                    <div data-testid="accrual-doctor-dues" className="rounded-control border border-border p-3 space-y-1">
                        <span className="block text-xs text-text-secondary">
                            {t('finance.accrual.doctor_dues_accrued', 'مستحقات أطباء')}
                        </span>
                        <Money amount={accrualView.doctor_dues_accrued ?? 0} currency={currency} size="md" maximumFractionDigits={2} />
                    </div>
                    <div data-testid="accrual-staff-dues" className="rounded-control border border-border p-3 space-y-1">
                        <span className="block text-xs text-text-secondary">
                            {t('finance.accrual.staff_dues_accrued', 'مستحقات موظفين')}
                        </span>
                        <Money amount={accrualView.staff_dues_accrued ?? 0} currency={currency} size="md" maximumFractionDigits={2} />
                    </div>
                </div>
            </div>

            <div
                data-testid="accrual-excluded-stock-purchases"
                className="flex flex-wrap items-center justify-between gap-2 rounded-control border border-dashed border-border px-3.5 py-2 text-xs text-text-secondary"
            >
                <span>
                    {t(
                        'finance.accrual.excluded_stock_purchases',
                        'مشتريات مخزون مرتبطة مستبعدة من الاستحقاق (لمنع التكرار مع تكلفة الاستهلاك)',
                    )}
                </span>
                <Money
                    amount={accrualView.excluded_inventory_purchase_expenses ?? 0}
                    currency={currency}
                    size="sm"
                    maximumFractionDigits={2}
                />
            </div>

            {cashView && (
                <div
                    data-testid="cash-view-summary"
                    className="rounded-control border border-border bg-muted/20 p-3.5 space-y-2.5"
                >
                    <div className="flex items-center gap-2 text-xs font-bold text-text-primary">
                        <Banknote className="w-4 h-4 text-text-muted" aria-hidden="true" />
                        <span>{t('finance.accrual.cash_view_title', 'الحركة النقدية المستقلة (الأساس النقدي)')}</span>
                    </div>
                    <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
                        <div data-testid="cash-external-collections" className="space-y-0.5">
                            <span className="block text-text-secondary">
                                {t('finance.accrual.cash_collections', 'صافي التحصيل الخارجي')}
                            </span>
                            <Money amount={cashView.external_collections_net ?? 0} currency={currency} size="sm" maximumFractionDigits={2} />
                        </div>
                        <div data-testid="cash-lab-payments" className="space-y-0.5">
                            <span className="block text-text-secondary">
                                {t('finance.accrual.cash_lab_payments', 'مدفوعات المعامل النقدية')}
                            </span>
                            <Money amount={cashView.lab_payments ?? 0} currency={currency} size="sm" maximumFractionDigits={2} />
                        </div>
                        <div data-testid="cash-expenses" className="space-y-0.5">
                            <span className="block text-text-secondary">
                                {t('finance.accrual.cash_expenses', 'إجمالي المصروفات النقدية')}
                            </span>
                            <Money amount={cashView.expenses ?? 0} currency={currency} size="sm" maximumFractionDigits={2} />
                        </div>
                        <div data-testid="cash-net-movement" className="space-y-0.5">
                            <span className="block text-text-secondary">
                                {t('finance.accrual.cash_net_movement', 'صافي الحركة النقدية')}
                            </span>
                            <Money amount={cashView.net_cash_movement ?? 0} currency={currency} size="sm" colored maximumFractionDigits={2} />
                        </div>
                    </div>
                </div>
            )}
        </section>
    );
}
