import ClinicalChartRenderer from '@/features/clinical-chart/components/ClinicalChartRenderer';
import QuickTreatmentSheet from '@/features/clinical-chart/components/QuickTreatmentSheet';
import EditPatientModal from '@/features/patients/modals/EditPatientModal.jsx';
import PrescriptionModal from '@/shared/ui/modals/PrescriptionModal';
import PaymentModal from '@/shared/ui/modals/PaymentModal';
import { ConfirmDialog, Modal, toast } from '@/shared/ui';
import { FinishCareSessionSheet, GenericVisitWorkspace } from '@/features/care-sessions';
import { formatApiError } from '@/utils/formatApiError';

/** Modal, sheet, and confirmation dialog stack extracted from PatientDetails. */
const PatientDetailsModals = ({
    id,
    patient,
    isEditPatientOpen,
    setIsEditPatientOpen,
    onCloseEditPatient,
    handleSavePatient,
    refetchPatient,
    isTreatmentSheetOpen,
    setIsTreatmentSheetOpen,
    setEditingTreatmentId,
    handleSaveTreatment,
    handleSaveMultiToothTreatment,
    refetchClinicalData,
    newTreatment,
    setNewTreatment,
    workspaceSnapshot,
    activeCareSession,
    refetchActiveSession,
    setActiveTab,
    setIsRctWorkflowOpen,
    handleResumeTreatment,
    editingTreatmentId,
    isNativeWritesEnabled,
    procedures,
    selectedToothCondition,
    setSelectedToothCondition,
    selectedTeeth,
    selectedSurfacesByTooth,
    setSelectedTeeth,
    isRxModalOpen,
    setIsRxModalOpen,
    handlePrintRx,
    isPaymentModalOpen,
    setIsPaymentModalOpen,
    handleSavePayment,
    accountSummary = null,
    isToothSelectModalOpen,
    setIsToothSelectModalOpen,
    adaptedModalChart,
    getInitialTreatment,
    isRctWorkflowOpen,
    visitWorkItems,
    handleUpdateStepStatus,
    handleSaveObservation,
    setIsFinishSheetOpen,
    careSessionDraftData,
    updateCareSessionDraft,
    flushCareSessionDraft,
    hasUnsavedCareSessionDraft,
    careSessionDraftStatus,
    resolveCareSessionDraftConflict,
    isFinishSheetOpen,
    handleFinishSession,
    finishCareSessionMutation,
    pendingConfirm,
    closePendingConfirm,
    executePendingConfirm,
    t,
}) => (
    <>
        <EditPatientModal
            isOpen={isEditPatientOpen}
            onClose={onCloseEditPatient || (() => setIsEditPatientOpen(false))}
            onSave={handleSavePatient}
            onReloadLatest={refetchPatient}
            initialData={patient}
        />

        <QuickTreatmentSheet
            isOpen={isTreatmentSheetOpen}
            onClose={() => {
                setIsTreatmentSheetOpen(false);
                setEditingTreatmentId(null);
            }}
            onSave={handleSaveTreatment}
            onSaveMultiTooth={handleSaveMultiToothTreatment}
            onRefetch={refetchClinicalData}
            onOpenCareSessions={async () => {
                setIsTreatmentSheetOpen(false);
                const targetWorkItemId = newTreatment.work_item_id ?? newTreatment.clinical_work_item_id;
                const item = (workspaceSnapshot?.work_items || []).find((candidate) => candidate.id === targetWorkItemId);
                if (!item) {
                    setActiveTab('history');
                    return;
                }
                if (activeCareSession) {
                    if (!(activeCareSession.procedures || []).some((procedure) => procedure.work_item_id === item.id)) {
                        try {
                            const { addCareSessionProcedure } = await import('@/api/patients');
                            await addCareSessionProcedure(id, activeCareSession.id, item.id);
                            await refetchActiveSession();
                        } catch (error) {
                            toast.error(
                                formatApiError(
                                    error,
                                    t('care_session.start_error', 'Failed to add procedure to active session')
                                )
                            );
                            return;
                        }
                    }
                    setIsRctWorkflowOpen(true);
                } else {
                    await handleResumeTreatment({ workItemId: item.id, procedureCode: item.code });
                }
            }}
            initialData={newTreatment}
            isEditing={Boolean(editingTreatmentId)}
            isNativeWritesEnabled={isNativeWritesEnabled}
            procedures={procedures}
            patient={patient}
            selectedToothCondition={selectedToothCondition}
            setSelectedToothCondition={setSelectedToothCondition}
            selectedTeeth={selectedTeeth}
            selectedSurfacesByTooth={selectedSurfacesByTooth}
            teethStatus={workspaceSnapshot?.teeth || null}
            onSelectionChange={setSelectedTeeth}
        />

        <PrescriptionModal
            isOpen={isRxModalOpen}
            onClose={() => setIsRxModalOpen(false)}
            onPrint={handlePrintRx}
            patient={patient}
        />

        <PaymentModal
            isOpen={isPaymentModalOpen}
            onClose={() => setIsPaymentModalOpen(false)}
            onAdd={handleSavePayment}
            patientId={id}
            remainingBalance={
                accountSummary?.outstanding_balance !== undefined
                && accountSummary?.outstanding_balance !== null
                && Number.isFinite(Number(accountSummary.outstanding_balance))
                    ? Number(accountSummary.outstanding_balance)
                    : null
            }
            balanceUnavailable={!accountSummary}
        />

        {isToothSelectModalOpen && (
            <Modal
                isOpen={isToothSelectModalOpen}
                onClose={() => setIsToothSelectModalOpen(false)}
                title={t('patientDetails.chart.select_tooth')}
                size="lg"
            >
                <div className="min-w-0 space-y-4">
                    <ClinicalChartRenderer input={adaptedModalChart.rendererInput} />
                    <div className="sticky bottom-0 z-10 -mx-3 border-t border-border bg-surface-elevated px-3 pb-[max(0.25rem,env(safe-area-inset-bottom))] pt-3 sm:-mx-4 sm:px-4">
                        <button
                            type="button"
                            onClick={() => {
                                setNewTreatment({
                                    ...getInitialTreatment(),
                                    tooth_number: '',
                                    prefill_source: 'tooth_picker_no_tooth',
                                    selectedTeeth: [],
                                    default_price_list_id: patient?.default_price_list_id,
                                });
                                setIsToothSelectModalOpen(false);
                                setIsTreatmentSheetOpen(true);
                            }}
                            className="min-h-11 w-full rounded-xl bg-slate-100 px-4 py-2.5 font-bold text-slate-600 transition-colors hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-300 dark:hover:bg-slate-700"
                        >
                            {t('patient_details.chart.continue_no_tooth')}
                        </button>
                    </div>
                </div>
            </Modal>
        )}

        {isRctWorkflowOpen && activeCareSession && (
            <GenericVisitWorkspace
                session={activeCareSession}
                patient={patient}
                patientWorkItems={visitWorkItems}
                isOpen={isRctWorkflowOpen}
                onClose={() => setIsRctWorkflowOpen(false)}
                onUpdateStepStatus={handleUpdateStepStatus}
                onSaveObservation={handleSaveObservation}
                onOpenFinishSheet={() => {
                    setIsRctWorkflowOpen(false);
                    setIsFinishSheetOpen(true);
                }}
                draftData={careSessionDraftData}
                onDraftChange={updateCareSessionDraft}
                onFlushDraft={flushCareSessionDraft}
                hasUnsavedDraftChanges={hasUnsavedCareSessionDraft}
                careSessionDraftStatus={careSessionDraftStatus}
                resolveConflict={resolveCareSessionDraftConflict}
                refetchSession={refetchActiveSession}
                t={t}
            />
        )}

        {isFinishSheetOpen && activeCareSession && (
            <FinishCareSessionSheet
                isOpen={isFinishSheetOpen}
                onClose={() => setIsFinishSheetOpen(false)}
                session={activeCareSession}
                patientWorkItems={visitWorkItems}
                patientName={patient?.name || ''}
                onFinishSession={handleFinishSession}
                isFinishing={finishCareSessionMutation.isPending}
                draftData={careSessionDraftData}
                onDraftChange={updateCareSessionDraft}
                t={t}
            />
        )}

        <ConfirmDialog
            isOpen={Boolean(pendingConfirm)}
            onClose={closePendingConfirm}
            onConfirm={executePendingConfirm}
            title={pendingConfirm?.title || t('common.confirm', 'Confirm')}
            message={pendingConfirm?.message || ''}
            confirmText={t('common.delete', 'Delete')}
            cancelText={t('common.cancel', 'Cancel')}
            variant="danger"
        />
    </>
);

export default PatientDetailsModals;
