import { useTranslation } from 'react-i18next';
import { Calculator } from 'lucide-react';
import Money from '../../components/Money';
import ScopeBadge from '../../components/ScopeBadge';

/**
 * Visual compensation equation explaining doctor entitlement derivation (§15 MASTER_SPEC).
 * `fixedSalary` remains the configured monthly rule; `totalDue` is authoritative
 * for the selected period, so the displayed fixed component is derived from it.
 */
export default function DoctorCompensationEquation({
    collected = 0,
    labCost = 0,
    commissionPercent = 0,
    postedCommission,
    fixedSalaryPeriod,
    fixedSalary = 0,
    totalDue = 0,
}) {
    const { t } = useTranslation();

    const commissionBase = Math.max(0, Number(collected || 0) - Number(labCost || 0));
    const isPosted = postedCommission != null;
    const commissionAmount = isPosted ? postedCommission : Number(((commissionBase * (Number(commissionPercent || 0) / 100)) || 0).toFixed(2));
    const authoritativeTotal = Number(totalDue || 0);
    const periodFixedSalary = fixedSalaryPeriod ?? (authoritativeTotal > 0
        ? Math.max(0, Number((authoritativeTotal - commissionAmount).toFixed(2)))
        : Math.max(0, Number(fixedSalary || 0)));

    return (
        <div className="p-5 rounded-card border border-border bg-card space-y-4">
            <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2 text-text-primary font-bold text-xs">
                    <Calculator className="w-4 h-4 text-primary" aria-hidden="true" />
                    <span>{t('finance.compensation.equation_title', 'معادلة احتساب مستحقات الطبيب للفترة')}</span>
                </div>
                <ScopeBadge scope="period" />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 divide-y sm:divide-y-0 lg:divide-x rtl:lg:divide-x-reverse divide-border overflow-hidden rounded-card border border-border bg-surface-subtle/40">
                <div className="p-3.5 space-y-1 text-center">
                    <span className="text-[11px] font-semibold text-text-secondary block">
                        {t('finance.metrics.collected', 'المحصل')}
                    </span>
                    <Money amount={collected} size="sm" tone="positive" />
                </div>
                <div className="p-3.5 space-y-1 text-center">
                    <span className="text-[11px] font-semibold text-text-secondary block">
                        {!isPosted && <span className="me-1 text-text-muted" aria-hidden="true">−</span>}
                        {t('finance.expenses.lab_order_costs', 'تكلفة طلبات المعمل')}
                    </span>
                    <Money amount={labCost} size="sm" />
                </div>
                <div className="p-3.5 space-y-1 text-center bg-primary/5">
                    <span className="text-[11px] font-semibold text-primary block tabular-nums">
                        {!isPosted && <span className="me-1 text-text-muted" aria-hidden="true">=</span>}
                        {t('finance.compensation.commission_calc', 'العمولة')} {!isPosted && `(${commissionPercent}%)`}
                    </span>
                    <div data-testid="doctor-period-commission"><Money amount={commissionAmount} size="sm" /></div>
                </div>
                <div className="p-3.5 space-y-1 text-center">
                    <span className="text-[11px] font-semibold text-text-secondary block">
                        <span className="me-1 text-text-muted" aria-hidden="true">+</span>
                        {t('finance.compensation.fixed_salary', 'الراتب الثابت')}
                    </span>
                    <Money amount={periodFixedSalary} size="sm" />
                </div>
            </div>

            <div className="pt-3 border-t border-border flex items-center justify-between">
                <span className="text-xs font-bold text-text-secondary">
                    {t('finance.compensation.total_entitlement', 'إجمالي المستحقات النهائية للطبيب')}
                </span>
                <div className="flex items-center gap-2">
                    <Money
                        amount={totalDue}
                        size="xl"
                        tone={authoritativeTotal > 0 ? 'warning' : 'neutral'}
                    />
                </div>
            </div>
        </div>
    );
}
