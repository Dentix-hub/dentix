import { memo } from 'react';
import { ArrowUpRight, Scale, TrendingDown, Wallet } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Button, Card } from '@/shared/ui';

function formatPositionCurrency(amount, language) {
    const normalized = String(language || '').toLowerCase();
    const locale = normalized.startsWith('ar') ? 'ar-EG' : 'en-EG';
    return new Intl.NumberFormat(locale, {
        style: 'currency',
        currency: 'EGP',
        minimumFractionDigits: 0,
        maximumFractionDigits: 2,
    }).format(amount);
}

const PositionMetric = memo(({ label, meta, value, icon: Icon, valueClassName, iconClassName, testId, metricKey }) => (
    <div
        data-testid={testId}
        data-metric={metricKey}
        className="flex min-w-0 flex-col justify-between rounded-card border border-border bg-surface-subtle p-4"
    >
        <div className="flex items-start justify-between gap-2">
            <span className="min-w-0 break-words text-xs font-medium text-text-secondary sm:text-sm">
                {label}
            </span>
            <span className={`inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-control border ${iconClassName}`}>
                <Icon size={16} aria-hidden="true" />
            </span>
        </div>
        <div className="mt-3 min-w-0">
            <strong
                className={`block min-w-0 break-words text-xl font-bold tracking-tight tabular-nums sm:text-2xl ${valueClassName}`}
                dir="auto"
            >
                {value}
            </strong>
            <span className="mt-1 block break-words text-xs text-text-muted">
                {meta}
            </span>
        </div>
    </div>
));
PositionMetric.displayName = 'PositionMetric';

const PatientPositionCard = memo(({
    grossReceivables,
    patientCreditLiabilities,
    netPosition,
    canOpenAccounts = false,
    onOpenAccounts,
}) => {
    const { t, i18n } = useTranslation();
    const language = i18n.resolvedLanguage || i18n.language || 'ar';

    return (
        <section
            data-testid="dashboard-patient-position-card"
            aria-label={t('dashboard.patient_position.title')}
            className="min-w-0"
        >
        <Card className="min-w-0">
            <div className="mb-4 flex min-w-0 flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                    <h3 className="flex min-w-0 items-center gap-2 text-base font-semibold text-text-primary sm:text-lg">
                        <Scale size={18} className="shrink-0 text-primary-700 dark:text-primary-400" aria-hidden="true" />
                        <span className="min-w-0 break-words">{t('dashboard.patient_position.title')}</span>
                    </h3>
                    <p className="mt-0.5 break-words text-xs text-text-secondary sm:text-sm">
                        {t('dashboard.patient_position.subtitle')}
                    </p>
                </div>
                {canOpenAccounts && onOpenAccounts && (
                    <Button
                        variant="ghost"
                        size="sm"
                        onClick={onOpenAccounts}
                        className="shrink-0"
                    >
                        <span>{t('dashboard.patient_position.view_accounts')}</span>
                        <ArrowUpRight size={15} className="ms-1 rtl:rotate-180" aria-hidden="true" />
                    </Button>
                )}
            </div>

            <div className="grid min-w-0 grid-cols-1 gap-3 md:grid-cols-3 md:gap-4">
                <PositionMetric
                    testId="dashboard-patient-position-gross-receivables"
                    metricKey="gross_receivables"
                    label={t('dashboard.patient_position.gross_receivables')}
                    meta={t('dashboard.patient_position.gross_receivables_meta')}
                    value={formatPositionCurrency(grossReceivables, language)}
                    icon={TrendingDown}
                    iconClassName="bg-amber-50 border-amber-200/70 text-amber-800 dark:bg-amber-950/50 dark:border-amber-800/60 dark:text-amber-300"
                    valueClassName={grossReceivables > 0 ? 'text-amber-700 dark:text-amber-400' : 'text-text-primary'}
                />
                <PositionMetric
                    testId="dashboard-patient-position-credit-liabilities"
                    metricKey="patient_credit_liabilities"
                    label={t('dashboard.patient_position.patient_credit_liabilities')}
                    meta={t('dashboard.patient_position.patient_credit_liabilities_meta')}
                    value={formatPositionCurrency(patientCreditLiabilities, language)}
                    icon={Wallet}
                    iconClassName="bg-emerald-50 border-emerald-200/70 text-emerald-700 dark:bg-emerald-950/50 dark:border-emerald-800/60 dark:text-emerald-300"
                    valueClassName={patientCreditLiabilities > 0 ? 'text-emerald-700 dark:text-emerald-400' : 'text-text-primary'}
                />
                <PositionMetric
                    testId="dashboard-patient-position-net-position"
                    metricKey="net_position"
                    label={t('dashboard.patient_position.net_position')}
                    meta={t('dashboard.patient_position.net_position_meta')}
                    value={formatPositionCurrency(netPosition, language)}
                    icon={Scale}
                    iconClassName="bg-primary-50 border-primary-200/70 text-primary-700 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-300"
                    valueClassName={netPosition < 0 ? 'text-emerald-700 dark:text-emerald-400' : 'text-text-primary'}
                />
            </div>
        </Card>
        </section>
    );
});
PatientPositionCard.displayName = 'PatientPositionCard';

export default PatientPositionCard;
