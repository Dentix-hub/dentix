import { useState } from 'react';
import { ChevronDown } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import LabOrderStatusBadge from './LabOrderStatusBadge';
import { normalizeLabOrderStatus } from './labOrderStatusUtils';

const FALLBACK_STATUS_OPTIONS = [
    { value: 'pending', key: 'patientDetails.lab_orders.status.pending', fallback: 'معلق' },
    { value: 'in_progress', key: 'patientDetails.lab_orders.status.in_progress', fallback: 'قيد التنفيذ' },
    { value: 'try_in', key: 'patientDetails.lab_orders.status.try_in', fallback: 'تجربة' },
    { value: 'completed', key: 'patientDetails.lab_orders.status.completed', fallback: 'مكتمل' },
    { value: 'delivered', key: 'patientDetails.lab_orders.status.delivered', fallback: 'تم التسليم' },
    { value: 'cancelled', key: 'patientDetails.lab_orders.status.cancelled', fallback: 'ملغي' },
];

const buildActions = (fromState, allowedNextStates, t) => {
    const actions = [];
    for (const nextStatus of allowedNextStates) {
        if (nextStatus === 'in_progress' && fromState === 'try_in') {
            actions.push({
                key: 'try_in_finish',
                status: 'in_progress',
                isRevision: false,
                needsReason: false,
                label: t('labs.fsm.actions.return_to_finish', 'إرجاع للاستكمال'),
                variant: 'neutral',
            });
            actions.push({
                key: 'try_in_revision',
                status: 'in_progress',
                isRevision: true,
                needsReason: true,
                label: t('labs.fsm.actions.needs_modification', 'إرجاع للتعديل'),
                variant: 'warning',
            });
        } else if (nextStatus === 'in_progress' && fromState === 'completed') {
            actions.push({
                key: 'completed_return',
                status: 'in_progress',
                isRevision: true,
                needsReason: true,
                label: t('labs.fsm.actions.return_to_lab', 'إرجاع للمعمل'),
                variant: 'warning',
            });
        } else if (nextStatus === 'in_progress') {
            actions.push({
                key: 'send_to_lab',
                status: 'in_progress',
                isRevision: false,
                needsReason: false,
                label: t('labs.fsm.actions.send_to_lab', 'إرسال للمعمل'),
                variant: 'primary',
            });
        } else if (nextStatus === 'try_in') {
            actions.push({
                key: 'try_in',
                status: 'try_in',
                isRevision: false,
                needsReason: false,
                label: t('labs.fsm.actions.try_in', 'بروفة'),
                variant: 'info',
            });
        } else if (nextStatus === 'completed') {
            actions.push({
                key: 'mark_received',
                status: 'completed',
                isRevision: false,
                needsReason: false,
                label: t('labs.fsm.actions.mark_received', 'استلام نهائي'),
                variant: 'success',
            });
        } else if (nextStatus === 'delivered') {
            actions.push({
                key: 'deliver',
                status: 'delivered',
                isRevision: false,
                needsReason: false,
                label: t('labs.fsm.actions.deliver', 'تسليم للمريض'),
                variant: 'success',
            });
        } else if (nextStatus === 'cancelled') {
            actions.push({
                key: 'cancel',
                status: 'cancelled',
                isRevision: false,
                needsReason: false,
                label: t('labs.fsm.actions.cancel', 'إلغاء'),
                variant: 'danger',
            });
        }
    }
    return actions;
};

const VARIANT_CLASSES = {
    primary: 'border-primary/40 bg-surface text-primary-700 hover:bg-primary/10 dark:border-primary/50 dark:text-primary-300 dark:hover:bg-primary/20',
    info: 'border-blue-300 bg-surface text-blue-700 hover:bg-blue-50 dark:border-blue-700 dark:text-blue-300 dark:hover:bg-blue-950/50',
    success: 'border-emerald-300 bg-surface text-emerald-700 hover:bg-emerald-50 dark:border-emerald-700 dark:text-emerald-300 dark:hover:bg-emerald-950/50',
    warning: 'border-amber-300 bg-surface text-amber-800 hover:bg-amber-50 dark:border-amber-700 dark:text-amber-300 dark:hover:bg-amber-950/50',
    danger: 'border-rose-300 bg-surface text-rose-700 hover:bg-rose-50 dark:border-rose-700 dark:text-rose-300 dark:hover:bg-rose-950/50',
    neutral: 'border-border bg-surface text-text-primary hover:bg-surface-hover',
};

const ACTIVE_RING = 'ring-2 ring-primary/50 font-bold';

/**
 * Shared LabOrder FSM status control (Phase 1A PR-C).
 *
 * When ``order.allowed_next_states`` is null/undefined (tenant mode ``off``):
 * - ``immediate`` mode renders nothing so existing tables/cards stay unchanged.
 * - ``form`` mode renders the legacy 6-option status ``<select>`` fallback.
 */
