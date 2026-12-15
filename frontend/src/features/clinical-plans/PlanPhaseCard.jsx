import PropTypes from 'prop-types';
import { useTranslation } from 'react-i18next';
import {
    ChevronDown,
    ChevronUp,
    Layers,
    Pencil,
    Plus,
    Trash2,
} from 'lucide-react';
import { formatCurrency } from '@/utils/formatters';
import PlanItemRow from './PlanItemRow';
import { formatPhaseName } from './planDisplayUtils';

export default function PlanPhaseCard({
    plan,
    phase,
    idx,
    canModifyPlan,
    activeOverlayPlanId,
    activeOverlayPhaseId,
    onToggleOverlay,
    onMovePhaseUp,
    onMovePhaseDown,
    onOpenEditPhase,
    onDeletePhase,
    onOpenAddProcedure,
    onRemoveItem,
    isReorderPending,
    isRemoveItemPending,
    isNativeWritesEnabled = false,
    onPerformItem,
}) {
    const { t, i18n } = useTranslation();
    const displayPhaseName = formatPhaseName(phase.name, t);
    const totalItems = phase.items?.length || 0;
    const completedItems = (phase.items || []).filter(
        (it) => (it.work_item?.status || it.status) === 'completed'
    ).length;

    return (
        <div
            data-testid={`clinical-phase-item-${phase.id}`}
            className="py-3 first:pt-0 last:pb-0"
        >
            {/* Phase Header */}
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2 text-xs">
                    <span className="inline-flex h-6 w-6 items-center justify-center rounded-control bg-primary/10 text-xs font-semibold text-primary tabular-nums">
                        {phase.phase_order + 1}
                    </span>
                    <h5 className="text-sm font-semibold text-text-primary">
                        {displayPhaseName}
                    </h5>
                    <span
                        data-testid={`phase-status-${phase.id}`}
                        className="rounded-control border border-border bg-surface-subtle px-1.5 py-0.5 text-[11px] font-medium text-text-secondary"
                    >
                        {t(`clinical_plans.status.${phase.status}`, phase.status)}
                    </span>
                    <span
                        data-testid={`phase-estimate-badge-${phase.id}`}
                        className="inline-flex items-center gap-1 font-medium text-text-secondary tabular-nums"
                        title={
                            (phase.unpriced_items_count ?? 0) > 0
                                ? t('clinical_plans.contains_unpriced', 'Contains unpriced procedures')
                                : undefined
                        }
                    >
                        <span>
                            {t('clinical_plans.estimate', 'Estimate')}: {formatCurrency(phase.phase_estimated_total ?? 0, 'EGP', i18n.language)}
                        </span>
                        {(phase.unpriced_items_count ?? 0) > 0 && (
                            <span
                                data-testid={`phase-unpriced-indicator-${phase.id}`}
                                className="font-bold text-amber-600 dark:text-amber-400"
                                title={t('clinical_plans.contains_unpriced', 'Contains unpriced procedures')}
                            >
                                *
                            </span>
                        )}
                    </span>
                    {totalItems > 0 && (
                        <span
                            data-testid={`phase-progress-${phase.id}`}
                            className="text-text-muted tabular-nums"
                        >
                            · {t('clinical_plans.progress_done', '{{completed}} of {{total}} done', {
                                completed: completedItems,
                                total: totalItems,
                            })}
                        </span>
                    )}
                    {phase.notes && (
                        <span
                            data-testid={`phase-notes-${phase.id}`}
                            className="text-xs italic text-text-muted"
                        >
                            ({phase.notes})
                        </span>
                    )}
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                    {/* Overlay Phase toggle (G9-M09) */}
                    <button
                        type="button"
                        data-testid={`overlay-phase-button-${phase.id}`}
                        onClick={() => onToggleOverlay?.(plan.id, phase.id)}
                        aria-pressed={activeOverlayPlanId === plan.id && activeOverlayPhaseId === phase.id}
                        className={`inline-flex min-h-9 items-center gap-1 rounded-control border px-2.5 py-1 text-xs font-medium transition-colors ${
                            activeOverlayPlanId === plan.id && activeOverlayPhaseId === phase.id
                                ? 'border-primary-700 bg-primary/10 text-primary-700 dark:text-primary-300'
                                : 'border-border bg-surface-subtle text-text-secondary hover:bg-surface-hover hover:text-text-primary'
                        }`}
                        title={t('clinical_plans.overlay.phase_tooltip', 'Highlight only this phase on chart')}
                    >
                        <Layers size={13} />
                        <span>{t('clinical_plans.overlay.phase_btn', 'Overlay Phase')}</span>
                    </button>

                    {canModifyPlan && (
                        <>
                            {/* Move Up */}
                            <button
                                type="button"
                                data-testid={`move-up-phase-${phase.id}`}
                                disabled={idx === 0 || isReorderPending}
                                onClick={() => onMovePhaseUp(plan, idx)}
                                className="inline-flex h-9 w-9 items-center justify-center rounded-control border border-border bg-surface text-text-secondary hover:bg-surface-hover hover:text-text-primary disabled:opacity-30"
                                title={t('clinical_plans.actions.move_up', 'Move Up')}
                                aria-label={`Move phase ${displayPhaseName} up`}
                            >
                                <ChevronUp size={14} />
                            </button>

                            {/* Move Down */}
                            <button
                                type="button"
                                data-testid={`move-down-phase-${phase.id}`}
                                disabled={idx === (plan.phases || []).length - 1 || isReorderPending}
                                onClick={() => onMovePhaseDown(plan, idx)}
                                className="inline-flex h-9 w-9 items-center justify-center rounded-control border border-border bg-surface text-text-secondary hover:bg-surface-hover hover:text-text-primary disabled:opacity-30"
                                title={t('clinical_plans.actions.move_down', 'Move Down')}
                                aria-label={`Move phase ${displayPhaseName} down`}
                            >
                                <ChevronDown size={14} />
                            </button>

                            {/* Edit / Rename */}
                            <button
                                type="button"
                                data-testid={`edit-phase-button-${phase.id}`}
                                onClick={() => onOpenEditPhase(plan.id, phase)}
                                className="inline-flex h-9 w-9 items-center justify-center rounded-control border border-border bg-surface text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                                title={t('clinical_plans.actions.edit_phase', 'Edit Phase')}
                                aria-label={`Edit phase ${displayPhaseName}`}
                            >
                                <Pencil size={13} />
                            </button>

                            {/* Delete Phase */}
                            <button
                                type="button"
                                data-testid={`delete-phase-button-${phase.id}`}
                                onClick={() => onDeletePhase({ planId: plan.id, phaseId: phase.id, name: displayPhaseName })}
                                className="inline-flex h-9 w-9 items-center justify-center rounded-control border border-border bg-surface text-rose-600 hover:bg-rose-50 dark:text-rose-400 dark:hover:bg-rose-950/30"
                                title={t('clinical_plans.actions.delete_phase', 'Delete Phase')}
                                aria-label={`Delete phase ${displayPhaseName}`}
                            >
                                <Trash2 size={13} />
                            </button>
                        </>
                    )}

                    {/* Add Procedure button - only visible if plan is draft or proposed (Decision 4) */}
                    {canModifyPlan && (
                        <button
                            type="button"
                            data-testid={`add-procedure-button-${phase.id}`}
                            onClick={() => onOpenAddProcedure(plan.id, phase.id, displayPhaseName)}
                            className="inline-flex min-h-9 items-center gap-1 rounded-control border border-border bg-surface-subtle px-2.5 py-1 text-xs font-semibold text-text-primary transition-colors hover:bg-surface-hover"
                        >
                            <Plus size={13} />
                            <span>{t('clinical_plans.add_procedure', 'Add Procedure')}</span>
                        </button>
                    )}
                </div>
            </div>

            {/* Phase Items */}
            <div className="mt-2.5">
                {!phase.items || phase.items.length === 0 ? (
                    <div
                        data-testid={`phase-empty-${phase.id}`}
                        className="rounded-control border border-dashed border-border py-2.5 text-center text-xs text-text-muted"
                    >
                        {t(
                            'clinical_plans.no_procedures_in_phase',
                            'No procedures attached to this phase yet.'
                        )}
                    </div>
                ) : (
                    <div className="divide-y divide-border rounded-card border border-border bg-surface-subtle/40">
                        {phase.items.map((item) => (
                            <PlanItemRow
                                key={item.id}
                                item={item}
                                plan={plan}
                                canModifyPlan={canModifyPlan}
                                onRemoveItem={() => onRemoveItem(plan.id, phase.id, item.id)}
                                isRemovePending={isRemoveItemPending}
                                isNativeWritesEnabled={isNativeWritesEnabled}
                                onPerformItem={onPerformItem}
                            />
                        ))}
                    </div>
                )}
            </div>
        </div>
    );
}

