import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useAuth } from '@/auth/useAuth';
import { useAuthStore } from '@/store/auth.store';
import { createPermissionState } from '@/auth/usePermissions';
import { useTenantStore } from '@/store/tenant.store';
import { adaptWorkspaceSnapshotToRenderer } from '@/features/clinical-chart/adapters/workspaceSnapshotAdapter';
import PatientInfoCard from '@/features/patients/PatientInfoCard';
import { useProcedures } from '@/shared/context/ProceduresContext';
import { recordOnboardingEvent } from '@/api/onboarding';
import { Breadcrumb, Button, TabGroup, toast } from '@/shared/ui';
import { useTranslation } from 'react-i18next';
import { useHotkeys } from 'react-hotkeys-hook';
import {
    usePatient,
    usePatientTeeth,
    usePatientClinicalWorkspace,
    usePatientTreatments,
    usePatientPayments,
    usePatientLabOrders,
    usePatientAttachments,
    usePatientClinicalAttachmentLinks,
    useCreateClinicalAttachmentLink,
    useDeleteClinicalAttachmentLink,
    useCreatePayment,
    useVoidPayment,
    useDeletePayment,
    useTenantFeatures,
    usePatientClinicalPlans,
    useActiveCareSession,
    useResumableCareSession,
    useStartCareSession,
    useFinishCareSession,
    useTransitionCareSession,
    useUpdateCareSessionStep,
    useApplyCareSessionTemplate,
    useRecordCareObservation,
} from '@/hooks/usePatientDetails';
import {
    usePatientIdentityDenial,
    isTerminalPatientIdentityError,
    purgePatientIdentityScopeCache,
} from '@/hooks/usePatientIdentityAccess';
import { useCareSessionDraft } from '@/features/care-sessions';
import { useTreatmentOperations } from '@/features/patients/hooks/useTreatmentOperations';
import { usePatientClinicalWorkItems } from '@/features/patients/hooks/usePatientClinicalWorkItems';
import { Loader2, CheckCircle2, AlertTriangle, Activity, FileText, WalletCards, FolderOpen, FlaskConical } from 'lucide-react';

import { getTodayStr } from '../utils/toothUtils';
import { formatApiError } from '@/utils/formatApiError';
import {
    createPatientClinicalFinding,
    createPatientClinicalFindingsBulk,
    createPatientClinicalProcedure,
    createPatientClinicalProceduresBulk,
    updateToothStatus,
} from '../api';

import { useFinancePermissions } from '@/features/finance/useFinancePermissions';
import { TabSkeleton, PatientInfoSkeleton } from '@/features/patients/components/PatientDetailsSkeletons';
import { usePatientTouchScrollGuard } from '@/features/patients/hooks/usePatientTouchScrollGuard';
import { usePatientChartSelection } from '@/features/patients/hooks/usePatientChartSelection';
import { usePatientPlanOverlay } from '@/features/patients/hooks/usePatientPlanOverlay';
import { usePatientRecordActions } from '@/features/patients/hooks/usePatientRecordActions';
import {
    parseAuthoritativeAccountSummary,
    usePatientAccountSummary,
} from '@/features/patients/hooks/usePatientAccountSummary';
import { invalidatePatientClinicalQueries } from '@/features/patients/utils/invalidatePatientClinicalQueries';
import { buildTreatmentPrefill } from '@/features/patients/utils/buildTreatmentPrefill';
import PatientChartTabPanel from '@/features/patients/components/PatientChartTabPanel';
import PatientDetailsModals from '@/features/patients/components/PatientDetailsModals';

const TreatmentHistory = lazy(() => import('@/features/patients/PatientTabs/TreatmentHistory'));
const PatientFiles = lazy(() => import('@/features/patients/PatientTabs/PatientFiles'));
const PatientBilling = lazy(() => import('@/features/patients/PatientTabs/PatientBilling'));
const LabOrdersTab = lazy(() => import('@/features/lab/LabOrdersTab'));

const EMPTY_ARRAY = [];

const isDomainNativeComplete = (snapshot, domain) => {
    if (!snapshot || snapshot.read_mode !== 'VNEXT_PRIMARY') return false;
    if (snapshot.coverage?.[domain] !== 'COMPLETE') return false;
    const warnings = Array.isArray(snapshot.warnings) ? snapshot.warnings : [];
    return !warnings.some(
        (w) => w?.code === 'FALLBACK_DATA_ACTIVE' || w?.code === 'LEGACY_WRITE_COMPATIBILITY_ACTIVE'
    );
};

const hasLegacyDoctorClinicalWrite = (user) => {
    if (String(user?.role || '').toLowerCase() !== 'doctor') return false;
    if (Array.isArray(user?.effective_permissions)) return false;
    let legacyPermissions = user?.permissions;
    if (typeof legacyPermissions === 'string') {
        try {
            legacyPermissions = JSON.parse(legacyPermissions);
        } catch {
            return false;
        }
    }
    return Array.isArray(legacyPermissions)
        && legacyPermissions.includes('clinical:write')
        && !legacyPermissions.includes('clinical:read');
};

const isNativeWritesDisabledError = (err) => {
    if (err?.response?.status !== 404) return false;
    const detail = err?.response?.data?.detail;
    if (typeof detail === 'string') {
        return detail.includes('Clinical native writes are disabled');
    }
    if (detail && typeof detail === 'object') {
        return (
            (typeof detail.message === 'string' && detail.message.includes('Clinical native writes are disabled')) ||
            (typeof detail.detail === 'string' && detail.detail.includes('Clinical native writes are disabled'))
        );
    }
    return false;
};

