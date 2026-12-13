import PropTypes from 'prop-types';
import { useTranslation } from 'react-i18next';
import { Play, Trash2 } from 'lucide-react';
import { formatCurrency } from '@/utils/formatters';
import {
    formatClinicalPlanStatus,
    formatWorkItemLabel,
    formatWorkItemTargets,
} from './planDisplayUtils';

export default function PlanItemRow({
    item,
    plan,
    canModifyPlan,
    onRemoveItem,
    isRemovePending,
    isNativeWritesEnabled = false,
    onPerformItem,
}) {
    const { t, i18n } = useTranslation();

    const targets = item.work_item?.targets || [];
    const toothKeys = Array.from(new Set(targets.map((tg) => tg.tooth_key).filter(Boolean)));
    const isSingleTooth = toothKeys.length === 1;
    const surfaces = targets.map((tg) => tg.surface || tg.surface_code).filter(Boolean);

    const isProcedure = (item.work_item?.kind || 'procedure') === 'procedure';
    const isOpenStatus = ['open', 'proposed', 'planned', 'active', 'scheduled', 'in_progress'].includes(item.work_item?.status);
    const isPlanAccepted = plan?.status === 'accepted';
    const canPerformNow = !isNativeWritesEnabled && isPlanAccepted && isProcedure && isOpenStatus && isSingleTooth;

    const targetsDesc = formatWorkItemTargets(targets);

    return (
        <div
            data-testid={`phase-item-${item.id}`}
            className="flex items-center justify-between gap-2 px-3 py-2 text-xs"
        >
            <div className="flex min-w-0 flex-wrap items-center gap-x-2.5 gap-y-1">
                <span className="font-semibold text-text-primary">
                    {formatWorkItemLabel(item.work_item, {
                        language: i18n?.language,
                        t,
                        fallbackId: item.id,
                    })}
                </span>
                {targetsDesc && (
                    <span className="rounded bg-surface px-1.5 py-0.5 text-[11px] font-medium text-text-secondary border border-border tabular-nums">
                        {targetsDesc}
                    </span>
                )}
                {item.work_item?.status && (
                    <span className="text-[11px] text-text-muted">
                        {formatClinicalPlanStatus(item.work_item.status, t)}
                    </span>
                )}
                {item.unpriced ? (
                    <span
                        data-testid={`item-unpriced-badge-${item.id}`}
                        className="rounded border border-amber-200 bg-amber-50 px-1.5 py-0.5 text-[10px] font-medium text-amber-800 dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-300"
                    >
                        {t('clinical_plans.unpriced', 'Unpriced')}
                    </span>
                ) : (
                    <span
                        data-testid={`item-estimate-${item.id}`}
                        className="text-[11px] font-medium text-text-secondary tabular-nums"
                    >
                        {t('clinical_plans.estimate_abbr', 'Est')}: {formatCurrency(item.estimated_fee ?? 0, 'EGP', i18n.language)}
                    </span>
                )}
            </div>

            <div className="flex items-center gap-1.5 shrink-0">
                {/* Perform now button (U2.3): when native writes OFF, accepted plan, open procedure, single tooth */}
                {canPerformNow && (
                    <button
                        type="button"
                        data-testid={`perform-plan-item-${item.id}`}
                        onClick={() => onPerformItem?.({ item, plan, toothKey: toothKeys[0], surfaces })}
                        title={t('clinical_plans.perform_now', 'Perform now')}
                        aria-label={t('clinical_plans.perform_now', 'Perform now')}
                        className="inline-flex min-h-7 items-center gap-1 rounded-control bg-primary/10 px-2 py-1 text-[11px] font-semibold text-primary-700 hover:bg-primary/15 dark:text-primary-300 transition-colors"
                    >
                        <Play size={11} className="fill-current" />
                        <span>{t('clinical_plans.perform_now', 'Perform now')}</span>
                    </button>
                )}

                {/* Remove Procedure button - only visible if plan is draft or proposed (Decision 4) */}
                {canModifyPlan && (
                    <button
                        type="button"
                        data-testid={`remove-phase-item-${item.id}`}
                        onClick={onRemoveItem}
                        disabled={isRemovePending}
                        title={t('clinical_plans.remove_procedure', 'Remove procedure from phase')}
                        aria-label={t('clinical_plans.remove_procedure', 'Remove procedure from phase')}
                        className="inline-flex h-7 w-7 items-center justify-center rounded-control text-text-muted transition-colors hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/30 dark:hover:text-red-400"
                    >
                        <Trash2 size={13} />
                    </button>
                )}
            </div>
        </div>
    );
}

PlanItemRow.propTypes = {
    item: PropTypes.shape({
        id: PropTypes.number.isRequired,
        unpriced: PropTypes.bool,
        estimated_fee: PropTypes.number,
        work_item: PropTypes.shape({
            id: PropTypes.number,
            kind: PropTypes.string,
            display_name: PropTypes.string,
            procedure_code: PropTypes.string,
            code: PropTypes.string,
            status: PropTypes.string,
            targets: PropTypes.arrayOf(
                PropTypes.shape({
                    tooth_key: PropTypes.string,
                    surface: PropTypes.string,
                    surface_code: PropTypes.string,
                })
            ),
        }),
    }).isRequired,
    plan: PropTypes.shape({
        id: PropTypes.number,
        status: PropTypes.string,
    }),
    canModifyPlan: PropTypes.bool,
    onRemoveItem: PropTypes.func.isRequired,
    isRemovePending: PropTypes.bool,
    isNativeWritesEnabled: PropTypes.bool,
    onPerformItem: PropTypes.func,
};
