/**
 * AI Chat Component - Smart Dent Clinic
 * Floating chat interface for natural language queries with voice support
 * Features: Context Memory, Medical Scribe Mode, Draft-Bound Action Preview (T021)
 */
import { useState, useRef, useEffect, useCallback } from 'react';
import logger from '@/utils/logger';
import {
    Send,
    X,
    Bot,
    Loader2,
    Mic,
    MicOff,
    Calendar,
    Users,
    DollarSign,
    Building2,
    Volume2,
    VolumeX,
    FileEdit,
    RefreshCw,
    Pencil,
    CheckCircle2,
    Ban,
} from 'lucide-react';
import {
    sendAIQuery,
    getActionDraft,
    patchActionDraft,
    confirmActionDraft,
    cancelActionDraft,
} from '@/api';
import { useVoiceInput } from '@/hooks/useVoiceInput';
import { useTextToSpeech } from '@/hooks/useTextToSpeech';
import { formatAIResponse } from '@/utils/aiResponseFormatter';
import { useTranslation } from 'react-i18next';
import { useTenantStore } from '@/store/tenant.store';

const NUMERIC_PARAM_FIELDS = new Set(['age', 'cost', 'paid_amount', 'duration', 'doctor_id', 'price_list_id', 'work_item_id']);
const SERVER_OWNED_DRAFT_PARAM_FIELDS = new Set([
    'patient_id',
    'clinic_timezone',
    'snapshot_digest',
    'snapshot_text',
    'snapshot_source',
    'snapshot_created_at',
    'snapshot_actor_id',
    'snapshot_actor_name',
    'snapshot_category',
]);

function unwrapApiData(response) {
    if (!response) return null;
    if (response.data && typeof response.data === 'object' && 'success' in response.data && 'data' in response.data) {
        return response.data.data;
    }
    return response.data ?? response;
}

function getSafeActionErrorMeta(operation, err) {
    const rawStatus = err?.response?.status;
    const status = typeof rawStatus === 'number' && Number.isFinite(rawStatus) ? rawStatus : null;
    const rawCode = err?.code;
    const code = typeof rawCode === 'string' && rawCode.length > 0 && rawCode.length <= 40 ? rawCode : null;
    return {
        operation,
        status,
        code,
    };
}

