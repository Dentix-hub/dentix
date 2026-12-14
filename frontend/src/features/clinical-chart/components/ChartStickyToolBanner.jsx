import PropTypes from 'prop-types';
import { useTranslation } from 'react-i18next';
import { X, MousePointerClick } from 'lucide-react';

export default function ChartStickyToolBanner({
    activeTool,
    appliedCount = 0,
    onExit,
    onSurfaceToggle,
}) {
    const { t, i18n } = useTranslation();
    const isRtl = i18n?.language?.startsWith('ar');

    if (!activeTool || !activeTool.item) return null;

    const { item, targetKind, surfaces = [] } = activeTool;
    const isFinding = item.kind === 'finding';
    const displayName = isRtl ? item.nameAr || item.name : item.name;
    const isSurfaceCapable = item.allowed_target_kinds?.includes('surface');

    return (
        <div
            data-testid="chart-sticky-tool-banner"
            role="region"
            aria-live="polite"
            className="flex flex-col gap-3 rounded-card border border-primary/40 bg-primary/5 p-3.5 sm:flex-row sm:items-center sm:justify-between"
        >
            <div className="flex flex-wrap items-center gap-3">
                <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-control bg-primary-700 text-white">
                    <MousePointerClick className="h-4 w-4" aria-hidden="true" />
                </div>

                <div className="space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                        <span className="text-xs font-semibold text-primary-700 dark:text-primary-300">
                            {t('patient_details.chart.sticky_tool_active', 'Sticky Tool Active')}:
                        </span>
                        <span className="text-sm font-bold text-text-primary">
                            {displayName}
                        </span>
                        <span
                            className={`rounded-control px-1.5 py-0.5 text-[11px] font-medium ${
                                isFinding
                                    ? 'bg-amber-100 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300'
                                    : 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300'
                            }`}
                        >
                            {isFinding
                                ? t('patient_details.chart.finding_badge', 'Finding')
                                : t('patient_details.chart.procedure_badge', 'Procedure')}
                        </span>
                        {appliedCount > 0 && (
                            <span
                                data-testid="sticky-applied-count"
                                className="rounded-control bg-primary-700 px-2 py-0.5 text-xs font-semibold text-white tabular-nums"
                            >
                                {t('patient_details.chart.sticky_applied', {
                                    count: appliedCount,
                                    defaultValue: `Applied: ${appliedCount}`,
                                })}
                            </span>
                        )}
                    </div>
                    <p className="text-xs text-text-secondary">
                        {t(
                            'patient_details.chart.sticky_instructions',
                            'Click teeth on the chart to apply. Press Esc or click Exit when done.'
                        )}
                    </p>
                </div>
            </div>

            <div className="flex flex-wrap items-center gap-2">
                {isSurfaceCapable && targetKind === 'surface' && onSurfaceToggle && (
                    <div className="flex items-center gap-1 rounded-control border border-border bg-surface p-1">
                        <span className="px-1 text-[11px] font-medium text-text-secondary">
                            {t('patient_details.chart.surfaces', 'Surfaces')}:
                        </span>
                        {['M', 'D', 'O', 'I', 'B', 'L', 'P'].map((surf) => {
                            const isSelected = surfaces.includes(surf);
                            return (
                                <button
                                    key={surf}
                                    type="button"
                                    onClick={() => onSurfaceToggle(surf)}
                                    aria-pressed={isSelected}
                                    data-testid={`sticky-surface-pill-${surf}`}
                                    className={`min-h-9 min-w-9 rounded-control px-2 py-1 text-xs font-semibold transition-colors duration-fast ${
                                        isSelected
                                            ? 'bg-primary-700 text-white'
                                            : 'bg-surface-subtle text-text-secondary hover:bg-surface-hover hover:text-text-primary'
                                    }`}
                                >
                                    {surf}
                                </button>
                            );
                        })}
                    </div>
                )}

                <button
                    type="button"
                    onClick={onExit}
                    data-testid="exit-sticky-mode-button"
                    className="inline-flex min-h-10 items-center justify-center gap-1.5 rounded-control border border-border bg-surface px-3 py-1.5 text-xs font-semibold text-text-primary transition-colors hover:bg-surface-hover"
                >
                    <X className="h-4 w-4" aria-hidden="true" />
                    <span>{t('patient_details.chart.exit_sticky', 'Exit Sticky Mode')}</span>
                    <kbd className="ms-1 rounded bg-surface-subtle px-1.5 py-0.5 text-[10px] text-text-muted">
                        Esc
                    </kbd>
                </button>
            </div>
        </div>
    );
}

ChartStickyToolBanner.propTypes = {
    activeTool: PropTypes.shape({
        item: PropTypes.object.isRequired,
        targetKind: PropTypes.string,
        surfaces: PropTypes.arrayOf(PropTypes.string),
    }),
    appliedCount: PropTypes.number,
    onExit: PropTypes.func.isRequired,
    onSurfaceToggle: PropTypes.func,
};
