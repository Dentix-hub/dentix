import { memo, useId } from 'react';
import { useTranslation } from 'react-i18next';
import { Card } from '@/shared/ui';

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

const PositionRow = memo(({
    label,
    meta,
    metaId,
    value,
    valueClassName,
    testId,
    metricKey,
    emphasize = false,
}) => (
    <div
        data-testid={testId}
        data-metric={metricKey}
        aria-describedby={metaId}
        title={meta}
        className={`flex min-w-0 items-baseline justify-between gap-3 ${
            emphasize
                ? 'mt-1.5 border-t border-border pt-2'
                : 'py-1'
        }`}
    >
        <dt
            className={`min-w-0 flex-1 break-words ${
                emphasize
                    ? 'text-xs font-semibold text-text-primary sm:text-sm'
                    : 'text-xs font-medium text-text-secondary'
            }`}
        >
            {label}
        </dt>
        <dd
            className={`max-w-[60%] shrink-0 break-words text-end tabular-nums ${
                emphasize
                    ? 'text-sm font-bold sm:text-base'
                    : 'text-sm font-semibold'
            } ${valueClassName}`}
            dir="auto"
        >
            <strong className={emphasize ? 'font-bold' : 'font-semibold'}>
                {value}
            </strong>
        </dd>
    </div>
));
PositionRow.displayName = 'PositionRow';

const PatientPositionCard = memo(({
    grossReceivables,
    patientCreditLiabilities,
    netPosition,
    canOpenAccounts = false,
    onOpenAccounts,
}) => {
    const { t, i18n } = useTranslation();
    const language = i18n.resolvedLanguage || i18n.language || 'ar';
    const baseId = useId();
    const subtitleId = `${baseId}-subtitle`;

    const rows = [
        {
            testId: 'dashboard-patient-position-gross-receivables',
            metricKey: 'gross_receivables',
            metaId: `${baseId}-gross-meta`,
            label: t('dashboard.patient_position.gross_receivables'),
            meta: t('dashboard.patient_position.gross_receivables_meta'),
            value: formatPositionCurrency(grossReceivables, language),
            valueClassName: grossReceivables > 0 ? 'text-amber-700 dark:text-amber-400' : 'text-text-primary',
            emphasize: false,
        },
        {
            testId: 'dashboard-patient-position-credit-liabilities',
            metricKey: 'patient_credit_liabilities',
            metaId: `${baseId}-credit-meta`,
            label: t('dashboard.patient_position.patient_credit_liabilities'),
            meta: t('dashboard.patient_position.patient_credit_liabilities_meta'),
            value: formatPositionCurrency(patientCreditLiabilities, language),
            valueClassName: patientCreditLiabilities > 0 ? 'text-emerald-700 dark:text-emerald-400' : 'text-text-primary',
            emphasize: false,
        },
        {
            testId: 'dashboard-patient-position-net-position',
            metricKey: 'net_position',
            metaId: `${baseId}-net-meta`,
            label: t('dashboard.patient_position.net_position'),
            meta: t('dashboard.patient_position.net_position_meta'),
            value: formatPositionCurrency(netPosition, language),
            valueClassName: netPosition < 0 ? 'text-emerald-700 dark:text-emerald-400' : 'text-text-primary',
            emphasize: true,
        },
    ];

    return (
        <section
            data-testid="dashboard-patient-position-card"
            aria-label={t('dashboard.patient_position.title')}
            aria-describedby={subtitleId}
            className="min-w-0"
        >
            <Card className="min-w-0">
                <div className="mb-2 flex min-w-0 flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
                    <h3 className="min-w-0 break-words text-base font-semibold text-text-primary">
                        {t('dashboard.patient_position.title')}
                    </h3>
                    {canOpenAccounts && onOpenAccounts && (
                        <button
                            type="button"
                            onClick={onOpenAccounts}
                            className="min-h-10 shrink-0 rounded-control text-xs font-medium text-primary-700 dark:text-primary-300 transition-colors duration-fast hover:text-primary-hover hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-2 focus-visible:ring-offset-surface"
                        >
                            {t('dashboard.patient_position.view_accounts')}
                        </button>
                    )}
                </div>

                <dl className="min-w-0 space-y-0.5">
                    {rows.map((row) => (
                        <PositionRow key={row.metricKey} {...row} />
                    ))}
                </dl>

                <details className="mt-2 min-w-0 text-xs text-text-secondary">
                    <summary className="w-fit cursor-pointer select-none rounded-control font-medium text-text-muted transition-colors duration-fast hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus focus-visible:ring-offset-2 focus-visible:ring-offset-surface">
                        {t('common.details', 'Details')}
                    </summary>
                    <div className="mt-2 space-y-1.5 rounded-control bg-surface-subtle p-2.5 leading-relaxed text-text-secondary">
                        <p id={subtitleId} className="break-words">
                            {t('dashboard.patient_position.subtitle')}
                        </p>
                        <ul className="space-y-1 text-text-muted">
                            {rows.map((row) => (
                                <li key={row.metricKey} className="break-words">
                                    <span className="font-medium text-text-secondary">
                                        {row.label}:
                                    </span>{' '}
                                    <span id={row.metaId}>{row.meta}</span>
                                </li>
                            ))}
                        </ul>
                    </div>
                </details>
            </Card>
        </section>
    );
});
PatientPositionCard.displayName = 'PatientPositionCard';

export default PatientPositionCard;
