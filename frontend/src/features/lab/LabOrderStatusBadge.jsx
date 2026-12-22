import { CheckCircle2, Clock, FlaskConical, XCircle } from 'lucide-react';
import { useTranslation } from 'react-i18next';

const LEGACY_ALIAS_MAP = {
    sent: 'in_progress',
    sent_to_lab: 'in_progress',
    ready: 'completed',
    received: 'completed',
};

export const normalizeLabOrderStatus = (value) => {
    if (!value) return 'pending';
    const raw = String(value).trim().toLowerCase().replace(/[\s-]+/g, '_');
    return LEGACY_ALIAS_MAP[raw] || raw || 'pending';
};

const STATUS_BADGE_CONFIG = {
    pending: {
        className: 'bg-amber-700 text-white dark:bg-amber-600',
        Icon: Clock,
        labelKey: 'patientDetails.lab_orders.status.pending',
        fallbackLabel: 'معلق',
    },
    in_progress: {
        className: 'bg-blue-600 text-white dark:bg-blue-500',
        Icon: Clock,
        labelKey: 'patientDetails.lab_orders.status.in_progress',
        fallbackLabel: 'جاري',
    },
    try_in: {
        className: 'bg-indigo-600 text-white dark:bg-indigo-500',
        Icon: FlaskConical,
        labelKey: 'patientDetails.lab_orders.status.try_in',
        fallbackLabel: 'تجربة',
    },
    completed: {
        className: 'bg-emerald-700 text-white dark:bg-emerald-600',
        Icon: CheckCircle2,
        labelKey: 'patientDetails.lab_orders.status.completed',
        fallbackLabel: 'مكتمل',
    },
    delivered: {
        className: 'bg-teal-700 text-white dark:bg-teal-600',
        Icon: CheckCircle2,
        labelKey: 'patientDetails.lab_orders.status.delivered',
        fallbackLabel: 'تم التسليم',
    },
    cancelled: {
        className: 'bg-rose-700 text-white dark:bg-rose-600',
        Icon: XCircle,
        labelKey: 'patientDetails.lab_orders.status.cancelled',
        fallbackLabel: 'ملغي',
    },
};

const LabOrderStatusBadge = ({ status, label, className = '', testId, t: tProp }) => {
    const { t: tHook } = useTranslation();
    const t = tProp || tHook;

    const normalized = normalizeLabOrderStatus(status);
    const config = STATUS_BADGE_CONFIG[normalized] || STATUS_BADGE_CONFIG.pending;
    const { Icon } = config;
    const resolvedLabel = label ?? t(config.labelKey, config.fallbackLabel);

    return (
        <span
            data-testid={testId}
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-bold leading-none whitespace-nowrap shadow-sm ${config.className} ${className}`}
        >
            <Icon size={12} className="shrink-0" aria-hidden="true" />
            <span>{resolvedLabel}</span>
        </span>
    );
};

export default LabOrderStatusBadge;