const LabOrderStatusActions = ({
    order,
    mode = 'immediate',
    compact = false,
    collapsible = false,
    showSectionLabel = false,
    disabled = false,
    onTransition,
    value,
    reasonValue = '',
    isRevisionValue = false,
    onSelectChange,
    selectId,
    selectClassName = 'w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm',
    t: tProp,
}) => {
    const { t: tHook } = useTranslation();
    const t = tProp || tHook;

    const [isExpanded, setIsExpanded] = useState(false);
    const [pendingAction, setPendingAction] = useState(null);
    const [inlineReason, setInlineReason] = useState('');
    const [submitting, setSubmitting] = useState(false);

    const allowedNext = order?.allowed_next_states;
    const isFsmEnabled = Array.isArray(allowedNext);
    const currentStatus = normalizeLabOrderStatus(order?.status);

    // Mode off fallback
    if (!isFsmEnabled) {
        if (mode === 'immediate') {
            return null;
        }
        return (
            <select
                id={selectId}
                value={value ?? currentStatus}
                disabled={disabled}
                onChange={(e) => {
                    onSelectChange?.({
                        status: e.target.value,
                        status_reason: '',
                        is_revision: false,
                    });
                }}
                className={selectClassName}
            >
                {FALLBACK_STATUS_OPTIONS.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                        {t(opt.key, opt.fallback)}
                    </option>
                ))}
            </select>
        );
    }

    const actions = buildActions(currentStatus, allowedNext, t);

    // Terminal state
    if (actions.length === 0) {
        if (mode === 'immediate') {
            return null;
        }
        return (
            <div
                data-testid="lab-fsm-terminal-notice"
                className="rounded-control border border-border bg-surface-subtle px-3 py-2 text-xs font-medium text-text-secondary"
            >
                {t('labs.fsm.terminal_state', 'هذه الحالة نهائية ولا يمكن تغييرها')}
            </div>
        );
    }

    const handleImmediateClick = async (action) => {
        if (disabled || submitting || !onTransition) return;
        if (action.needsReason) {
            setPendingAction(action);
            setInlineReason('');
            return;
        }
        setSubmitting(true);
        try {
            await onTransition({
                status: action.status,
                is_revision: action.isRevision,
            });
            if (collapsible) {
                setIsExpanded(false);
            }
        } finally {
            setSubmitting(false);
        }
    };

    const handleConfirmReason = async () => {
        const trimmed = inlineReason.trim();
        if (!pendingAction || !trimmed || disabled || submitting || !onTransition) return;
        setSubmitting(true);
        try {
            await onTransition({
                status: pendingAction.status,
                status_reason: trimmed,
                is_revision: true,
            });
            setPendingAction(null);
            setInlineReason('');
            if (collapsible) {
                setIsExpanded(false);
            }
        } finally {
            setSubmitting(false);
        }
    };

    if (mode === 'immediate') {
        const actionsBody = (
            <>
                <div className="flex flex-wrap items-center gap-1.5">
                    {actions.map((action) => (
                        <button
                            key={action.key}
                            type="button"
                            disabled={disabled || submitting}
                            onClick={() => handleImmediateClick(action)}
                            className={`rounded-md border font-medium whitespace-nowrap transition-colors disabled:opacity-50 ${
                                compact ? 'px-2 py-1 text-xs' : 'min-h-9 px-2.5 py-1.5 text-xs'
                            } ${VARIANT_CLASSES[action.variant] || VARIANT_CLASSES.neutral}`}
                        >
                            {action.label}
                        </button>
                    ))}
                </div>
                {pendingAction && (
                    <div className="flex flex-wrap items-center gap-1.5 rounded-control border border-amber-200 bg-amber-50/60 p-1.5 dark:border-amber-800/70 dark:bg-amber-950/30">
                        <input
                            type="text"
                            aria-label={t('labs.fsm.reason_label', 'سبب الإرجاع / التعديل')}
                            placeholder={t('labs.fsm.reason_placeholder', 'اكتب السبب بإيجاز...')}
                            value={inlineReason}
                            onChange={(e) => setInlineReason(e.target.value)}
                            className="min-w-0 flex-1 rounded-control border border-border bg-input px-2 py-1 text-xs text-text-primary outline-none focus:border-primary focus:ring-1 focus:ring-primary/30"
                        />
                        <button
                            type="button"
                            disabled={disabled || submitting || !inlineReason.trim()}
                            onClick={handleConfirmReason}
                            className="rounded-control bg-primary-700 px-2.5 py-1 text-xs font-semibold text-white transition-colors hover:bg-primary-800 disabled:opacity-50"
                        >
                            {t('labs.fsm.confirm_reason', 'تأكيد')}
                        </button>
                        <button
                            type="button"
                            disabled={submitting}
                            onClick={() => {
                                setPendingAction(null);
                                setInlineReason('');
                            }}
                            className="rounded-control border border-border bg-surface px-2 py-1 text-xs text-text-secondary transition-colors hover:bg-surface-hover"
                        >
                            {t('common.cancel', 'إلغاء')}
                        </button>
                    </div>
                )}
            </>
        );

        if (collapsible) {
            return (
                <div
                    className="space-y-1.5"
                    data-testid={`lab-fsm-actions-${order.id}`}
                    onKeyDown={(e) => {
                        if (e.key === 'Escape' && isExpanded) {
                            e.stopPropagation();
                            setIsExpanded(false);
                            setPendingAction(null);
                            setInlineReason('');
                        }
                    }}
                >
                    <button
                        type="button"
                        data-testid={`lab-fsm-toggle-${order.id}`}
                        aria-expanded={isExpanded}
                        disabled={disabled || submitting}
                        onClick={() => {
                            if (isExpanded) {
                                setIsExpanded(false);
                                setPendingAction(null);
                                setInlineReason('');
                            } else {
                                setIsExpanded(true);
                            }
                        }}
                        className="inline-flex items-center gap-1 rounded-md border border-border bg-surface px-2 py-0.5 text-xs font-semibold text-text-secondary whitespace-nowrap transition-colors hover:border-primary/40 hover:bg-surface-hover hover:text-primary disabled:opacity-50"
                    >
                        <span>{t('labs.fsm.change_status', 'تغيير الحالة')}</span>
                        <ChevronDown
                            size={12}
                            className={`transition-transform ${isExpanded ? 'rotate-180' : ''}`}
                            aria-hidden="true"
                        />
                    </button>
                    {isExpanded && (
                        <div className="min-w-max space-y-1.5 rounded-control border border-border bg-surface-subtle/90 p-2 shadow-low">
                            <p className="text-xs font-semibold text-text-muted">
                                {t('labs.fsm.transition_to', 'نقل إلى:')}
                            </p>
                            {actionsBody}
                        </div>
                    )}
                </div>
            );
        }

        return (
            <div
                className={`space-y-1.5 ${showSectionLabel ? 'border-t border-border/70 pt-2' : ''}`}
                data-testid={`lab-fsm-actions-${order.id}`}
            >
                {showSectionLabel && (
                    <p className="text-xs font-semibold text-text-muted">
                        {t('labs.fsm.transition_to', 'نقل إلى:')}
                    </p>
                )}
                {actionsBody}
            </div>
        );
    }

    // Form mode
    const selectedStatus = normalizeLabOrderStatus(value ?? currentStatus);
    const activeAction = actions.find(
        (action) => action.status === selectedStatus && Boolean(action.isRevision) === Boolean(isRevisionValue),
    );
    const isKeepingCurrent = selectedStatus === currentStatus;
    const needsFormReason = Boolean(activeAction?.needsReason);

    return (
        <div className="space-y-2" data-testid="lab-fsm-form-actions">
            <div className="flex flex-wrap items-center gap-2 text-xs text-text-secondary">
                <span className="font-medium">{t('labs.fsm.current_status_label', 'الحالة الحالية:')}</span>
                <LabOrderStatusBadge status={currentStatus} t={t} />
            </div>
            <div className="flex flex-wrap gap-1.5">
                <button
                    type="button"
                    disabled={disabled}
                    onClick={() => {
                        onSelectChange?.({
                            status: currentStatus,
                            status_reason: '',
                            is_revision: false,
                        });
                    }}
                    className={`rounded-control border px-2.5 py-1.5 text-xs transition-colors ${
                        isKeepingCurrent
                            ? `${VARIANT_CLASSES.neutral} ${ACTIVE_RING}`
                            : `${VARIANT_CLASSES.neutral} font-medium`
                    }`}
                >
                    {t('labs.fsm.keep_current', 'الإبقاء على الحالية')}
                </button>
                {actions.map((action) => {
                    const isSelected = activeAction?.key === action.key;
                    return (
                        <button
                            key={action.key}
                            type="button"
                            disabled={disabled}
                            onClick={() => {
                                onSelectChange?.({
                                    status: action.status,
                                    status_reason: action.needsReason ? reasonValue : '',
                                    is_revision: action.isRevision,
                                });
                            }}
                            className={`rounded-control border px-2.5 py-1.5 text-xs transition-colors disabled:opacity-50 ${
                                VARIANT_CLASSES[action.variant] || VARIANT_CLASSES.neutral
                            } ${isSelected ? ACTIVE_RING : 'font-medium'}`}
                        >
                            {action.label}
                        </button>
                    );
                })}
            </div>
            {needsFormReason && (
                <div>
                    <input
                        type="text"
                        aria-label={t('labs.fsm.reason_label', 'سبب الإرجاع / التعديل')}
                        placeholder={t('labs.fsm.reason_placeholder', 'اكتب السبب بإيجاز...')}
                        value={reasonValue}
                        onChange={(e) => {
                            onSelectChange?.({
                                status: activeAction.status,
                                status_reason: e.target.value,
                                is_revision: true,
                            });
                        }}
                        className="w-full rounded-control border border-border bg-input px-3 py-2 text-xs text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                    />
                    <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">
                        {t('labs.fsm.reason_required_hint', 'السبب مطلوب لهذا الانتقال.')}
                    </p>
                </div>
            )}
        </div>
    );
};

export default LabOrderStatusActions;
