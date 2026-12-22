import PropTypes from 'prop-types';
import ChartQuickActionLauncher from '@/features/clinical-chart/components/ChartQuickActionLauncher';
import ClinicalChartInspector from '@/features/clinical-chart/components/ClinicalChartInspector';
import { CLINICAL_CHART_COPY } from '@/features/clinical-chart/components/clinicalChartWorkspaceCopy';
import { fdiToPalmer } from '@/utils/toothUtils';

export default function ChairsideSelectionBar({
    selectedTeeth,
    resolvedActiveTooth,
    setActiveToothKey,
    handleRemoveToothFromSelection,
    isMultiSelectMode,
    handleClearSelection,
    handleRecordTreatmentFromSelection,
    activeSurfaces,
    handleToggleSurface,
    selectedSurfacesByTooth,
    handleQuickLauncherAction,
    setActiveStickyTool,
    setStickyAppliedCount,
    procedures,
    proceduresLoading = false,
    i18n,
    t,
    adaptedChart,
    workspaceSnapshot,
    history,
    treatmentPlans,
    payments,
    handleRemoveWorkItemOrTreatment,
    activeCareSession = null,
    onStartRctSession = null,
    onOpenRctWorkflow = null,
    patientId = null,
    attachments = [],
    attachmentLinks = [],
    onCreateAttachmentLink = null,
    onDeleteAttachmentLink = null,
    labOrders = [],
    isNativeComplete = false,
}) {
    if (!selectedTeeth || selectedTeeth.length === 0) {
        return null;
    }

    return (
        <div
            data-testid="chairside-selection-bar"
            className="space-y-4 rounded-card border border-border bg-surface p-4"
        >
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border pb-3">
                <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold text-text-secondary">
                        {t('patient_details.chart.selected_teeth', 'Selected Teeth')}:
                    </span>
                    <div className="flex flex-wrap items-center gap-1.5" data-testid="selected-teeth-badges">
                        {selectedTeeth.map((toothKey) => {
                            const fdi = Number.parseInt(toothKey, 10);
                            const palmer = fdiToPalmer(fdi);
                            const isActive = toothKey === resolvedActiveTooth;
                            return (
                                <button
                                    key={toothKey}
                                    type="button"
                                    onClick={() => setActiveToothKey(toothKey)}
                                    className={`inline-flex min-h-10 items-center gap-1.5 rounded-control px-3 py-1.5 text-xs font-semibold tabular-nums transition-colors duration-fast ${
                                        isActive
                                            ? 'bg-primary-700 text-white'
                                            : 'border border-border bg-surface-subtle text-text-primary hover:bg-surface-hover'
                                    }`}
                                    data-testid={`selected-tooth-badge-${toothKey}`}
                                >
                                    <span>{toothKey} ({palmer})</span>
                                    {isMultiSelectMode && (
                                        <span
                                            role="button"
                                            tabIndex={0}
                                            onClick={(e) => {
                                                e.stopPropagation();
                                                handleRemoveToothFromSelection(toothKey);
                                            }}
                                            onKeyDown={(e) => {
                                                if (e.key === 'Enter' || e.key === ' ') {
                                                    e.stopPropagation();
                                                    handleRemoveToothFromSelection(toothKey);
                                                }
                                            }}
                                            aria-label={`Remove tooth ${toothKey}`}
                                            className="inline-flex h-4 w-4 items-center justify-center rounded-full text-xs hover:bg-black/20"
                                        >
                                            ×
                                        </span>
                                    )}
                                </button>
                            );
                        })}
                    </div>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                    {activeCareSession ? (
                        <button
                            type="button"
                            onClick={onOpenRctWorkflow}
                            className="inline-flex min-h-10 items-center justify-center gap-1.5 rounded-control border border-primary bg-primary/10 px-3 py-1.5 text-xs font-semibold text-primary-700 hover:bg-primary/15 dark:text-primary-300"
                            data-testid="chairside-active-session-button"
                        >
                            <span>{t('care_session.active_session_btn', 'RCT Steps')}</span>
                        </button>
                    ) : (
                        <button
                            type="button"
                            onClick={() => onStartRctSession?.(resolvedActiveTooth || selectedTeeth[0])}
                            className="inline-flex min-h-10 items-center justify-center gap-1.5 rounded-control border border-primary/30 bg-primary/5 px-3 py-1.5 text-xs font-semibold text-primary-700 hover:bg-primary/10 dark:text-primary-300"
                            data-testid="chairside-start-rct-button"
                        >
                            <span>{t('care_session.start_rct_btn', 'Start RCT')}</span>
                        </button>
                    )}
                    <button
                        type="button"
                        onClick={handleClearSelection}
                        className="inline-flex min-h-10 items-center justify-center rounded-control border border-border bg-surface-subtle px-3 py-1.5 text-xs font-medium text-text-secondary hover:bg-surface-hover hover:text-text-primary"
                        data-testid="clear-selection-button"
                    >
                        {t('patient_details.chart.clear_selection', 'Clear Selection')}
                    </button>
                    <button
                        type="button"
                        onClick={handleRecordTreatmentFromSelection}
                        className="inline-flex min-h-10 items-center justify-center rounded-control border border-slate-300 dark:border-border bg-surface px-3.5 py-1.5 text-xs font-semibold text-text-primary hover:bg-surface-hover"
                        data-testid="record-treatment-button"
                        title={t('patient_details.chart.advanced_entry_tooltip', 'Open classic treatment entry modal')}
                    >
                        {t('patient_details.chart.advanced_entry', 'Advanced Entry')}
                    </button>
                </div>
            </div>

            {resolvedActiveTooth && (
                <div
                    className="flex flex-wrap items-center gap-2 border-b border-border pb-3"
                    data-testid="surface-pill-bar"
                >
                    <span className="me-1 text-xs font-semibold text-text-secondary tabular-nums">
                        {t('patient_details.chart.surfaces', 'Surfaces')} ({resolvedActiveTooth}):
                    </span>
                    {['M', 'D', 'O', 'I', 'B', 'L', 'P'].map((code) => {
                        const isSelected = activeSurfaces.includes(code);
                        return (
                            <button
                                key={code}
                                type="button"
                                onClick={() => handleToggleSurface(code)}
                                aria-pressed={isSelected}
                                data-testid={`surface-pill-${code}`}
                                className={`min-h-9 min-w-9 rounded-control border px-2.5 py-1 text-xs font-semibold transition-colors duration-fast ${
                                    isSelected
                                        ? 'border-primary-700 bg-primary-700 text-white'
                                        : 'border-border bg-surface-subtle text-text-primary hover:bg-surface-hover'
                                }`}
                            >
                                {code}
                            </button>
                        );
                    })}
                </div>
            )}

            <ChartQuickActionLauncher
                selectedTeeth={selectedTeeth}
                selectedSurfacesByTooth={selectedSurfacesByTooth}
                onAction={handleQuickLauncherAction}
                onActivateStickyTool={(tool) => {
                    setActiveStickyTool(tool);
                    setStickyAppliedCount(0);
                }}
                clinicProcedures={procedures}
                isLoading={proceduresLoading}
                onClose={handleClearSelection}
            />

            <ClinicalChartInspector
                copy={CLINICAL_CHART_COPY[i18n?.language?.startsWith('ar') ? 'ar' : 'en'] || CLINICAL_CHART_COPY.en}
                title={t('patient_details.chart.title')}
                selection={{
                    toothKey: resolvedActiveTooth,
                    surfaceCode: activeSurfaces[0] || null,
                    surfaceCodes: activeSurfaces,
                }}
                toothState={adaptedChart?.projection?.teeth?.[resolvedActiveTooth]}
                workItems={workspaceSnapshot?.work_items || []}
                treatments={history || []}
                treatmentPlans={treatmentPlans || []}
                payments={payments || []}
                labOrders={labOrders || []}
                onRemoveItem={handleRemoveWorkItemOrTreatment}
                patientId={patientId}
                attachments={attachments}
                attachmentLinks={attachmentLinks}
                onCreateAttachmentLink={onCreateAttachmentLink}
                onDeleteAttachmentLink={onDeleteAttachmentLink}
                activeCareSession={activeCareSession}
                isNativeComplete={isNativeComplete}
            />
        </div>
    );
}

