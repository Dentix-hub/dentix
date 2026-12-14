import { useTranslation } from 'react-i18next';
import {
    DollarSign,
    Receipt,
    FlaskConical,
    Users,
} from 'lucide-react';

/**
 * Accessible, semantic badge for financial event types (§17 MASTER_SPEC, `FIN-ACT-005`).
 */
export default function ActivityTypeBadge({ sourceType, direction }) {
    const { t } = useTranslation();

    const config = {
        payment: {
            label: t('finance.activity.type_payment', 'دفعة مريض'),
            icon: DollarSign,
            className: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 border-emerald-500/20',
        },
        expense: {
            label: t('finance.activity.type_expense', 'مصروف عيادة'),
            icon: Receipt,
            className: 'bg-surface-subtle text-text-secondary border-border',
        },
        lab: {
            label: t('finance.activity.type_lab', 'معمل أسنان'),
            icon: FlaskConical,
            className: 'bg-surface-subtle text-text-secondary border-border',
        },
        salary: {
            label: t('finance.activity.type_salary', 'راتب موظف'),
            icon: Users,
            className: 'bg-surface-subtle text-text-secondary border-border',
        },
    };

    const current = config[sourceType] || {
        label: sourceType,
        icon: DollarSign,
        className: 'bg-muted text-text-secondary border-border',
    };

    const Icon = current.icon;
    const isInflow = direction === 'inflow';

    return (
        <span className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-xs font-semibold border ${current.className}`}>
            <Icon className="w-3 h-3" aria-hidden="true" />
            <span>{current.label}</span>
            <span className="text-[10px] opacity-75 font-mono tabular-nums">
                ({isInflow ? '+' : '−'})
            </span>
        </span>
    );
}