export default function PatientDetails() {
    const tenantStoreTenantId = useTenantStore((state) => state.tenant?.id ?? state.tenant?.tenant_id ?? null);

    let authUser = null;
    try {
        const auth = useAuth();
        authUser = auth?.user;
    } catch {
        authUser = useAuthStore.getState?.()?.user || null;
    }
    const queryClient = useQueryClient();
    const { t } = useTranslation();
    const navigate = useNavigate();
    const { id } = useParams();

    // A clinic or actor change must also reset the chart tools and open dialogs.
    const tenantKey = JSON.stringify([
        authUser?.tenant_id ?? authUser?.tenantId ?? tenantStoreTenantId,
        tenantStoreTenantId,
        authUser?.id,
        authUser?.role,
    ]);

    const {
        data: patient,
        isLoading: patientLoading,
        error: patientError,
        isFetching: patientFetching,
        refetch: refetchPatient,
    } = usePatient(id, { tenantKey });
    const {
        isDenied: identityDeniedInCache,
        denialStatus,
        setDenied: setIdentityDenied,
    } = usePatientIdentityDenial(id, tenantKey);

    const routePatientId = id ? String(id) : '';
    const identityPatientId = patient?.id ?? patient?.patient_id;
    const identityMatchesRoute = Boolean(
        routePatientId
        && identityPatientId !== undefined
        && identityPatientId !== null
        && String(identityPatientId) === routePatientId,
    );
    const terminalIdentityError = isTerminalPatientIdentityError(patientError);
    const identityEffectiveStatus = Number(patientError?.response?.status ?? patientError?.status ?? denialStatus);
    const identityReady = identityMatchesRoute && !terminalIdentityError && !identityDeniedInCache;
    const identityInitialLoading = !identityMatchesRoute && !patientError && Boolean(patientLoading);

    useEffect(() => {
        if (terminalIdentityError && !identityDeniedInCache) {
            setIdentityDenied(true, identityEffectiveStatus);
            purgePatientIdentityScopeCache(queryClient, id);
        }
    }, [terminalIdentityError, identityDeniedInCache, identityEffectiveStatus, queryClient, id, setIdentityDenied]);

    useEffect(() => {
        if (identityMatchesRoute && !patientError && !patientFetching && identityDeniedInCache) {
            setIdentityDenied(false);
        }
    }, [identityMatchesRoute, patientError, patientFetching, identityDeniedInCache, setIdentityDenied]);

    if (!identityReady) {
        const serverDetail = patientError?.response?.data?.detail;
        const fallbackDetail = typeof serverDetail === 'string'
            ? serverDetail
            : (patientError?.message || t('patient_details.unknown_error', 'Unknown error'));

        const identityDetail = !id
            ? t('patient_details.identity_missing', 'No patient was selected.')
            : identityEffectiveStatus === 403
                ? t('patient_details.access_denied', 'You no longer have access to this patient.')
                : identityEffectiveStatus === 404 || identityEffectiveStatus === 410
                    ? t('patient_details.not_found', 'This patient record is not available.')
                    : fallbackDetail;

        return (
            <div className="min-w-0 space-y-4 pb-8 sm:space-y-6 sm:pb-10">
                {identityInitialLoading ? (
                    <PatientInfoSkeleton />
                ) : (
                    <section
                        data-testid="patient-identity-error"
                        role="alert"
                        className="rounded-xl border border-red-200 bg-red-50 p-3 text-red-700 sm:p-4 dark:border-red-800 dark:bg-red-950 dark:text-red-100"
                    >
                        <h2 className="mb-1 font-bold text-red-700 dark:text-red-100">
                            {identityEffectiveStatus === 403
                                ? t('patient_details.no_access_title', 'You do not have permission to access this patient')
                                : t('patient_details.loading_error', 'Failed to load patient data')}
                        </h2>
                        <p className="break-words text-sm text-red-700 dark:text-red-100">{identityDetail}</p>
                        <div className="mt-3 grid grid-cols-1 gap-2 min-[360px]:grid-cols-2 sm:flex">
                            <Button variant="secondary" onClick={() => refetchPatient()} isLoading={patientFetching}>
                                {t('patient_details.retry', 'Retry')}
                            </Button>
                            <Button variant="secondary" onClick={() => navigate('/patients')}>
                                {t('sidebar.patients', 'Patients')}
                            </Button>
                        </div>
                    </section>
                )}
            </div>
        );
    }

    return (
        <PatientDetailsContent
            key={JSON.stringify([tenantKey, id])}
            id={id}
            patient={patient}
            authUser={authUser}
            refetchPatient={refetchPatient}
            isStaleIdentityRefresh={Boolean(patientError)}
            patientFetching={patientFetching}
        />
    );
}