function generateIdempotencyKey() {
    if (typeof globalThis !== 'undefined' && globalThis.crypto?.randomUUID) {
        return globalThis.crypto.randomUUID();
    }
    return `act-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
}

function normalizeDraftItem(rawDraft, payload = {}) {
    if (!rawDraft || !rawDraft.action_id) return null;
    return {
        action_id: rawDraft.action_id,
        draft_id: rawDraft.draft_id,
        conversation_id: rawDraft.conversation_id ?? payload.conversation_id ?? null,
        tool_name: rawDraft.tool_name ?? payload.pending_tool ?? '',
        version: Number(rawDraft.version ?? payload.draft_version ?? 1),
        state: rawDraft.state ?? payload.draft_state ?? 'ready',
        patient_id: rawDraft.patient_id ?? payload.patient_id ?? null,
        patient_name: rawDraft.patient_name ?? payload.patient_name ?? rawDraft.parameters?.patient_name ?? null,
        care_session_id: rawDraft.care_session_id ?? payload.care_session_id ?? null,
        clinic_timezone: rawDraft.clinic_timezone ?? payload.clinic_timezone ?? null,
        scheduled_at_local: rawDraft.scheduled_at_local ?? payload.scheduled_at_local ?? null,
        duration_minutes: rawDraft.duration_minutes ?? payload.duration_minutes ?? null,
        doctor_id: rawDraft.doctor_id ?? payload.doctor_id ?? null,
        doctor_name: rawDraft.doctor_name ?? payload.doctor_name ?? null,
        storage_location: rawDraft.storage_location ?? payload.storage_location ?? null,
        storage_location_label: rawDraft.storage_location_label ?? payload.storage_location_label ?? null,
        work_item_id: rawDraft.work_item_id ?? payload.work_item_id ?? null,
        procedure_code: rawDraft.procedure_code ?? payload.procedure_code ?? null,
        tooth_key: rawDraft.tooth_key ?? payload.tooth_key ?? null,
        reviewed_note_content: rawDraft.reviewed_note_content ?? payload.reviewed_note_content ?? null,
        addendum_reason: rawDraft.addendum_reason ?? payload.addendum_reason ?? null,
        amount: rawDraft.amount ?? payload.amount ?? null,
        currency: rawDraft.currency ?? payload.currency ?? null,
        payment_notes: rawDraft.payment_notes ?? payload.payment_notes ?? null,
        current_patient_due: rawDraft.current_patient_due ?? payload.current_patient_due ?? null,
        treatment_procedure: rawDraft.treatment_procedure ?? payload.treatment_procedure ?? null,
        treatment_status: rawDraft.treatment_status ?? payload.treatment_status ?? null,
        treatment_cost: rawDraft.treatment_cost ?? payload.treatment_cost ?? null,
        treatment_diagnosis: rawDraft.treatment_diagnosis ?? payload.treatment_diagnosis ?? null,
        tooth_condition: rawDraft.tooth_condition ?? payload.tooth_condition ?? null,
        clinical_notes: rawDraft.clinical_notes ?? payload.clinical_notes ?? null,
        deferred_payment_amount: rawDraft.deferred_payment_amount ?? payload.deferred_payment_amount ?? null,
        knowledge_text: rawDraft.knowledge_text ?? payload.knowledge_text ?? null,
        knowledge_category: rawDraft.knowledge_category ?? payload.knowledge_category ?? null,
        knowledge_item_id: rawDraft.knowledge_item_id ?? payload.knowledge_item_id ?? null,
        knowledge_source: rawDraft.knowledge_source ?? payload.knowledge_source ?? null,
        knowledge_created_at: rawDraft.knowledge_created_at ?? payload.knowledge_created_at ?? null,
        knowledge_actor_name: rawDraft.knowledge_actor_name ?? payload.knowledge_actor_name ?? null,
        knowledge_actor_id: rawDraft.knowledge_actor_id ?? payload.knowledge_actor_id ?? null,
        parameters: rawDraft.parameters ?? payload.parameters ?? {},
        payload_digest: rawDraft.payload_digest ?? null,
        missing_fields_count: Number(rawDraft.missing_fields_count ?? 0),
        missing_fields: Array.isArray(rawDraft.missing_fields)
            ? rawDraft.missing_fields
            : (Array.isArray(payload.missing_fields) ? payload.missing_fields : []),
        warnings: Array.isArray(rawDraft.warnings)
            ? rawDraft.warnings
            : (Array.isArray(payload.warnings) ? payload.warnings : []),
        duplicate_candidates: Array.isArray(rawDraft.duplicate_candidates)
            ? rawDraft.duplicate_candidates
            : (Array.isArray(payload.duplicate_candidates) ? payload.duplicate_candidates : []),
        expires_at: rawDraft.expires_at ?? payload.expires_at ?? null,
        confirmation_eligible: Boolean(rawDraft.confirmation_eligible ?? payload.confirmation_eligible ?? false),
        confirmation_challenge: rawDraft.confirmation_challenge ?? payload.confirmation_challenge ?? null,
        saved: Boolean(rawDraft.saved ?? false),
        approved: Boolean(rawDraft.approved ?? false),
        executed: Boolean(rawDraft.executed ?? false),
        execution_status: rawDraft.execution_status ?? null,
    };
}

function extractDraftListFromResponse(responseData) {
    const payload = responseData?.data;
    if (!payload || typeof payload !== 'object') return [];
    if (Array.isArray(payload.action_drafts) && payload.action_drafts.length > 0) {
        return payload.action_drafts
            .map((item) => normalizeDraftItem(item, item === payload.action_drafts[0] ? payload : {}))
            .filter(Boolean);
    }
    const single = normalizeDraftItem(payload.action_id && payload.draft_id ? payload : null, payload);
    return single ? [single] : [];
}

function isLocalRegistrationResponse(responseData) {
    const payload = responseData?.data;
    if (!payload || typeof payload !== 'object') return false;
    if (payload.provider_excluded === true) return true;
    if (payload.pending_tool === 'create_patient' || payload.original_tool === 'create_patient') return true;
    if (payload._intent === 'patient_registration' || payload._intent === 'patient_registration_confirm') return true;
    if (Array.isArray(payload.action_drafts) && payload.action_drafts.some((d) => d?.tool_name === 'create_patient')) {
        return true;
    }
    return false;
}

function isDraftExpiredAt(draft, nowMs) {
    if (!draft) return false;
    if (draft.state === 'expired') return true;
    if (!draft.expires_at) return false;
    const parsed = Date.parse(draft.expires_at);
    return Number.isFinite(parsed) && parsed <= nowMs;
}

function getEditableDraftFields(parameters, missingFields = []) {
    const editable = {};
    if (parameters && typeof parameters === 'object') {
        for (const [key, value] of Object.entries(parameters)) {
            if (SERVER_OWNED_DRAFT_PARAM_FIELDS.has(key)) continue;
            editable[key] = value == null ? '' : String(value);
        }
    }
    if (Array.isArray(missingFields)) {
        for (const fieldName of missingFields) {
            if (
                typeof fieldName === 'string'
                && fieldName
                && !SERVER_OWNED_DRAFT_PARAM_FIELDS.has(fieldName)
                && !(fieldName in editable)
            ) {
                editable[fieldName] = '';
            }
        }
    }
    return editable;
}

function parseEditedDraftParameters(editedValues, originalParameters) {
    const nextParams = {};
    for (const [key, rawVal] of Object.entries(editedValues)) {
        const trimmed = typeof rawVal === 'string' ? rawVal.trim() : rawVal;
        if (key === 'amount' || key === 'cost') {
            if (trimmed === '' && originalParameters?.[key] == null) {
                continue;
            }
            nextParams[key] = trimmed;
            continue;
        }
        if (NUMERIC_PARAM_FIELDS.has(key) || typeof originalParameters?.[key] === 'number') {
            if (trimmed === '' && originalParameters?.[key] == null) {
                continue;
            }
            if (trimmed !== '' && !Number.isNaN(Number(trimmed))) {
                nextParams[key] = Number(trimmed);
                continue;
            }
        }
        nextParams[key] = trimmed;
    }
    return nextParams;
}

export default function AIChat() {
    const { t } = useTranslation();
    const { entitlements } = useTenantStore();
    const aiQuota = entitlements?.capacities?.ai;
    const isQuotaExhausted = !!(aiQuota && aiQuota.daily_limit > 0 && aiQuota.remaining_quota === 0);
    const [avatarError, setAvatarError] = useState(false);
    // Initial greeting in current language
    const [messages, setMessages] = useState([
        {
            role: 'assistant',
            content: t('ai_chat.welcome_message'),
            type: 'greeting'
        }
    ]);
    const [isOpen, setIsOpen] = useState(false);
    const [input, setInput] = useState('');
    const [isLoading, setIsLoading] = useState(false);
    const [isActionLoading, setIsActionLoading] = useState(false);
    const [activeDraft, setActiveDraft] = useState(null);
    const [draftList, setDraftList] = useState([]);
    const [isEditingDraft, setIsEditingDraft] = useState(false);
    const [editedParams, setEditedParams] = useState({});
    const [nowMs, setNowMs] = useState(() => Date.now());
    const [autoSendAfterSpeech, setAutoSendAfterSpeech] = useState(false);
    const [lastPatientName, setLastPatientName] = useState(null); // For context memory
    const [scribeMode, setScribeMode] = useState(false); // Medical Scribe Mode
    const messagesEndRef = useRef(null);
    const inputRef = useRef(null);
    const sendSeqRef = useRef(0);
    const isChatPendingRef = useRef(false);
    const actionSeqRef = useRef(0);
    const draftGenRef = useRef(0);
    const activeDraftRef = useRef(null);
    const attemptKeyRef = useRef({ key: null, signature: null });

    useEffect(() => {
        activeDraftRef.current = activeDraft;
    }, [activeDraft]);

    // Refresh local clock periodically while an active ready draft is shown so expiry reflects real time
    useEffect(() => {
        if (!activeDraft || activeDraft.state !== 'ready' || !activeDraft.expires_at) return undefined;
        setNowMs(Date.now());
        const timer = setInterval(() => {
            setNowMs(Date.now());
        }, 15000);
        return () => clearInterval(timer);
    }, [activeDraft]);

    // Custom Hooks
    const {
        isListening,
        toggleListening,
        stopListening,
        startListening,
        speechSupported,
        transcript
    } = useVoiceInput((finalText) => {
        if (finalText.trim()) {
            setAutoSendAfterSpeech(true);
        }
    });
    const {
        ttsEnabled,
        setTtsEnabled,
        speakText
    } = useTextToSpeech(false);

    const handleSend = useCallback(async (overrideInput) => {
        const messageText = typeof overrideInput === 'string' ? overrideInput.trim() : input.trim();
        if (!messageText || isLoading || isChatPendingRef.current || isQuotaExhausted) return;
        if (isListening) {
            stopListening();
        }
        const seq = ++sendSeqRef.current;
        const turnId = seq;
        isChatPendingRef.current = true;
        draftGenRef.current += 1;
        const previousPatient = lastPatientName;
        setInput('');
        setMessages(prev => [...prev, { id: turnId, role: 'user', content: messageText }]);
        setIsLoading(true);
        try {
            const conversationContext = messages
                .filter((m) => !m.providerExcluded)
                .slice(-10)
                .map((m) => ({
                    role: m.role,
                    content: m.content
                }));
            const response = await sendAIQuery(messageText, {
                context: conversationContext,
                last_patient_name: lastPatientName,
                scribe_mode: scribeMode
            });
            if (seq !== sendSeqRef.current) return;
            const responseData = response?.data;
            const incomingDrafts = extractDraftListFromResponse(responseData);
            const incomingDraft = incomingDrafts.length > 0 ? incomingDrafts[0] : null;
            const isExcludedTurn = isLocalRegistrationResponse(responseData);
            const assistantMessage = {
                ...formatAIResponse(responseData),
                ...(isExcludedTurn ? { providerExcluded: true } : {}),
            };
            setMessages(prev => [
                ...prev.map((m) => (isExcludedTurn && m.id === turnId ? { ...m, providerExcluded: true } : m)),
                assistantMessage,
            ]);
            if (ttsEnabled && assistantMessage.content) {
                speakText(assistantMessage.content);
            }
            const responsePatientName = responseData?.data?.patient?.name || responseData?.data?.patient_name || null;
            const responsePatientId = responseData?.data?.patient?.id ?? responseData?.data?.patient_id ?? null;

            if (!isExcludedTurn) {
                if (incomingDraft?.patient_name && incomingDraft.tool_name !== 'create_patient') {
                    setLastPatientName(incomingDraft.patient_name);
                } else if (responsePatientName) {
                    setLastPatientName(responsePatientName);
                }
            }

            if (incomingDraft) {
                draftGenRef.current += 1;
                attemptKeyRef.current = { key: null, signature: null };
                setIsEditingDraft(false);
                setDraftList(incomingDrafts);
                setActiveDraft(incomingDraft);
            } else if (
                responseData?.data?.action_state === 'cancelled'
                || responseData?.data?.action_state === 'no_active_draft'
            ) {
                draftGenRef.current += 1;
                attemptKeyRef.current = { key: null, signature: null };
                setIsEditingDraft(false);
                setDraftList([]);
                setActiveDraft(prev => (
                    prev
                        ? {
                            ...prev,
                            state: 'cancelled',
                            confirmation_eligible: false,
                            confirmation_challenge: null,
                        }
                        : null
                ));
            } else if (
                activeDraftRef.current
                && (
                    (responsePatientId != null && activeDraftRef.current.patient_id != null && Number(responsePatientId) !== Number(activeDraftRef.current.patient_id))
                    || (responsePatientName && activeDraftRef.current.patient_name && responsePatientName !== activeDraftRef.current.patient_name)
                    || (responsePatientName && previousPatient && responsePatientName !== previousPatient)
                )
            ) {
                // Context switched to a different patient: invalidate prior client preview state
                draftGenRef.current += 1;
                attemptKeyRef.current = { key: null, signature: null };
                setIsEditingDraft(false);
                setDraftList([]);
                setActiveDraft(null);
            }
        } catch (err) {
            if (seq !== sendSeqRef.current) return;
            logger.error('AI query error', getSafeActionErrorMeta('chat_send', err));
            const detail = err.response?.data?.detail;
            const isCommercialDenied = err.response?.status === 403 || err.response?.status === 429;
            setMessages(prev => [...prev, {
                role: 'assistant',
                content: typeof detail === 'string' ? detail : t('ai_chat.chat.connection_error'),
                type: 'error'
            }]);
            if (isCommercialDenied) {
                useTenantStore.getState().fetchTenant();
            }
        } finally {
            useTenantStore.getState().fetchTenant();
            if (seq === sendSeqRef.current) {
                isChatPendingRef.current = false;
                setIsLoading(false);
            }
        }
    }, [input, isLoading, isListening, isQuotaExhausted, lastPatientName, messages, scribeMode, speakText, stopListening, t, ttsEnabled]);

    const handleActionError = useCallback((err, targetDraft) => {
        const status = err?.response?.status;
        const detail = err?.response?.data?.detail;
        const serverData = err?.response?.data?.data;
        const detailStr = typeof detail === 'string' ? detail : '';
        const lower = detailStr.toLowerCase();

        if (status === 403 || status === 429) {
            useTenantStore.getState().fetchTenant();
        }

        if (serverData && typeof serverData === 'object' && serverData.state) {
            setActiveDraft(prev => (
                prev && prev.action_id === targetDraft.action_id
                    ? {
                        ...prev,
                        state: serverData.state,
                        confirmation_eligible: false,
                        confirmation_challenge: null,
                    }
                    : prev
            ));
        } else if (status === 403) {
            setActiveDraft(prev => (
                prev && prev.action_id === targetDraft.action_id
                    ? { ...prev, state: 'revoked', confirmation_eligible: false, confirmation_challenge: null }
                    : prev
            ));
        } else if (status === 404 || status === 409) {
            let nextState = targetDraft.state;
            if (lower.includes('expired')) nextState = 'expired';
            else if (lower.includes('cancelled')) nextState = 'cancelled';
            else if (lower.includes('superseded') || lower.includes('stale')) nextState = 'superseded';
            else if (status === 404) nextState = 'cancelled';
            setActiveDraft(prev => (
                prev && prev.action_id === targetDraft.action_id
                    ? { ...prev, state: nextState, confirmation_eligible: false, confirmation_challenge: null }
                    : prev
            ));
        }

        setMessages(prev => [...prev, {
            role: 'assistant',
            content: detailStr || t('ai_chat.chat.connection_error'),
            type: status === 403 ? 'error' : 'warning'
        }]);
    }, [t]);

    const handleReviewDraft = useCallback(async () => {
        const current = activeDraftRef.current;
        if (!current || isActionLoading || isLoading || isChatPendingRef.current) return;
        const gen = draftGenRef.current;
        const actionSeq = ++actionSeqRef.current;
        setIsActionLoading(true);
        setNowMs(Date.now());
        try {
            const res = await getActionDraft(current.action_id);
            if (gen !== draftGenRef.current || isChatPendingRef.current) return;
            const preview = unwrapApiData(res);
            if (preview && preview.action_id) {
                setActiveDraft(prev => (prev && prev.action_id === current.action_id ? { ...prev, ...preview } : preview));
                setDraftList(prevList => prevList.map(d => (d.action_id === preview.action_id ? { ...d, ...preview } : d)));
            }
        } catch (err) {
            if (gen !== draftGenRef.current || isChatPendingRef.current) return;
            logger.error('Action draft error', getSafeActionErrorMeta('review', err));
            handleActionError(err, current);
        } finally {
            useTenantStore.getState().fetchTenant();
            if (actionSeq === actionSeqRef.current) {
                setIsActionLoading(false);
            }
        }
    }, [handleActionError, isActionLoading, isLoading]);

    const handleStartEditDraft = useCallback(() => {
        const current = activeDraftRef.current;
        if (!current || isActionLoading || isLoading || isChatPendingRef.current) return;
        setEditedParams(getEditableDraftFields(current.parameters, current.missing_fields));
        setIsEditingDraft(true);
    }, [isActionLoading, isLoading]);

    const handleSaveEditDraft = useCallback(async () => {
        const current = activeDraftRef.current;
        if (!current || isActionLoading || isLoading || isChatPendingRef.current) return;
        const gen = draftGenRef.current;
        const actionSeq = ++actionSeqRef.current;
        setIsActionLoading(true);
        try {
            const nextParams = parseEditedDraftParameters(editedParams, current.parameters);
            const res = await patchActionDraft(current.action_id, {
                version: current.version,
                parameters: nextParams,
            });
            if (gen !== draftGenRef.current || isChatPendingRef.current) return;
            const updated = unwrapApiData(res);
            if (updated && updated.action_id) {
                attemptKeyRef.current = { key: null, signature: null };
                setActiveDraft(prev => (prev && prev.action_id === current.action_id ? { ...prev, ...updated } : updated));
                setDraftList(prevList => prevList.map(d => (d.action_id === updated.action_id ? { ...d, ...updated } : d)));
                setIsEditingDraft(false);
            }
        } catch (err) {
            if (gen !== draftGenRef.current || isChatPendingRef.current) return;
            logger.error('Action draft error', getSafeActionErrorMeta('patch', err));
            handleActionError(err, current);
        } finally {
            useTenantStore.getState().fetchTenant();
            if (actionSeq === actionSeqRef.current) {
                setIsActionLoading(false);
            }
        }
    }, [editedParams, handleActionError, isActionLoading, isLoading]);

    const handleConfirmDraft = useCallback(async () => {
        const current = activeDraftRef.current;
        const currentNow = Date.now();
        setNowMs(currentNow);
        if (
            !current
            || isActionLoading
            || isLoading
            || isChatPendingRef.current
            || current.state !== 'ready'
            || !current.confirmation_eligible
            || !current.confirmation_challenge
            || isDraftExpiredAt(current, currentNow)
        ) {
            return;
        }
        const gen = draftGenRef.current;
        const actionSeq = ++actionSeqRef.current;
        const sig = `${current.action_id}:${current.version}:${current.confirmation_challenge}`;
        const idemKey = attemptKeyRef.current.signature === sig && attemptKeyRef.current.key
            ? attemptKeyRef.current.key
            : generateIdempotencyKey();
        attemptKeyRef.current = { key: idemKey, signature: sig };

        setIsActionLoading(true);
        try {
            const res = await confirmActionDraft(current.action_id, {
                version: current.version,
                challenge: current.confirmation_challenge,
                idempotency_key: idemKey,
            });
            if (gen !== draftGenRef.current || isChatPendingRef.current) return;
            const result = unwrapApiData(res);
            const isActuallySaved = Boolean(result?.saved === true && result?.executed === true);
            const nextConfirmPatch = (prev) => ({
                ...prev,
                state: result?.state || prev.state,
                saved: isActuallySaved,
                executed: Boolean(result?.executed),
                execution_status: result?.execution_status || 'execution_deferred',
                current_patient_due: prev.tool_name === 'create_payment' ? null : prev.current_patient_due,
            });
            setActiveDraft(prev => (
                prev && prev.action_id === current.action_id
                    ? nextConfirmPatch(prev)
                    : prev
            ));
            setDraftList(prevList => prevList.map(d => (
                d.action_id === current.action_id ? nextConfirmPatch(d) : d
            )));
            setMessages(prev => [...prev, {
                role: 'assistant',
                content: result?.message || t('ai_chat.action_draft.states.execution_deferred', { defaultValue: 'Validated (executor pending)' }),
                type: isActuallySaved ? 'success' : 'warning',
                ...(current.tool_name === 'create_patient' ? { providerExcluded: true } : {}),
            }]);
        } catch (err) {
            if (gen !== draftGenRef.current || isChatPendingRef.current) return;
            logger.error('Action draft error', getSafeActionErrorMeta('confirm', err));
            handleActionError(err, current);
        } finally {
            useTenantStore.getState().fetchTenant();
            if (actionSeq === actionSeqRef.current) {
                setIsActionLoading(false);
            }
        }
    }, [handleActionError, isActionLoading, isLoading, t]);

    const handleCancelDraft = useCallback(async () => {
        const current = activeDraftRef.current;
        if (!current || isActionLoading || isLoading || isChatPendingRef.current) return;
        const gen = draftGenRef.current;
        const actionSeq = ++actionSeqRef.current;
        const cancelKey = generateIdempotencyKey();
        setIsActionLoading(true);
        try {
            const res = await cancelActionDraft(current.action_id, {
                version: current.version,
                idempotency_key: cancelKey,
            });
            if (gen !== draftGenRef.current || isChatPendingRef.current) return;
            const result = unwrapApiData(res);
            attemptKeyRef.current = { key: null, signature: null };
            setIsEditingDraft(false);
            setActiveDraft(prev => (
                prev && prev.action_id === current.action_id
                    ? {
                        ...prev,
                        state: result?.state || 'cancelled',
                        confirmation_eligible: false,
                        confirmation_challenge: null,
                    }
                    : prev
            ));
            setDraftList(prevList => prevList.map(d => (
                d.action_id === current.action_id
                    ? {
                        ...d,
                        state: result?.state || 'cancelled',
                        confirmation_eligible: false,
                        confirmation_challenge: null,
                    }
                    : d
            )));
            setMessages(prev => [...prev, {
                role: 'assistant',
                content: result?.message || t('ai_chat.action_draft.states.cancelled', { defaultValue: 'Cancelled' }),
                type: 'info',
                ...(current.tool_name === 'create_patient' ? { providerExcluded: true } : {}),
            }]);
        } catch (err) {
            if (gen !== draftGenRef.current || isChatPendingRef.current) return;
            logger.error('Action draft error', getSafeActionErrorMeta('cancel', err));
            handleActionError(err, current);
        } finally {
            useTenantStore.getState().fetchTenant();
            if (actionSeq === actionSeqRef.current) {
                setIsActionLoading(false);
            }
        }
    }, [handleActionError, isActionLoading, isLoading, t]);

    // Sync transcript to input
    useEffect(() => {
        if (isListening) {
            setInput(transcript);
        }
    }, [transcript, isListening]);
    // Auto-scroll to bottom
    useEffect(() => {
        messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
    }, [messages, activeDraft]);
    // Focus input when opened
    useEffect(() => {
        if (isOpen) {
            inputRef.current?.focus();
        }
    }, [isOpen]);
    // Auto-send after speech recognition ends
    useEffect(() => {
        if (autoSendAfterSpeech && input.trim() && !isListening) {
            setAutoSendAfterSpeech(false);
            handleSend();
        }
    }, [autoSendAfterSpeech, handleSend, isListening, input]);
    // Sync Scribe Mode with Microphone
    useEffect(() => {
        if (scribeMode) {
            if (!isListening) startListening();
        } else {
            if (isListening) stopListening();
        }
    }, [isListening, scribeMode, startListening, stopListening]);
    // Quick action handler - transmits the exact query to backend
    const handleQuickAction = (displayLabel, queryText) => {
        setInput(queryText);
        setTimeout(() => {
            if (inputRef.current) {
                handleSend(queryText);
            }
        }, 100);
    };
    const handleKeyPress = (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            handleSend();
        }
    };
    const getMessageStyle = (type) => {
        switch (type) {
            case 'error': return 'bg-red-50 dark:bg-red-900/20 border-red-200 dark:border-red-800';
            case 'warning': return 'bg-amber-50 dark:bg-amber-900/20 border-amber-200 dark:border-amber-800';
            case 'success': return 'bg-emerald-50 dark:bg-emerald-900/20 border-emerald-200 dark:border-emerald-800';
            default: return 'bg-white dark:bg-slate-800 border-slate-200 dark:border-slate-700';
        }
    };

    const isDraftBusy = isActionLoading || isLoading;
    const isDraftExpired = isDraftExpiredAt(activeDraft, nowMs);
    const effectiveDraftState = activeDraft
        ? (activeDraft.state === 'ready' && isDraftExpired ? 'expired' : activeDraft.state)
        : null;
    const canConfirmDraft = Boolean(
        activeDraft
        && effectiveDraftState === 'ready'
        && activeDraft.confirmation_eligible
        && activeDraft.confirmation_challenge
        && !isDraftExpired
        && !isDraftBusy
    );
    const canEditOrCancelDraft = Boolean(
        activeDraft
        && ['ready', 'collecting'].includes(effectiveDraftState)
        && !isDraftExpired
        && !isDraftBusy
    );
    const paramEntries = activeDraft && activeDraft.parameters && typeof activeDraft.parameters === 'object'
        ? Object.entries(activeDraft.parameters).filter(([key]) => !key.startsWith('snapshot_'))
        : [];

    return (
        <>
            {/* Floating Button */}
            <button
                aria-label={t('ai_chat.toggle_assistant', { defaultValue: 'فتح أو إغلاق المساعد / Toggle assistant' })}
                onClick={() => setIsOpen(!isOpen)}
                className={`fixed bottom-[max(1.5rem,env(safe-area-inset-bottom))] z-50 p-0 rounded-full shadow-2xl transition-all duration-300 end-6 ${isOpen
                    ? 'bg-slate-700 hover:bg-slate-800 rotate-90 w-14 h-14 flex items-center justify-center'
                    : 'bg-transparent animate-bounce-slow hover:scale-110'
                    }`}
            >
                {isOpen ? (
                    <X size={24} className="text-white" />
                ) : avatarError ? (
                    <Bot size={32} className="text-primary drop-shadow-lg" />
                ) : (
                    <img
                        src={'/dental-ai-avatar.webp'}
                        alt="AI Assistant"
                        loading="lazy"
                        onError={() => setAvatarError(true)}
                        className="w-16 h-16 md:w-24 md:h-24 drop-shadow-2xl filter hover:brightness-110 transition-all transform hover:scale-105"
                    />
                )}
            </button>
            {/* Chat Window */}
            {isOpen && (
                <div className="fixed bottom-[max(6rem,env(safe-area-inset-bottom))] z-50 w-96 max-w-[calc(100vw-3rem)] h-[500px] max-h-[70vh] bg-white dark:bg-slate-900 rounded-2xl shadow-2xl border border-slate-200 dark:border-slate-700 flex flex-col overflow-hidden animate-in slide-in-from-bottom-4 duration-300 end-6">
                    {/* Header */}
                    <div className="bg-gradient-to-r from-cyan-600 to-indigo-600 p-4 flex items-center gap-3">
                        <div className="bg-white/10 rounded-full border border-white/20 w-12 h-12 flex items-center justify-center overflow-hidden shrink-0">
                            {avatarError ? (
                                <Bot size={24} className="text-white" />
                            ) : (
                                <img src={'/dental-ai-avatar.webp'} alt="AI" loading="lazy" onError={() => setAvatarError(true)} className="w-full h-full object-cover" />
                            )}
                        </div>
                        <div className="flex-1">
                            <h3 className="text-white font-bold">{t('ai_chat.title')}</h3>
                            {aiQuota && aiQuota.daily_limit > 0 && aiQuota.remaining_quota != null ? (
                                <p className="text-cyan-200 text-xs">
                                    {t('ai_chat.quota_status', {
                                        remaining: aiQuota.remaining_quota ?? 0,
                                        total: aiQuota.daily_limit,
                                        defaultValue: `المتبقي اليوم: ${aiQuota.remaining_quota ?? 0} من ${aiQuota.daily_limit}`
                                    })}
                                </p>
                            ) : (
                                <p className="text-cyan-200 text-xs">{aiQuota && aiQuota.remaining_quota == null ? t('ai_chat.quota_unavailable', { defaultValue: 'Quota unavailable / الحصة غير متاحة' }) : t('ai_chat.subtitle')}</p>
                            )}
                        </div>
                        {isListening && (
                            <div className="flex items-center gap-1 bg-red-500 text-white px-2 py-1 rounded-full text-xs animate-pulse">
                                <Mic size={12} />
                                <span>{t('ai_chat.listening')}</span>
                            </div>
                        )}
                        {/* TTS Toggle */}
                        <button
                            type="button"
                            onClick={() => setTtsEnabled(!ttsEnabled)}
                            className={`p-2 rounded-lg transition-all ${ttsEnabled ? 'bg-green-500 text-white' : 'bg-white/20 text-white/70 hover:bg-white/30'}`}
                            title={ttsEnabled ? t('ai_chat.toggle_sound_off') : t('ai_chat.toggle_sound_on')}
                        >
                            {ttsEnabled ? <Volume2 size={16} /> : <VolumeX size={16} />}
                        </button>
                    </div>
                    {/* Quota Exhausted Warning (inference disabled; local draft review/confirm/edit/cancel remain available below) */}
                    {isQuotaExhausted && (
                        <div className="bg-amber-500/10 border-b border-amber-500/20 px-3 py-1.5 text-center text-xs text-amber-600 dark:text-amber-400 font-medium">
                            {t('ai_chat.quota_exhausted', {
                                timezone: aiQuota.timezone || 'Africa/Cairo',
                                defaultValue: `تم استهلاك الحصة اليومية بالكامل. تتجدد الحصة تلقائياً عند منتصف الليل (${aiQuota.timezone || 'Africa/Cairo'})`
                            })}
                        </div>
                    )}
                    {/* Quick Actions */}
                    <div className="px-3 py-2 border-b border-slate-200 dark:border-slate-700 flex gap-2 overflow-x-auto">
                        <button
                            type="button"
                            onClick={() => handleQuickAction(t('ai_chat.quick_actions.appointments'), t('ai_chat.quick_queries.appointments'))}
                            className="flex items-center gap-1 px-3 py-1.5 bg-cyan-100 dark:bg-cyan-900/30 text-cyan-700 dark:text-cyan-300 rounded-full text-xs whitespace-nowrap hover:bg-cyan-200 dark:hover:bg-cyan-900/50 transition-all"
                        >
                            <Calendar size={12} />
                            <span>{t('ai_chat.quick_actions.appointments')}</span>
                        </button>
                        <button
                            type="button"
                            onClick={() => handleQuickAction(t('ai_chat.quick_actions.debtors'), t('ai_chat.quick_queries.debtors'))}
                            className="flex items-center gap-1 px-3 py-1.5 bg-amber-100 dark:bg-amber-900/30 text-amber-700 dark:text-amber-300 rounded-full text-xs whitespace-nowrap hover:bg-amber-200 dark:hover:bg-amber-900/50 transition-all"
                        >
                            <DollarSign size={12} />
                            <span>{t('ai_chat.quick_actions.debtors')}</span>
                        </button>
                        <button
                            type="button"
                            onClick={() => handleQuickAction(t('ai_chat.quick_actions.staff'), t('ai_chat.quick_queries.staff'))}
                            className="flex items-center gap-1 px-3 py-1.5 bg-blue-100 dark:bg-blue-900/30 text-blue-700 dark:text-blue-300 rounded-full text-xs whitespace-nowrap hover:bg-blue-200 dark:hover:bg-blue-900/50 transition-all"
                        >
                            <Users size={12} />
                            <span>{t('ai_chat.quick_actions.staff')}</span>
                        </button>
                        <button
                            type="button"
                            onClick={() => handleQuickAction(t('ai_chat.quick_actions.clinic'), t('ai_chat.quick_queries.clinic'))}
                            className="flex items-center gap-1 px-3 py-1.5 bg-emerald-100 dark:bg-emerald-900/30 text-emerald-700 dark:text-emerald-300 rounded-full text-xs whitespace-nowrap hover:bg-emerald-200 dark:hover:bg-emerald-900/50 transition-all"
                        >
                            <Building2 size={12} />
                            <span>{t('ai_chat.quick_actions.clinic')}</span>
                        </button>
                        {/* Medical Scribe Mode Toggle */}
                        <button
                            type="button"
                            onClick={() => setScribeMode(!scribeMode)}
                            className={`flex items-center gap-1 px-3 py-1.5 rounded-full text-xs whitespace-nowrap transition-all ${scribeMode
                                ? 'bg-rose-500 text-white animate-pulse'
                                : 'bg-rose-100 dark:bg-rose-900/30 text-rose-700 dark:text-rose-300 hover:bg-rose-200 dark:hover:bg-rose-900/50'
                                }`}
                            title={t('ai_chat.scribe_mode.tooltip')}
                        >
                            <FileEdit size={12} />
                            <span>{scribeMode ? t('ai_chat.scribe_mode.button_active') : t('ai_chat.scribe_mode.button_inactive')}</span>
                        </button>
                    </div>
                    {/* Scribe Mode Banner */}
                    {scribeMode && (
                        <div className="px-3 py-2 bg-gradient-to-r from-rose-500 to-pink-500 text-white text-xs flex items-center justify-between">
                            <span>{t('ai_chat.scribe_mode.banner')}</span>
                            <button
                                type="button"
                                onClick={() => setScribeMode(false)}
                                className="px-2 py-0.5 bg-white/20 rounded hover:bg-white/30"
                            >
                                {t('ai_chat.scribe_mode.stop')}
                            </button>
                        </div>
                    )}
                    {/* Messages */}
                    <div className="flex-1 overflow-y-auto p-4 space-y-4">
                        {messages.map((msg, idx) => (
                            <div key={idx} className={`flex ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}>
                                <div className={`max-w-[85%] ${msg.role === 'user'
                                    ? 'bg-gradient-to-r from-cyan-600 to-indigo-600 text-white rounded-2xl rounded-br-sm'
                                    : `${getMessageStyle(msg.type)} border rounded-2xl rounded-bl-sm`
                                    } p-3 shadow-sm`}>
                                    {msg.role === 'assistant' && (
                                        <div className="flex items-center gap-2 mb-2 text-cyan-600 dark:text-cyan-400">
                                            <Bot size={16} />
                                            <span className="text-xs font-bold">{t('ai_chat.chat.assistant_label')}</span>
                                        </div>
                                    )}
                                    <div className={`text-sm whitespace-pre-wrap ${msg.role === 'user' ? '' : 'text-slate-700 dark:text-slate-300'}`}>
                                        {msg.content.split('**').map((part, i) =>
                                            i % 2 === 1 ? <strong key={i}>{part}</strong> : part
                                        )}
                                    </div>
                                    {/* Smart Suggestions */}
                                    {msg.suggestions && msg.suggestions.length > 0 && (
                                        <div className="mt-3 pt-2 border-t border-slate-200 dark:border-slate-600 flex flex-wrap gap-2">
                                            {msg.suggestions.map((suggestion, si) => (
                                                <button
                                                    type="button"
                                                    key={si}
                                                    onClick={() => handleQuickAction(suggestion, suggestion)}
                                                    className="text-xs px-2 py-1 bg-cyan-100 dark:bg-cyan-900/30 text-cyan-700 dark:text-cyan-300 rounded-full hover:bg-cyan-200 dark:hover:bg-cyan-900/50 transition-all"
                                                >
                                                    💡 {suggestion}
                                                </button>
                                            ))}
                                        </div>
                                    )}
                                </div>
                            </div>
                        ))}
                        {/* Scoped Action Draft Preview Card (T021) */}
                        {activeDraft && (
                            <div
                                data-testid="action-draft-preview"
                                dir="auto"
                                className="border border-amber-300 dark:border-amber-700 bg-amber-50/80 dark:bg-amber-950/30 rounded-xl p-3 text-xs space-y-2 text-start"
                            >
                                <div className="flex items-center justify-between gap-2">
                                    <span className="font-bold text-slate-800 dark:text-slate-100">
                                        {t('ai_chat.action_draft.title', { defaultValue: 'معاينة الإجراء / Action preview' })}: {activeDraft.tool_name}
                                    </span>
                                    <span className="px-2 py-0.5 rounded-full bg-slate-200 dark:bg-slate-700 text-slate-700 dark:text-slate-200 font-medium">
                                        {t(`ai_chat.action_draft.states.${effectiveDraftState}`, { defaultValue: effectiveDraftState })}
                                        {' · '}
                                        {t('ai_chat.action_draft.version', { defaultValue: 'v' })}{activeDraft.version}
                                    </span>
                                </div>
                                {draftList.length > 1 && (
                                    <div data-testid="action-draft-companion-tabs" className="flex flex-wrap gap-1.5">
                                        {draftList.map((dItem, idx) => (
                                            <button
                                                key={dItem.action_id}
                                                type="button"
                                                disabled={isDraftBusy}
                                                onClick={() => {
                                                    attemptKeyRef.current = { key: null, signature: null };
                                                    setIsEditingDraft(false);
                                                    setActiveDraft(dItem);
                                                }}
                                                className={`px-2 py-0.5 rounded-md border text-[11px] font-medium transition-colors ${
                                                    dItem.action_id === activeDraft.action_id
                                                        ? 'bg-cyan-600 text-white border-cyan-600'
                                                        : 'bg-white/80 dark:bg-slate-800 text-slate-700 dark:text-slate-200 border-slate-300 dark:border-slate-600'
                                                }`}
                                            >
                                                {idx + 1}. {dItem.tool_name}
                                            </button>
                                        ))}
                                    </div>
                                )}
                                {(activeDraft.patient_name || activeDraft.patient_id != null) && (
                                    <div className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.patient', { defaultValue: 'Patient' })}:</span>{' '}
                                        <span>{activeDraft.patient_name || `#${activeDraft.patient_id}`}</span>
                                    </div>
                                )}
                                {activeDraft.care_session_id != null && (
                                    <div className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.target_session', { defaultValue: 'Care session' })}:</span>{' '}
                                        <span>#{activeDraft.care_session_id}</span>
                                    </div>
                                )}
                                {activeDraft.scheduled_at_local && (
                                    <div data-testid="action-draft-schedule" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.scheduled_at', { defaultValue: 'الموعد / Schedule' })}:</span>{' '}
                                        <span>{activeDraft.scheduled_at_local}</span>
                                        {activeDraft.clinic_timezone ? ` (${activeDraft.clinic_timezone})` : ''}
                                        {activeDraft.duration_minutes != null ? ` · ${activeDraft.duration_minutes}m` : ''}
                                    </div>
                                )}
                                {!activeDraft.scheduled_at_local && activeDraft.clinic_timezone && (
                                    <div data-testid="action-draft-timezone" className="text-slate-600 dark:text-slate-400">
                                        <span className="font-medium">{t('ai_chat.action_draft.timezone', { defaultValue: 'المنطقة الزمنية / Timezone' })}:</span>{' '}
                                        <span>{activeDraft.clinic_timezone}</span>
                                    </div>
                                )}
                                {(activeDraft.doctor_name || activeDraft.doctor_id != null) && (
                                    <div data-testid="action-draft-doctor" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.doctor', { defaultValue: 'الطبيب / Doctor' })}:</span>{' '}
                                        <span>{activeDraft.doctor_name || `#${activeDraft.doctor_id}`}</span>
                                    </div>
                                )}
                                {(activeDraft.storage_location_label || activeDraft.storage_location) && (
                                    <div data-testid="action-draft-storage-location" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.storage_location', { defaultValue: 'موقع الحفظ / Storage location' })}:</span>{' '}
                                        <span>{activeDraft.storage_location_label || activeDraft.storage_location}</span>
                                        {activeDraft.storage_location_label && activeDraft.storage_location ? ` (${activeDraft.storage_location})` : ''}
                                    </div>
                                )}
                                {(activeDraft.procedure_code || activeDraft.work_item_id != null) && (
                                    <div data-testid="action-draft-procedure" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.procedure', { defaultValue: 'الإجراء / Procedure' })}:</span>{' '}
                                        <span>{activeDraft.procedure_code ? `${activeDraft.procedure_code}${activeDraft.work_item_id != null ? ` (#${activeDraft.work_item_id})` : ''}` : `#${activeDraft.work_item_id}`}</span>
                                    </div>
                                )}
                                {activeDraft.tooth_key && (
                                    <div data-testid="action-draft-tooth" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.tooth', { defaultValue: 'السن / Tooth' })}:</span>{' '}
                                        <span>{activeDraft.tooth_key}</span>
                                    </div>
                                )}
                                {activeDraft.addendum_reason && (
                                    <div data-testid="action-draft-addendum-reason" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.addendum_reason', { defaultValue: 'سبب الملحق / Reason' })}:</span>{' '}
                                        <span>{activeDraft.addendum_reason}</span>
                                    </div>
                                )}
                                {activeDraft.reviewed_note_content && (
                                    <div data-testid="action-draft-note-content" className="text-slate-800 dark:text-slate-200 bg-white/70 dark:bg-slate-800/70 rounded px-2 py-1 whitespace-pre-wrap">
                                        <span className="font-medium">{t('ai_chat.action_draft.note_content', { defaultValue: 'النص المراجع / Reviewed note' })}:</span>{' '}
                                        <span>{activeDraft.reviewed_note_content}</span>
                                    </div>
                                )}
                                {(activeDraft.tool_name === 'create_payment' && (activeDraft.amount != null || activeDraft.currency)) && (
                                    <div data-testid="action-draft-payment-amount" className="text-slate-800 dark:text-slate-200 font-medium">
                                        <span>{t('ai_chat.action_draft.payment_amount', { defaultValue: 'المبلغ / Amount' })}:</span>{' '}
                                        <span>{activeDraft.amount ?? '—'} {activeDraft.currency || 'EGP'}</span>
                                    </div>
                                )}
                                {activeDraft.current_patient_due != null && (
                                    <div data-testid="action-draft-payment-due" className="text-slate-700 dark:text-slate-300">
                                        <span>{t('ai_chat.action_draft.current_patient_due', { defaultValue: 'الرصيد المستحق الحالي / Current due' })}:</span>{' '}
                                        <span>{activeDraft.current_patient_due} {activeDraft.currency || 'EGP'}</span>
                                    </div>
                                )}
                                {activeDraft.payment_notes && (
                                    <div data-testid="action-draft-payment-notes" className="text-slate-700 dark:text-slate-300 bg-white/70 dark:bg-slate-800/70 rounded px-2 py-1 whitespace-pre-wrap">
                                        <span className="font-medium">{t('ai_chat.action_draft.payment_notes', { defaultValue: 'ملاحظات الدفعة / Payment notes' })}:</span>{' '}
                                        <span>{activeDraft.payment_notes}</span>
                                    </div>
                                )}
                                {activeDraft.treatment_procedure && (
                                    <div data-testid="action-draft-treatment-procedure" className="text-slate-800 dark:text-slate-200 font-medium">
                                        <span>{t('ai_chat.action_draft.treatment_procedure', { defaultValue: 'الإجراء العلاجي / Treatment' })}:</span>{' '}
                                        <span>{activeDraft.treatment_procedure}</span>
                                    </div>
                                )}
                                {activeDraft.treatment_status && (
                                    <div data-testid="action-draft-treatment-status" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.treatment_status', { defaultValue: 'الحالة / Status' })}:</span>{' '}
                                        <span>{activeDraft.treatment_status}</span>
                                    </div>
                                )}
                                {activeDraft.treatment_cost != null && (
                                    <div data-testid="action-draft-treatment-cost" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.treatment_cost', { defaultValue: 'التكلفة / Cost' })}:</span>{' '}
                                        <span>{activeDraft.treatment_cost} {activeDraft.currency || 'EGP'}</span>
                                    </div>
                                )}
                                {activeDraft.treatment_diagnosis && (
                                    <div data-testid="action-draft-treatment-diagnosis" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.treatment_diagnosis', { defaultValue: 'التشخيص / Diagnosis' })}:</span>{' '}
                                        <span>{activeDraft.treatment_diagnosis}</span>
                                    </div>
                                )}
                                {activeDraft.tooth_condition && (
                                    <div data-testid="action-draft-tooth-condition" className="text-slate-800 dark:text-slate-200 font-medium">
                                        <span>{t('ai_chat.action_draft.tooth_condition', { defaultValue: 'حالة السن / Tooth condition' })}:</span>{' '}
                                        <span>{activeDraft.tooth_condition}</span>
                                    </div>
                                )}
                                {activeDraft.clinical_notes && (
                                    <div data-testid="action-draft-clinical-notes" className="text-slate-700 dark:text-slate-300 bg-white/70 dark:bg-slate-800/70 rounded px-2 py-1 whitespace-pre-wrap">
                                        <span className="font-medium">{t('ai_chat.action_draft.clinical_notes', { defaultValue: 'الملاحظات / Notes' })}:</span>{' '}
                                        <span>{activeDraft.clinical_notes}</span>
                                    </div>
                                )}
                                {activeDraft.deferred_payment_amount && (
                                    <div data-testid="action-draft-deferred-payment" className="text-amber-800 dark:text-amber-200 bg-amber-100/70 dark:bg-amber-900/30 rounded px-2 py-1">
                                        <span className="font-medium">{t('ai_chat.action_draft.deferred_payment', { defaultValue: 'مراجعة دفع منفصلة مطلوبة / Separate payment review required' })}:</span>{' '}
                                        <span>{activeDraft.deferred_payment_amount} EGP</span>
                                    </div>
                                )}
                                {activeDraft.knowledge_text && (
                                    <div data-testid="action-draft-knowledge-text" className="text-slate-700 dark:text-slate-300 bg-white/70 dark:bg-slate-800/70 rounded px-2 py-1 whitespace-pre-wrap">
                                        <span className="font-medium">{t('ai_chat.action_draft.knowledge_text', { defaultValue: 'المعلومة / Knowledge' })}:</span>{' '}
                                        <span>{activeDraft.knowledge_text}</span>
                                    </div>
                                )}
                                {activeDraft.knowledge_item_id && (
                                    <div data-testid="action-draft-knowledge-item-id" className="text-slate-700 dark:text-slate-300 break-all">
                                        <span className="font-medium">{t('ai_chat.action_draft.knowledge_item_id', { defaultValue: 'معرف العنصر / Item ID' })}:</span>{' '}
                                        <span>{activeDraft.knowledge_item_id}</span>
                                    </div>
                                )}
                                {activeDraft.knowledge_category && (
                                    <div data-testid="action-draft-knowledge-category" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.knowledge_category', { defaultValue: 'التصنيف / Category' })}:</span>{' '}
                                        <span>{activeDraft.knowledge_category}</span>
                                    </div>
                                )}
                                {activeDraft.knowledge_source && (
                                    <div data-testid="action-draft-knowledge-source" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.knowledge_source', { defaultValue: 'المصدر / Source' })}:</span>{' '}
                                        <span>{activeDraft.knowledge_source}</span>
                                    </div>
                                )}
                                {activeDraft.knowledge_created_at && (
                                    <div data-testid="action-draft-knowledge-created-at" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.knowledge_created_at', { defaultValue: 'التاريخ / Date' })}:</span>{' '}
                                        <span>{activeDraft.knowledge_created_at}</span>
                                    </div>
                                )}
                                {(activeDraft.knowledge_actor_name || activeDraft.knowledge_actor_id != null) && (
                                    <div data-testid="action-draft-knowledge-actor" className="text-slate-700 dark:text-slate-300">
                                        <span className="font-medium">{t('ai_chat.action_draft.knowledge_actor', { defaultValue: 'الكاتب / Author' })}:</span>{' '}
                                        <span>{activeDraft.knowledge_actor_name || `#${activeDraft.knowledge_actor_id}`}</span>
                                    </div>
                                )}
                                {Array.isArray(activeDraft.warnings) && activeDraft.warnings.length > 0 && (
                                    <div
                                        data-testid="action-draft-warnings"
                                        className="text-amber-700 dark:text-amber-300 font-medium"
                                    >
                                        <span>{t('ai_chat.action_draft.warnings', { defaultValue: 'تنبيهات / Warnings' })}:</span>{' '}
                                        <span>{activeDraft.warnings.join(', ')}</span>
                                    </div>
                                )}
                                {activeDraft.expires_at && (
                                    <div className="text-slate-600 dark:text-slate-400">
                                        <span className="font-medium">{t('ai_chat.action_draft.expires_at', { defaultValue: 'Expires at' })}:</span>{' '}
                                        <span>{new Date(activeDraft.expires_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
                                    </div>
                                )}
                                {Array.isArray(activeDraft.missing_fields) && activeDraft.missing_fields.length > 0 && (
                                    <div
                                        data-testid="action-draft-missing-fields"
                                        className="text-amber-700 dark:text-amber-300 font-medium"
                                    >
                                        <span>{t('ai_chat.action_draft.missing_fields', { defaultValue: 'حقول مطلوبة / Missing fields' })}:</span>{' '}
                                        <span>{activeDraft.missing_fields.join(', ')}</span>
                                    </div>
                                )}
                                {Array.isArray(activeDraft.duplicate_candidates) && activeDraft.duplicate_candidates.length > 0 && (
                                    <div
                                        data-testid="action-draft-duplicate-candidates"
                                        className="text-amber-800 dark:text-amber-200 bg-amber-100/70 dark:bg-amber-900/30 rounded px-2 py-1"
                                    >
                                        <span className="font-medium">{t('ai_chat.action_draft.duplicate_candidates', { defaultValue: 'ملفات مشابهة / Candidate matches' })}:</span>{' '}
                                        <span>
                                            {activeDraft.duplicate_candidates.map((cand) => `${cand.name} (#${cand.file_number ?? cand.id})`).join(' · ')}
                                        </span>
                                    </div>
                                )}
                                {!isEditingDraft ? (
                                    <div className="space-y-1 bg-white/70 dark:bg-slate-900/50 rounded-lg p-2 border border-slate-200 dark:border-slate-700">
                                        {paramEntries.length > 0 ? paramEntries.map(([k, v]) => (
                                            <div key={k} className="flex justify-between gap-2">
                                                <span className="text-slate-500 dark:text-slate-400">{k}:</span>
                                                <span className="font-medium text-slate-800 dark:text-slate-200 break-all">{String(v ?? '')}</span>
                                            </div>
                                        )) : (
                                            <span className="text-slate-500">{t('ai_chat.action_draft.no_parameters', { defaultValue: 'No fields to display' })}</span>
                                        )}
                                    </div>
                                ) : (
                                    <div className="space-y-2 bg-white/80 dark:bg-slate-900/60 rounded-lg p-2 border border-slate-200 dark:border-slate-700">
                                        {Object.entries(editedParams).map(([k, val]) => (
                                            <label key={k} className="block space-y-1">
                                                <span className="text-slate-600 dark:text-slate-300 font-medium">{k}</span>
                                                <input
                                                    type="text"
                                                    dir="auto"
                                                    aria-label={k}
                                                    value={val}
                                                    onChange={(e) => setEditedParams(prev => ({ ...prev, [k]: e.target.value }))}
                                                    className="w-full px-2 py-1 rounded border border-slate-300 dark:border-slate-600 bg-white dark:bg-slate-800 text-slate-800 dark:text-slate-100"
                                                />
                                            </label>
                                        ))}
                                        <div className="flex gap-2 justify-end">
                                            <button
                                                type="button"
                                                disabled={isDraftBusy}
                                                onClick={() => setIsEditingDraft(false)}
                                                aria-label={t('ai_chat.action_draft.cancel_edit', { defaultValue: 'إغلاق التعديل / Close edit' })}
                                                className="px-2 py-1 rounded bg-slate-200 dark:bg-slate-700 text-slate-700 dark:text-slate-200 disabled:opacity-50"
                                            >
                                                {t('ai_chat.action_draft.cancel_edit', { defaultValue: 'Close edit' })}
                                            </button>
                                            <button
                                                type="button"
                                                disabled={isDraftBusy}
                                                onClick={handleSaveEditDraft}
                                                aria-label={t('ai_chat.action_draft.save_edit', { defaultValue: 'حفظ التعديل / Save edit' })}
                                                className="px-2 py-1 rounded bg-cyan-600 text-white disabled:opacity-50"
                                            >
                                                {t('ai_chat.action_draft.save_edit', { defaultValue: 'Save edit' })}
                                            </button>
                                        </div>
                                    </div>
                                )}
                                <div className="flex flex-wrap gap-2 pt-1">
                                    <button
                                        type="button"
                                        disabled={isDraftBusy}
                                        onClick={handleReviewDraft}
                                        aria-label={t('ai_chat.action_draft.review', { defaultValue: 'مراجعة المسودة / Review action draft' })}
                                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-slate-200 dark:bg-slate-700 text-slate-800 dark:text-slate-100 hover:bg-slate-300 disabled:opacity-50"
                                    >
                                        <RefreshCw size={12} />
                                        <span>{t('ai_chat.action_draft.review', { defaultValue: 'Review' })}</span>
                                    </button>
                                    {canEditOrCancelDraft && Object.keys(getEditableDraftFields(activeDraft.parameters, activeDraft.missing_fields)).length > 0 && !isEditingDraft && (
                                        <button
                                            type="button"
                                            disabled={isDraftBusy}
                                            onClick={handleStartEditDraft}
                                            aria-label={t('ai_chat.action_draft.edit', { defaultValue: 'تعديل المسودة / Edit action draft' })}
                                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-indigo-100 dark:bg-indigo-900/40 text-indigo-800 dark:text-indigo-200 hover:bg-indigo-200 disabled:opacity-50"
                                        >
                                            <Pencil size={12} />
                                            <span>{t('ai_chat.action_draft.edit', { defaultValue: 'Edit' })}</span>
                                        </button>
                                    )}
                                    <button
                                        type="button"
                                        disabled={!canConfirmDraft}
                                        onClick={handleConfirmDraft}
                                        aria-label={t('ai_chat.action_draft.confirm', { defaultValue: 'تأكيد الإجراء المعلّق / Confirm pending action' })}
                                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-600 text-white hover:bg-emerald-700 disabled:opacity-50"
                                    >
                                        <CheckCircle2 size={12} />
                                        <span>{t('ai_chat.action_draft.confirm', { defaultValue: 'Confirm' })}</span>
                                    </button>
                                    <button
                                        type="button"
                                        disabled={!canEditOrCancelDraft}
                                        onClick={handleCancelDraft}
                                        aria-label={t('ai_chat.action_draft.cancel', { defaultValue: 'إلغاء الإجراء المعلّق / Cancel pending action' })}
                                        className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-rose-100 dark:bg-rose-900/40 text-rose-800 dark:text-rose-200 hover:bg-rose-200 disabled:opacity-50"
                                    >
                                        <Ban size={12} />
                                        <span>{t('ai_chat.action_draft.cancel', { defaultValue: 'Cancel' })}</span>
                                    </button>
                                </div>
                            </div>
                        )}
                        {isLoading && (
                            <div className="flex justify-start">
                                <div className="bg-slate-100 dark:bg-slate-800 rounded-2xl rounded-bl-sm p-4 flex items-center gap-2">
                                    <Loader2 size={16} className="animate-spin text-cyan-600" />
                                    <span className="text-sm text-slate-500">{t('ai_chat.processing')}</span>
                                </div>
                            </div>
                        )}
                        <div ref={messagesEndRef} />
                    </div>
                    {/* Input with Voice */}
                    <div className="p-3 border-t border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800/50">
                        <div className="flex gap-2">
                            {/* Voice Button */}
                            {speechSupported && (
                                <button
                                    type="button"
                                    onClick={toggleListening}
                                    disabled={isLoading}
                                    className={`px-4 py-3 rounded-xl transition-all ${isListening
                                        ? 'bg-red-500 text-white animate-pulse'
                                        : 'bg-slate-200 dark:bg-slate-700 text-slate-600 dark:text-slate-300 hover:bg-slate-300 dark:hover:bg-slate-600'
                                        } disabled:opacity-50`}
                                >
                                    {isListening ? <MicOff size={20} /> : <Mic size={20} />}
                                </button>
                            )}
                            <input
                                ref={inputRef}
                                type="text"
                                value={input}
                                onChange={(e) => setInput(e.target.value)}
                                onKeyPress={handleKeyPress}
                                placeholder={isListening ? t('ai_chat.chat.input_listening') : t('ai_chat.chat.input_placeholder')}
                                className="flex-1 bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 rounded-xl px-4 py-3 focus:outline-none focus:ring-2 focus:ring-cyan-500 disabled:opacity-50"
                                disabled={isLoading}
                                dir="auto"
                            />
                            <button
                                type="button"
                                onClick={handleSend}
                                disabled={!input.trim() || isLoading || isQuotaExhausted}
                                className="bg-gradient-to-r from-cyan-600 to-indigo-600 text-white px-4 py-3 rounded-xl hover:shadow-lg hover:scale-105 transition-all disabled:opacity-50 disabled:hover:scale-100 md:w-auto"
                            >
                                <Send size={20} />
                            </button>
                        </div>
                        <div className="text-center mt-2">
                            <p className="text-[10px] text-slate-500">
                                {t('ai_chat.chat.powered_by')} • {speechSupported ? t('ai_chat.chat.voice_enabled') : t('ai_chat.chat.voice_unsupported')}
                            </p>
                        </div>
                    </div>
                </div>
            )}
        </>
    );
}