PlanPhaseCard.propTypes = {
    plan: PropTypes.shape({
        id: PropTypes.number.isRequired,
        phases: PropTypes.array,
    }).isRequired,
    phase: PropTypes.shape({
        id: PropTypes.number.isRequired,
        phase_order: PropTypes.number.isRequired,
        name: PropTypes.string.isRequired,
        status: PropTypes.string,
        notes: PropTypes.string,
        phase_estimated_total: PropTypes.number,
        unpriced_items_count: PropTypes.number,
        items: PropTypes.array,
    }).isRequired,
    idx: PropTypes.number.isRequired,
    canModifyPlan: PropTypes.bool,
    activeOverlayPlanId: PropTypes.number,
    activeOverlayPhaseId: PropTypes.number,
    onToggleOverlay: PropTypes.func,
    onMovePhaseUp: PropTypes.func.isRequired,
    onMovePhaseDown: PropTypes.func.isRequired,
    onOpenEditPhase: PropTypes.func.isRequired,
    onDeletePhase: PropTypes.func.isRequired,
    onOpenAddProcedure: PropTypes.func.isRequired,
    onRemoveItem: PropTypes.func.isRequired,
    isReorderPending: PropTypes.bool,
    isRemoveItemPending: PropTypes.bool,
    isNativeWritesEnabled: PropTypes.bool,
    onPerformItem: PropTypes.func,
};