function PatientDetailsContent({ id, patient, authUser, refetchPatient, isStaleIdentityRefresh, patientFetching }) {
    const isSuperAdmin = authUser?.role === 'super_admin';
    const queryClient = useQueryClient();
    const { t, i18n } = useTranslation();
    const navigate = useNavigate();
    const [searchParams, setSearchParams] = useSearchParams();
    const rawRequestedTab = searchParams.get('tab') || 'chart';
    const requestedTab = rawRequestedTab === 'timeline' ? 'chart' : rawRequestedTab;
    const [activeTab, setActiveTab] = useState(requestedTab);

    const permissionState = useMemo(() => createPermissionState(authUser), [authUser]);
    const canViewClinical = permissionState.canViewModule('clinical')
        && (
            permissionState.hasPermission('clinical:read')
            || hasLegacyDoctorClinicalWrite(authUser)
        );
    const canEditClinical = canViewClinical && permissionState.canEditModule('clinical');
    const canViewFinance = permissionState.canViewModule('finance')
        && (
            permissionState.hasPermission('finance:receivable:read')
            || permissionState.hasPermission('financial:read')
        );
    const canEditFinance = canViewFinance && permissionState.canEditModule('finance');
    const canViewLabs = permissionState.canViewModule('labs');
    const canEditPatients = permissionState.canEditModule('patients');
    const canEditAppointments = permissionState.canEditModule('appointments');
    const canEditLabs = permissionState.canEditModule('labs');
    const allowedTabIds = useMemo(() => [
        ...(canViewClinical ? ['chart', 'history'] : []),
        'files',
        ...(canViewFinance ? ['billing'] : []),
        ...(canViewLabs ? ['labs'] : []),
    ], [canViewClinical, canViewFinance, canViewLabs]);

    useEffect(() => {
        if (id) {
            recordOnboardingEvent('patient_file_opened').catch(() => {});
        }
    }, [id]);

    const handleTabChange = (tabId) => {
        setActiveTab(tabId);
        setSearchParams({ tab: tabId }, { replace: true });
    };

    const { procedures, loading: proceduresLoading } = useProcedures();
    const [isPediatric, setIsPediatric] = useState(false);
    const [isToothSelectModalOpen, setIsToothSelectModalOpen] = useState(false);

    const [isEditPatientOpen, setIsEditPatientOpen] = useState(false);
    const editModalSessionTokenRef = useRef(0);
    const openEditPatientModal = useCallback(() => {
        editModalSessionTokenRef.current += 1;
        setIsEditPatientOpen(true);
    }, []);
    const closeEditPatientModal = useCallback(() => {
        editModalSessionTokenRef.current += 1;
        setIsEditPatientOpen(false);
    }, []);
    useEffect(() => {
        editModalSessionTokenRef.current += 1;
        return () => {
            editModalSessionTokenRef.current += 1;
        };
    }, [id]);
    const [isRxModalOpen, setIsRxModalOpen] = useState(false);
    const [isTreatmentSheetOpen, setIsTreatmentSheetOpen] = useState(false);
    const [isPaymentModalOpen, setIsPaymentModalOpen] = useState(false);

    useEffect(() => {
        setActiveTab(allowedTabIds.includes(requestedTab) ? requestedTab : allowedTabIds[0]);
    }, [requestedTab, allowedTabIds]);

    const getInitialTreatment = useCallback(() => ({
        date: getTodayStr(),
        diagnosis: '',
        procedure: '',
        cost: '',
        discount: '',
        tooth_number: '',
        surface: '',
        surfaces: [],
        target_kind: 'tooth',
        canal_count: '',
        canals: [{ name: '', length: '' }],
        sessions: '',
        complications: '',
        notes: '',
    }), []);

    const [newTreatment, setNewTreatment] = useState(getInitialTreatment);
    const [editingTreatmentId, setEditingTreatmentId] = useState(null);
    const [selectedToothCondition, setSelectedToothCondition] = useState('Healthy');

    const {
        data: workspaceSnapshot,
        isLoading: workspaceLoading,
        isError: workspaceIsError,
        error: workspaceError,
        refetch: refetchWorkspace,
    } = usePatientClinicalWorkspace(id, {
        enabled: canViewClinical && (activeTab === 'chart' || isToothSelectModalOpen),
    });
    const isTeethNativeComplete = isDomainNativeComplete(workspaceSnapshot, 'teeth');
    const isTreatmentsNativeComplete = isDomainNativeComplete(workspaceSnapshot, 'treatments');
    const { data: teethStatus = {}, refetch: refetchTeeth } = usePatientTeeth(
        id,
        activeTab === 'chart' && canViewClinical && !workspaceLoading && !isTeethNativeComplete
    );

    const { data: tenantFeatures = EMPTY_ARRAY, isLoading: tenantFeaturesLoading, refetch: refetchTenantFeatures } = useTenantFeatures();
    const isTreatmentPlansEnabled = Array.isArray(tenantFeatures) && tenantFeatures.includes('clinical_treatment_plans');
    const isNativeWritesEnabled = Array.isArray(tenantFeatures) && tenantFeatures.includes('clinical_vnext_native_writes');

    const effectiveTeethStatusRef = useRef({});
    const executeClinicalActionRef = useRef(null);

    const { isTouchScrollingRef, handleTouchStart, handleTouchMove, handleTouchEnd } = usePatientTouchScrollGuard();

    const {
        selectedTeeth,
        setSelectedTeeth,
        selectedSurfacesByTooth,
        isMultiSelectMode,
        setIsMultiSelectMode,
        setActiveToothKey,
        activeStickyTool,
        setActiveStickyTool,
        stickyAppliedCount,
        setStickyAppliedCount,
        isQuickLauncherOpen,
        setIsQuickLauncherOpen,
        activeOverlayPlanId,
        activeOverlayPhaseId,
        resolvedActiveTooth,
        activeSurfaces,
        handleModalToothSelect,
        handleToothClick,
        handleSurfaceClick,
        handleToggleSurface,
        handleRecordTreatmentFromSelection,
        handleClearSelection,
        handleRemoveToothFromSelection,
        handleTogglePlanOverlay,
    } = usePatientChartSelection({
        isPediatric,
        patient,
        effectiveTeethStatusRef,
        isTouchScrollingRef,
        executeClinicalActionRef,
        setNewTreatment,
        setIsTreatmentSheetOpen,
        setSelectedToothCondition,
        getInitialTreatment,
    });

    const effectiveSnapshot = useMemo(() => {
        if (workspaceSnapshot) return workspaceSnapshot;
        if (!teethStatus || Object.keys(teethStatus).length === 0) return null;
        const teeth = {};
        Object.entries(teethStatus).forEach(([num, item]) => {
            teeth[String(num)] = {
                condition: item?.condition,
                notes: item?.notes,
            };
        });
        return { teeth };
    }, [workspaceSnapshot, teethStatus]);

    const { data: treatmentPlans = EMPTY_ARRAY } = usePatientClinicalPlans(id, {
        enabled: canViewClinical && isTreatmentPlansEnabled && !!id,
    });

    const planOverlay = usePatientPlanOverlay({
        activeOverlayPlanId,
        activeOverlayPhaseId,
        treatmentPlans,
    });

    const { data: labOrders = EMPTY_ARRAY } = usePatientLabOrders(
        id,
        (canViewClinical && activeTab === 'chart') || (canViewLabs && activeTab === 'labs')
    );

    const { data: activeCareSession, refetch: refetchActiveSession } = useActiveCareSession(id, {
        enabled: !!id && activeTab === 'chart' && canViewClinical && isNativeWritesEnabled,
    });
    const { data: resumableCareSession, refetch: refetchResumableSession } = useResumableCareSession(id, {
        enabled: !!id && activeTab === 'chart' && canViewClinical && isNativeWritesEnabled,
    });
    const startCareSessionMutation = useStartCareSession();
    const finishCareSessionMutation = useFinishCareSession();
    const transitionCareSessionMutation = useTransitionCareSession();
    const updateCareSessionStepMutation = useUpdateCareSessionStep();
    const applyCareSessionTemplateMutation = useApplyCareSessionTemplate();
    const recordCareObservationMutation = useRecordCareObservation();

    const {
        draftData: careSessionDraftData,
        updateDraft: updateCareSessionDraft,
        discardDraft: discardCareSessionDraft,
        status: careSessionDraftStatus,
        hasUnsavedChanges: hasUnsavedCareSessionDraft,
        resolveConflict: resolveCareSessionDraftConflict,
        saveNow: flushCareSessionDraft,
    } = useCareSessionDraft({
        patientId: id ? Number(id) : null,
        careSessionId: activeCareSession?.id || null,
        enabled: Boolean(activeCareSession?.id && isNativeWritesEnabled),
    });

    const autosaveIndicator = useMemo(() => {
        if (!activeCareSession || careSessionDraftStatus === 'idle') return null;
        return (
            <div data-testid="care-session-autosave-indicator" className="inline-flex items-center gap-1.5 text-xs">
                {careSessionDraftStatus === 'saving' && (
                    <span className="flex items-center gap-1 text-slate-500 font-medium">
                        <Loader2 className="h-3 w-3 animate-spin" />
                        <span>{t('care_session.saving_draft', 'Saving draft...')}</span>
                    </span>
                )}
                {careSessionDraftStatus === 'saved' && (
                    <span className="flex items-center gap-1 text-emerald-600 font-medium">
                        <CheckCircle2 className="h-3 w-3" />
                        <span>{t('care_session.draft_saved', 'Draft autosaved')}</span>
                    </span>
                )}
                {careSessionDraftStatus === 'conflict' && (
                    <span className="flex items-center gap-1 text-amber-600 font-bold">
                        <AlertTriangle className="h-3 w-3" />
                        <span>{t('care_session.draft_conflict', 'Draft conflict')}</span>
                        <button
                            type="button"
                            onClick={() => resolveCareSessionDraftConflict({ overwrite: true })}
                            className="underline text-xs ml-1 text-amber-700 hover:text-amber-900"
                        >
                            {t('common.overwrite', 'Overwrite')}
                        </button>
                    </span>
                )}
                {careSessionDraftStatus === 'error' && (
                    <span className="flex items-center gap-1 text-red-500 font-medium">
                        <AlertTriangle className="h-3 w-3" />
                        <span>{t('care_session.draft_error', 'Sync error')}</span>
                    </span>
                )}
            </div>
        );
    }, [activeCareSession, careSessionDraftStatus, resolveCareSessionDraftConflict, t]);

    const [isRctWorkflowOpen, setIsRctWorkflowOpen] = useState(false);
    const [isFinishSheetOpen, setIsFinishSheetOpen] = useState(false);
    const { data: linkedClinicalWorkItems } = usePatientClinicalWorkItems(
        id, isNativeWritesEnabled && Boolean(activeCareSession) && (isRctWorkflowOpen || isFinishSheetOpen)
    );
    const visitWorkItems = linkedClinicalWorkItems ?? workspaceSnapshot?.work_items ?? [];
    const [careSessionDisabledNotice, setCareSessionDisabledNotice] = useState(null);

    const handleStartRctSession = useCallback(async (targetToothKey) => {
        try {
            const tooth = targetToothKey || resolvedActiveTooth || '46';
            const sessionRes = await startCareSessionMutation.mutateAsync({
                patientId: id,
                data: { notes: `Started RCT workflow on tooth ${tooth}` },
            });
            const createdSession = sessionRes.data;
            if (createdSession?.id) {
                await applyCareSessionTemplateMutation.mutateAsync({
                    patientId: id,
                    sessionId: createdSession.id,
                    data: { template_code: 'ENDO_RCT' },
                });
                await refetchActiveSession();
                await refetchResumableSession();
                setIsRctWorkflowOpen(true);
                toast.success(t('care_session.rct_started', 'RCT care session started successfully'));
            }
        } catch (err) {
            if (isNativeWritesDisabledError(err)) {
                const disabledMsg = t('care_session.disabled_message', 'ميزة الجلسات الجديدة غير مفعّلة لهذه العيادة');
                toast.error(disabledMsg);
                setCareSessionDisabledNotice(disabledMsg);
                return;
            }
            toast.error(formatApiError(err, t('care_session.start_error', 'Failed to start care session')));
        }
    }, [id, resolvedActiveTooth, startCareSessionMutation, applyCareSessionTemplateMutation, refetchActiveSession, refetchResumableSession, t]);

    const handleResumeTreatment = useCallback(async ({ workItemId, workItemIds, sessionId, isPaused, toothKey, procedureCode }) => {
        try {
            if (isPaused && sessionId) {
                await transitionCareSessionMutation.mutateAsync({
                    patientId: id,
                    sessionId,
                    data: { to_status: 'in_progress' },
                });
            } else {
                const effectiveWorkItemIds = (workItemIds && workItemIds.length > 0)
                    ? workItemIds
                    : (workItemId ? [workItemId] : undefined);

                const sessionRes = await startCareSessionMutation.mutateAsync({
                    patientId: id,
                    data: {
                        resume_work_item_id: effectiveWorkItemIds?.[0] || workItemId || undefined,
                        resume_work_item_ids: effectiveWorkItemIds,
                        resume_from_session_id: sessionId || undefined,
                        notes: toothKey ? `Resumed treatment on tooth ${toothKey}` : undefined,
                    },
                });
                const createdSession = sessionRes.data;
                if (createdSession?.id) {
                    const existingWorkItemIdsWithSteps = new Set(
                        (createdSession.steps || []).map((s) => s.work_item_id).filter(Boolean)
                    );

                    const itemsToApply = (resumableCareSession?.items || []).filter(
                        (it) => !effectiveWorkItemIds || effectiveWorkItemIds.includes(it.work_item_id)
                    );

                    if (itemsToApply.length > 0) {
                        for (const it of itemsToApply) {
                            if (!existingWorkItemIdsWithSteps.has(it.work_item_id)) {
                                const templateCode = it.procedure_code || 'ENDO_RCT';
                                await applyCareSessionTemplateMutation.mutateAsync({
                                    patientId: id,
                                    sessionId: createdSession.id,
                                    data: { template_code: templateCode, work_item_id: it.work_item_id },
                                });
                            }
                        }
                    } else if (workItemId && !existingWorkItemIdsWithSteps.has(workItemId)) {
                        const templateCode = procedureCode || 'ENDO_RCT';
                        await applyCareSessionTemplateMutation.mutateAsync({
                            patientId: id,
                            sessionId: createdSession.id,
                            data: { template_code: templateCode, work_item_id: workItemId },
                        });
                    }
                }
            }
            await refetchActiveSession();
            await refetchResumableSession();
            setIsRctWorkflowOpen(true);
            toast.success(t('care_session.resumed_success', 'Treatment resumed successfully'));
        } catch (err) {
            if (isNativeWritesDisabledError(err)) {
                const disabledMsg = t('care_session.disabled_message', 'ميزة الجلسات الجديدة غير مفعّلة لهذه العيادة');
                toast.error(disabledMsg);
                setCareSessionDisabledNotice(disabledMsg);
                return;
            }
            toast.error(formatApiError(err, t('care_session.resume_error', 'Failed to resume treatment')));
        }
    }, [id, resumableCareSession?.items, transitionCareSessionMutation, startCareSessionMutation, applyCareSessionTemplateMutation, refetchActiveSession, refetchResumableSession, t]);

    const handleUpdateStepStatus = useCallback(async (stepId, updateData, legacyNotes) => {
        if (!activeCareSession?.id) return false;
        const payload = typeof updateData === 'string'
            ? { status: updateData, ...(legacyNotes ? { notes: legacyNotes } : {}) }
            : updateData;
        try {
            await updateCareSessionStepMutation.mutateAsync({
                patientId: id,
                sessionId: activeCareSession.id,
                stepId,
                data: payload,
            });
            await refetchActiveSession();
            return true;
        } catch (err) {
            toast.error(formatApiError(err, t('care_session.step_update_error', 'Failed to update step')));
            return false;
        }
    }, [id, activeCareSession?.id, updateCareSessionStepMutation, refetchActiveSession, t]);

    const handleSaveObservation = useCallback(async (obsData, { batch = false } = {}) => {
        if (!activeCareSession?.id) return;
        try {
            const lengthMm = obsData.structured_value?.length_mm ?? obsData.length_mm;
            const refPoint = obsData.structured_value?.reference_point ?? obsData.reference_point;
            const maf = obsData.structured_value?.maf ?? obsData.maf;
            await recordCareObservationMutation.mutateAsync({
                patientId: id,
                sessionId: activeCareSession.id,
                data: {
                    observation_code: obsData.observation_code || 'working_length',
                    work_item_id: obsData.work_item_id,
                    tooth_key: String(obsData.tooth_key),
                    root_id: obsData.root_id,
                    canal_id: obsData.canal_id,
                    structured_value: obsData.structured_value || {
                        length_mm: lengthMm != null ? Number(lengthMm) : undefined,
                        reference_point: refPoint,
                        maf: maf,
                        ...(obsData.taper != null ? { taper: obsData.taper } : {}),
                    },
                    notes: obsData.notes,
                },
            });
            await refetchActiveSession();
            if (!batch) toast.success(t('care_session.length_saved', `Saved ${obsData.canal_id} length: ${lengthMm} mm`));
            return true;
        } catch (err) {
            if (!batch) toast.error(formatApiError(err, 'Failed to record measurement'));
            return false;
        }
    }, [id, activeCareSession?.id, recordCareObservationMutation, refetchActiveSession, t]);

    const handleFinishSession = useCallback(async ({ notes, next_visit_request } = {}) => {
        if (!activeCareSession?.id) return;
        try {
            if (flushCareSessionDraft) {
                await flushCareSessionDraft();
            }
            await finishCareSessionMutation.mutateAsync({
                patientId: id,
                sessionId: activeCareSession.id,
                data: { notes, next_visit_request },
            });
            await discardCareSessionDraft();
            await refetchActiveSession();
            await refetchResumableSession();
            refetchWorkspace();
            setIsRctWorkflowOpen(false);
            setIsFinishSheetOpen(false);
            toast.success(t('care_session.finished_success', 'Care session completed successfully'));
            return true;
        } catch (err) {
            toast.error(formatApiError(err, t('care_session.finish_error', 'Failed to finish care session')));
            return false;
        }
    }, [id, activeCareSession?.id, finishCareSessionMutation, discardCareSessionDraft, flushCareSessionDraft, refetchActiveSession, refetchResumableSession, refetchWorkspace, t]);

    const adaptedChart = useMemo(() => {
        return adaptWorkspaceSnapshotToRenderer(effectiveSnapshot, {
            chartId: `patient-chart-${id}`,
            isPediatric,
            showRoots: true,
            showSurfaces: true,
            enableSurfaceSelection: true,
            selectedToothKeys: selectedTeeth,
            selectedSurfacesByTooth,
            planOverlay,
            labOrders,
            onToothClick: canEditClinical ? handleToothClick : undefined,
            onSurfaceClick: canEditClinical ? handleSurfaceClick : undefined,
        });
    }, [effectiveSnapshot, id, isPediatric, selectedTeeth, selectedSurfacesByTooth, planOverlay, labOrders, handleToothClick, handleSurfaceClick, canEditClinical]);

    const adaptedModalChart = useMemo(() => {
        return adaptWorkspaceSnapshotToRenderer(effectiveSnapshot, {
            chartId: `patient-modal-chart-${id}`,
            isPediatric,
            showRoots: false,
            showSurfaces: false,
            onToothClick: (toothKey, notation) => {
                handleModalToothSelect(toothKey, notation);
                setIsToothSelectModalOpen(false);
            },
        });
    }, [effectiveSnapshot, id, isPediatric, handleModalToothSelect]);

    const effectiveTeethStatus = workspaceSnapshot ? adaptedChart.teethStatus : teethStatus;
    effectiveTeethStatusRef.current = effectiveTeethStatus;

    const { data: history = EMPTY_ARRAY, refetch: refetchHistory } = usePatientTreatments(
        id,
        canViewClinical && (
            activeTab === 'chart'
            || activeTab === 'history'
            || (canViewFinance && activeTab === 'billing')
            || (canViewLabs && activeTab === 'labs')
        )
    );
    const { data: payments = EMPTY_ARRAY } = usePatientPayments(
        id,
        canViewFinance && ((canViewClinical && activeTab === 'chart') || activeTab === 'billing')
    );
    const {
        data: accountAdjustmentsData,
        isError: isAccountSummaryError,
    } = usePatientAccountSummary(id, {
        enabled: Boolean(id) && canViewFinance && (activeTab === 'billing' || isPaymentModalOpen),
    });
    const authoritativeAccountSummary = useMemo(
        () => (isAccountSummaryError ? null : parseAuthoritativeAccountSummary(accountAdjustmentsData)),
        [accountAdjustmentsData, isAccountSummaryError],
    );
    const {
        data: attachments = EMPTY_ARRAY,
        isLoading: attachmentsLoading,
        refetch: refetchAttachments,
        isPollingStalled: isAttachmentsPollingStalled,
    } = usePatientAttachments(id, activeTab === 'files' || (activeTab === 'chart' && canViewClinical));
    const {
        data: attachmentLinks = EMPTY_ARRAY,
        refetch: refetchAttachmentLinks,
    } = usePatientClinicalAttachmentLinks(
        id,
        {},
        { enabled: Boolean(id) && canViewClinical && activeTab === 'chart' },
    );
    const createAttachmentLinkMutation = useCreateClinicalAttachmentLink();
    const deleteAttachmentLinkMutation = useDeleteClinicalAttachmentLink();
    const handleCreateAttachmentLink = useCallback(async (payload) => {
        if (!id) return;
        await createAttachmentLinkMutation.mutateAsync({ patientId: id, data: payload });
        await refetchAttachmentLinks?.();
    }, [id, createAttachmentLinkMutation, refetchAttachmentLinks]);
    const handleDeleteAttachmentLink = useCallback(async (linkId) => {
        if (!id) return;
        await deleteAttachmentLinkMutation.mutateAsync({ patientId: id, linkId });
        await refetchAttachmentLinks?.();
    }, [id, deleteAttachmentLinkMutation, refetchAttachmentLinks]);

    const { canVoidPayment } = useFinancePermissions();
    const { mutateAsync: createPaymentMutate } = useCreatePayment();
    const { mutateAsync: voidPaymentMutate } = useVoidPayment();
    const { mutateAsync: deletePaymentMutate } = useDeletePayment();

    const refetchAllTeeth = useCallback(() => {
        if (!isTeethNativeComplete) {
            refetchTeeth();
        }
        refetchWorkspace?.();
    }, [isTeethNativeComplete, refetchTeeth, refetchWorkspace]);

    const { handleSaveTreatment, handleSaveMultiToothTreatment, refetchClinicalData } = useTreatmentOperations({
        patientId: id,
        refetchHistory,
        refetchTeeth: refetchAllTeeth,
        refetchWorkspace,
        setIsTreatmentSheetOpen,
        setEditingTreatmentId,
        editingTreatmentId,
        selectedToothCondition,
    });

    const {
        handleFileUpload,
        handleDeleteAttachment,
        handleSavePatient,
        handleNewAppointment,
        handleSavePayment,
        openManualTreatment,
        handleEditTreatment,
        handleDeleteTreatment,
        handleRemoveWorkItemOrTreatment,
        handleVoidPayment,
        handlePrintInvoice,
        handlePrintRx,
        pendingConfirm,
        closePendingConfirm,
        executePendingConfirm,
    } = usePatientRecordActions({
        id,
        patient,
        navigate,
        t,
        refetchPatient,
        refetchAttachments,
        refetchHistory,
        refetchWorkspace,
        createPaymentMutate,
        voidPaymentMutate,
        deletePaymentMutate,
        setIsEditPatientOpen,
        editModalSessionTokenRef,
        setIsPaymentModalOpen,
        setIsTreatmentSheetOpen,
        setIsRxModalOpen,
        setEditingTreatmentId,
        setNewTreatment,
        getInitialTreatment,
    });

    const executeClinicalAction = useCallback(async (actionData) => {
        const { item, toothKeys, targetKind, surfaces } = actionData;
        const primaryTooth = toothKeys?.[0] || resolvedActiveTooth;
        if (!primaryTooth) return false;

        // Flow A: When clinical_vnext_native_writes is enabled, findings and sticky-tool painting
        // dispatch to G7 native endpoints. Direct procedure card clicks open Flow B (QuickTreatmentSheet)
        // immediately with tooth/surfaces/pricing/BOM/lab fields prefilled.
        if (
            isNativeWritesEnabled &&
            (item.kind === 'finding' || (Boolean(actionData.fromStickyTool) && Boolean(item.code)))
        ) {
            try {
                const isFinding = item.kind === 'finding';
                if (isFinding) {
                    if (toothKeys && toothKeys.length > 1) {
                        const items = toothKeys.map((tk) => ({
                            code: item.code,
                            targets: targetKind === 'surface' && surfaces && surfaces.length > 0
                                ? surfaces.map((s) => ({ tooth_key: tk, target_kind: 'surface', surface_code: s }))
                                : [{ tooth_key: tk, target_kind: 'tooth' }],
                        }));
                        await createPatientClinicalFindingsBulk(id, { items });
                    } else {
                        const targets = targetKind === 'surface' && surfaces && surfaces.length > 0
                            ? surfaces.map((s) => ({ tooth_key: primaryTooth, target_kind: 'surface', surface_code: s }))
                            : [{ tooth_key: primaryTooth, target_kind: 'tooth' }];
                        await createPatientClinicalFinding(id, { code: item.code, targets });
                    }
                } else {
                    // Procedure
                    if (toothKeys && toothKeys.length > 1) {
                        const items = toothKeys.map((tk) => ({
                            code: item.code,
                            targets: targetKind === 'surface' && surfaces && surfaces.length > 0
                                ? surfaces.map((s) => ({ tooth_key: tk, target_kind: 'surface', surface_code: s }))
                                : [{ tooth_key: tk, target_kind: 'tooth' }],
                        }));
                        await createPatientClinicalProceduresBulk(id, { items });
                    } else {
                        const targets = targetKind === 'surface' && surfaces && surfaces.length > 0
                            ? surfaces.map((s) => ({ tooth_key: primaryTooth, target_kind: 'surface', surface_code: s }))
                            : [{ tooth_key: primaryTooth, target_kind: 'tooth' }];
                        await createPatientClinicalProcedure(id, { code: item.code, targets });
                    }
                }
                await Promise.all([refetchWorkspace?.(), refetchTeeth?.(), refetchHistory?.()]);
                invalidatePatientClinicalQueries(queryClient, id);
                toast.success(t('patient_details.alerts.treatment_save_success', 'Action recorded successfully'));
                return true;
            } catch (err) {
                toast.error(formatApiError(err, t('patient_details.alerts.treatment_save_fail')));
                return false;
            }
        }

        // Flow B: Safe legacy path when native writes are OFF (preserves 100% billing and inventory)
        if (item.kind === 'finding') {
            try {
                const fdiNum = Number.parseInt(primaryTooth, 10);
                const conditionMap = {
                    CARIES: 'Decayed',
                    PAIN: 'Decayed',
                    FRACTURE: 'Fractured',
                };
                const condition = conditionMap[item.code] || 'Decayed';
                await updateToothStatus({
                    patient_id: parseInt(id, 10),
                    tooth_number: fdiNum,
                    condition,
                });
                await Promise.all([refetchTeeth?.(), refetchWorkspace?.()]);
                invalidatePatientClinicalQueries(queryClient, id);
                toast.success(t('patient_details.alerts.treatment_save_success', 'Finding recorded successfully'));
                return true;
            } catch (err) {
                toast.error(t('patient_details.alerts.tooth_update_fail'));
                return false;
            }
        }

        // For procedures: open compact QuickTreatmentSheet pre-populated (U4D / D1)
        const prefill = buildTreatmentPrefill({
            baseTreatment: getInitialTreatment(),
            source: 'quick_launcher',
            toothKey: primaryTooth,
            selectedTeeth: toothKeys && toothKeys.length > 0 ? toothKeys : (primaryTooth ? [primaryTooth] : []),
            selectedSurfacesByTooth: actionData.selectedSurfacesByTooth || selectedSurfacesByTooth || {},
            surfaces,
            targetKind,
            procedureName: item.name,
            defaultPriceListId: patient?.default_price_list_id,
        });
        setNewTreatment(prefill);
        setIsTreatmentSheetOpen(true);
        return true;
    }, [id, resolvedActiveTooth, isNativeWritesEnabled, patient, getInitialTreatment, refetchWorkspace, refetchTeeth, refetchHistory, queryClient, t, selectedSurfacesByTooth]);

    const handlePerformPlanItem = useCallback(({ item, plan, toothKey, surfaces }) => {
        const workItemId = item.work_item?.id || item.work_item_id;
        const code = item.work_item?.code || item.work_item?.procedure_code;

        let matchedProcedureName = item.work_item?.display_name || '';
        if (procedures && procedures.length > 0) {
            const match = procedures.find(
                (p) => (code && p.canonical_code === code) || p.name === matchedProcedureName
            );
            if (match) {
                matchedProcedureName = match.name;
            }
        }

        const prefill = buildTreatmentPrefill({
            baseTreatment: getInitialTreatment(),
            source: 'plan_item',
            toothKey,
            surfaces,
            procedureName: matchedProcedureName,
            clinicalWorkItemId: workItemId,
            planTitle: plan?.title,
            planId: plan?.id,
            workItemCode: code,
            defaultPriceListId: patient?.default_price_list_id,
        });
        setNewTreatment(prefill);
        setIsTreatmentSheetOpen(true);
    }, [procedures, patient, getInitialTreatment]);

    executeClinicalActionRef.current = executeClinicalAction;
    const handleQuickLauncherAction = executeClinicalAction;

    useHotkeys('n', (event) => {
        event.preventDefault();
        handleNewAppointment();
    }, [handleNewAppointment]);

    useHotkeys('t', (event) => {
        event.preventDefault();
        setIsToothSelectModalOpen(true);
    });

    useHotkeys('e', (event) => {
        event.preventDefault();
        openEditPatientModal();
    });

    useHotkeys('/', (event) => {
        if (activeTab === 'chart') {
            const target = event.target;
            if (target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.isContentEditable)) {
                return;
            }
            event.preventDefault();
            if (selectedTeeth.length === 0) {
                setSelectedTeeth(['16']);
                setActiveToothKey('16');
            }
            setTimeout(() => {
                const searchInput = document.querySelector('[data-testid="chart-quick-action-search"]');
                searchInput?.focus();
            }, 50);
        }
    }, [activeTab, selectedTeeth, setSelectedTeeth, setActiveToothKey]);

    useHotkeys('alt+k', (event) => {
        if (activeTab === 'chart') {
            event.preventDefault();
            if (selectedTeeth.length === 0) {
                setSelectedTeeth(['16']);
                setActiveToothKey('16');
            }
            setTimeout(() => {
                const searchInput = document.querySelector('[data-testid="chart-quick-action-search"]');
                searchInput?.focus();
            }, 50);
        }
    }, [activeTab, selectedTeeth, setSelectedTeeth, setActiveToothKey]);

    return (
        <div className="min-w-0 space-y-4 pb-8 sm:space-y-6 sm:pb-10">
            <div className="min-w-0 overflow-hidden">
                <Breadcrumb items={[
                    { label: t('sidebar.patients'), to: '/patients' },
                    { label: patient.name },
                ]} />
            </div>

            <PatientInfoCard
                patient={patient}
                onEdit={canEditPatients ? openEditPatientModal : undefined}
                onPrescription={canEditClinical ? () => setIsRxModalOpen(true) : undefined}
                onNewAppointment={canEditAppointments ? handleNewAppointment : undefined}
            />

            {isStaleIdentityRefresh && (
                <div
                    data-testid="patient-identity-stale"
                    role="status"
                    className="flex min-w-0 flex-col gap-2 rounded-xl border border-amber-300 bg-amber-50 p-3 text-amber-900 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-100 sm:flex-row sm:items-center sm:justify-between sm:p-4"
                >
                    <div className="min-w-0">
                        <p className="flex items-center gap-2 font-bold text-amber-900 dark:text-amber-100">
                            <AlertTriangle size={16} aria-hidden="true" />
                            {t('patient_details.stale_title', 'Showing previously loaded patient information')}
                        </p>
                        <p className="mt-1 text-sm text-amber-900 dark:text-amber-100">{t('patient_details.stale_message', 'The latest refresh failed. This information may be out of date.')}</p>
                    </div>
                    <Button variant="secondary" className="min-h-11 shrink-0" onClick={() => refetchPatient()} isLoading={patientFetching}>
                        {t('patient_details.retry', 'Retry')}
                    </Button>
                </div>
            )}

            <section className="min-h-[32rem] min-w-0 lg:min-h-[600px]">
                <TabGroup
                    variant="underline"
                    activeTab={activeTab}
                    onChange={handleTabChange}
                    tabs={[
                        ...(canViewClinical ? [
                            { id: 'chart', label: t('patients.tabs.chart'), icon: Activity },
                            { id: 'history', label: t('patients.tabs.history'), icon: FileText },
                        ] : []),
                        { id: 'files', label: t('patients.tabs.files'), icon: FolderOpen },
                        ...(canViewFinance ? [{ id: 'billing', label: t('patients.tabs.billing'), icon: WalletCards }] : []),
                        ...(canViewLabs ? [{ id: 'labs', label: t('patients.tabs.labs'), icon: FlaskConical }] : []),
                    ]}
                />

                <div className="mt-4 min-w-0 sm:mt-5">
                    <Suspense fallback={<TabSkeleton />}>
                        {activeTab === 'chart' && canViewClinical && (
                            <PatientChartTabPanel
                                canEditClinical={canEditClinical}
                                id={id}
                                isPediatric={isPediatric}
                                setIsPediatric={setIsPediatric}
                                isMultiSelectMode={isMultiSelectMode}
                                setIsMultiSelectMode={setIsMultiSelectMode}
                                isQuickLauncherOpen={isQuickLauncherOpen}
                                setIsQuickLauncherOpen={setIsQuickLauncherOpen}
                                activeStickyTool={activeStickyTool}
                                setActiveStickyTool={setActiveStickyTool}
                                stickyAppliedCount={stickyAppliedCount}
                                setStickyAppliedCount={setStickyAppliedCount}
                                setIsToothSelectModalOpen={setIsToothSelectModalOpen}
                                workspaceLoading={workspaceLoading}
                                workspaceIsError={workspaceIsError}
                                workspaceError={workspaceError}
                                refetchWorkspace={refetchWorkspace}
                                isSuperAdmin={isSuperAdmin}
                                adaptedChart={adaptedChart}
                                careSessionDisabledNotice={careSessionDisabledNotice}
                                setCareSessionDisabledNotice={setCareSessionDisabledNotice}
                                activeCareSession={activeCareSession}
                                setIsRctWorkflowOpen={setIsRctWorkflowOpen}
                                setIsFinishSheetOpen={setIsFinishSheetOpen}
                                autosaveIndicator={autosaveIndicator}
                                resumableCareSession={resumableCareSession}
                                handleResumeTreatment={handleResumeTreatment}
                                startCareSessionMutation={startCareSessionMutation}
                                transitionCareSessionMutation={transitionCareSessionMutation}
                                handleTouchStart={handleTouchStart}
                                handleTouchMove={handleTouchMove}
                                handleTouchEnd={handleTouchEnd}
                                planOverlay={planOverlay}
                                handleTogglePlanOverlay={handleTogglePlanOverlay}
                                selectedTeeth={selectedTeeth}
                                handleQuickLauncherAction={handleQuickLauncherAction}
                                procedures={procedures}
                                proceduresLoading={proceduresLoading}
                                resolvedActiveTooth={resolvedActiveTooth}
                                setActiveToothKey={setActiveToothKey}
                                handleRemoveToothFromSelection={handleRemoveToothFromSelection}
                                handleClearSelection={handleClearSelection}
                                handleRecordTreatmentFromSelection={handleRecordTreatmentFromSelection}
                                activeSurfaces={activeSurfaces}
                                handleToggleSurface={handleToggleSurface}
                                selectedSurfacesByTooth={selectedSurfacesByTooth}
                                i18n={i18n}
                                t={t}
                                workspaceSnapshot={workspaceSnapshot}
                                history={history}
                                treatmentPlans={treatmentPlans}
                                payments={payments}
                                labOrders={labOrders}
                                handleRemoveWorkItemOrTreatment={handleRemoveWorkItemOrTreatment}
                                handleStartRctSession={handleStartRctSession}
                                attachments={attachments}
                                attachmentLinks={attachmentLinks}
                                onCreateAttachmentLink={handleCreateAttachmentLink}
                                onDeleteAttachmentLink={handleDeleteAttachmentLink}
                                isTreatmentPlansEnabled={isTreatmentPlansEnabled}
                                activeOverlayPlanId={activeOverlayPlanId}
                                activeOverlayPhaseId={activeOverlayPhaseId}
                                handlePerformPlanItem={handlePerformPlanItem}
                                isNativeWritesEnabled={isNativeWritesEnabled}
                                isNativeComplete={isTreatmentsNativeComplete}
                            />
                        )}

                        {activeTab === 'history' && canViewClinical && (
                            <TreatmentHistory
                                history={history}
                                patientId={id}
                                nativeWritesEnabled={isNativeWritesEnabled}
                                nativeWritesLoading={tenantFeaturesLoading}
                                onRecheckNativeWrites={async () => {
                                    const result = await refetchTenantFeatures();
                                    return !result.isError && Array.isArray(result.data) && result.data.includes('clinical_vnext_native_writes');
                                }}
                                onAdd={canEditClinical ? openManualTreatment : undefined}
                                onEdit={canEditClinical ? handleEditTreatment : undefined}
                                onDelete={canEditClinical ? handleDeleteTreatment : undefined}
                            />
                        )}

                        {activeTab === 'files' && (
                            <PatientFiles
                                attachments={attachments}
                                handleFileUpload={handleFileUpload}
                                handleDeleteAttachment={handleDeleteAttachment}
                                loading={attachmentsLoading}
                                reloadAttachments={refetchAttachments}
                                isPollingStalled={isAttachmentsPollingStalled}
                                patientId={id}
                                patient={patient}
                                activeCareSession={activeCareSession}
                                workItems={workspaceSnapshot?.work_items || []}
                            />
                        )}

                        {activeTab === 'billing' && canViewFinance && (
                            <PatientBilling
                                patientId={id}
                                patient={patient}
                                history={history}
                                payments={payments}
                                canViewClinical={canViewClinical}
                                onAddPayment={canEditFinance ? () => setIsPaymentModalOpen(true) : undefined}
                                onVoidPayment={canVoidPayment && canEditFinance ? handleVoidPayment : undefined}
                                onPrintInvoice={handlePrintInvoice}
                                tenantFeatures={tenantFeatures}
                            />
                        )}

                        {activeTab === 'labs' && canViewLabs && <LabOrdersTab patientId={id} treatments={history} readOnly={!canEditLabs} canPayLab={canEditFinance} />}
                    </Suspense>
                </div>
            </section>

            <PatientDetailsModals
                id={id}
                patient={patient}
                isEditPatientOpen={isEditPatientOpen}
                setIsEditPatientOpen={setIsEditPatientOpen}
                onCloseEditPatient={closeEditPatientModal}
                handleSavePatient={handleSavePatient}
                refetchPatient={refetchPatient}
                isTreatmentSheetOpen={isTreatmentSheetOpen}
                setIsTreatmentSheetOpen={setIsTreatmentSheetOpen}
                setEditingTreatmentId={setEditingTreatmentId}
                handleSaveTreatment={handleSaveTreatment}
                handleSaveMultiToothTreatment={handleSaveMultiToothTreatment}
                refetchClinicalData={refetchClinicalData}
                newTreatment={newTreatment}
                setNewTreatment={setNewTreatment}
                workspaceSnapshot={workspaceSnapshot}
                activeCareSession={activeCareSession}
                refetchActiveSession={refetchActiveSession}
                setActiveTab={setActiveTab}
                setIsRctWorkflowOpen={setIsRctWorkflowOpen}
                handleResumeTreatment={handleResumeTreatment}
                editingTreatmentId={editingTreatmentId}
                isNativeWritesEnabled={isNativeWritesEnabled}
                procedures={procedures}
                selectedToothCondition={selectedToothCondition}
                setSelectedToothCondition={setSelectedToothCondition}
                selectedTeeth={selectedTeeth}
                selectedSurfacesByTooth={selectedSurfacesByTooth}
                setSelectedTeeth={setSelectedTeeth}
                isRxModalOpen={isRxModalOpen}
                setIsRxModalOpen={setIsRxModalOpen}
                handlePrintRx={handlePrintRx}
                isPaymentModalOpen={isPaymentModalOpen}
                setIsPaymentModalOpen={setIsPaymentModalOpen}
                handleSavePayment={handleSavePayment}
                accountSummary={authoritativeAccountSummary}
                isToothSelectModalOpen={isToothSelectModalOpen}
                setIsToothSelectModalOpen={setIsToothSelectModalOpen}
                adaptedModalChart={adaptedModalChart}
                getInitialTreatment={getInitialTreatment}
                isRctWorkflowOpen={isRctWorkflowOpen}
                visitWorkItems={visitWorkItems}
                handleUpdateStepStatus={handleUpdateStepStatus}
                handleSaveObservation={handleSaveObservation}
                setIsFinishSheetOpen={setIsFinishSheetOpen}
                careSessionDraftData={careSessionDraftData}
                updateCareSessionDraft={updateCareSessionDraft}
                flushCareSessionDraft={flushCareSessionDraft}
                hasUnsavedCareSessionDraft={hasUnsavedCareSessionDraft}
                careSessionDraftStatus={careSessionDraftStatus}
                resolveCareSessionDraftConflict={resolveCareSessionDraftConflict}
                isFinishSheetOpen={isFinishSheetOpen}
                handleFinishSession={handleFinishSession}
                finishCareSessionMutation={finishCareSessionMutation}
                pendingConfirm={pendingConfirm}
                closePendingConfirm={closePendingConfirm}
                executePendingConfirm={executePendingConfirm}
                t={t}
            />
        </div>
    );
}