ChairsideSelectionBar.propTypes = {
    selectedTeeth: PropTypes.arrayOf(PropTypes.string).isRequired,
    resolvedActiveTooth: PropTypes.string,
    setActiveToothKey: PropTypes.func.isRequired,
    handleRemoveToothFromSelection: PropTypes.func.isRequired,
    isMultiSelectMode: PropTypes.bool.isRequired,
    handleClearSelection: PropTypes.func.isRequired,
    handleRecordTreatmentFromSelection: PropTypes.func.isRequired,
    activeSurfaces: PropTypes.arrayOf(PropTypes.string).isRequired,
    handleToggleSurface: PropTypes.func.isRequired,
    selectedSurfacesByTooth: PropTypes.object.isRequired,
    handleQuickLauncherAction: PropTypes.func.isRequired,
    setActiveStickyTool: PropTypes.func.isRequired,
    setStickyAppliedCount: PropTypes.func.isRequired,
    procedures: PropTypes.array,
    i18n: PropTypes.object,
    t: PropTypes.func.isRequired,
    adaptedChart: PropTypes.object,
    workspaceSnapshot: PropTypes.object,
    history: PropTypes.array,
    treatmentPlans: PropTypes.array,
    payments: PropTypes.array,
    handleRemoveWorkItemOrTreatment: PropTypes.func.isRequired,
    attachments: PropTypes.array,
    attachmentLinks: PropTypes.array,
    onCreateAttachmentLink: PropTypes.func,
    onDeleteAttachmentLink: PropTypes.func,
    isNativeComplete: PropTypes.bool,
};
