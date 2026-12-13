import PropTypes from 'prop-types';
import { formatPhaseName } from '@/features/clinical-plans/planDisplayUtils';

export default function PlanOverlayActiveBanner({ planOverlay, onToggleOverlay, t }) {
    if (!planOverlay) return null;

    const activePhaseName = planOverlay.phaseId
        ? formatPhaseName(planOverlay.phases.find((p) => p.id === planOverlay.phaseId)?.name, t)
        : '';

    return (
        <div
            data-testid="plan-overlay-active-banner"
            className="flex flex-wrap items-center justify-between gap-3 rounded-card border border-primary/30 bg-primary/5 p-3"
        >
            <div className="flex flex-wrap items-center gap-3">
                <div className="flex items-center gap-2">
                    <span className="flex h-2 w-2 rounded-full bg-primary" aria-hidden="true" />
                    <span className="text-xs font-semibold text-text-secondary">
                        {t('clinical_plans.overlay.active_banner', 'Plan Overlay Active')}:
                    </span>
                    <span className="text-xs font-bold text-primary-700 dark:text-primary-300">
                        {planOverlay.planTitle}
                        {planOverlay.phaseId && ` (${activePhaseName})`}
                    </span>
                </div>
                <div className="flex flex-wrap items-center gap-2 border-s border-border ps-3">
                    {planOverlay.phases.map((ph, idx) => (
                        <span
                            key={ph.id}
                            className="inline-flex items-center gap-1 rounded-control px-2 py-0.5 text-[11px] font-medium tabular-nums"
                            style={{
                                backgroundColor: ph.colorConfig.bg,
                                color: ph.colorConfig.text,
                                border: `1px solid ${ph.colorConfig.border}`,
                            }}
                        >
                            <span
                                className="inline-block h-1.5 w-1.5 rounded-full"
                                style={{ backgroundColor: ph.colorConfig.badgeBg }}
                            />
                            {formatPhaseName(ph.name, t)} (P{idx + 1})
                        </span>
                    ))}
                </div>
            </div>
            <button
                type="button"
                onClick={() => onToggleOverlay(planOverlay.planId, planOverlay.phaseId)}
                className="inline-flex min-h-9 items-center justify-center rounded-control border border-border bg-surface px-3 py-1.5 text-xs font-semibold text-text-primary hover:bg-surface-hover"
                data-testid="clear-plan-overlay-button"
            >
                {t('clinical_plans.overlay.clear_overlay', 'Clear Overlay')}
            </button>
        </div>
    );
}

PlanOverlayActiveBanner.propTypes = {
    planOverlay: PropTypes.shape({
        planId: PropTypes.oneOfType([PropTypes.string, PropTypes.number]),
        planTitle: PropTypes.string,
        phaseId: PropTypes.oneOfType([PropTypes.string, PropTypes.number]),
        phases: PropTypes.arrayOf(
            PropTypes.shape({
                id: PropTypes.oneOfType([PropTypes.string, PropTypes.number]),
                name: PropTypes.string,
                colorConfig: PropTypes.object,
            })
        ),
    }),
    onToggleOverlay: PropTypes.func.isRequired,
    t: PropTypes.func.isRequired,
};
