import { Baby, SlidersHorizontal, X } from 'lucide-react';
import ClinicalChartRenderer from '@/features/clinical-chart/components/ClinicalChartRenderer';
import ChartStickyToolBanner from '@/features/clinical-chart/components/ChartStickyToolBanner';
import ChartQuickActionLauncher from '@/features/clinical-chart/components/ChartQuickActionLauncher';
import TreatmentPlansCard from '@/features/clinical-plans/TreatmentPlansCard';
import { CareSessionActiveBanner, ContinueTreatmentCard } from '@/features/care-sessions';
import OnboardingTooltip from '@/features/onboarding/components/OnboardingTooltip';
import { TabSkeleton } from '@/features/patients/components/PatientDetailsSkeletons';
import ClinicalWorkspaceStatusBanner from '@/features/patients/components/ClinicalWorkspaceStatusBanner';
import PlanOverlayActiveBanner from '@/features/patients/components/PlanOverlayActiveBanner';
import ChairsideSelectionBar from '@/features/patients/components/ChairsideSelectionBar';
import AssistantLauncherButton from '@/features/ai/AssistantLauncherButton';
import { formatApiError } from '@/utils/formatApiError';

/** Dental Chart workspace tab panel extracted from PatientDetails. */
const PatientChartTabPanel = ({
    id,
    canEditClinical = true,
    isPediatric,
    setIsPediatric,
    isMultiSelectMode,
    setIsMultiSelectMode,
    isQuickLauncherOpen,
    setIsQuickLauncherOpen,
    activeStickyTool,
    setActiveStickyTool,
    stickyAppliedCount,
    setStickyAppliedCount,
    setIsToothSelectModalOpen,
    workspaceLoading,
    workspaceIsError,
    workspaceError,
    refetchWorkspace,
    isSuperAdmin,
    adaptedChart,
    careSessionDisabledNotice,
    setCareSessionDisabledNotice,
    activeCareSession,
    setIsRctWorkflowOpen,
    setIsFinishSheetOpen,
    autosaveIndicator,
    resumableCareSession,
    handleResumeTreatment,
    startCareSessionMutation,
    transitionCareSessionMutation,
    handleTouchStart,
    handleTouchMove,
    handleTouchEnd,
    planOverlay,
    handleTogglePlanOverlay,
    selectedTeeth,
    handleQuickLauncherAction,
    procedures,
    proceduresLoading,
    resolvedActiveTooth,
    setActiveToothKey,
    handleRemoveToothFromSelection,
    handleClearSelection,
    handleRecordTreatmentFromSelection,
    activeSurfaces,
    handleToggleSurface,
    selectedSurfacesByTooth,
    i18n,
    t,
    workspaceSnapshot,
    history,
    treatmentPlans,
    payments,
    labOrders,
    handleRemoveWorkItemOrTreatment,
    handleStartRctSession,
    attachments,
    attachmentLinks = [],
    onCreateAttachmentLink = null,
    onDeleteAttachmentLink = null,
    isTreatmentPlansEnabled,
    activeOverlayPlanId,
    activeOverlayPhaseId,
    handlePerformPlanItem,
    isNativeWritesEnabled,
    isNativeComplete = false,
}) => (
    <div className="min-w-0 space-y-4">
        <div className="flex min-w-0 flex-col gap-3 md:flex-row md:items-center md:justify-between">
            <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                    <h3 className="break-words font-bold text-slate-800 dark:text-white">{t('patient_details.chart.title')}</h3>
                    {!workspaceLoading && !workspaceIsError && isSuperAdmin && (
                        <span
                            data-testid="clinical-workspace-read-mode"
                            data-read-mode={adaptedChart.readMode}
                            className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold ${
                                adaptedChart.readMode === 'VNEXT_PRIMARY'
                                    ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/30 dark:text-emerald-300'
                                    : adaptedChart.readMode === 'SHADOW'
                                        ? 'bg-amber-100 text-amber-800 dark:bg-amber-900/30 dark:text-amber-300'
                                        : 'bg-slate-100 text-slate-800 dark:bg-slate-800 dark:text-slate-300'
                            }`}
                        >
                            {t(`clinical.read_mode.${adaptedChart.readMode?.toLowerCase()}`, adaptedChart.readMode)}
                        </span>
                    )}
                </div>
                <p className="mt-1 break-words text-xs text-slate-500 dark:text-slate-400">{t('patient_details.chart.subtitle')}</p>
            </div>
            <div className="grid w-full min-w-0 grid-cols-2 gap-2 sm:flex sm:w-auto sm:flex-wrap">
                <button
                    type="button"
                    onClick={() => setIsPediatric(value => !value)}
                    className={`inline-flex min-h-10 items-center justify-center gap-2 rounded-control border px-3 py-2 text-sm font-medium transition-colors duration-fast ${isPediatric ? 'border-amber-300 bg-amber-50 text-amber-800 dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-300' : 'border-border bg-surface-subtle text-text-secondary hover:bg-surface-hover hover:text-text-primary'}`}
                    title={t('patient_details.chart.pediatric_mode')}
                >
                    <Baby size={16} className="shrink-0" aria-hidden="true" />
                    <span>{isPediatric ? t('patient_details.chart.child') : t('patient_details.chart.adult')}</span>
                </button>
                {canEditClinical && (
                <>
                <button
                    type="button"
                    onClick={() => setIsMultiSelectMode(value => !value)}
                    aria-pressed={isMultiSelectMode}
                    data-testid="chart-multi-select-toggle"
                    className={`inline-flex min-h-10 items-center justify-center gap-2 rounded-control border px-3 py-2 text-sm font-medium transition-colors duration-fast ${isMultiSelectMode ? 'border-primary bg-primary/10 text-primary-700 dark:text-primary-300' : 'border-border bg-surface-subtle text-text-secondary hover:bg-surface-hover hover:text-text-primary'}`}
                >
                    <span>{t('patient_details.chart.multi_select', 'Multi-Select')}</span>
                </button>
                <button
                    type="button"
                    onClick={() => setIsQuickLauncherOpen(value => !value)}
                    aria-pressed={isQuickLauncherOpen || !!activeStickyTool}
                    data-testid="chart-quick-tool-toggle"
                    className={`inline-flex min-h-10 items-center justify-center gap-2 rounded-control border px-3 py-2 text-sm font-medium transition-colors duration-fast ${isQuickLauncherOpen || activeStickyTool ? 'border-primary bg-primary/10 text-primary-700 dark:text-primary-300' : 'border-border bg-surface-subtle text-text-secondary hover:bg-surface-hover hover:text-text-primary'}`}
                    title={t('patient_details.chart.quick_tools', 'Quick Tools')}
                >
                    <SlidersHorizontal size={15} className="shrink-0" aria-hidden="true" />
                    <span>{t('patient_details.chart.quick_tools', 'Quick Tools')}</span>
                </button>
                </>
                )}
                {Number(id) > 0 && (
                    <AssistantLauncherButton
                        testId="patient-chart-assistant-launcher"
                        label={t('ai_chat.assist_here', 'Assistant')}
                        context={{
                            kind: 'patient',
                            patientId: Number(id),
                            source: 'patient_chart',
                            sourceRefs: [{ kind: 'patient', id: Number(id) }],
                        }}
                    />
                )}
                {canEditClinical && (
                <button
                    type="button"
                    onClick={() => setIsToothSelectModalOpen(true)}
                    data-testid="header-advanced-entry-button"
                    className="inline-flex min-h-10 items-center justify-center gap-2 rounded-control border border-slate-200 dark:border-border bg-surface-subtle px-3 py-2 text-sm font-medium text-text-secondary transition-colors duration-fast hover:bg-surface-hover hover:text-text-primary"
                    title={t('patient_details.chart.advanced_entry_tooltip', 'Open classic treatment entry modal')}
                >
                    <span>{t('patient_details.chart.advanced_entry', 'Advanced Entry')}</span>
                    <span className="sr-only">{t('patient_details.chart.new_treatment')}</span>
                </button>
                )}
            </div>
        </div>

        {!workspaceLoading && !workspaceIsError && (
            <ClinicalWorkspaceStatusBanner adaptedChart={adaptedChart} t={t} />
        )}

        {workspaceLoading ? (
            <TabSkeleton />
        ) : workspaceIsError ? (
            <section
                data-testid="clinical-workspace-error"
                className="rounded-xl border border-red-200 bg-red-50 p-3 text-red-700 sm:p-4"
            >
                <h4 className="font-bold">{t('patient_details.chart_error', 'Failed to load clinical workspace')}</h4>
                <p className="mt-1 text-sm">{formatApiError(workspaceError, workspaceError?.message || t('patient_details.unknown_error'))}</p>
                <button
                    type="button"
                    onClick={() => refetchWorkspace()}
                    className="mt-3 min-h-9 rounded-lg border border-red-200 bg-white px-3 py-1.5 text-xs font-bold text-red-700 transition-colors hover:bg-red-50"
                >
                    {t('patient_details.retry', 'Retry')}
                </button>
            </section>
        ) : (
            <>
                {careSessionDisabledNotice && (
                    <div
                        data-testid="care-session-disabled-notice"
                        className="mb-3 flex min-w-0 items-start justify-between gap-3 rounded-card border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 shadow-low"
                        role="alert"
                    >
                        <span className="font-medium">{careSessionDisabledNotice}</span>
                        <button
                            type="button"
                            onClick={() => setCareSessionDisabledNotice(null)}
                            className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-control text-amber-700 hover:bg-amber-100 hover:text-amber-900 dark:text-amber-300 dark:hover:bg-amber-900/40"
                            aria-label="Close"
                        >
                            <X size={15} aria-hidden="true" />
                        </button>
                    </div>
                )}
                {activeCareSession ? (
                    <div className="mb-3">
                        <CareSessionActiveBanner
                            session={activeCareSession}
                            onOpenWorkflow={() => setIsRctWorkflowOpen(true)}
                            onOpenFinishSheet={() => setIsFinishSheetOpen(true)}
                            patientId={id}
                            autosaveIndicator={autosaveIndicator}
                            t={t}
                        />
                    </div>
                ) : resumableCareSession?.has_resumable ? (
                    <div className="mb-3">
                        <ContinueTreatmentCard
                            resumableContext={resumableCareSession}
                            onResumeTreatment={handleResumeTreatment}
                            isResuming={startCareSessionMutation.isPending || transitionCareSessionMutation.isPending}
                            t={t}
                        />
                    </div>
                ) : null}
                <div
                    onTouchStart={handleTouchStart}
                    onTouchMove={handleTouchMove}
                    onTouchEnd={handleTouchEnd}
                    onTouchCancel={handleTouchEnd}
                    className="space-y-3"
                >
                    {canEditClinical && activeStickyTool && (
                        <ChartStickyToolBanner
                            activeTool={activeStickyTool}
                            appliedCount={stickyAppliedCount}
                            onExit={() => {
                                setActiveStickyTool(null);
                                setStickyAppliedCount(0);
                            }}
                            onSurfaceToggle={(surf) => {
                                setActiveStickyTool((prev) => {
                                    if (!prev) return null;
                                    const exists = prev.surfaces?.includes(surf);
                                    const nextSurfaces = exists
                                        ? prev.surfaces.filter((s) => s !== surf)
                                        : [...(prev.surfaces || []), surf];
                                    return { ...prev, surfaces: nextSurfaces };
                                });
                            }}
                        />
                    )}
                    <PlanOverlayActiveBanner
                        planOverlay={planOverlay}
                        onToggleOverlay={handleTogglePlanOverlay}
                        t={t}
                    />
                    <OnboardingTooltip tipKey="chart_click_tip" content={t('onboarding.chart_click_tip')} side="top">
                        <ClinicalChartRenderer input={adaptedChart.rendererInput} />
                    </OnboardingTooltip>
                </div>

                {canEditClinical && isQuickLauncherOpen && selectedTeeth.length === 0 && (
                    <div className="mt-3">
                        <ChartQuickActionLauncher
                            selectedTeeth={[]}
                            selectedSurfacesByTooth={{}}
                            onAction={handleQuickLauncherAction}
                            onActivateStickyTool={(tool) => {
                                setActiveStickyTool(tool);
                                setStickyAppliedCount(0);
                            }}
                            clinicProcedures={procedures}
                            isLoading={proceduresLoading}
                            onClose={() => setIsQuickLauncherOpen(false)}
                        />
                    </div>
                )}

                {canEditClinical && (
                <ChairsideSelectionBar
                    selectedTeeth={selectedTeeth}
                    resolvedActiveTooth={resolvedActiveTooth}
                    setActiveToothKey={setActiveToothKey}
                    handleRemoveToothFromSelection={handleRemoveToothFromSelection}
                    isMultiSelectMode={isMultiSelectMode}
                    handleClearSelection={handleClearSelection}
                    handleRecordTreatmentFromSelection={handleRecordTreatmentFromSelection}
                    activeSurfaces={activeSurfaces}
                    handleToggleSurface={handleToggleSurface}
                    selectedSurfacesByTooth={selectedSurfacesByTooth}
                    handleQuickLauncherAction={handleQuickLauncherAction}
                    setActiveStickyTool={setActiveStickyTool}
                    setStickyAppliedCount={setStickyAppliedCount}
                    procedures={procedures}
                    proceduresLoading={proceduresLoading}
                    i18n={i18n}
                    t={t}
                    adaptedChart={adaptedChart}
                    workspaceSnapshot={workspaceSnapshot}
                    history={history}
                    treatmentPlans={treatmentPlans}
                    payments={payments}
                    labOrders={labOrders}
                    handleRemoveWorkItemOrTreatment={handleRemoveWorkItemOrTreatment}
                    activeCareSession={activeCareSession}
                    onStartRctSession={handleStartRctSession}
                    onOpenRctWorkflow={() => setIsRctWorkflowOpen(true)}
                    patientId={id}
                    attachments={attachments}
                    attachmentLinks={attachmentLinks}
                    onCreateAttachmentLink={onCreateAttachmentLink}
                    onDeleteAttachmentLink={onDeleteAttachmentLink}
                    isNativeComplete={isNativeComplete}
                />
                )}
            </>
        )}

        {isTreatmentPlansEnabled && (
            <TreatmentPlansCard
                patientId={id}
                activeOverlayPlanId={activeOverlayPlanId}
                activeOverlayPhaseId={activeOverlayPhaseId}
                onToggleOverlay={handleTogglePlanOverlay}
                onPerformItem={handlePerformPlanItem}
                isNativeWritesEnabled={isNativeWritesEnabled}
            />
        )}
    </div>
);

export default PatientChartTabPanel;
