import { useId, useState } from 'react';
import { Bot, ChevronDown, Database } from 'lucide-react';
import { useTranslation } from 'react-i18next';

const SOURCE_KEYS = new Map([
    ['user_repository:tenant_rows', 'staff'],
    ['patient_service:bilateral_balance_aggregate', 'balances'],
    ['appointment_repository:tenant_visible_rows', 'appointments'],
    ['analytics_service:clinic_summary', 'clinic'],
    ['finance_summary_v2:current_patient_debt', 'debt'],
    ['pricing_service:default_price_list', 'prices'],
]);

function SourceDetails({ source, id }) {
    const { t, i18n } = useTranslation();
    const label = SOURCE_KEYS.get(source.source);
    const period = typeof source.period === 'string' ? source.period
        : Object.values(source.period || {}).filter(Boolean).join(' / ');
    const date = source.retrievedAt && new Date(source.retrievedAt);
    const fields = [
        ['source', label ? t(`ai_chat.source_names.${label}`) : source.source],
        ['period', period === 'all_time_as_of_now' ? t('ai_chat.all_time') : period],
        ['policy', source.policy && t(`ai_chat.source_policies.${source.policy}`, { defaultValue: source.policy })],
        ['retrieved_at', date && Number.isFinite(date.getTime())
            ? <time dateTime={source.retrievedAt}>{date.toLocaleString(i18n.language, { dateStyle: 'medium', timeStyle: 'short' })}</time>
            : source.retrievedAt],
    ];
    return (
        <dl id={id} data-testid="ai-read-provenance" className="mb-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 rounded-control bg-surface-subtle p-2 text-xs leading-relaxed text-text-secondary">
            {fields.filter(([, value]) => value).map(([key, value]) => (
                <div key={key} className="contents">
                    <dt>{t(`ai_chat.provenance.${key}`)}</dt>
                    <dd className="min-w-0 text-text-primary [overflow-wrap:anywhere]"><bdi>{value}</bdi></dd>
                </div>
            ))}
        </dl>
    );
}

// Group the integer part without converting server decimals to floats.
const groupAmount = amount => amount.replace(/^-?\d+/, whole => whole.replace(/\B(?=(\d{3})+(?!\d))/g, ','));

function BalanceList({ list }) {
    const { t } = useTranslation();
    const [expanded, setExpanded] = useState(false);
    const preview = 4;
    return (
        <div className="text-sm text-text-primary tabular-nums">
            <div className="mb-1 font-semibold">{list.heading}</div>
            <div className="flex flex-wrap items-baseline justify-between gap-x-2 pb-2">
                <span className="text-xs text-text-secondary">{t('ai_chat.total_outstanding')}</span>
                <bdi className="font-bold text-primary-700 dark:text-primary-300">{groupAmount(list.total)}</bdi>
            </div>
            <ul>
                {(expanded ? list.rows : list.rows.slice(0, preview)).map((row, index) => (
                    <li key={index} className="flex flex-wrap items-baseline justify-between gap-x-2 border-t border-border py-2">
                        <span className="min-w-0 flex-1 [overflow-wrap:anywhere]"><bdi>{row.name}</bdi></span>
                        <bdi className="max-w-full font-medium [overflow-wrap:anywhere]">{groupAmount(row.amount)}</bdi>
                    </li>
                ))}
            </ul>
            {list.rows.length > preview && (
                <button type="button" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}
                    className="flex min-h-10 w-full items-center justify-center gap-1 rounded-control text-xs font-medium text-primary-700 hover:bg-surface-hover dark:text-primary-300">
                    {expanded ? t('ai_chat.show_less') : t('ai_chat.show_more_balances', { available: list.rows.length })}
                    <ChevronDown size={14} className={expanded ? 'rotate-180' : ''} aria-hidden="true" />
                </button>
            )}
        </div>
    );
}

export default function AssistantReply({ message, children }) {
    const { t } = useTranslation();
    const [open, setOpen] = useState(false);
    const id = useId();
    const source = message.provenance;
    const hasSource = source && (source.source || source.policy || source.retrievedAt || source.period);
    const warnings = [];
    if (source) {
        for (const key of ['missing', 'redacted', 'unavailable']) {
            const fields = source[key] || [];
            const label = t(`ai_chat.provenance.${key}`);
            if (fields.length) warnings.push(`${label}: ${[...new Set(fields)].join(', ')}`);
            else if ((source.status === key || (key === 'redacted' && source.status === 'permission_redacted'))
                && !message.body?.includes(label)) warnings.push(label);
        }
        if (source.status === 'ambiguous') warnings.push(t('ai_chat.needs_selection'));
    }
    return (
        <>
            <div className="mb-1.5 flex items-center gap-1.5 text-xs font-semibold text-primary-700 dark:text-primary-300">
                <Bot size={14} aria-hidden="true" />
                <span>{t('ai_chat.chat.assistant_label')}</span>
                {hasSource && (
                    <button type="button" data-testid="ai-source-toggle" aria-expanded={open} aria-controls={open ? id : undefined}
                        onClick={() => setOpen(!open)}
                        className="-my-1 ms-auto flex min-h-9 items-center gap-1 rounded-control px-2 font-medium text-text-secondary hover:bg-surface-hover focus-visible:ring-2 focus-visible:ring-primary">
                        <Database size={13} aria-hidden="true" />
                        {t('ai_chat.provenance.source')}
                        <ChevronDown size={13} className={open ? 'rotate-180' : ''} aria-hidden="true" />
                    </button>
                )}
            </div>
            {open && hasSource && <SourceDetails source={source} id={id} />}
            {warnings.length > 0 && (
                <p className="mb-2 text-xs leading-relaxed text-amber-800 dark:text-amber-200 [overflow-wrap:anywhere]">{warnings.join(' · ')}</p>
            )}
            {message.balanceList ? <BalanceList list={message.balanceList} /> : children}
        </>
    );
}
