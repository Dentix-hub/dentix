import { useCallback, useContext, useEffect, useRef, useState } from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import { invalidatePatientClinicalQueries } from '../utils/invalidatePatientClinicalQueries';
import { toast } from '@/shared/ui';
import { fdiToPalmer, getTodayStr } from '@/utils/toothUtils';
import { formatApiError } from '@/utils/formatApiError';
import { resolveExpectedClinicFileNumber } from '@/utils/patientIdentity';
import { attachFinancialOpOptions } from '@/api/billing';
import {
    capturePaymentCommitScope,
    getPaymentCommitScope,
    getPostCommitRefreshStatus,
    matchesPaymentCommitScope,
} from '@/features/finance/utils/paymentPostCommitRefresh';
import {
    updatePatient,
    deleteTreatment,
    uploadAttachment,
    deleteAttachment,
    createPrescription,
    updatePatientClinicalWorkItem,
} from '@/api';

export function usePatientRecordActions({
    id,
    patient,
    navigate,
    t,
    refetchPatient,
    refetchAttachments,
    refetchHistory,
    refetchWorkspace,
    createPaymentMutate,
    voidPaymentMutate = null,
    deletePaymentMutate,
    setIsEditPatientOpen,
    editModalSessionTokenRef = null,
    setIsPaymentModalOpen,
    setIsTreatmentSheetOpen,
    setIsRxModalOpen,
    setEditingTreatmentId,
    setNewTreatment,
    getInitialTreatment,
}) {
    const queryClient = useContext(QueryClientContext);
    const [pendingConfirm, setPendingConfirm] = useState(null);
    const currentPatientIdRef = useRef(id);
    currentPatientIdRef.current = id;
    const isMountedRef = useRef(true);
    useEffect(() => {
        isMountedRef.current = true;
        return () => {
            isMountedRef.current = false;
        };
    }, []);

    const handleFileUpload = useCallback(async (event) => {
        const file = event.target?.files?.[0];
        if (!file) return;
        try {
            await uploadAttachment(id, file);
            refetchAttachments();
            queryClient?.invalidateQueries?.({ queryKey: ['patient', id, 'attachments'] });
        } catch (error) {
            const detail = error?.response?.data?.detail;
            const message = error?.response?.data?.message;
            let displayMessage = t('patient_details.alerts.upload_fail');

            if (typeof detail === 'string' && detail.trim()) {
                displayMessage = detail.trim();
            } else if (
                detail
                && typeof detail === 'object'
                && !Array.isArray(detail)
                && typeof detail.message === 'string'
                && detail.message.trim()
            ) {
                displayMessage = detail.message.trim();
            } else if (Array.isArray(detail) && detail[0]?.msg) {
                displayMessage = detail[0].msg;
            } else if (typeof message === 'string' && message.trim()) {
                displayMessage = message.trim();
            }

            toast.error(displayMessage);
        } finally {
            if (event.target) {
                event.target.value = '';
            }
        }
    }, [id, refetchAttachments, queryClient, t]);

    const handleDeleteAttachment = useCallback((attachmentId) => {
        setPendingConfirm({
            title: t('common.confirm', 'Confirm'),
            message: t('patient_details.alerts.delete_file_confirm', 'Delete this file?'),
            action: async () => {
                try {
                    await deleteAttachment(attachmentId);
                    refetchAttachments();
                    queryClient?.invalidateQueries?.({ queryKey: ['patient', id, 'attachments'] });
                } catch {
                    // Preserve existing silent attachment-delete failure behavior.
                }
            },
        });
    }, [id, refetchAttachments, queryClient, t]);

    const handleSavePatient = useCallback(async (updatedData) => {
        const originatingId = id;
        const capturedSessionToken = editModalSessionTokenRef ? editModalSessionTokenRef.current : null;
        try {
            const res = await updatePatient(originatingId, updatedData);
            const updatedPatient = res?.data?.data ?? res?.data;
            const pidStr = String(originatingId);
            const pidNum = Number(originatingId);
            if (
                updatedPatient
                && typeof updatedPatient === 'object'
                && updatedPatient.id !== null
                && updatedPatient.id !== undefined
                && String(updatedPatient.id) === pidStr
            ) {
                if (typeof queryClient?.setQueriesData === 'function') {
                    queryClient.setQueriesData(
                        {
                            predicate: (query) => (
                                Array.isArray(query.queryKey)
                                && query.queryKey[0] === 'patient'
                                && String(query.queryKey[1]) === pidStr
                                && (query.queryKey.length === 2 || query.queryKey[2] === 'identity')
                            ),
                        },
                        updatedPatient,
                    );
                } else if (typeof queryClient?.setQueryData === 'function') {
                    queryClient.setQueryData(['patient', originatingId], updatedPatient);
                    if (pidStr !== originatingId) {
                        queryClient.setQueryData(['patient', pidStr], updatedPatient);
                    }
                    if (!Number.isNaN(pidNum) && pidNum !== originatingId) {
                        queryClient.setQueryData(['patient', pidNum], updatedPatient);
                    }
                }
            }
            const isSamePatient = (
                isMountedRef.current
                && String(currentPatientIdRef.current) === pidStr
            );
            const isSameSession = (
                isSamePatient
                && (!editModalSessionTokenRef || editModalSessionTokenRef.current === capturedSessionToken)
            );
            if (isSameSession) {
                if (editModalSessionTokenRef) {
                    editModalSessionTokenRef.current += 1;
                }
                setIsEditPatientOpen(false);
            }
            // Keep the originating patient header/list in sync immediately (not only after a reload).
            queryClient?.invalidateQueries?.({ queryKey: ['patient', originatingId] });
            queryClient?.invalidateQueries?.({ queryKey: ['patients'] });
            if (isSamePatient) {
                try {
                    await Promise.resolve(refetchPatient?.());
                } catch {
                    // Save already succeeded; keep success toast if background refetch fails.
                }
            }
            toast.success(t('patients.update_success'));
        } catch (error) {
            const message = formatApiError(error, t('common.error'));
            toast.error(`${t('common.error')}: ${message}`);
            throw error;
        }
    }, [id, refetchPatient, setIsEditPatientOpen, editModalSessionTokenRef, queryClient, t]);

    const handleNewAppointment = useCallback(() => {
        navigate(`/appointments?patient_id=${id}`);
    }, [navigate, id]);

    const handleSavePayment = useCallback(async (data, opOptions = undefined) => {
        const originatingId = id;
        const originatingScope = capturePaymentCommitScope();
        const expectedClinicFileNumber = resolveExpectedClinicFileNumber(patient);
        if (expectedClinicFileNumber === undefined) {
            const msg = t('finance.payments.error_patient_identity_unloaded', 'تعذّر التحقق من رقم ملف المريض — يرجى تحديث الصفحة والمحاولة مرة أخرى');
            toast.error(msg);
            throw new Error(msg);
        }
        try {
            const payload = {
                ...data,
                patient_id: parseInt(originatingId, 10),
                expected_clinic_file_number: expectedClinicFileNumber,
            };
            if (opOptions && typeof opOptions === 'object') {
                attachFinancialOpOptions(payload, opOptions);
            }
            const response = await createPaymentMutate(payload);
            const refreshStatus = getPostCommitRefreshStatus(response);
            const responseScope = getPaymentCommitScope(response) ?? originatingScope;
            const isStaleContext = (
                Boolean(refreshStatus?.staleScope)
                || !matchesPaymentCommitScope(responseScope)
                || !isMountedRef.current
                || String(currentPatientIdRef.current) !== String(originatingId)
            );
            if (isStaleContext) {
                return response;
            }
            if (refreshStatus && refreshStatus.ok === false) {
                toast.info(
                    t(
                        'finance.payments.confirmed_refresh_failed_toast',
                        'تم تأكيد الدفعة، لكن تعذّر تحديث الأرقام — أعد تحميل الأرقام دون إعادة التحصيل',
                    ),
                );
                return response;
            }
            setIsPaymentModalOpen(false);
            toast.success(t('finance.pay_success', 'تم الدفع بنجاح'));
            return response;
        } catch (error) {
            if (
                !matchesPaymentCommitScope(originatingScope)
                || !isMountedRef.current
                || String(currentPatientIdRef.current) !== String(originatingId)
            ) {
                throw error;
            }
            const errorForFormat = (
                error
                && typeof error === 'object'
                && !error.financialOperation
                && !error.unresolvedOperation?.operation
                && (error.isOfflineWriteBlock === true || error.code === 'OFFLINE_WRITE_BLOCKED' || error.outcomeUncertain === true)
            )
                ? Object.assign(Object.create(Object.getPrototypeOf(error)), error, {
                    message: error.message,
                    financialOperation: 'payment.create',
                })
                : error;
            const message = formatApiError(errorForFormat, t('patient_details.alerts.payment_save_fail'));
            if (error?.outcomeUncertain === true) {
                toast.info(message);
            } else {
                toast.error(message);
            }
            throw error;
        }
    }, [id, patient, createPaymentMutate, setIsPaymentModalOpen, t]);

    const openManualTreatment = useCallback(() => {
        setEditingTreatmentId(null);
        setNewTreatment({
            ...getInitialTreatment(),
            prefill_source: 'manual',
            tooth_number: '',
            surface: '',
            surfaces: [],
            target_kind: 'tooth',
            default_price_list_id: patient?.default_price_list_id,
        });
        setIsTreatmentSheetOpen(true);
    }, [patient, setEditingTreatmentId, setNewTreatment, getInitialTreatment, setIsTreatmentSheetOpen]);

    const handleEditTreatment = useCallback((item) => {
        setEditingTreatmentId(item.id);
        let canals = [{ name: '', length: '' }];
        try {
            const parsed = item.canal_lengths ? JSON.parse(item.canal_lengths) : null;
            if (Array.isArray(parsed) && parsed.length) canals = parsed;
        } catch {
            // Preserve empty-canal fallback for malformed historical data.
        }

        const initialSurfaces = Array.isArray(item.surfaces)
            ? item.surfaces
            : (item.surface ? item.surface.split('').filter(Boolean) : []);

        setNewTreatment({
            id: item.id,
            patient_id: item.patient_id,
            doctor_id: item.doctor_id,
            date: item.date ? new Date(item.date).toLocaleDateString('en-CA') : getTodayStr(),
            diagnosis: item.diagnosis || '',
            procedure: item.procedure || '',
            cost: item.cost ?? '',
            discount: item.discount ?? '',
            tooth_number: item.tooth_number ? fdiToPalmer(item.tooth_number) : '',
            tooth_numbers: item.tooth_numbers || '',
            target_roles: item.target_roles || null,
            surface: item.surface || initialSurfaces.join(''),
            surfaces: initialSurfaces,
            target_kind: item.target_kind || (initialSurfaces.length ? 'surface' : 'tooth'),
            canal_count: item.canal_count ?? '',
            canals,
            sessions: item.sessions || '',
            complications: item.complications || '',
            notes: item.notes || '',
            status: item.status || 'Done',
            lab_choice: item.lab_choice,
            work_item_id: item.work_item_id || item.clinical_work_item_id,
            clinical_work_item_id: item.clinical_work_item_id,
            consumedMaterials: item.consumedMaterials || [],
            treatment_sessions: item.treatment_sessions || [],
            default_price_list_id: patient?.default_price_list_id,
        });
        setIsTreatmentSheetOpen(true);
    }, [patient, setEditingTreatmentId, setNewTreatment, setIsTreatmentSheetOpen]);

    const handleDeleteTreatment = useCallback((treatmentId) => {
        setPendingConfirm({
            title: t('common.confirm', 'Confirm'),
            message: t('patient_details.alerts.delete_treatment_confirm'),
            action: async () => {
                try {
                    await deleteTreatment(treatmentId);
                    await Promise.all([refetchHistory(), refetchWorkspace()]);
                    invalidatePatientClinicalQueries(queryClient, id);
                    toast.success(t('common.delete_success', 'تم الحذف بنجاح'));
                } catch (error) {
                    toast.error(formatApiError(error, t('patient_details.alerts.delete_treatment_fail')));
                }
            },
        });
    }, [refetchHistory, refetchWorkspace, t, queryClient, id]);

    const handleRemoveWorkItemOrTreatment = useCallback(async (item) => {
        try {
            const resolvedTreatmentId = item?.treatmentId
                ?? item?.treatment_id
                ?? (item?.sourceType === 'treatment' ? item?.id : null);
            if (resolvedTreatmentId != null && resolvedTreatmentId !== '') {
                await deleteTreatment(resolvedTreatmentId);
                await Promise.all([refetchHistory(), refetchWorkspace()]);
                invalidatePatientClinicalQueries(queryClient, id);
                toast.success(t('common.delete_success', 'تم الحذف بنجاح'));
                return;
            }
            const rawId = item?.workItemId ?? item?.id;
            const strId = rawId == null ? '' : String(rawId);
            const isVisualOnly = (
                item?.sourceType === 'visual_finding'
                || item?.sourceType === 'visual_procedure'
                || !strId
                || /^(ve-|legacy-)/.test(strId)
            );
            if (isVisualOnly) {
                toast.error(
                    t(
                        'patient_details.alerts.cannot_remove_visual_item',
                        'لا يمكن حذف هذا العنصر المرئي مباشرة من المخطط.',
                    ),
                );
                return;
            }
            await updatePatientClinicalWorkItem(id, rawId, { status: 'cancelled' });
            await refetchWorkspace();
            invalidatePatientClinicalQueries(queryClient, id);
            toast.success(t('common.delete_success', 'تم الحذف بنجاح'));
        } catch (error) {
            toast.error(formatApiError(error, t('patient_details.alerts.delete_treatment_fail', 'Failed to remove item')));
        }
    }, [id, refetchHistory, refetchWorkspace, t, queryClient]);

    const handleVoidPayment = useCallback(async (paymentId, reason = null) => {
        if (!voidPaymentMutate) return;
        try {
            await voidPaymentMutate({ paymentId, patientId: parseInt(id, 10), reason });
            toast.success(t('finance.payments.void_success', 'تم إلغاء سند التحصيل بنجاح'));
        } catch (error) {
            toast.error(formatApiError(error, t('finance.payments.void_fail', 'فشل إلغاء سند التحصيل')));
            throw error;
        }
    }, [id, voidPaymentMutate, t]);

    const handleDeletePayment = useCallback((paymentId) => {
        setPendingConfirm({
            title: t('common.confirm', 'Confirm'),
            message: t('patient_details.alerts.delete_payment_confirm'),
            action: async () => {
                try {
                    await deletePaymentMutate({ paymentId, patientId: parseInt(id, 10) });
                    toast.success(t('common.delete_success', 'تم الحذف بنجاح'));
                } catch (error) {
                    toast.error(formatApiError(error, t('patient_details.alerts.delete_payment_fail')));
                }
            },
        });
    }, [id, deletePaymentMutate, t]);

    const handlePrintInvoice = useCallback(() => {
        navigate(`/print/invoice/${id}`);
    }, [navigate, id]);

    const handlePrintRx = useCallback(async ({ drugs, notes }) => {
        try {
            const payload = {
                patient_id: parseInt(id, 10),
                medications: JSON.stringify(drugs || []),
                notes: notes || '',
            };
            const res = await createPrescription(payload);
            // Print route carries the real prescription id; no PHI in sessionStorage.
            setIsRxModalOpen(false);
            window.open(`/print/rx/${res.data?.id}`, '_blank');
        } catch (error) {
            toast.error(formatApiError(error, t('patient_details.alerts.rx_fail')));
        }
    }, [id, setIsRxModalOpen, t]);

    const closePendingConfirm = useCallback(() => {
        setPendingConfirm(null);
    }, []);

    const executePendingConfirm = useCallback(async () => {
        await pendingConfirm?.action?.();
    }, [pendingConfirm]);

    return {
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
        handleDeletePayment,
        handlePrintInvoice,
        handlePrintRx,
        pendingConfirm,
        closePendingConfirm,
        executePendingConfirm,
    };
}
