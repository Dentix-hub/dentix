import { useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import PropTypes from 'prop-types';
import { useTranslation } from 'react-i18next';
import { QueryClientContext } from '@tanstack/react-query';
import { Check, AlertCircle, AlertTriangle, FlaskConical } from 'lucide-react';

import DentixBottomSheet from '@/shared/ui/DentixBottomSheet';
import { toast } from '@/shared/ui';
import { useFencedOperations } from '@/pwa/useFencedOperations';
import logger from '@/utils/logger';
import { formatApiError } from '@/utils/formatApiError';
import {
    extractInlineLabLinkOrderId,
    formatTreatmentNotesForDisplay,
    isInternalLabLinkNote,
    mergeNotesWithLabLinkToken,
    stripInternalLabLinkToken,
} from '@/utils/formatClinicalNotes';
import { queryKeys } from '@/lib/queryClient';
import { financeKeys } from '@/features/finance/queryKeys';
import { getMaterials, getStockSummary, getTreatmentMaterials } from '@/api/inventory';
import { getLaboratories, getPatientLabOrders, createLabPayment, createMultiToothTreatment, updateLabOrder, evaluateMedicalAlerts, confirmMedicalAlert } from '@/api';
import MedicalAlertSafetyBanner from '@/features/patients/components/MedicalAlertSafetyBanner';
import MedicalAlertConfirmModal from '@/features/patients/components/MedicalAlertConfirmModal';
import TrackSessionModal from '@/features/inventory/components/TrackSessionModal';
import { EnhancedMaterialConsumption } from '@/features/inventory/components/EnhancedMaterialConsumption';
import { resolveProcedureSelection } from '@/features/patients/utils/resolveProcedureSelection';
import { buildTreatmentPayload } from '@/features/patients/utils/buildTreatmentPayload';
import { resolveEffectiveProcedureChartBehavior } from '@/features/clinical-chart/domain/procedureChartAppearance';
import { supportsCombinedMultiTooth } from '@/features/clinical-chart/domain/catalogDefinitions';
import {
    palmerToFdi,
    fdiToPalmer,
    parseTreatmentTeeth,
    BRIDGE_TARGET_ROLES,
    computeDefaultBridgeRoles,
    formatBridgePrescription,
} from '@/utils/toothUtils';
import {
    CLINICAL_SURFACES,
    TOOTH_CONDITIONS,
    normalizeSheetData,
    getClinicalLinkErrorMessage,
    suggestConditionForProcedure,
    generateIdempotencyKey,
} from './quickTreatmentHelpers';
import {
    QuickTreatmentAdvancedSection,
    QuickTreatmentSessionsSection,
} from './QuickTreatmentAdvancedSection';
import QuickTreatmentInventorySection from './QuickTreatmentInventorySection';
import QuickTreatmentLabSection from './QuickTreatmentLabSection';

/**
 * Unified Treatment Entry & Edit Sheet.
 * Built on `DentixBottomSheet`. Replaces the legacy treatment modal completely.
 * Features: Procedure data, localized tooth status chips, condition confirmation,
 * interactive surface selector pills, inventory consumption, legacy sessions tracking,
 * and lab order integration without duplicate procedures.
 */
export default function QuickTreatmentSheet({
    isOpen,
    onClose,
    onSave,
    onSaveMultiTooth = null,
    onOpenCareSessions,
    initialData,
    isEditing = false,
    isNativeWritesEnabled = false,
    procedures = [],
    patient = null,
    selectedToothCondition = 'Healthy',
    setSelectedToothCondition = null,
    selectedTeeth = [],
    selectedSurfacesByTooth = {},
    teethStatus = null,
    onSelectionChange,
    onRefetch,
}) {
    const { t, i18n } = useTranslation();
    const isRtl = Boolean(i18n?.language?.startsWith('ar'));
    const queryClient = useContext(QueryClientContext);

    const [treatment, setTreatment] = useState(() => normalizeSheetData(initialData));
    const [consumedMaterials, setConsumedMaterials] = useState([]);
    const [materialsDirty, setMaterialsDirty] = useState(false);
    const [isLoadingEditMaterials, setIsLoadingEditMaterials] = useState(false);
    const handleUserMaterialsChange = useCallback((updater) => {
        setMaterialsDirty(true);
        setConsumedMaterials(updater);
    }, []);
    const [isSaving, setIsSaving] = useState(false);
    const isSavingRef = useRef(false);
    const requestKeys = useRef(new Map());
    const evalSeqRef = useRef(0);
    const evaluatedSignatureRef = useRef('');
    const isConfirmingAlertRef = useRef(false);
    useEffect(() => {
        if (!isOpen) {
            requestKeys.current.clear();
            evalSeqRef.current += 1;
            evaluatedSignatureRef.current = '';
            isConfirmingAlertRef.current = false;
            userPickedTreatmentModeRef.current = false;
            userEditedRolesRef.current = false;
            setPricingMode('per_unit');
            setTargetRolesByTooth({});
            setAddToothInput('');
            setAddToothError('');
            setMedicalAlerts([]);
            setConfirmedAlertRefs(new Set());
            setIsAlertConfirmOpen(false);
        }
    }, [isOpen]);
    const requestKeyFor = (tooth) => {
        const key = String(tooth || 'no-tooth');
        if (!requestKeys.current.has(key)) requestKeys.current.set(key, generateIdempotencyKey());
        return requestKeys.current.get(key);
    };
    const [highlightedInvalidTeeth, setHighlightedInvalidTeeth] = useState([]);

    // UI expansion & specialized states
    const [showAdvanced, setShowAdvanced] = useState(false);
    const [isManualProcedure, setIsManualProcedure] = useState(false);
    const [linkError, setLinkError] = useState(null);
    const [validationError, setValidationError] = useState(null);
    const [explicitToothCondition, setExplicitToothCondition] = useState(null);
    const [suggestedCondition, setSuggestedCondition] = useState(null);

    // Inventory consumption modals
    const [availableMaterials, setAvailableMaterials] = useState([]);
    const [isMaterialsLoading, setIsMaterialsLoading] = useState(false);
    const [isSmartConsumptionOpen, setIsSmartConsumptionOpen] = useState(false);
    const [smartConsumptionMode, setSmartConsumptionMode] = useState('smart');

    // Conflict / TrackSession state
    const [isTrackSessionOpen, setIsTrackSessionOpen] = useState(false);
    const [trackSessionMode, setTrackSessionMode] = useState('OPEN');
    const [trackSessionMaterial, setTrackSessionMaterial] = useState(null);
    const [trackSessionStockItem, setTrackSessionStockItem] = useState(null);

    // Lab section state
    const [laboratories, setLaboratories] = useState([]);
    const [patientLabOrdersList, setPatientLabOrdersList] = useState([]);
    const [labData, setLabData] = useState({
        laboratory_id: '',
        shade: '',
        material: '',
        delivery_date: '',
        notes: '',
        cost: '',
        paid_now: '',
        status: 'pending',
    });
    const [isRecordingPayment, setIsRecordingPayment] = useState(false);
    const [labFencedConfirmed, setLabFencedConfirmed] = useState(false);
    const [paymentAmount, setPaymentAmount] = useState('');
    const [paymentNotes, setPaymentNotes] = useState('');
    const [isSubmittingPayment, setIsSubmittingPayment] = useState(false);
    const [paymentError, setPaymentError] = useState('');
    const [labOrderMode, setLabOrderMode] = useState('combined');
    const [treatmentMode, setTreatmentMode] = useState('separate');
    const [pricingMode, setPricingMode] = useState('per_unit');
    const [targetRolesByTooth, setTargetRolesByTooth] = useState({});
    const [addToothInput, setAddToothInput] = useState('');
    const [addToothError, setAddToothError] = useState('');
    const userPickedTreatmentModeRef = useRef(false);
    const userEditedRolesRef = useRef(false);

    // Phase 1B medical alert evaluation & confirmation state (flag-gated server-side)
    const [medicalAlerts, setMedicalAlerts] = useState([]);
    const [confirmedAlertRefs, setConfirmedAlertRefs] = useState(() => new Set());
    const [isAlertConfirmOpen, setIsAlertConfirmOpen] = useState(false);
    const [isConfirmingAlert, setIsConfirmingAlert] = useState(false);
    const pendingSaveSkipStockRef = useRef(false);

    const handleSaveErrorRef = useRef(null);

    const safeProcedures = useMemo(
        () => (Array.isArray(procedures) ? procedures : []),
        [procedures],
    );
    const safeProceduresRef = useRef(safeProcedures);
    safeProceduresRef.current = safeProcedures;

    const matchedProcedure = useMemo(() => {
        if (!treatment?.procedure) return null;
        return safeProcedures.find((p) => p.name === treatment.procedure) || null;
    }, [safeProcedures, treatment?.procedure]);

    const chartBehavior = useMemo(() => {
        if (!matchedProcedure) return null;
        return resolveEffectiveProcedureChartBehavior(matchedProcedure);
    }, [matchedProcedure]);

    const paletteSwatch = useMemo(() => {
        return chartBehavior?.paletteSwatch || null;
    }, [chartBehavior]);

    const alertEvalSignature = `${patient?.id || ''}|${patient?.medical_history || ''}|${matchedProcedure?.id || ''}|${treatment?.procedure || ''}`;

    // Phase 1B: evaluate medical alerts only when sheet is open for a patient with an active alert flag.
    useEffect(() => {
        let cancelled = false;
        if (!isOpen || !patient?.id || !patient?.medical_alert?.has_alert) {
            evalSeqRef.current += 1;
            evaluatedSignatureRef.current = '';
            setMedicalAlerts([]);
            return undefined;
        }
        const seq = ++evalSeqRef.current;
        evaluateMedicalAlerts({
            patient_id: Number(patient.id),
            context: 'procedure',
            procedure_id: matchedProcedure?.id ? Number(matchedProcedure.id) : null,
            procedure_code: matchedProcedure?.canonical_code || matchedProcedure?.code || null,
            procedure_name: treatment?.procedure || null,
            procedure_category: matchedProcedure?.category || chartBehavior?.category || null,
        })
            .then((res) => {
                if (cancelled || seq !== evalSeqRef.current) return;
                const payload = res?.data || res;
                if (payload?.enabled && Array.isArray(payload.alerts)) {
                    setMedicalAlerts(payload.alerts);
                } else {
                    setMedicalAlerts([]);
                }
                evaluatedSignatureRef.current = alertEvalSignature;
            })
            .catch(() => {
                if (cancelled || seq !== evalSeqRef.current) return;
                setMedicalAlerts([]);
            });
        return () => {
            cancelled = true;
        };
    }, [
        isOpen,
        patient?.id,
        patient?.medical_alert?.has_alert,
        patient?.medical_history,
        alertEvalSignature,
        matchedProcedure?.id,
        matchedProcedure?.canonical_code,
        matchedProcedure?.code,
        matchedProcedure?.category,
        chartBehavior?.category,
        treatment?.procedure,
    ]);

    const unconfirmedConfirmAlerts = useMemo(
        () =>
            medicalAlerts.filter(
                (a) => a?.severity === 'CONFIRM' && !confirmedAlertRefs.has(`${a.alert_key}|${a.procedure_ref}`)
            ),
        [medicalAlerts, confirmedAlertRefs],
    );

    // Check if prosthetic / lab required
    const isProsthetic = useMemo(() => {
        if (!treatment?.procedure) return false;
        if (isNativeWritesEnabled) return matchedProcedure?.requires_lab === true;
        if (chartBehavior?.requires_lab) return true;
        if (chartBehavior?.category === 'prosthodontic' || chartBehavior?.category === 'prosthetics') return true;
        if (matchedProcedure?.category === 'prosthodontic' || matchedProcedure?.category === 'prosthetics') return true;
        if (matchedProcedure?.canonical_code?.startsWith('PROS_')) return true;
        return /crown|bridge|veneer|inlay|onlay|denture|طربوش|تاج|جسر|تركيب/i.test(treatment.procedure);
    }, [chartBehavior, matchedProcedure, treatment?.procedure, isNativeWritesEnabled]);

    // Cap at 32 teeth (full adult dentition).
    // When opened via Header Advanced Entry (tooth_picker / tooth_picker_no_tooth) or editing,
    // ignore stale parent chart selection so choosing "Continue without tooth" or a specific tooth works as expected.
    const isIsolatedToothPicker = (
        isEditing ||
        treatment?.prefill_source === 'tooth_picker' ||
        treatment?.prefill_source === 'tooth_picker_no_tooth' ||
        treatment?.prefill_source === 'manual'
    );
    const effectiveTeeth = useMemo(() => {
        if (isIsolatedToothPicker) {
            return treatment?.tooth_number ? [treatment.tooth_number] : [];
        }
        const raw = (Array.isArray(selectedTeeth) && selectedTeeth.length > 0)
            ? selectedTeeth
            : (Array.isArray(treatment?.selectedTeeth) && treatment.selectedTeeth.length > 0)
                ? treatment.selectedTeeth
                : (Array.isArray(initialData?.selectedTeeth) && initialData.selectedTeeth.length > 0)
                    ? initialData.selectedTeeth
                    : (Array.isArray(treatment?.toothKeys) && treatment.toothKeys.length > 0)
                        ? treatment.toothKeys
                        : (treatment?.tooth_number ? [treatment.tooth_number] : []);
        return raw.slice(0, 32);
    }, [isIsolatedToothPicker, selectedTeeth, treatment?.selectedTeeth, treatment?.toothKeys, treatment?.tooth_number, initialData?.selectedTeeth]);

    const supportsCombinedTreatment = useMemo(
        () => supportsCombinedMultiTooth(treatment?.procedure, matchedProcedure, chartBehavior),
        [treatment?.procedure, matchedProcedure, chartBehavior],
    );

    const isBridgeProcedure = useMemo(() => {
        const procName = String(treatment?.procedure || '');
        const explicitCode =
            matchedProcedure?.canonical_code
            || matchedProcedure?.code
            || chartBehavior?.effectiveTemplate
            || chartBehavior?.canonicalCode
            || null;
        if (explicitCode === 'PROS_DENTURE' || /\bdenture\b|طقم/i.test(procName)) {
            return false;
        }
        return explicitCode === 'PROS_BRIDGE' || /\bbridge\b|جسر|كوبري/i.test(procName);
    }, [treatment?.procedure, matchedProcedure, chartBehavior]);

    const isMultiTooth = !isEditing && effectiveTeeth.length > 1;
    const isCombinedTreatment = isMultiTooth && supportsCombinedTreatment && treatmentMode === 'combined';
    const isLumpSumPricing = isCombinedTreatment && pricingMode === 'lump_sum';
    const editingCombinedTeeth = useMemo(
        () => (isEditing ? parseTreatmentTeeth(treatment).sort((a, b) => Number(a) - Number(b)) : []),
        [isEditing, treatment],
    );
    const combinedFdiTeeth = useMemo(() => {
        const teeth = effectiveTeeth
            .map((tk) => String(palmerToFdi(tk) || tk || '').trim())
            .filter(Boolean);
        return Array.from(new Set(teeth)).sort((a, b) => Number(a) - Number(b));
    }, [effectiveTeeth]);
    const activeBridgeTeeth = useMemo(() => {
        if (!isBridgeProcedure) return [];
        if (isCombinedTreatment) return combinedFdiTeeth;
        if (isEditing && supportsCombinedTreatment && editingCombinedTeeth.length > 1) return editingCombinedTeeth;
        return [];
    }, [isBridgeProcedure, isCombinedTreatment, isEditing, supportsCombinedTreatment, combinedFdiTeeth, editingCombinedTeeth]);
    const bridgePrescriptionPreview = useMemo(() => {
        if (activeBridgeTeeth.length < 2) return '';
        return formatBridgePrescription(activeBridgeTeeth, targetRolesByTooth);
    }, [activeBridgeTeeth, targetRolesByTooth]);

    const effectiveSurfacesByTooth = useMemo(() => {
        if (isIsolatedToothPicker) {
            return treatment?.selectedSurfacesByTooth || {};
        }
        if (selectedSurfacesByTooth && Object.keys(selectedSurfacesByTooth).length > 0) {
            return selectedSurfacesByTooth;
        }
        return treatment?.selectedSurfacesByTooth || initialData?.selectedSurfacesByTooth || {};
    }, [isIsolatedToothPicker, selectedSurfacesByTooth, treatment?.selectedSurfacesByTooth, initialData?.selectedSurfacesByTooth]);

    const getSurfacesForTooth = useCallback((toothKey) => {
        if (!toothKey) return [];
        const fdi = palmerToFdi(toothKey) || toothKey;
        const strKey = String(toothKey);
        const strFdi = fdi != null ? String(fdi) : null;

        if (effectiveSurfacesByTooth) {
            if (Array.isArray(effectiveSurfacesByTooth[strKey]) && effectiveSurfacesByTooth[strKey].length > 0) {
                return effectiveSurfacesByTooth[strKey];
            }
            if (strFdi && Array.isArray(effectiveSurfacesByTooth[strFdi]) && effectiveSurfacesByTooth[strFdi].length > 0) {
                return effectiveSurfacesByTooth[strFdi];
            }
        }

        const treatFdi = palmerToFdi(treatment?.tooth_number) || treatment?.tooth_number;
        if (String(treatFdi) === strKey || (strFdi && String(treatFdi) === strFdi) || String(treatment?.tooth_number) === strKey) {
            if (Array.isArray(treatment?.surfaces) && treatment.surfaces.length > 0) {
                return treatment.surfaces;
            }
        }
        return [];
    }, [effectiveSurfacesByTooth, treatment?.tooth_number, treatment?.surfaces]);

    const procedureRequiresSurfaces = useMemo(() => {
        if (treatment?.target_kind === 'surface') return true;
        if (matchedProcedure?.allowed_target_kinds?.length === 1 && matchedProcedure.allowed_target_kinds[0] === 'surface') {
            return true;
        }
        return false;
    }, [treatment?.target_kind, matchedProcedure]);

    // Load inventory stock summary and laboratories when open
    useEffect(() => {
        if (!isOpen) return;

        setIsMaterialsLoading(true);
        getStockSummary().then((res) => {
            const list = res?.data?.data || res?.data || [];
            setAvailableMaterials(Array.isArray(list) ? list : []);
        }).catch(() => {
            getMaterials().then((res) => {
                const list = res?.data?.data || res?.data || [];
                setAvailableMaterials(Array.isArray(list) ? list : []);
            }).catch(() => {});
        }).finally(() => {
            setIsMaterialsLoading(false);
        });

        getLaboratories().then((res) => {
            setLaboratories(Array.isArray(res?.data) ? res.data : []);
        }).catch(() => {});

        const patientId = patient?.id || initialData?.patient_id;
        if (patientId) {
            const fetchLabOrders = () => getPatientLabOrders(patientId).then((res) => (Array.isArray(res?.data) ? res.data : []));
            const ordersPromise = typeof queryClient?.fetchQuery === 'function'
                ? queryClient.fetchQuery({
                    queryKey: ['patient', String(patientId), 'lab-orders'],
                    queryFn: fetchLabOrders,
                    staleTime: 30 * 1000,
                })
                : fetchLabOrders();
            ordersPromise.then((orders) => {
                setPatientLabOrdersList(Array.isArray(orders) ? orders : []);
            }).catch(() => {});
        }
    }, [isOpen, patient?.id, initialData?.patient_id, queryClient]);

    // Reset and initialize data on open
    useEffect(() => {
        if (!isOpen) return;
        let isCancelled = false;
        const normalized = normalizeSheetData(initialData);
        setTreatment(normalized);
        setHighlightedInvalidTeeth([]);
        setLinkError(null);
        setValidationError(null);
        setIsManualProcedure(false);
        setShowAdvanced(false);
        setLabData({
            laboratory_id: initialData?.lab_choice === 'in_clinic' ? 'in_clinic' : '',
            shade: '',
            material: '',
            delivery_date: '',
            notes: '',
            cost: '',
            paid_now: '',
            status: 'pending',
        });
        setIsRecordingPayment(false);
        setPaymentAmount('');
        setPaymentNotes('');
        setPaymentError('');
        setLabOrderMode('combined');
        setPricingMode('per_unit');
        userPickedTreatmentModeRef.current = false;
        const initialRoles = normalized?.target_roles && typeof normalized.target_roles === 'object'
            ? { ...normalized.target_roles }
            : {};
        setTargetRolesByTooth(initialRoles);
        userEditedRolesRef.current = Object.keys(initialRoles).length > 0;
        setAddToothInput('');
        setAddToothError('');

        // Only preserve an explicit condition choice if one was explicitly passed in initialData;
        // do NOT treat incidental initial diagnosis or parent selectedToothCondition as an explicit write.
        setExplicitToothCondition(initialData?.explicit_tooth_condition || null);

        const isEditMode = Boolean(initialData?.id);
        setMaterialsDirty(false);
        setIsLoadingEditMaterials(false);

        const procName = normalized?.procedure;
        if (isEditMode) {
            if (Array.isArray(initialData?.consumedMaterials) && initialData.consumedMaterials.length > 0) {
                setConsumedMaterials(initialData.consumedMaterials);
            } else {
                setConsumedMaterials([]);
                setIsLoadingEditMaterials(true);
                Promise.resolve(getTreatmentMaterials(initialData.id))
                    .then((res) => {
                        if (isCancelled) return;
                        const rows = Array.isArray(res?.data?.data)
                            ? res.data.data
                            : (Array.isArray(res?.data) ? res.data : []);
                        setConsumedMaterials(
                            rows.map((row) => ({
                                material_id: row.material_id,
                                quantity: row.quantity_used ?? row.weight_score ?? 1,
                                weight_score: row.weight_score ?? 1,
                                session_id: row.session_id ?? null,
                                is_manual_override: Boolean(row.is_manual_override),
                            }))
                        );
                    })
                    .catch(() => {
                        if (!isCancelled) setConsumedMaterials([]);
                    })
                    .finally(() => {
                        if (!isCancelled) setIsLoadingEditMaterials(false);
                    });
            }
        }
        if (procName) {
            const suggestion = suggestConditionForProcedure(procName);
            setSuggestedCondition(suggestion);

            resolveProcedureSelection({
                procedureName: procName,
                procedures: safeProceduresRef.current,
                defaultPriceListId: normalized?.default_price_list_id,
                currentPriceListId: normalized?.price_list_id,
            }).then(({ found, cost, price_list_id, autoMaterials }) => {
                if (isCancelled) return;
                if (!found) {
                    setIsManualProcedure(true);
                    setTreatment((prev) => (prev ? {
                        ...prev,
                        procedure: procName,
                        cost: prev.cost ?? '',
                        price_list_id: null,
                    } : prev));
                    if (!isEditMode) {
                        setConsumedMaterials(initialData?.consumedMaterials || []);
                    }
                } else {
                    const resolvedCost = (initialData?.cost !== undefined && initialData?.cost !== '')
                        ? initialData.cost
                        : cost;
                    setTreatment((prev) => (prev ? {
                        ...prev,
                        procedure: procName,
                        cost: prev.cost !== '' && prev.cost !== undefined && prev.cost !== normalized?.cost
                            ? prev.cost
                            : resolvedCost,
                        price_list_id,
                    } : prev));
                    if (!isEditMode) {
                        setConsumedMaterials(initialData?.consumedMaterials?.length ? initialData.consumedMaterials : (autoMaterials || []));
                    }
                }
            });
        } else if (!isEditMode) {
            setConsumedMaterials(initialData?.consumedMaterials || []);
        }

        return () => {
            isCancelled = true;
        };
    }, [isOpen, initialData]);

    // Sync default multi-tooth mode AFTER the open/initialData reset effect runs.
    useEffect(() => {
        if (!isOpen || !isMultiTooth) return;
        if (!supportsCombinedTreatment) {
            userPickedTreatmentModeRef.current = false;
            setTreatmentMode('separate');
            setPricingMode('per_unit');
            return;
        }
        if (userPickedTreatmentModeRef.current) return;
        setTreatmentMode('combined');
    }, [isOpen, isMultiTooth, supportsCombinedTreatment, initialData]);

    useEffect(() => {
        if (!isCombinedTreatment) {
            setPricingMode('per_unit');
        }
    }, [isCombinedTreatment]);

    useEffect(() => {
        if (!isOpen || activeBridgeTeeth.length < 2) return;
        setTargetRolesByTooth((prev) => {
            if (!userEditedRolesRef.current) {
                return computeDefaultBridgeRoles(activeBridgeTeeth, teethStatus || {});
            }
            const defaults = computeDefaultBridgeRoles(activeBridgeTeeth, teethStatus || {});
            const next = {};
            let changed = Object.keys(prev).some((k) => !activeBridgeTeeth.includes(k));
            activeBridgeTeeth.forEach((tk) => {
                if (prev[tk]) {
                    next[tk] = prev[tk];
                } else {
                    next[tk] = defaults[tk] || 'abutment';
                    changed = true;
                }
            });
            return changed ? next : prev;
        });
    }, [isOpen, activeBridgeTeeth, teethStatus]);

    // Find linked lab order for this treatment if editing.
    // Match by treatment link, native work item, or the legacy Link:LabOrder:<id> note token.
    const linkedLabOrder = useMemo(() => {
        const activeOrders = patientLabOrdersList.filter((o) => o.status !== 'cancelled');
        const treatmentId = treatment?.id;
        const workItemId = treatment?.work_item_id || treatment?.clinical_work_item_id;
        const noteMatch = String(treatment?.notes || '').match(/Link:LabOrder:(\d+)/);
        const noteOrderId = noteMatch ? noteMatch[1] : null;
        const exactMatch = activeOrders.find((o) => (
            (treatmentId != null && String(o.treatment_id) === String(treatmentId))
            || (workItemId != null && String(o.work_item_id) === String(workItemId))
            || (noteOrderId != null && String(o.id) === noteOrderId)
        ));
        if (exactMatch) return exactMatch;

        if (
            treatmentId != null
            && treatment?.lab_choice !== 'in_clinic'
            && treatment?.tooth_number
        ) {
            const targetTooth = String(palmerToFdi(treatment.tooth_number) || treatment.tooth_number).trim();
            const procName = String(treatment?.procedure || '').trim().toLowerCase();
            if (targetTooth && procName) {
                return activeOrders.find((o) => {
                    const tokens = String(o.tooth_number || '')
                        .split(',')
                        .map((tok) => tok.replace(/\([^)]*\)/g, '').trim())
                        .filter(Boolean);
                    return (
                        tokens.length > 1
                        && tokens.includes(targetTooth)
                        && String(o.work_type || '').trim().toLowerCase() === procName
                    );
                }) || null;
            }
        }
        return null;
    }, [
        treatment?.id,
        treatment?.work_item_id,
        treatment?.clinical_work_item_id,
        treatment?.notes,
        treatment?.lab_choice,
        treatment?.tooth_number,
        treatment?.procedure,
        patientLabOrdersList,
    ]);

    const labFencedOps = useFencedOperations({
        operation: 'lab_payment.create',
        targetId: linkedLabOrder ? `${linkedLabOrder.laboratory_id}:${linkedLabOrder.id}` : '__none__',
    });

    useEffect(() => {
        setLabFencedConfirmed(false);
    }, [linkedLabOrder?.id, isRecordingPayment]);

    // Hydrate the editable lab fields from the linked order once it is known so
    // delivery_date/status/cost can be edited without losing the association.
    useEffect(() => {
        if (!isOpen || !linkedLabOrder) return;
        setLabData((prev) => ({
            ...prev,
            laboratory_id: linkedLabOrder.laboratory_id ?? prev.laboratory_id,
            shade: linkedLabOrder.shade ?? prev.shade,
            material: linkedLabOrder.material ?? prev.material,
            delivery_date: linkedLabOrder.delivery_date
                ? String(linkedLabOrder.delivery_date).slice(0, 10)
                : prev.delivery_date,
            notes: linkedLabOrder.notes ?? prev.notes,
            cost: linkedLabOrder.cost != null ? String(linkedLabOrder.cost) : prev.cost,
            status: linkedLabOrder.status || prev.status || 'pending',
        }));
    }, [isOpen, linkedLabOrder, initialData]);

    if (!isOpen || !treatment) return null;

    const fdiTooth = palmerToFdi(treatment.tooth_number) || treatment.tooth_number || '';
    const surfaceList = Array.isArray(treatment.surfaces) ? treatment.surfaces : [];
    const numericCost = parseFloat(treatment.cost) || 0;
    const isUnpriced = numericCost === 0;
    const currentStatus = treatment.status || 'Done';
    const totalCost = isMultiTooth
        ? (isLumpSumPricing ? numericCost : (numericCost * effectiveTeeth.length))
        : numericCost;
    const totalCostFormatted = totalCost.toFixed(2);

    const selectedCondition = explicitToothCondition || treatment.diagnosis || selectedToothCondition || 'Healthy';

    const getConditionLabel = (condKey) => {
        const found = TOOTH_CONDITIONS.find((c) => c.key.toLowerCase() === (condKey || '').toLowerCase());
        if (found) return t(found.labelKey, found.defaultAr);
        return condKey;
    };

    const handleConfirmCondition = (condKey) => {
        setExplicitToothCondition(condKey);
        setSelectedToothCondition?.(condKey);
        setTreatment((prev) => ({
            ...prev,
            diagnosis: condKey,
        }));
    };

    // Surface manipulation
    const toggleSurface = (code) => {
        const current = Array.isArray(treatment?.surfaces) ? [...treatment.surfaces] : [];
        const exists = current.includes(code);
        const updated = exists ? current.filter((s) => s !== code) : [...current, code];
        const order = ['M', 'O', 'I', 'D', 'B', 'L', 'P'];
        updated.sort((a, b) => order.indexOf(a) - order.indexOf(b));
        const surfaceStr = updated.join('');
        setTreatment((prev) => ({
            ...prev,
            surfaces: updated,
            surface: surfaceStr,
            target_kind: updated.length > 0 ? 'surface' : 'tooth',
        }));
    };

    const handleSurfaceInputChange = (value) => {
        const clean = value.replace(/[^A-Za-z]/g, '').toUpperCase();
        const letters = clean.split('').filter((c, i, arr) => arr.indexOf(c) === i);
        setTreatment((prev) => ({
            ...prev,
            surface: clean,
            surfaces: letters,
            target_kind: letters.length > 0 ? 'surface' : 'tooth',
        }));
    };

    const handleProcedureChange = async (e) => {
        const val = e.target.value;
        setValidationError(null);
        if (val === 'MANUAL_ENTRY_OPTION') {
            setIsManualProcedure(true);
            setConsumedMaterials([]);
            setTreatment((prev) => ({ ...prev, procedure: '', cost: '', price_list_id: null }));
            return;
        }

        const suggestion = suggestConditionForProcedure(val);
        setSuggestedCondition(suggestion);
        setConsumedMaterials([]);
        setTreatment((prev) => ({ ...prev, procedure: val }));

        try {
            const { cost, price_list_id, autoMaterials } = await resolveProcedureSelection({
                procedureName: val,
                procedures: safeProcedures,
                defaultPriceListId: treatment.default_price_list_id,
                currentPriceListId: treatment.price_list_id,
            });

            if (autoMaterials && autoMaterials.length > 0) {
                setConsumedMaterials(autoMaterials);
            }

            setTreatment((prev) => ({
                ...prev,
                procedure: val,
                cost,
                price_list_id,
            }));
        } catch (err) {
            logger.error('[QUICK_SHEET] Failed to resolve procedure selection:', err);
        }
    };

    // Conflict recovery helpers (F4)
    const getConfirmOpenDetail = (error) => {
        const data = error?.response?.data;
        const candidates = [
            data?.error?.details,
            typeof data?.detail === 'object' ? data.detail : null,
            data?.details,
            data?.data,
            data,
        ];
        const structured = candidates.find((item) => item?.code === 'CONFIRM_OPEN_REQUIRED');
        if (structured) return structured;

        const message = [
            typeof data?.detail === 'string' ? data.detail : '',
            data?.error?.message,
            data?.message,
        ].find((value) => typeof value === 'string' && value.includes('CONFIRM_OPEN_REQUIRED'));

        if (!message) return null;

        const [, rest = ''] = message.split('CONFIRM_OPEN_REQUIRED:');
        const [stockId, ...nameParts] = rest.split(':');
        return {
            code: 'CONFIRM_OPEN_REQUIRED',
            stock_item_id: parseInt(stockId, 10),
            material_info: nameParts.join(':') || 'Material',
        };
    };

    const openTrackSessionForConflict = (detail) => {
        const stockItemId = Number(detail.stock_item_id || detail.stockItemId || detail.stock_item?.id);
        const materialName = detail.material_info || detail.material_name || detail.message || 'Material';

        setTrackSessionMode('OPEN');
        setTrackSessionMaterial({
            id: detail.material_id,
            name: materialName,
            material_name: materialName,
        });
        setTrackSessionStockItem(stockItemId ? {
            id: stockItemId,
            name: materialName,
            material_name: materialName,
        } : null);
        setIsTrackSessionOpen(true);
    };

    const handleSaveError = (error, forceSkipStock = false) => {
        logger.error('[QUICK_SHEET] Save Error Details:', error);

        const confirmOpenDetail = getConfirmOpenDetail(error);
        if (confirmOpenDetail) {
            openTrackSessionForConflict(confirmOpenDetail);
            return;
        }

        const responseData = error.response?.data;
        const errDetail = responseData?.detail;

        // Case 1: Clinical plan item link error
        const clinicalLinkCode = (
            (typeof errDetail === 'string' && errDetail.startsWith('CLINICAL_LINK_') ? errDetail : null) ||
            (typeof errDetail?.code === 'string' && errDetail.code.startsWith('CLINICAL_LINK_') ? errDetail.code : null) ||
            (typeof responseData?.code === 'string' && responseData.code.startsWith('CLINICAL_LINK_') ? responseData.code : null) ||
            (typeof responseData?.message === 'string' && responseData.message.startsWith('CLINICAL_LINK_') ? responseData.message : null) ||
            (typeof error?.message === 'string' && error.message.includes('CLINICAL_LINK_') ? error.message : null)
        );

        if (clinicalLinkCode) {
            const linkErrorMsg = getClinicalLinkErrorMessage(clinicalLinkCode, t);
            setLinkError(linkErrorMsg);
            toast.error(linkErrorMsg);
            return;
        }

        // Case 2: Stock validation failure (400)
        const isStockError = error.response?.status === 400 && (
            (typeof errDetail === 'string' && (errDetail.includes('مخزون') || errDetail.includes('stock') || errDetail.includes('Insufficient'))) ||
            (typeof responseData?.message === 'string' && responseData.message.includes('مخزون'))
        );

        if (isStockError && !forceSkipStock) {
            toast((toastObj) => (
                <div className="flex flex-col gap-2 max-w-xs" dir={isRtl ? 'rtl' : 'ltr'}>
                    <div className="flex items-center gap-2 text-red-700 font-bold text-sm">
                        <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
                        <span>{t('quick_treatment_sheet.stock_insufficient', 'نقص في المخزون')}</span>
                    </div>
                    <p className="text-xs text-slate-600 leading-relaxed">
                        {typeof errDetail === 'string' ? errDetail : 'بعض المواد غير متوفرة في المخزن حالياً.'}
                    </p>
                    <div className="flex gap-2 pt-1 border-t border-slate-100">
                        <button
                            type="button"
                            onClick={() => {
                                toast.dismiss(toastObj.id);
                                handleSave(null, true);
                            }}
                            className="flex-1 px-3 py-1.5 bg-amber-500 hover:bg-amber-600 text-white rounded-lg text-xs font-bold transition-colors"
                        >
                            {t('quick_treatment_sheet.save_without_stock', 'حفظ بدون خصم مخزون')}
                        </button>
                        <button
                            type="button"
                            onClick={() => toast.dismiss(toastObj.id)}
                            className="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 text-slate-600 rounded-lg text-xs font-bold transition-colors"
                        >
                            {t('quick_treatment_sheet.cancel_button', 'إلغاء')}
                        </button>
                    </div>
                </div>
            ), { duration: 15000 });
            return;
        }

        const friendlyMsg = formatApiError(
            error,
            t('quick_treatment_sheet.errors.save_failed', 'فشل حفظ العلاج')
        );
        setValidationError(friendlyMsg);

        if (!error.alreadyNotified) {
            toast.error(friendlyMsg);
        }
    };
    handleSaveErrorRef.current = handleSaveError;

    const handleRecordLabPayment = async (e) => {
        if (e && typeof e.preventDefault === 'function') e.preventDefault();
        setPaymentError('');
        if (!linkedLabOrder) return;
        const remaining = linkedLabOrder.remaining_amount != null
            ? Number(linkedLabOrder.remaining_amount)
            : Math.max(0, (Number(linkedLabOrder.cost) || 0) - (Number(linkedLabOrder.paid_amount) || 0));
        const amt = parseFloat(paymentAmount);
        if (isNaN(amt) || amt <= 0) {
            const msg = t('labs.details.payments.messages.invalid_amount', 'يرجى إدخال مبلغ صحيح أكبر من الصفر');
            setPaymentError(msg);
            toast.error(msg);
            return;
        }
        if (amt > remaining) {
            const msg = t('labs.details.payments.messages.overpay', 'المبلغ المدفوع يتجاوز المتبقي للطلب');
            setPaymentError(msg);
            toast.error(msg);
            return;
        }
        if (labFencedOps.length > 0 && !labFencedConfirmed) {
            return;
        }
        setIsSubmittingPayment(true);
        try {
            const payload = {
                lab_order_id: linkedLabOrder.id,
                amount: amt,
                notes: paymentNotes || undefined,
            };
            if (labFencedOps.length > 0 && labFencedConfirmed) {
                await createLabPayment(linkedLabOrder.laboratory_id, payload, { confirmNewAfterFenced: true });
            } else {
                await createLabPayment(linkedLabOrder.laboratory_id, payload);
            }
            toast.success(t('quick_treatment_sheet.payment_success', 'تم تسجيل الدفعة بنجاح'));
            setIsRecordingPayment(false);
            setPaymentAmount('');
            setPaymentNotes('');
            setLabFencedConfirmed(false);
            const patientId = patient?.id || initialData?.patient_id;
            if (queryClient) {
                queryClient.invalidateQueries({ queryKey: financeKeys.all });
                queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats });
                if (patientId) {
                    queryClient.invalidateQueries({ queryKey: ['patient', String(patientId), 'lab-orders'] });
                    queryClient.invalidateQueries({ queryKey: ['patient', Number(patientId), 'lab-orders'] });
                }
            }
            if (patientId) {
                const res = await getPatientLabOrders(patientId);
                setPatientLabOrdersList(Array.isArray(res?.data) ? res.data : []);
            }
            await onRefetch?.();
        } catch (err) {
            const msg = formatApiError(err, t('labs.details.payments.messages.add_fail', 'فشل تسجيل الدفعة'));
            setPaymentError(msg);
            toast.error(msg);
        } finally {
            setIsSubmittingPayment(false);
        }
    };

    const handleSave = async (e, forceSkipStock = false) => {
        if (e && typeof e.preventDefault === 'function') e.preventDefault();
        if (isSavingRef.current) return;

        setValidationError(null);

        const parsedCost = parseFloat(treatment.cost) || 0;
        const parsedDiscount = parseFloat(treatment.discount) || 0;
        const maxDiscountBase = isCombinedTreatment
            ? Number((isLumpSumPricing ? parsedCost : (parsedCost * effectiveTeeth.length)).toFixed(2))
            : parsedCost;
        if (parsedCost < 0 || parsedDiscount < 0) {
            const msg = t('quick_treatment_sheet.errors.negative_values', 'لا يمكن أن تكون التكلفة أو الخصم قيمة سالبة');
            setValidationError(msg);
            toast.error(msg);
            return;
        }
        if (parsedDiscount > maxDiscountBase) {
            const msg = t('quick_treatment_sheet.errors.discount_exceeds_cost', 'الخصم لا يمكن أن يتجاوز التكلفة');
            setValidationError(msg);
            toast.error(msg);
            return;
        }

        // Surface validation: if procedure requires surfaces, ensure every tooth has surfaces specified
        if (procedureRequiresSurfaces) {
            const invalidTeeth = effectiveTeeth.filter((t) => getSurfacesForTooth(t).length === 0);
            if (invalidTeeth.length > 0) {
                setHighlightedInvalidTeeth(invalidTeeth);
                const displayTeeth = invalidTeeth.map((t) => palmerToFdi(t) || t).join(', ');
                const msg = t(
                    'quick_treatment_sheet.errors.surfaces_required_for_teeth',
                    'يرجى تحديد أسطح للأسنان التالية: {{teeth}}',
                    { teeth: displayTeeth }
                );
                setValidationError(msg);
                toast.error(msg);
                return;
            }
        }

        if (isNativeWritesEnabled && isProsthetic && !linkedLabOrder && !labData.laboratory_id) {
            const msg = t('quick_treatment_sheet.lab_choice_required', 'يرجى اختيار معمل أو بدون معمل داخل العيادة');
            setValidationError(msg);
            toast.error(msg);
            return;
        }
        if (isProsthetic && labData.laboratory_id && labData.laboratory_id !== 'in_clinic') {
            const numCost = parseFloat(labData.cost) || 0;
            const numPaid = parseFloat(labData.paid_now) || 0;
            if (numPaid > numCost) {
                const msg = t('quick_treatment_sheet.paid_now_exceeds_cost', 'المبلغ المدفوع الآن لا يمكن أن يتجاوز تكلفة الطلب');
                setValidationError(msg);
                toast.error(msg);
                return;
            }
        }

        let effectiveUnconfirmedAlerts = unconfirmedConfirmAlerts;
        if (
            patient?.id &&
            patient?.medical_alert?.has_alert &&
            !e?.__medicalAlertConfirmed &&
            evaluatedSignatureRef.current !== alertEvalSignature
        ) {
            const evalSeq = ++evalSeqRef.current;
            try {
                const res = await evaluateMedicalAlerts({
                    patient_id: Number(patient.id),
                    context: 'procedure',
                    procedure_id: matchedProcedure?.id ? Number(matchedProcedure.id) : null,
                    procedure_code: matchedProcedure?.canonical_code || matchedProcedure?.code || null,
                    procedure_name: treatment?.procedure || null,
                    procedure_category: matchedProcedure?.category || chartBehavior?.category || null,
                });
                const payload = res?.data || res;
                const freshAlerts = payload?.enabled && Array.isArray(payload.alerts) ? payload.alerts : [];
                if (evalSeq === evalSeqRef.current) {
                    setMedicalAlerts(freshAlerts);
                    evaluatedSignatureRef.current = alertEvalSignature;
                }
                effectiveUnconfirmedAlerts = freshAlerts.filter(
                    (a) => a?.severity === 'CONFIRM' && !confirmedAlertRefs.has(`${a.alert_key}|${a.procedure_ref}`)
                );
            } catch {
                // Fail open gracefully on transient evaluation error.
            }
        }

        if (effectiveUnconfirmedAlerts.length > 0 && !e?.__medicalAlertConfirmed) {
            pendingSaveSkipStockRef.current = Boolean(forceSkipStock);
            setIsAlertConfirmOpen(true);
            return;
        }

        isSavingRef.current = true;
        setIsSaving(true);

        try {
            const cleanTreatment = { ...treatment };
            if (explicitToothCondition) {
                cleanTreatment.explicit_tooth_condition = explicitToothCondition;
            }
            if (linkedLabOrder) {
                // Preserve the existing laboratory association while editing it in place.
                cleanTreatment.lab_choice = cleanTreatment.lab_choice
                    || (linkedLabOrder.laboratory_id ? 'external_lab' : 'in_clinic');
                cleanTreatment.work_item_id = cleanTreatment.work_item_id || linkedLabOrder.work_item_id || undefined;
                const labUpdates = {};
                const nextCost = parseFloat(labData.cost);
                if (!Number.isNaN(nextCost) && nextCost !== Number(linkedLabOrder.cost)) {
                    labUpdates.cost = nextCost;
                }
                const currentDelivery = linkedLabOrder.delivery_date
                    ? String(linkedLabOrder.delivery_date).slice(0, 10)
                    : '';
                if ((labData.delivery_date || '') !== currentDelivery) {
                    labUpdates.delivery_date = labData.delivery_date ? `${labData.delivery_date}T00:00:00` : null;
                }
                if (labData.status && labData.status !== linkedLabOrder.status) {
                    labUpdates.status = labData.status;
                    if (labData.is_revision) {
                        labUpdates.is_revision = true;
                    }
                    if (String(labData.status_reason || '').trim()) {
                        labUpdates.status_reason = String(labData.status_reason).trim();
                    }
                }
                if (Object.keys(labUpdates).length > 0) {
                    await updateLabOrder(linkedLabOrder.id, labUpdates);
                }
            } else if (isProsthetic && labData.laboratory_id) {
                if (isNativeWritesEnabled) cleanTreatment.lab_choice = labData.laboratory_id === 'in_clinic' ? 'in_clinic' : 'external_lab';
                if (labData.laboratory_id !== 'in_clinic') cleanTreatment.lab_order = labData;
            }
            if (isNativeWritesEnabled && !isEditing && !isMultiTooth) {
                cleanTreatment.idempotency_key = requestKeyFor(treatment.tooth_number);
            }
            if (isEditing && supportsCombinedTreatment) {
                const surviving = parseTreatmentTeeth(cleanTreatment);
                cleanTreatment.tooth_numbers = surviving.length > 1
                    ? surviving.sort((a, b) => Number(a) - Number(b)).join(', ')
                    : null;
                if (isBridgeProcedure && surviving.length > 1) {
                    const prunedRoles = {};
                    surviving.forEach((tk) => {
                        if (targetRolesByTooth[tk]) prunedRoles[tk] = targetRolesByTooth[tk];
                    });
                    cleanTreatment.target_roles = Object.keys(prunedRoles).length > 0 ? prunedRoles : null;
                } else if (Object.prototype.hasOwnProperty.call(cleanTreatment, 'target_roles')) {
                    cleanTreatment.target_roles = null;
                }
            }

            if (!isMultiTooth) {
                const payload = buildTreatmentPayload(
                    {
                        ...cleanTreatment,
                        status: currentStatus,
                    },
                    {
                        consumedMaterials,
                        procedures: safeProcedures,
                        isEditing,
                        forceSkipStock,
                        includeConsumedMaterials: !isEditing || materialsDirty,
                    },
                );

                try {
                    setLinkError(null);
                    await onSave(payload);
                    onClose?.();
                } catch (error) {
                    handleSaveError(error, forceSkipStock);
                }
                return;
            }

            // Multi-tooth combined treatment (1 single Treatment + 1 ClinicalWorkItem + optional 1 LabOrder)
            // OR separate per-tooth treatments sharing 1 combined external LabOrder.
            const hasExternalLab = Boolean(
                isProsthetic
                && labData.laboratory_id
                && labData.laboratory_id !== 'in_clinic'
            );
            const shouldUseMultiToothEndpoint = (
                isCombinedTreatment
                || (hasExternalLab && labOrderMode === 'combined')
            );
            if (shouldUseMultiToothEndpoint) {
                const prunedBridgeRoles = {};
                if (isCombinedTreatment && isBridgeProcedure) {
                    combinedFdiTeeth.forEach((tk) => {
                        if (targetRolesByTooth[tk]) prunedBridgeRoles[tk] = targetRolesByTooth[tk];
                    });
                }
                const seenToothNums = new Set();
                const teethItems = [];
                for (const toothKey of effectiveTeeth) {
                    const toothFdiNum = Number(palmerToFdi(toothKey) || toothKey);
                    if (!Number.isFinite(toothFdiNum) || seenToothNums.has(toothFdiNum)) continue;
                    seenToothNums.add(toothFdiNum);
                    const toothSurfaces = getSurfacesForTooth(toothKey);
                    const assignedRole = prunedBridgeRoles[String(toothFdiNum)];
                    teethItems.push({
                        tooth_number: toothFdiNum,
                        surfaces: toothSurfaces.length > 0 ? toothSurfaces : undefined,
                        surface: toothSurfaces.length > 0 ? toothSurfaces.join('') : undefined,
                        target_kind: toothSurfaces.length > 0 ? 'surface' : (cleanTreatment.target_kind || 'tooth'),
                        ...(assignedRole ? { target_role: assignedRole } : {}),
                    });
                }

                const basePayload = buildTreatmentPayload(
                    {
                        ...cleanTreatment,
                        status: currentStatus,
                    },
                    {
                        consumedMaterials,
                        procedures: safeProcedures,
                        isEditing: false,
                        forceSkipStock,
                    },
                );

                const deliveryDateValue = labData.delivery_date
                    ? (String(labData.delivery_date).includes('T') ? labData.delivery_date : `${labData.delivery_date}T00:00:00`)
                    : undefined;

                const resolvedLabChoice = (isNativeWritesEnabled && isProsthetic && labData.laboratory_id)
                    ? (labData.laboratory_id === 'in_clinic' ? 'in_clinic' : 'external_lab')
                    : undefined;
                const payloadCost = isCombinedTreatment
                    ? Number((isLumpSumPricing ? parsedCost : (parsedCost * teethItems.length)).toFixed(2))
                    : basePayload.cost;

                const multiToothPayload = {
                    patient_id: Number(patient?.id || cleanTreatment.patient_id),
                    teeth: teethItems,
                    combine_treatment: isCombinedTreatment,
                    ...(Object.keys(prunedBridgeRoles).length > 0 ? { target_roles: prunedBridgeRoles } : {}),
                    procedure: basePayload.procedure,
                    diagnosis: basePayload.diagnosis || '',
                    cost: payloadCost,
                    discount: basePayload.discount,
                    doctor_id: basePayload.doctor_id || undefined,
                    canal_count: basePayload.canal_count,
                    canal_lengths: basePayload.canal_lengths || undefined,
                    sessions: basePayload.sessions || undefined,
                    complications: basePayload.complications || undefined,
                    notes: basePayload.notes || undefined,
                    status: basePayload.status,
                    consumedMaterials: basePayload.consumedMaterials,
                    skip_stock_check: basePayload.skip_stock_check,
                    price_list_id: basePayload.price_list_id || undefined,
                    ...(resolvedLabChoice ? { lab_choice: resolvedLabChoice } : {}),
                    ...(isNativeWritesEnabled ? {
                        idempotency_key: requestKeyFor(`${isCombinedTreatment ? 'combined' : 'multi'}_${combinedFdiTeeth.join('_')}`),
                    } : {}),
                    ...(hasExternalLab ? {
                        lab_order: {
                            laboratory_id: parseInt(labData.laboratory_id, 10),
                            work_type: basePayload.procedure,
                            tooth_number: combinedFdiTeeth.join(', '),
                            ...(labData.shade ? { shade: labData.shade } : {}),
                            ...(labData.material ? { material: labData.material } : {}),
                            ...(deliveryDateValue ? { delivery_date: deliveryDateValue } : {}),
                            ...(labData.notes ? { notes: labData.notes } : {}),
                            cost: parseFloat(labData.cost) || 0,
                            paid_now: parseFloat(labData.paid_now) || 0,
                            price_to_patient: 0,
                        },
                    } : {}),
                    ...(explicitToothCondition ? { explicit_tooth_condition: explicitToothCondition } : {}),
                };

                try {
                    setLinkError(null);
                    if (typeof onSaveMultiTooth === 'function') {
                        await onSaveMultiTooth(multiToothPayload, { skipToast: true, skipRefetch: true, keepSheetOpen: true });
                    } else {
                        await createMultiToothTreatment(multiToothPayload);
                    }
                    if (typeof onRefetch === 'function') {
                        await onRefetch();
                    }
                    toast.success(
                        hasExternalLab
                            ? t('quick_treatment_sheet.multi_save_combined_lab_success', 'تم حفظ العلاج لـ {{count}} أسنان في طلب معمل واحد مجمع', {
                                count: teethItems.length,
                            })
                            : t('quick_treatment_sheet.multi_save_combined_treatment_success', 'تم حفظ العلاج المجمع لـ {{count}} أسنان بنجاح', {
                                count: teethItems.length,
                            })
                    );
                    onSelectionChange?.([]);
                    onClose?.();
                } catch (error) {
                    handleSaveError(error, forceSkipStock);
                }
                return;
            }

            // Multi-tooth sequential save
            let failedIndex = -1;
            let lastError = null;
            let successCount = 0;

            for (let i = 0; i < effectiveTeeth.length; i++) {
                const toothKey = effectiveTeeth[i];
                const toothSurfaces = getSurfacesForTooth(toothKey);
                const toothFdi = palmerToFdi(toothKey) || toothKey;
                const toothPalmer = fdiToPalmer(toothFdi) || String(toothKey);
                const singleTargetKind = toothSurfaces.length > 0 ? 'surface' : (cleanTreatment.target_kind || 'tooth');

                const singleTreatment = {
                    ...cleanTreatment,
                    ...(isNativeWritesEnabled ? { idempotency_key: requestKeyFor(toothFdi) } : {}),
                    tooth_number: toothPalmer,
                    surfaces: toothSurfaces,
                    surface: toothSurfaces.join(''),
                    target_kind: singleTargetKind,
                    status: currentStatus,
                };

                const singlePayload = buildTreatmentPayload(
                    singleTreatment,
                    {
                        consumedMaterials,
                        procedures: safeProcedures,
                        isEditing: false,
                        forceSkipStock,
                    },
                );

                try {
                    await onSave(singlePayload, { skipToast: true, skipRefetch: true, keepSheetOpen: true });
                    successCount++;
                } catch (error) {
                    failedIndex = i;
                    lastError = error;
                    break;
                }
            }

            if (successCount > 0 && typeof onRefetch === 'function') {
                await onRefetch();
            }

            if (failedIndex !== -1) {
                const remainingTeeth = effectiveTeeth.slice(failedIndex);
                onSelectionChange?.(remainingTeeth);
                handleSaveError(lastError, forceSkipStock);
            } else {
                toast.success(
                    t('quick_treatment_sheet.multi_save_success', 'تم حفظ الإجراءات لـ {{count}} أسنان بنجاح', {
                        count: effectiveTeeth.length,
                        defaultValue: t('patient_details.alerts.treatment_save_success', 'تم حفظ الإجراء بنجاح'),
                    })
                );
                onSelectionChange?.([]);
                onClose?.();
            }
        } catch (unexpectedError) {
            handleSaveError(unexpectedError, forceSkipStock);
        } finally {
            isSavingRef.current = false;
            setIsSaving(false);
        }
    };

    const dialogTitle = isEditing
        ? t('quick_treatment_sheet.edit_title', 'تعديل بيانات العلاج')
        : t('quick_treatment_sheet.create_title', 'تسجيل علاج جديد');
    const targetKindLabel = treatment.target_kind === 'surface'
        ? t('quick_treatment_sheet.target_kind.surface', 'الأسطح')
        : t('quick_treatment_sheet.target_kind.tooth', 'السن بالكامل');

    const headerTitle = (
        <span className="inline-flex items-center gap-2" data-testid="quick-treatment-sheet-header">
            {paletteSwatch && (
                <span
                    data-testid="quick-treatment-sheet-swatch"
                    data-color-key={paletteSwatch.key}
                    style={{
                        backgroundColor: paletteSwatch.fill,
                        borderColor: paletteSwatch.stroke,
                    }}
                    className="inline-block h-3.5 w-3.5 shrink-0 rounded-full border"
                    title={`${paletteSwatch.labelAr} / ${paletteSwatch.labelEn}`}
                />
            )}
            <span data-testid="quick-treatment-sheet-procedure-name">
                {treatment.procedure || dialogTitle}
            </span>
            {treatment.tooth_number && (
                <span className="text-xs text-text-muted font-normal">
                    (#{treatment.tooth_number})
                </span>
            )}
            <span className="sr-only">{dialogTitle}</span>
        </span>
    );

    const sessions = treatment.treatment_sessions || [];

    return (
        <>
            <DentixBottomSheet
                open={isOpen}
                onOpenChange={(nextOpen) => {
                    if (!nextOpen) onClose?.();
                }}
                title={headerTitle}
                closeLabel={t('quick_treatment_sheet.close_button_label', 'إغلاق نافذة العلاج')}
            >
                <form
                    noValidate
                    onSubmit={handleSave}
                    data-testid="quick-treatment-sheet"
                    className="space-y-4"
                >
                    {/* Hidden helper testids for tests expecting legacy treatment sheet semantics */}
                    <div data-testid="treatment-modal" className="sr-only">
                        <span data-testid="treatment-modal-tooth">{treatment.tooth_number}</span>
                        <span data-testid="treatment-modal-procedure">{treatment.procedure}</span>
                        <span data-testid="treatment-modal-surface">{treatment.surface}</span>
                        <span data-testid="treatment-modal-surfaces">{(treatment.surfaces || []).join(',')}</span>
                        <span data-testid="treatment-modal-target-kind" data-target-kind={treatment.target_kind}>{targetKindLabel}</span>
                    </div>

                    {/* Clinical link error banner */}
                    {linkError && (
                        <div
                            data-testid="clinical-link-error-banner"
                            className="flex items-center gap-2 rounded-xl border border-red-200 bg-red-50 p-3 text-xs font-medium text-red-700 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300"
                        >
                            <AlertCircle size={16} className="shrink-0 text-red-600 dark:text-red-400" />
                            <span>{linkError}</span>
                        </div>
                    )}

                    {/* Plan Item Chip when linking from treatment plan */}
                    {Boolean(treatment.clinical_work_item_id) && (
                        <div
                            data-testid="clinical-link-item-chip"
                            className="flex items-center justify-between rounded-xl border border-blue-200 bg-blue-50/70 p-2.5 text-xs text-blue-800 dark:border-blue-900/50 dark:bg-blue-950/40 dark:text-blue-300"
                        >
                            <div className="flex items-center gap-2">
                                <span className="rounded-md bg-blue-600 px-2 py-0.5 text-xs font-bold text-white uppercase">
                                    {t('clinical_plans.linked_plan_item', 'Plan Item')}
                                </span>
                                <span className="font-semibold">
                                    {treatment.plan_title ? `${treatment.plan_title} — ` : ''}
                                    {treatment.procedure || treatment.work_item_code || `#${treatment.clinical_work_item_id}`}
                                </span>
                                {treatment.tooth_number && (
                                    <span className="rounded bg-blue-100 px-1.5 py-0.5 text-xs font-medium text-blue-700 dark:bg-blue-900/60 dark:text-blue-200">
                                        #{treatment.tooth_number} {treatment.surface ? `(${treatment.surface})` : ''}
                                    </span>
                                )}
                            </div>
                        </div>
                    )}

                    {/* Modal Context Header for chart-driven opens */}
                    {Boolean(treatment.prefill_source && !treatment.clinical_work_item_id) && (
                        <div
                            data-testid="treatment-modal-context-banner"
                            className="flex items-center justify-between rounded-xl border border-slate-200/80 bg-slate-50/80 p-2.5 text-xs text-slate-700 dark:border-slate-800 dark:bg-slate-900/50 dark:text-slate-300"
                        >
                            <div className="flex items-center gap-2 flex-wrap">
                                <span className="rounded-md bg-slate-200 px-2 py-0.5 text-xs font-bold text-slate-700 uppercase dark:bg-slate-800 dark:text-slate-200">
                                    {t(`treatment_modal.prefill_source.${treatment.prefill_source}`, treatment.prefill_source)}
                                </span>
                                {treatment.procedure && (
                                    <span className="font-semibold text-text-primary">
                                        {treatment.procedure}
                                    </span>
                                )}
                                {treatment.tooth_number && (
                                    <span className="rounded bg-slate-200/70 px-1.5 py-0.5 text-xs font-medium text-slate-700 dark:bg-slate-800 dark:text-slate-200">
                                        #{treatment.tooth_number} {treatment.surface ? `(${treatment.surface})` : ''}
                                    </span>
                                )}
                            </div>
                        </div>
                    )}

                    {/* Tooth & Surface Target Chips */}
                    <div className="flex flex-wrap items-center gap-2" data-testid="quick-treatment-sheet-targets">
                        {isMultiTooth ? (
                            <>
                                <span
                                    data-testid="quick-treatment-multi-tooth-count"
                                    className="inline-flex items-center rounded-lg bg-blue-100 px-2.5 py-1 text-xs font-bold text-blue-800 dark:bg-blue-900/60 dark:text-blue-200"
                                >
                                    {t('quick_treatment_sheet.multi_teeth_count', '{{count}} أسنان', { count: effectiveTeeth.length })}
                                </span>
                                <div className="flex flex-wrap items-center gap-1.5" data-testid="quick-treatment-multi-tooth-chips">
                                    {effectiveTeeth.map((toothKey) => {
                                        const fdi = palmerToFdi(toothKey) || toothKey;
                                        const palmer = fdiToPalmer(fdi);
                                        const surfs = getSurfacesForTooth(toothKey);
                                        const isInvalid = highlightedInvalidTeeth.includes(toothKey);

                                        return (
                                            <span
                                                key={toothKey}
                                                data-testid={`quick-treatment-tooth-chip-${fdi}`}
                                                data-invalid={isInvalid ? 'true' : undefined}
                                                className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-xs font-bold transition-all ${
                                                    isInvalid
                                                        ? 'border-red-400 bg-red-50 text-red-700 ring-2 ring-red-400 dark:border-red-700 dark:bg-red-950/50 dark:text-red-300'
                                                        : 'border-blue-200 bg-blue-50 text-blue-800 dark:border-blue-800 dark:bg-blue-950/50 dark:text-blue-200'
                                                }`}
                                            >
                                                <span className="font-mono">{fdi}</span>
                                                {palmer && String(palmer) !== String(fdi) && (
                                                    <span className="text-blue-600/70 font-mono text-xs dark:text-blue-300/70">
                                                        ({palmer})
                                                    </span>
                                                )}
                                                {surfs.length > 0 ? (
                                                    <span className="rounded bg-indigo-100 px-1 py-0.2 font-mono text-xs text-indigo-700 dark:bg-indigo-900/50 dark:text-indigo-300">
                                                        {surfs.join('')}
                                                    </span>
                                                ) : (
                                                    <span className="text-xs text-text-muted">
                                                        ({t('quick_treatment_sheet.whole_tooth_short', 'كامل')})
                                                    </span>
                                                )}
                                            </span>
                                        );
                                    })}
                                </div>
                                {supportsCombinedTreatment ? (
                                    <div
                                        data-testid="multi-tooth-treatment-mode-toggle"
                                        className="w-full space-y-1.5 rounded-xl border border-blue-200/80 bg-blue-50/40 p-2.5 dark:border-blue-900/50 dark:bg-blue-950/20"
                                    >
                                        <span className="block text-xs font-bold text-text-secondary">
                                            {t('quick_treatment_sheet.treatment_mode_label', 'طريقة تسجيل الأسنان المحددة')}
                                        </span>
                                        <div className="grid grid-cols-2 gap-1 rounded-lg border border-border bg-surface p-1">
                                            <button
                                                type="button"
                                                data-testid="treatment-mode-combined"
                                                aria-pressed={treatmentMode === 'combined'}
                                                onClick={() => {
                                                    userPickedTreatmentModeRef.current = true;
                                                    setTreatmentMode('combined');
                                                }}
                                                className={`rounded-md px-2.5 py-1.5 text-xs font-bold transition-colors ${
                                                    treatmentMode === 'combined'
                                                        ? 'bg-primary-700 text-white shadow-xs'
                                                        : 'text-text-secondary hover:text-text-primary'
                                                }`}
                                            >
                                                {t('quick_treatment_sheet.treatment_mode_combined', 'علاج واحد مجمع')}
                                            </button>
                                            <button
                                                type="button"
                                                data-testid="treatment-mode-separate"
                                                aria-pressed={treatmentMode === 'separate'}
                                                onClick={() => {
                                                    userPickedTreatmentModeRef.current = true;
                                                    setTreatmentMode('separate');
                                                }}
                                                className={`rounded-md px-2.5 py-1.5 text-xs font-bold transition-colors ${
                                                    treatmentMode === 'separate'
                                                        ? 'bg-primary-700 text-white shadow-xs'
                                                        : 'text-text-secondary hover:text-text-primary'
                                                }`}
                                            >
                                                {t('quick_treatment_sheet.treatment_mode_separate', 'علاج منفصل لكل سن')}
                                            </button>
                                        </div>
                                        <p className="text-xs text-text-secondary">
                                            {treatmentMode === 'combined'
                                                ? t('quick_treatment_sheet.treatment_mode_combined_hint', 'سيُسجَّل كعلاج واحد متصل للأسنان: {{teeth}}', { teeth: combinedFdiTeeth.join(', ') })
                                                : t('quick_treatment_sheet.treatment_mode_separate_hint', 'سيُسجَّل {{count}} علاجات منفصلة (علاج لكل سن)', { count: effectiveTeeth.length })}
                                        </p>
                                        {treatmentMode === 'combined' && isBridgeProcedure && combinedFdiTeeth.length >= 2 && (
                                            <div
                                                data-testid="bridge-role-picker"
                                                className="space-y-1.5 border-t border-blue-200/70 pt-2 dark:border-blue-900/50"
                                            >
                                                <span className="block text-xs font-bold text-text-secondary">
                                                    {t('quick_treatment_sheet.bridge_roles_label', 'أدوار أسنان الجسر')}
                                                </span>
                                                <div className="space-y-1">
                                                    {combinedFdiTeeth.map((fdi) => {
                                                        const activeRole = targetRolesByTooth[fdi] || 'abutment';
                                                        return (
                                                            <div key={fdi} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-white px-2 py-1 dark:bg-slate-900">
                                                                <span className="font-mono text-xs font-bold text-text-primary tabular-nums">{fdi}</span>
                                                                <div className="flex items-center gap-1">
                                                                    {BRIDGE_TARGET_ROLES.map((role) => (
                                                                        <button
                                                                            key={role}
                                                                            type="button"
                                                                            data-testid={`bridge-role-${fdi}-${role}`}
                                                                            aria-pressed={activeRole === role}
                                                                            onClick={() => {
                                                                                userEditedRolesRef.current = true;
                                                                                setTargetRolesByTooth((prev) => ({
                                                                                    ...prev,
                                                                                    [fdi]: role,
                                                                                }));
                                                                            }}
                                                                            className={`rounded-md border px-2 py-0.5 text-xs font-semibold transition-colors ${
                                                                                activeRole === role
                                                                                    ? 'border-purple-600 bg-purple-600 text-white'
                                                                                    : 'border-border bg-surface-subtle text-text-secondary hover:text-text-primary'
                                                                            }`}
                                                                        >
                                                                            {t(`quick_treatment_sheet.bridge_role_${role}`, role)}
                                                                        </button>
                                                                    ))}
                                                                </div>
                                                            </div>
                                                        );
                                                    })}
                                                </div>
                                            </div>
                                        )}
                                    </div>
                                ) : isProsthetic ? (
                                    <div
                                        data-testid="multi-tooth-separate-only-note"
                                        className="w-full rounded-xl border border-teal-200/80 bg-teal-50/40 p-2.5 text-xs font-medium text-teal-800 dark:border-teal-900/50 dark:bg-teal-950/20 dark:text-teal-200"
                                    >
                                        {t(
                                            'quick_treatment_sheet.crown_separate_treatment_hint',
                                            'سيُسجَّل {{count}} علاجات منفصلة (علاج لكل سن) مع إمكانية إرسال طلب معمل واحد مجمع بالأسفل',
                                            { count: effectiveTeeth.length },
                                        )}
                                    </div>
                                ) : null}
                            </>
                        ) : isEditing && supportsCombinedTreatment ? (
                            <div className="w-full space-y-2 rounded-xl border border-blue-200/80 bg-blue-50/40 p-2.5 dark:border-blue-900/50 dark:bg-blue-950/20">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                    <span
                                        data-testid="quick-treatment-editing-combined-badge"
                                        className="inline-flex items-center rounded-lg bg-blue-100 px-2.5 py-1 text-xs font-bold text-blue-800 dark:bg-blue-900/60 dark:text-blue-200"
                                    >
                                        {editingCombinedTeeth.length > 1
                                            ? t('quick_treatment_sheet.combined_teeth_badge', 'علاج مجمع ({{count}} أسنان)', { count: editingCombinedTeeth.length })
                                            : t('quick_treatment_sheet.edit_combined_teeth_label', 'أسنان العلاج المجمع')}
                                    </span>
                                    <div className="flex items-center gap-1.5">
                                        <input
                                            type="text"
                                            data-testid="edit-combined-add-tooth-input"
                                            value={addToothInput}
                                            onChange={(e) => {
                                                setAddToothInput(e.target.value);
                                                setAddToothError('');
                                            }}
                                            placeholder={t('quick_treatment_sheet.add_tooth_placeholder', 'أضف سناً (مثل 17 أو UR7)')}
                                            className="w-36 rounded-lg border border-border bg-surface px-2 py-1 text-xs font-mono text-text-primary outline-none focus:border-primary"
                                        />
                                        <button
                                            type="button"
                                            data-testid="edit-combined-add-tooth-btn"
                                            onClick={() => {
                                                const fdi = palmerToFdi(addToothInput.trim());
                                                const fdiStr = fdi != null ? String(fdi) : '';
                                                if (!fdiStr || !/^[1-8][1-8]$/.test(fdiStr)) {
                                                    setAddToothError(t('quick_treatment_sheet.invalid_tooth_error', 'يرجى إدخال رقم سن صحيح'));
                                                    return;
                                                }
                                                const nextTeeth = Array.from(new Set([...editingCombinedTeeth, fdiStr])).sort((a, b) => Number(a) - Number(b));
                                                setTreatment((prev) => ({
                                                    ...prev,
                                                    tooth_number: fdiToPalmer(Number(nextTeeth[0])) || nextTeeth[0],
                                                    tooth_numbers: nextTeeth.length > 1 ? nextTeeth.join(', ') : null,
                                                }));
                                                if (isBridgeProcedure) {
                                                    setTargetRolesByTooth((prev) => {
                                                        if (prev[fdiStr]) return prev;
                                                        const defaults = computeDefaultBridgeRoles(nextTeeth, teethStatus || {});
                                                        return { ...prev, [fdiStr]: defaults[fdiStr] || 'abutment' };
                                                    });
                                                }
                                                setAddToothInput('');
                                                setAddToothError('');
                                            }}
                                            className="rounded-lg bg-primary-700 px-2.5 py-1 text-xs font-bold text-white hover:bg-primary-800"
                                        >
                                            {t('quick_treatment_sheet.add_tooth_button', 'إضافة سن')}
                                        </button>
                                    </div>
                                </div>
                                {addToothError && (
                                    <p className="text-xs font-semibold text-red-600 dark:text-red-400">{addToothError}</p>
                                )}
                                <div className="flex flex-wrap items-center gap-1.5" data-testid="quick-treatment-editing-combined-chips">
                                    {editingCombinedTeeth.map((fdi) => {
                                        const palmer = fdiToPalmer(Number(fdi));
                                        return (
                                            <span
                                                key={fdi}
                                                data-testid={`quick-treatment-tooth-chip-${fdi}`}
                                                className="inline-flex items-center gap-1 rounded-lg border border-blue-200 bg-blue-50 px-2 py-1 text-xs font-bold text-blue-800 dark:border-blue-800 dark:bg-blue-950/50 dark:text-blue-200"
                                            >
                                                <span className="font-mono">{fdi}</span>
                                                {palmer && String(palmer) !== String(fdi) && (
                                                    <span className="text-blue-600/70 font-mono text-xs dark:text-blue-300/70">
                                                        ({palmer})
                                                    </span>
                                                )}
                                                {editingCombinedTeeth.length > 1 && (
                                                    <button
                                                        type="button"
                                                        data-testid={`edit-combined-remove-tooth-${fdi}`}
                                                        aria-label={t('quick_treatment_sheet.remove_tooth_aria', 'إزالة السن {{tooth}}', { tooth: fdi })}
                                                        onClick={() => {
                                                            const nextTeeth = editingCombinedTeeth.filter((tk) => tk !== fdi);
                                                            if (nextTeeth.length === 0) return;
                                                            setTreatment((prev) => ({
                                                                ...prev,
                                                                tooth_number: fdiToPalmer(Number(nextTeeth[0])) || nextTeeth[0],
                                                                tooth_numbers: nextTeeth.length > 1 ? nextTeeth.join(', ') : null,
                                                            }));
                                                            setTargetRolesByTooth((prev) => {
                                                                const next = { ...prev };
                                                                delete next[fdi];
                                                                return next;
                                                            });
                                                            userEditedRolesRef.current = true;
                                                        }}
                                                        className="ms-0.5 inline-flex h-4 w-4 items-center justify-center rounded-full text-blue-700 hover:bg-blue-200 dark:text-blue-200 dark:hover:bg-blue-900"
                                                    >
                                                        ×
                                                    </button>
                                                )}
                                            </span>
                                        );
                                    })}
                                </div>
                                {isBridgeProcedure && editingCombinedTeeth.length >= 2 && (
                                    <div data-testid="bridge-role-picker" className="space-y-1.5 border-t border-blue-200/70 pt-2 dark:border-blue-900/50">
                                        <span className="block text-xs font-bold text-text-secondary">
                                            {t('quick_treatment_sheet.bridge_roles_label', 'أدوار أسنان الجسر')}
                                        </span>
                                        <div className="space-y-1">
                                            {editingCombinedTeeth.map((fdi) => {
                                                const activeRole = targetRolesByTooth[fdi] || 'abutment';
                                                return (
                                                    <div key={fdi} className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-white px-2 py-1 dark:bg-slate-900">
                                                        <span className="font-mono text-xs font-bold text-text-primary tabular-nums">{fdi}</span>
                                                        <div className="flex items-center gap-1">
                                                            {BRIDGE_TARGET_ROLES.map((role) => (
                                                                <button
                                                                    key={role}
                                                                    type="button"
                                                                    data-testid={`bridge-role-${fdi}-${role}`}
                                                                    aria-pressed={activeRole === role}
                                                                    onClick={() => {
                                                                        userEditedRolesRef.current = true;
                                                                        setTargetRolesByTooth((prev) => ({
                                                                            ...prev,
                                                                            [fdi]: role,
                                                                        }));
                                                                    }}
                                                                    className={`rounded-md border px-2 py-0.5 text-xs font-semibold transition-colors ${
                                                                        activeRole === role
                                                                            ? 'border-purple-600 bg-purple-600 text-white'
                                                                            : 'border-border bg-surface-subtle text-text-secondary hover:text-text-primary'
                                                                    }`}
                                                                >
                                                                    {t(`quick_treatment_sheet.bridge_role_${role}`, role)}
                                                                </button>
                                                            ))}
                                                        </div>
                                                    </div>
                                                );
                                            })}
                                        </div>
                                    </div>
                                )}
                            </div>
                        ) : (
                            <>
                                {treatment.tooth_number && (
                                    <span
                                        data-testid="quick-treatment-tooth-chip"
                                        data-palmer-tooth={treatment.tooth_number}
                                        data-fdi-tooth={fdiTooth}
                                        className="inline-flex items-center gap-1.5 rounded-lg border border-blue-200 bg-blue-50 px-3 py-1 text-xs font-bold text-blue-800 dark:border-blue-800 dark:bg-blue-950/50 dark:text-blue-200"
                                    >
                                        <span>{t('quick_treatment_sheet.tooth_label', 'السن:')}</span>
                                        <span className="font-mono">{fdiTooth}</span>
                                        {String(fdiTooth) !== String(treatment.tooth_number) && (
                                            <span className="text-blue-600/80 font-mono dark:text-blue-300/80">
                                                ({treatment.tooth_number})
                                            </span>
                                        )}
                                    </span>
                                )}

                                {surfaceList.length > 0 ? (
                                    <div className="flex flex-wrap items-center gap-1" data-testid="quick-treatment-surface-chips">
                                        <span className="text-xs font-bold text-slate-500 dark:text-slate-400">{t('quick_treatment_sheet.surfaces_label', 'الأسطح:')}</span>
                                        {surfaceList.map((surf) => (
                                            <span
                                                key={surf}
                                                data-testid={`quick-treatment-surface-chip-${surf}`}
                                                className="inline-flex items-center rounded-md border border-indigo-200 bg-indigo-50 px-2 py-0.5 font-mono text-xs font-bold text-indigo-800 dark:border-indigo-800 dark:bg-indigo-950/50 dark:text-indigo-200"
                                            >
                                                {surf}
                                            </span>
                                        ))}
                                    </div>
                                ) : (
                                    <span
                                        data-testid="quick-treatment-whole-tooth-chip"
                                        className="inline-flex items-center rounded-lg border border-slate-200 bg-slate-100 px-2.5 py-1 text-xs font-semibold text-slate-600 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300"
                                    >
                                        {t('quick_treatment_sheet.whole_tooth', 'كامل السن (Whole tooth)')}
                                    </span>
                                )}
                            </>
                        )}
                    </div>

                    {/* Tooth Status Chips & Suggestion Banner */}
                    {treatment.tooth_number && (
                        <div className="space-y-2 rounded-xl border border-slate-200 bg-slate-50/50 p-3 dark:border-slate-800 dark:bg-slate-900/30">
                            <div className="flex items-center justify-between">
                                <span className="text-xs font-bold text-slate-600 dark:text-slate-300">
                                    {t('quick_treatment_sheet.tooth_condition_label', 'حالة السن')}
                                </span>
                                {selectedCondition && (
                                    <span className="rounded bg-slate-200 px-2 py-0.5 font-mono text-xs font-bold text-slate-700 dark:bg-slate-700 dark:text-slate-300">
                                        {getConditionLabel(selectedCondition)}
                                    </span>
                                )}
                            </div>

                            {suggestedCondition && suggestedCondition !== selectedCondition && (
                                <div
                                    data-testid="condition-suggestion-banner"
                                    className="flex items-center justify-between rounded-lg border border-amber-200 bg-amber-50 p-2 text-xs dark:border-amber-900/40 dark:bg-amber-950/40"
                                >
                                    <span className="text-amber-800 dark:text-amber-200">
                                        {t('dental_chart.condition_suggested', 'الحالة المقترحة:')}{' '}
                                        <strong>{getConditionLabel(suggestedCondition)}</strong>
                                    </span>
                                    <button
                                        type="button"
                                        onClick={() => handleConfirmCondition(suggestedCondition)}
                                        className="rounded-md bg-amber-600 px-2.5 py-1 text-xs font-bold text-white shadow-xs hover:bg-amber-700"
                                    >
                                        {t('dental_chart.confirm_condition', 'تأكيد الحالة')}
                                    </button>
                                </div>
                            )}

                            <div className="flex flex-wrap gap-1.5">
                                {TOOTH_CONDITIONS.map((cond) => {
                                    const isActive = (selectedCondition || 'Healthy').toLowerCase() === cond.key.toLowerCase();
                                    const localizedLabel = t(cond.labelKey, cond.defaultAr);
                                    return (
                                        <button
                                            key={cond.key}
                                            type="button"
                                            onClick={() => handleConfirmCondition(cond.key)}
                                            className={`rounded-full px-3 py-1 text-xs font-bold transition-all border ${
                                                isActive
                                                    ? 'bg-slate-800 text-white border-slate-800 shadow-xs dark:bg-slate-100 dark:text-slate-900'
                                                    : 'bg-white text-slate-700 border-slate-200 hover:bg-slate-100 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700'
                                            }`}
                                        >
                                            {localizedLabel}
                                        </button>
                                    );
                                })}
                            </div>
                        </div>
                    )}

                    {/* Tooth Number & Interactive Surface Pills */}
                    <div className="space-y-1.5">
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                            <div>
                                <label htmlFor="treatment-tooth-number" className="mb-1 block text-xs font-bold text-slate-600 dark:text-slate-300">
                                    {t('quick_treatment_sheet.tooth_label', 'رقم السن')}
                                </label>
                                <input
                                    id="treatment-tooth-number"
                                    aria-label="رقم السن"
                                    type="text"
                                    value={treatment.tooth_number || ''}
                                    onChange={(e) => setTreatment((prev) => ({ ...prev, tooth_number: e.target.value }))}
                                    placeholder="رقم السن (e.g. 11 or UR1)"
                                    className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs font-bold text-slate-900 outline-none focus:border-blue-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                                />
                            </div>
                            <div>
                                <label htmlFor="treatment-surface" className="mb-1 block text-xs font-bold text-slate-600 dark:text-slate-300">
                                    {t('quick_treatment_sheet.surfaces_label', 'سطح السن (Surface)')}
                                </label>
                                <input
                                    id="treatment-surface"
                                    aria-label="سطح السن (Surface)"
                                    type="text"
                                    value={treatment.surface || ''}
                                    onChange={(e) => handleSurfaceInputChange(e.target.value)}
                                    placeholder="مثال: MOD أو O أو M"
                                    className="w-full rounded-xl border border-slate-200 bg-white p-2.5 font-mono text-xs uppercase text-slate-900 outline-none focus:border-blue-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                                />
                            </div>
                        </div>

                        {/* Interactive Surface Selector Pills */}
                        <div className="flex flex-wrap items-center gap-1.5 pt-1">
                            <span className="text-xs font-bold text-slate-500 dark:text-slate-400 me-1">
                                {t('quick_treatment_sheet.surfaces_label', 'الأسطح:')}
                            </span>
                            {CLINICAL_SURFACES.map(({ code, label, description }) => {
                                const isSelected = Array.isArray(treatment?.surfaces) && treatment.surfaces.includes(code);
                                return (
                                    <button
                                        key={code}
                                        type="button"
                                        onClick={() => toggleSurface(code)}
                                        title={description}
                                        aria-pressed={isSelected}
                                        aria-label={`تحديد السطح ${code} - ${description}`}
                                        className={`rounded-lg px-2.5 py-1 text-xs font-bold border transition-all ${
                                            isSelected
                                                ? 'bg-blue-600 text-white border-blue-600 shadow-xs scale-105'
                                                : 'bg-white text-slate-700 border-slate-200 hover:bg-slate-50 dark:bg-slate-800 dark:text-slate-300 dark:border-slate-700'
                                        }`}
                                    >
                                        {label}
                                    </button>
                                );
                            })}
                            {Array.isArray(treatment?.surfaces) && treatment.surfaces.length > 0 && (
                                <button
                                    type="button"
                                    onClick={() => setTreatment((prev) => ({ ...prev, surfaces: [], surface: '', target_kind: 'tooth' }))}
                                    className="text-xs text-slate-500 hover:text-red-500 ms-2 underline dark:text-slate-400"
                                >
                                    {t('quick_treatment_sheet.clear_surfaces', 'مسح الأسطح')}
                                </button>
                            )}
                        </div>
                    </div>

                    {/* Procedure & Price Section */}
                    <div className="space-y-3 rounded-xl border border-slate-200 bg-slate-50/50 p-3 dark:border-slate-800 dark:bg-slate-900/30">
                        <div>
                            <label htmlFor="treatment-diagnosis" className="mb-1 block text-xs font-bold text-slate-600 dark:text-slate-300">
                                {t('quick_treatment_sheet.diagnosis_label', 'التشخيص')}
                            </label>
                            <input
                                id="treatment-diagnosis"
                                aria-label="التشخيص"
                                type="text"
                                value={treatment.diagnosis || ''}
                                onChange={(e) => setTreatment((prev) => ({ ...prev, diagnosis: e.target.value }))}
                                placeholder={t('quick_treatment_sheet.diagnosis_placeholder', 'التشخيص (مثال: تسوس أسنان، التهاب عصب)')}
                                className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs text-slate-900 outline-none focus:border-blue-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                            />
                        </div>

                        <div>
                            <label htmlFor="treatment-procedure" className="mb-1 block text-xs font-bold text-slate-600 dark:text-slate-300">
                                {t('quick_treatment_sheet.procedure_label', 'الإجراء')}
                            </label>
                            {isManualProcedure ? (
                                <div className="flex gap-2">
                                    <input
                                        value={treatment.procedure || ''}
                                        onChange={(e) => setTreatment((prev) => ({ ...prev, procedure: e.target.value }))}
                                        placeholder="أدخل اسم الإجراء يدوياً..."
                                        aria-label="اسم الإجراء العلاجي"
                                        className="flex-1 rounded-xl border border-blue-200 bg-blue-50/50 p-2.5 text-xs font-bold text-blue-900 outline-none focus:border-blue-500 dark:border-blue-800 dark:bg-blue-950/40 dark:text-blue-100"
                                        autoFocus
                                    />
                                    <button
                                        type="button"
                                        onClick={() => {
                                            setIsManualProcedure(false);
                                            setTreatment((prev) => ({ ...prev, procedure: '' }));
                                        }}
                                        className="rounded-xl border border-slate-200 bg-white px-3 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300"
                                    >
                                        قائمة
                                    </button>
                                </div>
                            ) : (
                                <select
                                    id="treatment-procedure"
                                    aria-label="الإجراء العلاجي"
                                    value={treatment.procedure || ''}
                                    onChange={handleProcedureChange}
                                    className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs font-bold text-slate-900 outline-none focus:border-blue-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                                >
                                    <option value="">اختر الإجراء العلاجي...</option>
                                    <option value="MANUAL_ENTRY_OPTION" className="font-bold text-blue-600 bg-blue-50">
                                        {t('quick_treatment_sheet.manual_entry_option', 'كتابة إجراء يدوي (غير مضاف)')}
                                    </option>
                                    {safeProcedures.map((p) => (
                                        <option key={p.id} value={p.name}>{p.name}</option>
                                    ))}
                                </select>
                            )}
                        </div>

                        {/* Phase 1B Medical Alert Safety Banner right beside the procedure selector */}
                        <MedicalAlertSafetyBanner alerts={medicalAlerts} />

                        {/* Cost & Discount */}
                        {isCombinedTreatment && (
                            <div
                                data-testid="combined-pricing-mode-toggle"
                                className="space-y-1.5 rounded-xl border border-slate-200 bg-white p-2 dark:border-slate-700 dark:bg-slate-900"
                            >
                                <span className="block text-xs font-bold text-slate-600 dark:text-slate-300">
                                    {t('quick_treatment_sheet.pricing_mode_label', 'طريقة تسعير العلاج المجمع')}
                                </span>
                                <div className="grid grid-cols-2 gap-1 rounded-lg border border-border bg-surface-subtle p-1">
                                    <button
                                        type="button"
                                        data-testid="pricing-mode-per-unit"
                                        aria-pressed={pricingMode === 'per_unit'}
                                        onClick={() => {
                                            setValidationError(null);
                                            setPricingMode('per_unit');
                                        }}
                                        className={`rounded-md px-2.5 py-1.5 text-xs font-bold transition-colors ${
                                            pricingMode === 'per_unit'
                                                ? 'bg-primary-700 text-white shadow-xs'
                                                : 'text-text-secondary hover:text-text-primary'
                                        }`}
                                    >
                                        {t('quick_treatment_sheet.pricing_mode_per_unit', 'سعر الوحدة × العدد')}
                                    </button>
                                    <button
                                        type="button"
                                        data-testid="pricing-mode-lump-sum"
                                        aria-pressed={pricingMode === 'lump_sum'}
                                        onClick={() => {
                                            setValidationError(null);
                                            setPricingMode('lump_sum');
                                        }}
                                        className={`rounded-md px-2.5 py-1.5 text-xs font-bold transition-colors ${
                                            pricingMode === 'lump_sum'
                                                ? 'bg-primary-700 text-white shadow-xs'
                                                : 'text-text-secondary hover:text-text-primary'
                                        }`}
                                    >
                                        {t('quick_treatment_sheet.pricing_mode_lump_sum', 'سعر إجمالي مقطوع')}
                                    </button>
                                </div>
                            </div>
                        )}
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                            <div>
                                <div className="mb-1 flex items-center justify-between">
                                    <label
                                        htmlFor="quick-treatment-cost"
                                        className="text-xs font-bold text-slate-600 dark:text-slate-300"
                                    >
                                        {isLumpSumPricing
                                            ? t('quick_treatment_sheet.lump_sum_cost_label', 'السعر الإجمالي المقطوع')
                                            : isMultiTooth
                                                ? t('quick_treatment_sheet.unit_cost_label', 'سعر السن الواحد')
                                                : t('quick_treatment_sheet.cost_label', 'التكلفة')}
                                    </label>
                                    {isUnpriced && (
                                        <span
                                            data-testid="quick-treatment-unpriced-hint"
                                            className="rounded bg-amber-100 px-1.5 py-0.5 text-xs font-bold text-amber-800 dark:bg-amber-900/40 dark:text-amber-200"
                                        >
                                            {t('quick_treatment_sheet.unpriced_hint', 'غير مسعّر')}
                                        </span>
                                    )}
                                </div>
                                <input
                                    id="quick-treatment-cost"
                                    data-testid="quick-treatment-cost-input"
                                    aria-label="التكلفة"
                                    type="number"
                                    step="any"
                                    value={treatment.cost ?? ''}
                                    onChange={(e) => {
                                        setValidationError(null);
                                        setTreatment((prev) => ({ ...prev, cost: e.target.value }));
                                    }}
                                    placeholder="0.00"
                                    className="w-full rounded-xl border border-slate-200 bg-white p-2.5 font-bold text-slate-900 outline-none focus:border-blue-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                                />
                                {isMultiTooth && (
                                    <div
                                        data-testid="quick-treatment-total-cost-summary"
                                        className="mt-1.5 flex items-center justify-between rounded-lg bg-slate-100 px-2.5 py-1.5 text-xs font-semibold text-slate-700 dark:bg-slate-800/80 dark:text-slate-300"
                                    >
                                        <span>
                                            {isCombinedTreatment
                                                ? t('quick_treatment_sheet.combined_total_cost_label', 'إجمالي العلاج المجمع ({{count}} أسنان):', { count: effectiveTeeth.length })
                                                : t('quick_treatment_sheet.total_cost_label', 'الإجمالي ({{count}} أسنان):', { count: effectiveTeeth.length })}
                                        </span>
                                        <span className="font-mono font-bold text-blue-600 dark:text-blue-400">
                                            {isLumpSumPricing
                                                ? `${totalCostFormatted} (${t('quick_treatment_sheet.lump_sum_summary_hint', 'إجمالي مقطوع')})`
                                                : `${totalCostFormatted} (${effectiveTeeth.length} × ${numericCost.toFixed(2)})`}
                                        </span>
                                    </div>
                                )}
                            </div>

                            <div>
                                <label
                                    htmlFor="treatment-discount"
                                    className="mb-1 block text-xs font-bold text-slate-600 dark:text-slate-300"
                                >
                                    {isCombinedTreatment
                                        ? t('quick_treatment_sheet.total_discount_label', 'إجمالي الخصم')
                                        : t('quick_treatment_sheet.discount_label', 'الخصم')}
                                </label>
                                <input
                                    id="treatment-discount"
                                    aria-label="الخصم"
                                    type="number"
                                    step="any"
                                    value={treatment.discount ?? ''}
                                    onChange={(e) => {
                                        setValidationError(null);
                                        setTreatment((prev) => ({ ...prev, discount: e.target.value }));
                                    }}
                                    placeholder="0.00"
                                    className="w-full rounded-xl border border-slate-200 bg-white p-2.5 font-bold text-slate-900 outline-none focus:border-blue-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                                />
                            </div>
                        </div>

                        {/* Status Segmented Control */}
                        <div>
                            <span className="mb-1 block text-xs font-bold text-slate-600 dark:text-slate-300">
                                {t('quick_treatment_sheet.status_label', 'حالة الإجراء')}
                            </span>
                            <div
                                data-testid="quick-treatment-status-control"
                                className="flex gap-1 rounded-xl border border-slate-200 bg-white p-1 dark:border-slate-700 dark:bg-slate-900"
                            >
                                {[
                                    { id: 'Done', label: t('quick_treatment_sheet.status_done', 'تم الانتهاء'), activeClass: 'border-emerald-200 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/60 dark:text-emerald-300' },
                                    { id: 'Pending', label: t('quick_treatment_sheet.status_pending', 'قيد التنفيذ'), activeClass: 'border-amber-200 bg-amber-50 text-amber-700 dark:border-amber-800 dark:bg-amber-950/60 dark:text-amber-300' },
                                ].map((opt) => {
                                    const isActive = currentStatus === opt.id;
                                    return (
                                        <button
                                            key={opt.id}
                                            type="button"
                                            data-testid={`quick-treatment-status-${opt.id}`}
                                            aria-pressed={isActive}
                                            onClick={() => setTreatment((prev) => ({ ...prev, status: opt.id }))}
                                            className={`flex-1 rounded-lg py-2 text-xs font-bold transition-all ${
                                                isActive
                                                    ? `${opt.activeClass} border shadow-xs`
                                                    : 'text-slate-500 hover:text-slate-700 dark:text-slate-400'
                                            }`}
                                        >
                                            {opt.label}
                                        </button>
                                    );
                                })}
                            </div>
                        </div>
                    </div>

                    {/* Advanced Collapsible (Canals, Complications, Sessions Notes) */}
                    <QuickTreatmentAdvancedSection
                        treatment={treatment}
                        setTreatment={setTreatment}
                        showAdvanced={showAdvanced}
                        setShowAdvanced={setShowAdvanced}
                        t={t}
                    />

                    {/* Inventory BOM & Consumed Materials */}
                    <QuickTreatmentInventorySection
                        consumedMaterials={consumedMaterials}
                        setConsumedMaterials={handleUserMaterialsChange}
                        availableMaterials={availableMaterials}
                        queryClient={queryClient}
                        treatment={treatment}
                        safeProcedures={safeProcedures}
                        disableAutoSync={isEditing || isLoadingEditMaterials}
                        isMultiToothSeparate={isMultiTooth && !isCombinedTreatment}
                        multiToothCount={effectiveTeeth.length}
                        onOpenManualMaterial={() => {
                            setSmartConsumptionMode('manual');
                            setIsSmartConsumptionOpen(true);
                        }}
                        t={t}
                    />

                    {/* Lab Section (D2, D3) */}
                    {isProsthetic && (
                        <QuickTreatmentLabSection
                            linkedLabOrder={linkedLabOrder}
                            laboratories={laboratories}
                            labData={labData}
                            setLabData={setLabData}
                            setValidationError={setValidationError}
                            isNativeWritesEnabled={isNativeWritesEnabled}
                            isRecordingPayment={isRecordingPayment}
                            setIsRecordingPayment={setIsRecordingPayment}
                            paymentAmount={paymentAmount}
                            setPaymentAmount={setPaymentAmount}
                            paymentNotes={paymentNotes}
                            setPaymentNotes={setPaymentNotes}
                            isSubmittingPayment={isSubmittingPayment}
                            paymentError={paymentError}
                            setPaymentError={setPaymentError}
                            handleRecordLabPayment={handleRecordLabPayment}
                            fencedOperations={labFencedOps}
                            fencedConfirmed={labFencedConfirmed}
                            onFencedConfirmChange={setLabFencedConfirmed}
                            isMultiTooth={isMultiTooth}
                            isCombinedTreatment={isCombinedTreatment}
                            selectedTeethFdi={combinedFdiTeeth}
                            bridgePrescriptionPreview={bridgePrescriptionPreview}
                            labOrderMode={labOrderMode}
                            setLabOrderMode={setLabOrderMode}
                            t={t}
                        />
                    )}

                    {/* Sessions Section (D4, legacy path) */}
                    <QuickTreatmentSessionsSection
                        isNativeWritesEnabled={isNativeWritesEnabled}
                        isEditing={isEditing}
                        onOpenCareSessions={onOpenCareSessions}
                        treatment={treatment}
                        sessions={sessions}
                        t={t}
                    />

                    {/* Notes textarea (mask raw Link:LabOrder:N internal tokens while preserving DB value) */}
                    <div>
                        <label htmlFor="treatment-notes" className="mb-1 block text-xs font-bold text-slate-600 dark:text-slate-300">
                            {t('quick_treatment_sheet.notes_label', 'ملاحظات عامة')}
                        </label>
                        {isInternalLabLinkNote(treatment.notes) ? (
                            <div
                                data-testid="treatment-notes-lab-link-badge"
                                className="flex items-center gap-2 rounded-xl border border-teal-200 bg-teal-50/70 p-2.5 text-xs font-semibold text-teal-800 dark:border-teal-800 dark:bg-teal-950/40 dark:text-teal-200"
                            >
                                <FlaskConical size={14} className="shrink-0" aria-hidden="true" />
                                <span>{formatTreatmentNotesForDisplay(treatment.notes, t)}</span>
                            </div>
                        ) : (() => {
                            const inlineLabOrderId = extractInlineLabLinkOrderId(treatment.notes);
                            const visibleNotes = inlineLabOrderId
                                ? stripInternalLabLinkToken(treatment.notes)
                                : (treatment.notes || '');
                            return (
                                <div className="space-y-1.5">
                                    {inlineLabOrderId && (
                                        <div
                                            data-testid="treatment-notes-lab-link-badge"
                                            className="flex items-center gap-2 rounded-xl border border-teal-200 bg-teal-50/70 px-2.5 py-1.5 text-xs font-semibold text-teal-800 dark:border-teal-800 dark:bg-teal-950/40 dark:text-teal-200"
                                        >
                                            <FlaskConical size={14} className="shrink-0" aria-hidden="true" />
                                            <span>{formatTreatmentNotesForDisplay(`Link:LabOrder:${inlineLabOrderId}`, t)}</span>
                                        </div>
                                    )}
                                    <textarea
                                        id="treatment-notes"
                                        aria-label="ملاحظات عامة"
                                        value={visibleNotes}
                                        onChange={(e) => {
                                            const nextVisible = e.target.value;
                                            setTreatment((prev) => ({
                                                ...prev,
                                                notes: inlineLabOrderId
                                                    ? mergeNotesWithLabLinkToken(nextVisible, inlineLabOrderId)
                                                    : nextVisible,
                                            }));
                                        }}
                                        placeholder="ملاحظات سريرية..."
                                        className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs text-slate-900 outline-none focus:border-blue-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white min-h-[60px]"
                                    />
                                </div>
                            );
                        })()}
                    </div>

                    {/* Inline validation or missing required lab guidance near Save */}
                    {isNativeWritesEnabled && isProsthetic && !linkedLabOrder && !labData.laboratory_id && (
                        <div
                            data-testid="quick-treatment-lab-required-hint"
                            className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 bg-amber-50 p-3 text-xs font-semibold text-amber-800 dark:border-amber-900/50 dark:bg-amber-950/40 dark:text-amber-200"
                        >
                            <div className="flex items-center gap-2">
                                <AlertCircle size={16} className="shrink-0 text-amber-600 dark:text-amber-400" />
                                <span>
                                    {t('quick_treatment_sheet.lab_choice_required', 'يرجى اختيار معمل أو بدون معمل داخل العيادة')}
                                </span>
                            </div>
                            <div className="flex flex-wrap items-center gap-2">
                                <button
                                    type="button"
                                    data-testid="quick-treatment-choose-in-clinic"
                                    onClick={() => {
                                        setValidationError(null);
                                        setLabData((prev) => ({ ...prev, laboratory_id: 'in_clinic' }));
                                    }}
                                    className="rounded-lg border border-amber-300 bg-amber-600 px-2.5 py-1 text-xs font-bold text-white hover:bg-amber-700 transition-colors"
                                >
                                    {t('quick_treatment_sheet.in_clinic', 'بدون معمل (داخل العيادة)')}
                                </button>
                                <button
                                    type="button"
                                    data-testid="quick-treatment-jump-to-lab"
                                    onClick={() => {
                                        const el = document.getElementById('quick-treatment-lab-select');
                                        if (el) {
                                            el.scrollIntoView?.({ behavior: 'smooth', block: 'center' });
                                            el.focus();
                                        }
                                    }}
                                    className="rounded-lg border border-amber-300 bg-white px-2.5 py-1 text-xs font-bold text-amber-800 hover:bg-amber-100 dark:border-amber-800 dark:bg-slate-900 dark:text-amber-200"
                                >
                                    {t('quick_treatment_sheet.go_to_lab_select', 'اختر المعمل الآن')}
                                </button>
                            </div>
                        </div>
                    )}

                    {validationError && (
                        <div
                            role="alert"
                            data-testid="quick-treatment-validation-error"
                            className="flex items-center gap-2 rounded-xl border border-red-200 bg-red-50 p-3 text-xs font-semibold text-red-700 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300"
                        >
                            <AlertCircle size={16} className="shrink-0 text-red-600 dark:text-red-400" />
                            <span>{validationError}</span>
                        </div>
                    )}

                    {/* Action buttons: Cancel, Save */}
                    <div className="flex flex-wrap items-center justify-end gap-2 border-t border-slate-200 pt-3 dark:border-slate-800">
                        <button
                            type="button"
                            data-testid="quick-treatment-cancel-button"
                            onClick={() => onClose?.()}
                            className="min-h-11 rounded-xl border border-slate-200 bg-white px-4 py-2 text-xs font-bold text-slate-600 hover:bg-slate-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300"
                        >
                            {t('quick_treatment_sheet.cancel_button', 'إلغاء')}
                        </button>
                        <button
                            type="submit"
                            data-testid="quick-treatment-save-button"
                            disabled={isSaving || (isNativeWritesEnabled && isProsthetic && !linkedLabOrder && !labData.laboratory_id)}
                            className="inline-flex min-h-11 items-center gap-1.5 rounded-xl bg-blue-600 px-5 py-2 text-xs font-bold text-white shadow-xs hover:bg-blue-700 disabled:opacity-60"
                        >
                            <Check className="h-4 w-4" aria-hidden="true" />
                            <span>
                                {isSaving
                                    ? t('quick_treatment_sheet.saving_button', 'جاري الحفظ...')
                                    : (isMultiTooth
                                        ? t('quick_treatment_sheet.save_all_button', 'حفظ للكل ({{count}})', { count: effectiveTeeth.length })
                                        : t('quick_treatment_sheet.save_button', 'حفظ'))}
                            </span>
                        </button>
                    </div>
                </form>
            </DentixBottomSheet>

            {/* Smart Inventory Modal */}
            {isSmartConsumptionOpen && (
                <EnhancedMaterialConsumption
                    isOpen={isSmartConsumptionOpen}
                    onClose={() => setIsSmartConsumptionOpen(false)}
                    procedure={matchedProcedure}
                    patientAge={null}
                    patientId={treatment?.patient_id || patient?.id}
                    availableMaterials={availableMaterials}
                    isLoading={isMaterialsLoading}
                    initialMaterials={consumedMaterials}
                    mode={smartConsumptionMode}
                    onSave={(newMaterials) => {
                        const mapped = newMaterials.map((m) => ({
                            material_id: m.material_id || m.id,
                            quantity: m.quantity,
                            unit: m.unit,
                            name: m.name || m.material_name,
                            is_manual_override: true,
                        }));
                        handleUserMaterialsChange((prev) => {
                            const existingIds = new Set(mapped.map((m) => m.material_id.toString()));
                            const filteredPrev = prev.filter((p) => !existingIds.has((p.material_id || p.id).toString()));
                            return [...filteredPrev, ...mapped];
                        });
                        setIsSmartConsumptionOpen(false);
                    }}
                />
            )}

            {/* Conflict / TrackSession Modal */}
            {isTrackSessionOpen && (
                <TrackSessionModal
                    isOpen={isTrackSessionOpen}
                    onClose={() => {
                        setIsTrackSessionOpen(false);
                        setTrackSessionStockItem(null);
                    }}
                    mode={trackSessionMode}
                    material={trackSessionMaterial}
                    stockItem={trackSessionStockItem}
                    onSuccess={() => {
                        if (trackSessionMode === 'OPEN') {
                            setTimeout(() => handleSave(), 100);
                        }
                    }}
                />
            )}

            {/* Phase 1B Medical Alert Confirmation Modal */}
            <MedicalAlertConfirmModal
                isOpen={isAlertConfirmOpen}
                alerts={unconfirmedConfirmAlerts}
                isSubmitting={isConfirmingAlert}
                onCancel={() => setIsAlertConfirmOpen(false)}
                onConfirm={async (alertsToConfirm) => {
                    if (!patient?.id) {
                        setIsAlertConfirmOpen(false);
                        return;
                    }
                    if (isConfirmingAlertRef.current) return;
                    isConfirmingAlertRef.current = true;
                    setIsConfirmingAlert(true);
                    try {
                        for (const alertItem of alertsToConfirm) {
                            await confirmMedicalAlert({
                                patient_id: Number(patient.id),
                                alert_key: alertItem.alert_key,
                                procedure_ref: alertItem.procedure_ref,
                            });
                        }
                        setConfirmedAlertRefs((prev) => {
                            const next = new Set(prev);
                            for (const alertItem of alertsToConfirm) {
                                next.add(`${alertItem.alert_key}|${alertItem.procedure_ref}`);
                            }
                            return next;
                        });
                        setIsAlertConfirmOpen(false);
                        await handleSave({ __medicalAlertConfirmed: true }, pendingSaveSkipStockRef.current);
                    } catch {
                        toast.error(t('medical_alerts.confirm_error', 'تعذّر تسجيل تأكيد التنبيه الطبي. يرجى المحاولة مرة أخرى.'));
                    } finally {
                        isConfirmingAlertRef.current = false;
                        setIsConfirmingAlert(false);
                    }
                }}
            />
        </>
    );
}

QuickTreatmentSheet.propTypes = {
    onOpenCareSessions: PropTypes.func,
    isOpen: PropTypes.bool.isRequired,
    onClose: PropTypes.func.isRequired,
    onSave: PropTypes.func.isRequired,
    onSaveMultiTooth: PropTypes.func,
    initialData: PropTypes.object,
    isEditing: PropTypes.bool,
    isNativeWritesEnabled: PropTypes.bool,
    procedures: PropTypes.arrayOf(PropTypes.object),
    patient: PropTypes.object,
    selectedToothCondition: PropTypes.string,
    setSelectedToothCondition: PropTypes.func,
    selectedTeeth: PropTypes.arrayOf(PropTypes.oneOfType([PropTypes.string, PropTypes.number])),
    selectedSurfacesByTooth: PropTypes.object,
    teethStatus: PropTypes.object,
    onSelectionChange: PropTypes.func,
    onRefetch: PropTypes.func,
};
