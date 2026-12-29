/**
 * AI Chat Component - Smart Dent Clinic
 * Floating chat interface for natural language queries with voice support
 * Features: Context Memory, Medical Scribe Mode, Draft-Bound Action Preview (T021)
 */
import { useState, useRef, useEffect, useLayoutEffect, useCallback } from 'react';
import { useQueryClient } from '@tanstack/react-query';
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
    getActionDraft,
    patchActionDraft,
    confirmActionDraft,
    cancelActionDraft,
    listConversations,
    createConversation,
    getConversation,
    sendConversationMessage,
    getPatients,
} from '@/api';
import { useVoiceInput } from '@/hooks/useVoiceInput';
import { useTextToSpeech } from '@/hooks/useTextToSpeech';
import { formatAIResponse } from '@/utils/aiResponseFormatter';
import { useTranslation } from 'react-i18next';
import { useTenantStore } from '@/store/tenant.store';
import {
    GENERAL_CONTEXT,
    contextKeyOf,
    scopeKeyOf,
    useAssistantOwnerKey,
    useAssistantPanelStore,
} from './assistantPanel.store';
import {
    invalidateSavedActionQueries,
    isAuthoritativeSavedReceipt,
    planSavedActionInvalidations,
    retireStaleOwnerActionQueries,
} from './invalidateSavedActionQueries';
import {
    AI_PAYMENT_CONFIRM_OPERATION,
    attachAiFinancialOpOptions,
    buildAiPaymentOperationId,
    isCommercialDenial,
    isProviderCapacityError,
    isRolloutControlError,
    parseAiPaymentOperationId,
    safeVisibleDetail,
    visibleAssistantErrorMessage,
} from './safeAssistantErrors';
import {
    getUnresolvedOperation,
    listUnresolvedOperations,
    markOperationResolved,
} from '@/pwa/operationRecoveryStore';
import { useFencedOperations } from '@/pwa/useFencedOperations';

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

// T030: the T020 /send response is an AssistantTurnResult (already unwrapped
// by apiClient), so action drafts live at the top level instead of under `data`.
const KNOWN_DRAFT_FIELD_FALLBACKS = {
    patient_name: 'Patient Name',
    patient_id: 'Patient ID',
    amount: 'Amount',
    tooth_number: 'Tooth Number',
    tooth_key: 'Tooth',
    procedure: 'Procedure',
    procedure_name: 'Procedure',
    procedure_code: 'Procedure Code',
    date: 'Date',
    time: 'Time',
    scheduled_at: 'Scheduled At',
    duration_minutes: 'Duration (min)',
    notes: 'Notes',
    diagnosis: 'Diagnosis',
    doctor_id: 'Doctor',
    doctor_name: 'Doctor',
    phone: 'Phone',
    age: 'Age',
    gender: 'Gender',
    item_id: 'Item ID',
    quantity: 'Quantity',
    cost: 'Cost',
    discount: 'Discount',
    status: 'Status',
    category: 'Category',
    reason: 'Reason',
    payment_notes: 'Payment Notes',
    clinical_notes: 'Clinical Notes',
    treatment_cost: 'Treatment Cost',
    treatment_procedure: 'Treatment Procedure',
};

function formatDraftParamLabel(key, t) {
    if (!key) return '';
    if (Object.prototype.hasOwnProperty.call(KNOWN_DRAFT_FIELD_FALLBACKS, key)) {
        return t(`ai_chat.action_draft.fields.${key}`, {
            defaultValue: KNOWN_DRAFT_FIELD_FALLBACKS[key],
        });
    }
    return String(key).replace(/_/g, ' ');
}

function extractDraftListFromTurn(turn) {
    if (!turn || typeof turn !== 'object') return [];
    // The T020 turn carries action_drafts at the top level. The legacy adapter
    // shape nests them under `data`; accept both so older stored results and
    // the /query adapter cannot silently lose a reviewable draft.
    const drafts = Array.isArray(turn.action_drafts) && turn.action_drafts.length > 0
        ? turn.action_drafts
        : (Array.isArray(turn.data?.action_drafts) ? turn.data.action_drafts : []);
    if (drafts.length > 0) {
        return drafts
            .map((item) => normalizeDraftItem(item, item === drafts[0] ? turn : {}))
            .filter(Boolean);
    }
    const legacyDraft = turn.data && typeof turn.data === 'object' && turn.data.action_id && turn.data.draft_id
        ? turn.data
        : turn;
    const single = normalizeDraftItem(legacyDraft.action_id && legacyDraft.draft_id ? legacyDraft : null, legacyDraft);
    return single ? [single] : [];
}

function isLocalRegistrationTurn(turn) {
    if (!turn || typeof turn !== 'object') return false;
    const nested = turn.data && typeof turn.data === 'object' ? turn.data : {};
    if (turn.provider_excluded === true || nested.provider_excluded === true) return true;
    if (turn.tool === 'create_patient' || turn.original_tool === 'create_patient'
        || nested.pending_tool === 'create_patient' || nested.original_tool === 'create_patient') return true;
    if (turn._intent === 'patient_registration' || nested._intent === 'patient_registration'
        || nested._intent === 'patient_registration_confirm') return true;
    const drafts = Array.isArray(turn.action_drafts) ? turn.action_drafts : (nested.action_drafts || []);
    return drafts.some((draft) => draft?.tool_name === 'create_patient');
}

function isAccessRevokedError(err) {
    const status = err?.response?.status;
    if (status === 401 || status === 404) return true;
    return status === 403 && !isCommercialDenial(err) && !isRolloutControlError(err);
}

// Action drafts have their own truthful status receipts (expired, cancelled,
// superseded …). Only an explicit permission loss purges them; 404/409/429 are
// treated as T021 receipts/other errors, never as scope revocation.
function isActionAccessRevoked(err) {
    const status = err?.response?.status;
    if (status === 401) return true;
    return status === 403 && !isCommercialDenial(err) && !isRolloutControlError(err);
}

function conversationMatchesScope(detail, context) {
    if (!detail) return false;
    if (detail.kind !== context.kind) return false;
    if (context.kind === 'general') return detail.patient_id == null;
    return Number(detail.patient_id) === Number(context.patientId);
}

function messagesFromDetail(detail) {
    return (detail?.messages || []).map((message, index) => ({
        id: `restored-${index}`,
        role: message.author,
        content: message.content,
        type: 'restored',
    }));
}

function greetingMessage(t, { speechSupported = true } = {}) {
    return [{
        role: 'assistant',
        content: t(speechSupported ? 'ai_chat.welcome_message' : 'ai_chat.welcome_message_text_only'),
        type: 'greeting',
    }];
}

function accessRevokedMessage(t) {
    return [{ role: 'assistant', content: t('ai_chat.access_revoked'), type: 'error' }];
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
        issued_at: rawDraft.issued_at ?? payload.issued_at ?? null,
        invalidated_at: rawDraft.invalidated_at ?? payload.invalidated_at ?? null,
        confirmed_at: rawDraft.confirmed_at ?? payload.confirmed_at ?? null,
        confirmation_eligible: Boolean(rawDraft.confirmation_eligible ?? payload.confirmation_eligible ?? false),
        confirmation_challenge: rawDraft.confirmation_challenge ?? payload.confirmation_challenge ?? null,
        // T031: grouped steps carry their own canonical ids, version, challenge
        // and dependency verdict. Never inherit these from a sibling step.
        group_id: rawDraft.group_id ?? payload.group_id ?? null,
        step_index: Number(rawDraft.step_index ?? payload.step_index ?? 0),
        depends_on_draft_id: rawDraft.depends_on_draft_id ?? payload.depends_on_draft_id ?? null,
        depends_on_action_id: rawDraft.depends_on_action_id ?? payload.depends_on_action_id ?? null,
        dependency_status: rawDraft.dependency_status ?? payload.dependency_status ?? 'not_applicable',
        dependency_message: rawDraft.dependency_message ?? payload.dependency_message ?? null,
        resolved_patient_id: rawDraft.resolved_patient_id ?? payload.resolved_patient_id ?? null,
        saved: Boolean(rawDraft.saved ?? false),
        approved: Boolean(rawDraft.approved ?? false),
        executed: Boolean(rawDraft.executed ?? false),
        execution_status: rawDraft.execution_status ?? payload.execution_status ?? null,
        outcome: rawDraft.outcome ?? null,
        outcome_code: rawDraft.outcome_code ?? null,
        safe_error_code: rawDraft.safe_error_code ?? null,
        execution_id: rawDraft.execution_id ?? null,
        target_entity_type: rawDraft.target_entity_type ?? null,
        target_entity_id: rawDraft.target_entity_id ?? null,
        completed_at: rawDraft.completed_at ?? null,
    };
}

function isDraftExpiredAt(draft, nowMs) {
    if (!draft) return false;
    if (draft.state === 'expired') return true;
    if (!draft.expires_at) return false;
    const parsed = Date.parse(draft.expires_at);
    return Number.isFinite(parsed) && parsed <= nowMs;
}

// T031: a green "saved" state is only allowed when the server returned a real
// successful receipt. A confirmation acknowledgement without a domain commit
// (execution_deferred), an uncertain answer or a transport failure never counts.
function hasSuccessfulReceipt(draft) {
    if (!draft || draft.saved !== true || draft.executed !== true) return false;
    const status = String(draft.execution_status || '').toLowerCase();
    return status === 'succeeded';
}

function conflictCodeOf(draft) {
    const code = String(draft?.outcome_code || draft?.safe_error_code || '').toLowerCase();
    if (draft?.state === 'conflict' || code.includes('conflict')) return code || 'conflict';
    return null;
}

const CONFIRMABLE_DEPENDENCY_STATES = new Set(['not_applicable', 'satisfied', undefined, null, '']);

function isStepConfirmable(draft) {
    return Boolean(draft)
        && CONFIRMABLE_DEPENDENCY_STATES.has(draft.dependency_status)
        && !String(draft.dependency_status || '').startsWith('blocked_')
        && draft.dependency_status !== 'waiting';
}

// Single truthful outcome for the review card. The server state/receipt wins;
// a local clock only turns a still-ready draft into `expired`.
function deriveActionOutcome(draft, nowMs) {
    if (!draft) return null;
    const state = String(draft.state || '').toLowerCase();
    const execution = String(draft.execution_status || '').toLowerCase();
    if (state === 'expired' || (state === 'ready' && isDraftExpiredAt(draft, nowMs))) return 'expired';
    if (state === 'cancelled') return 'cancelled';
    if (state === 'superseded') return 'superseded';
    if (state === 'revoked') return 'revoked';
    if (String(draft.dependency_status || '').startsWith('blocked_')) return 'blocked';
    if (state === 'uncertain' || execution === 'uncertain' || draft.outcome === 'uncertain') return 'uncertain';
    if (state === 'executing' || execution === 'executing') return 'executing';
    if (execution === 'execution_deferred' || draft.outcome === 'confirmation_validated_not_executed') {
        return 'execution_deferred';
    }
    if (hasSuccessfulReceipt(draft)) return 'succeeded';
    // A terminal "succeeded" label without a successful receipt is not a save.
    if (state === 'succeeded') return 'uncertain';
    if (conflictCodeOf(draft)) return 'conflict';
    if (state === 'failed' || execution === 'failed') return 'failed';
    if (state === 'blocked') return 'blocked';
    if (draft.dependency_status === 'waiting') return 'waiting';
    if (state === 'collecting') return 'collecting';
    return 'ready';
}

// A short, truthful effect summary built only from fields the server authored.
function describeActionEffect(draft) {
    if (!draft) return '';
    const tool = String(draft.tool_name || '');
    if (tool === 'create_payment' && draft.amount != null) return `${draft.amount} ${draft.currency || 'EGP'}`;
    if ((tool === 'create_appointment' || tool === 'smart_book_appointment') && draft.scheduled_at_local) {
        return draft.scheduled_at_local;
    }
    if (tool === 'record_medical_note' && (draft.storage_location_label || draft.storage_location)) {
        return draft.storage_location_label || draft.storage_location;
    }
    if (draft.target_entity_type && draft.target_entity_id != null) {
        return `${draft.target_entity_type} #${draft.target_entity_id}`;
    }
    return tool;
}

function getOutcomeBadgeStyle(outcome) {
    if (outcome === 'succeeded') {
        return 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/40 dark:text-emerald-200';
    }
    if (['failed', 'conflict', 'expired', 'revoked', 'cancelled', 'superseded'].includes(outcome)) {
        return 'bg-rose-100 text-rose-800 dark:bg-rose-900/40 dark:text-rose-200';
    }
    if (['uncertain', 'blocked', 'waiting', 'executing', 'execution_deferred'].includes(outcome)) {
        return 'bg-amber-100 text-amber-800 dark:bg-amber-900/40 dark:text-amber-200';
    }
    return 'bg-slate-200 text-slate-700 dark:bg-slate-700 dark:text-slate-200';
}

function deriveGroupStatus(steps, fallback) {
    if (!Array.isArray(steps) || steps.length === 0) return fallback || 'ready';
    const outcomes = steps.map((step) => step.outcome);
    const succeeded = outcomes.filter((value) => value === 'succeeded').length;
    const unsuccessful = outcomes.filter((value) => [
        'failed', 'conflict', 'uncertain', 'expired', 'cancelled', 'blocked',
    ].includes(value)).length;
    if (succeeded > 0 && unsuccessful > 0) return 'partial';
    if (succeeded === outcomes.length) return 'complete';
    if (outcomes.some((value) => value === 'blocked')) return 'blocked';
    if (outcomes.some((value) => value === 'failed' || value === 'conflict')) return 'failed';
    if (outcomes.some((value) => value === 'executing')) return 'executing';
    return fallback || 'ready';
}

function extractActionGroupsFromTurn(turn) {
    if (!turn || typeof turn !== 'object') return [];
    const groups = Array.isArray(turn.action_groups) && turn.action_groups.length > 0
        ? turn.action_groups
        : (Array.isArray(turn.data?.action_groups) ? turn.data.action_groups : []);
    return groups.filter((group) => group && group.group_id).map((group) => ({
        group_id: group.group_id,
        status: group.status || 'ready',
        steps: (Array.isArray(group.steps) ? group.steps : []).filter((step) => step && step.action_id).map((step) => ({
            action_id: step.action_id,
            draft_id: step.draft_id,
            step_index: Number(step.step_index ?? 0),
            tool_name: step.tool_name || '',
            version: Number(step.version ?? 1),
            state: step.state || 'ready',
            dependency_status: step.dependency_status || 'not_applicable',
            dependency_message: step.dependency_message || null,
            confirmation_eligible: Boolean(step.confirmation_eligible),
            execution_status: step.execution_status || null,
            target_entity_type: step.target_entity_type || null,
            target_entity_id: step.target_entity_id || null,
            outcome_code: step.outcome_code || null,
            safe_error_code: step.safe_error_code || null,
            resolved_patient_id: step.resolved_patient_id ?? null,
            saved: Boolean(step.saved),
            executed: Boolean(step.executed),
        })),
    }));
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
    const { t, i18n } = useTranslation();
    // Use the provider's cache (the app shares the singleton through it), so a
    // saved write refreshes the mounted view and tests can assert with a real
    // QueryClientProvider instead of the module-level client.
    const queryClient = useQueryClient();
    const { entitlements } = useTenantStore();
    const aiQuota = entitlements?.capacities?.ai;
    const isQuotaExhausted = !!(aiQuota && aiQuota.daily_limit > 0 && aiQuota.remaining_quota === 0);
    const isAiGloballyDisabled = Boolean(aiQuota?.globally_disabled);
    const isAiRolloutDisabled = Boolean(aiQuota && aiQuota.durable_rollout_enabled === false);
    const isAiWritersPaused = Boolean(
        aiQuota && (aiQuota.read_only === true || aiQuota.writers_enabled === false)
    );
    const isAiSurfaceBlocked = isAiGloballyDisabled || isAiRolloutDisabled;

    // Single shared panel state, owned by the Layout-mounted store.
    const isOpen = useAssistantPanelStore((state) => state.isOpen);
    const context = useAssistantPanelStore((state) => state.context);
    const panelOwnerKey = useAssistantPanelStore((state) => state.ownerKey);
    const epoch = useAssistantPanelStore((state) => state.epoch);
    const returnFocus = useAssistantPanelStore((state) => state.returnFocus);
    const panelOpen = useAssistantPanelStore((state) => state.open);
    const panelClose = useAssistantPanelStore((state) => state.close);
    const panelReset = useAssistantPanelStore((state) => state.resetForOwner);
    const selectConversation = useAssistantPanelStore((state) => state.selectConversation);
    const revokedScopes = useAssistantPanelStore((state) => state.revokedScopes);
    const isCurrentRef = useRef(null);
    isCurrentRef.current = (guard) => useAssistantPanelStore.getState().isCurrent(guard);
    const captureGuard = () => useAssistantPanelStore.getState().snapshot();
    // Translation functions are recreated by test/mocked providers on every
    // render; keep a stable ref so the history effect never re-runs on identity.
    const tRef = useRef(t);
    tRef.current = t;

    const derivedOwnerKey = useAssistantOwnerKey();
    const ownerKey = panelOwnerKey || derivedOwnerKey;
    const contextKey = contextKeyOf(context);
    const scopeKey = scopeKeyOf(ownerKey, context);

    // Chat content starts empty: nothing is invented. Server history or a real
    // greeting is installed by the bootstrap effect below.
    const [messages, setMessages] = useState([]);
    const [input, setInput] = useState('');
    const [isLoading, setIsLoading] = useState(false);
    const [elapsedSeconds, setElapsedSeconds] = useState(0);
    const [isActionLoading, setIsActionLoading] = useState(false);
    const [activeDraft, setActiveDraft] = useState(null);
    const [draftList, setDraftList] = useState([]);
    // T031: the server's grouped plan projection (AssistantActionGroupPreview).
    // Each step keeps its own action/draft ids, version, challenge and verdict.
    const [actionGroups, setActionGroups] = useState([]);
    const [isEditingDraft, setIsEditingDraft] = useState(false);
    const [editedParams, setEditedParams] = useState({});
    const [nowMs, setNowMs] = useState(() => Date.now());
    const [scribeMode, setScribeMode] = useState(false); // Medical Scribe Mode
    const [patients, setPatients] = useState([]);
    // T030 readiness: history bootstrap (list AND detail) must finish before a
    // send may create a conversation. Voice results and sends raised while a
    // previous scope is resolving are dropped, never queued.
    const [historyReady, setHistoryReady] = useState(false);
    const [selectedConversationId, setSelectedConversationId] = useState(null);
    const [conversationList, setConversationList] = useState([]);
    const messagesEndRef = useRef(null);
    const inputRef = useRef(null);
    const panelRef = useRef(null);
    const floatingLauncherRef = useRef(null);
    const patientSwitchRef = useRef(null);
    const conversationIdRef = useRef(null);
    const sendSeqRef = useRef(0);
    const sendAbortRef = useRef(null);
    const isChatPendingRef = useRef(false);
    const actionSeqRef = useRef(0);
    const draftGenRef = useRef(0);
    // Synchronous latch: two clicks in one tick both close over isActionLoading
    // as false, so UI disabling alone cannot stop rapid re-submission.
    const actionInFlightRef = useRef(false);
    const activeDraftRef = useRef(null);
    const attemptKeyRef = useRef({ key: null, signature: null });
    // Strictly in-memory challenge retention for manual same-tab retry of a
    // lost-response create_payment confirmation. Never written to browser storage.
    const uncertainChallengeRef = useRef(null);
    const historyReadyRef = useRef(false);
    // A new conversation may only be created after an authorized empty list or
    // an explicit "new conversation" choice — never while a detail read or a
    // previous scope's history is still unresolved.
    const creationAllowedRef = useRef(false);
    const loadSeqRef = useRef(0);
    // Guards against painting stale PHI in the frame between a route/epoch
    // change and the layout effect that wipes local state.
    const messagesEpochRef = useRef(epoch);

    const setReady = useCallback((value) => {
        historyReadyRef.current = value;
        setHistoryReady(value);
    }, []);

    const isScopeBlocked = useCallback(
        () => useAssistantPanelStore.getState().isScopeRevoked(scopeKey),
        [scopeKey],
    );

    // Called on a confirmed permission loss. Every in-flight request from the
    // old scope is invalidated, all temporary private state is purged, and the
    // scope stays blocked until an authorized server read revalidates it.
    const revokeScope = useCallback(() => {
        sendAbortRef.current?.abort();
        sendAbortRef.current = null;
        sendSeqRef.current += 1;
        loadSeqRef.current += 1;
        draftGenRef.current += 1;
        actionSeqRef.current += 1;
        isChatPendingRef.current = false;
        actionInFlightRef.current = false;
        conversationIdRef.current = null;
        creationAllowedRef.current = false;
        attemptKeyRef.current = { key: null, signature: null };
        uncertainChallengeRef.current = null;
        const store = useAssistantPanelStore.getState();
        store.markScopeRevoked(scopeKey);
        setInput('');
        setActiveDraft(null);
        setDraftList([]);
        setActionGroups([]);
        setIsEditingDraft(false);
        setEditedParams({});
        setIsLoading(false);
        setIsActionLoading(false);
        setConversationList([]);
        setSelectedConversationId(null);
        setReady(false);
        setMessages(accessRevokedMessage(tRef.current));
    }, [scopeKey, setReady]);

    useEffect(() => {
        activeDraftRef.current = activeDraft;
    }, [activeDraft]);

    useEffect(() => {
        if (!isLoading) {
            setElapsedSeconds(0);
            return undefined;
        }
        setElapsedSeconds(0);
        const timer = setInterval(() => {
            setElapsedSeconds((prev) => prev + 1);
        }, 1000);
        return () => clearInterval(timer);
    }, [isLoading]);

    useEffect(() => () => {
        sendAbortRef.current?.abort();
        sendAbortRef.current = null;
        uncertainChallengeRef.current = null;
    }, []);

    // A different authenticated owner (logout, account/clinic switch) must not
    // keep any prior panel state or owner-scoped selection marker.
    useLayoutEffect(() => {
        if (panelOwnerKey && panelOwnerKey !== derivedOwnerKey) {
            panelReset(derivedOwnerKey);
            queryClient.removeQueries({ queryKey: ['assistant'] });
        }
        // T033: a role/tenant/user switch must not expose cached results that
        // were invalidated for a previous actor.
        retireStaleOwnerActionQueries(queryClient, derivedOwnerKey);
    }, [derivedOwnerKey, panelOwnerKey, panelReset, queryClient]);

    // The panel host is unique to Layout; when it goes away the panel closes.
    useEffect(() => () => {
        useAssistantPanelStore.getState().close();
    }, []);

    // Refresh local clock periodically while an active ready draft is shown so expiry reflects real time
    useEffect(() => {
        if (!activeDraft || activeDraft.state !== 'ready' || !activeDraft.expires_at) return undefined;
        setNowMs(Date.now());
        const timer = setInterval(() => {
            setNowMs(Date.now());
        }, 15000);
        return () => clearInterval(timer);
    }, [activeDraft]);

    const {
        isListening,
        toggleListening,
        stopListening,
        speechSupported,
        transcript,
    } = useVoiceInput(undefined, `${epoch}:${selectedConversationId ?? ''}:${isOpen}:${Boolean(revokedScopes[scopeKey])}`);
    const { ttsEnabled, setTtsEnabled, speakText, cancelSpeech } = useTextToSpeech(false);

    // Medical dictation is only meaningful when the browser exposes speech
    // recognition. Never keep a stale active mode on an unsupported device.
    useEffect(() => {
        if (!speechSupported && scribeMode) setScribeMode(false);
    }, [scribeMode, speechSupported]);

    useLayoutEffect(() => {
        cancelSpeech?.();
    }, [cancelSpeech, epoch, isOpen, selectedConversationId, revokedScopes, scopeKey]);

    // One owner/context/epoch at a time. Every async result is checked against
    // this guard before touching client state, so a late completion from a
    // previous patient/account/tenant can never cross into the current context.
    // A layout effect wipes private view state before paint, so no old PHI is
    // rendered under a newly bound context while history is resolving.
    useLayoutEffect(() => {
        sendAbortRef.current?.abort();
        sendAbortRef.current = null;
        sendSeqRef.current += 1;
        loadSeqRef.current += 1;
        draftGenRef.current += 1;
        actionSeqRef.current += 1;
        isChatPendingRef.current = false;
        actionInFlightRef.current = false;
        conversationIdRef.current = null;
        creationAllowedRef.current = false;
        attemptKeyRef.current = { key: null, signature: null };
        uncertainChallengeRef.current = null;
        messagesEpochRef.current = epoch;
        setInput('');
        setIsLoading(false);
        setIsActionLoading(false);
        setActiveDraft(null);
        setDraftList([]);
        setActionGroups([]);
        setIsEditingDraft(false);
        setEditedParams({});
        setMessages([]);
        setPatients([]);
        setConversationList([]);
        setSelectedConversationId(null);
        setReady(false);
        if (!isOpen) return undefined;

        const guard = captureGuard();
        let cancelled = false;

        const recoverUnresolvedPaymentDraft = async (activeConvId = null) => {
            let unresolvedList = [];
            try {
                unresolvedList = listUnresolvedOperations().filter(
                    (entry) => entry.operation === AI_PAYMENT_CONFIRM_OPERATION,
                );
            } catch {
                return;
            }
            const knownEpoch = useTenantStore.getState?.()?.restoreEpoch;
            const matching = unresolvedList.find((entry) => {
                if (typeof knownEpoch === 'number' && Number.isInteger(knownEpoch) && entry.restoreEpoch !== knownEpoch) {
                    return false;
                }
                if (context.kind === 'patient') {
                    return String(entry.targetId) === String(context.patientId);
                }
                return true;
            });
            if (!matching) return;
            const parsed = parseAiPaymentOperationId(matching.operationId);
            if (!parsed?.actionId) return;
            try {
                const draftRes = await getActionDraft(parsed.actionId);
                if (cancelled || !isCurrentRef.current(guard)) return;
                const preview = unwrapApiData(draftRes);
                if (!preview || preview.action_id !== parsed.actionId || preview.tool_name !== 'create_payment') {
                    return;
                }
                if (context.kind === 'patient' && Number(preview.patient_id) !== Number(context.patientId)) {
                    return;
                }
                if (context.kind === 'general' && activeConvId && preview.conversation_id && preview.conversation_id !== activeConvId) {
                    return;
                }
                const norm = normalizeDraftItem(preview);
                if (!norm) return;
                if (
                    preview.state === 'succeeded'
                    && preview.saved === true
                    && preview.executed === true
                    && preview.execution_status === 'succeeded'
                ) {
                    if (
                        (!parsed.draftId || preview.draft_id === parsed.draftId)
                        && Number(preview.version) === Number(parsed.version)
                    ) {
                        markOperationResolved(matching.entryKey, {
                            scope: { tenantId: matching.tenantId, userId: matching.userId },
                            idempotencyKey: matching.idempotencyKey,
                            restoreEpoch: matching.restoreEpoch,
                        });
                    }
                    setDraftList([norm]);
                    setActiveDraft(norm);
                    return;
                }
                if (['ready', 'uncertain', 'executing'].includes(preview.state)) {
                    // Surface recovered draft strictly read-only — NEVER auto-resubmit.
                    setDraftList([norm]);
                    setActiveDraft(norm);
                }
            } catch {
                // Recovery probe is best-effort; never block history load or fabricate state.
            }
        };

        const restoreHistory = async () => {
            try {
                const listRes = await listConversations({
                    kind: context.kind,
                    patientId: context.kind === 'patient' ? Number(context.patientId) : undefined,
                    limit: 50,
                    offset: 0,
                });
                if (cancelled || !isCurrentRef.current(guard)) return;
                const summaries = Array.isArray(listRes?.data) ? listRes.data : [];
                setConversationList(summaries);
                const scopedSelection = useAssistantPanelStore.getState().selectedConversationFor(scopeKey);
                const newest = summaries.slice().sort((a, b) => (
                    new Date(b.updated_at || b.last_message_at || b.created_at).getTime()
                    - new Date(a.updated_at || a.last_message_at || a.created_at).getTime()
                ))[0];
                const selected = summaries.find((item) => item.id === scopedSelection) || newest;
                if (selected) {
                    const detailRes = await getConversation(selected.id);
                    if (cancelled || !isCurrentRef.current(guard)) return;
                    const detail = detailRes?.data;
                    if (conversationMatchesScope(detail, context)) {
                        // A successful, authorized detail read proves this
                        // scope is accessible again.
                        useAssistantPanelStore.getState().clearScopeRevoked(scopeKey);
                        conversationIdRef.current = detail.id;
                        setSelectedConversationId(detail.id);
                        selectConversation(scopeKey, detail.id);
                        const restored = messagesFromDetail(detail);
                        setMessages(restored.length > 0 ? restored : greetingMessage(tRef.current, { speechSupported }));
                        setReady(true);
                        await recoverUnresolvedPaymentDraft(detail.id);
                        return;
                    }
                    revokeScope();
                    return;
                }
                // Authorized empty selection (or a marker that no longer
                // exists): the next send may create exactly one conversation.
                useAssistantPanelStore.getState().clearScopeRevoked(scopeKey);
                conversationIdRef.current = null;
                creationAllowedRef.current = true;
                setSelectedConversationId(null);
                setMessages(greetingMessage(tRef.current, { speechSupported }));
                setReady(true);
                await recoverUnresolvedPaymentDraft(null);
            } catch (err) {
                if (cancelled || !isCurrentRef.current(guard)) return;
                logger.error('AI conversation history error', getSafeActionErrorMeta('history', err));
                if (isAccessRevokedError(err)) {
                    revokeScope();
                    useTenantStore.getState().fetchTenant();
                } else {
                    // A transient/failing detail read must not hang the panel,
                    // but it is not an authorized empty selection either.
                    setMessages([{
                        role: 'assistant',
                        content: tRef.current('ai_chat.history_error'),
                        type: 'warning',
                    }]);
                    setReady(true);
                }
            }
        };
        restoreHistory();

        // The switch always offers the authenticated tenant's authorized
        // patients; numeric ids are used, never a model-provided name.
        getPatients().then((res) => {
            if (cancelled || !isCurrentRef.current(guard)) return;
            const list = Array.isArray(res?.data) ? res.data : [];
            setPatients(list
                .map((patient) => ({
                    id: Number(patient.id),
                    name: patient.full_name || patient.name || `#${patient.id}`,
                }))
                .filter((patient) => Number.isFinite(patient.id) && patient.id > 0));
        }).catch(() => {
            if (!cancelled && isCurrentRef.current(guard)) setPatients([]);
        });
        return () => { cancelled = true; };
    }, [isOpen, ownerKey, contextKey, epoch, scopeKey, context, selectConversation, setReady, revokeScope, speechSupported]);

    const handleSend = useCallback(async (overrideInput) => {
        const messageText = typeof overrideInput === 'string' ? overrideInput.trim() : input.trim();
        // Never create or send while history is still resolving, or for a scope
        // whose access was revoked and not yet revalidated by the server.
        if (!messageText || isLoading || isChatPendingRef.current || isQuotaExhausted || isAiSurfaceBlocked) return;
        if (!historyReadyRef.current || isScopeBlocked() || !isCurrentRef.current(captureGuard())) return;
        if (!conversationIdRef.current && !creationAllowedRef.current) return;
        if (isListening) {
            stopListening();
        }
        const seq = ++sendSeqRef.current;
        const guard = captureGuard();
        const controller = new AbortController();
        sendAbortRef.current = controller;
        isChatPendingRef.current = true;
        setInput('');
        setMessages(prev => [...prev, { role: 'user', content: messageText }]);
        setIsLoading(true);
        try {
            let conversationId = conversationIdRef.current;
            if (!conversationId) {
                const created = await createConversation({
                    kind: context.kind,
                    patient_id: context.kind === 'patient' ? Number(context.patientId) : undefined,
                }, { signal: controller.signal });
                if (seq !== sendSeqRef.current || !isCurrentRef.current(guard)) return;
                conversationId = created?.data?.id;
                if (!conversationId) throw new Error('missing conversation id');
                conversationIdRef.current = conversationId;
                selectConversation(scopeKey, conversationId);
            }
            const response = await sendConversationMessage(conversationId, {
                text: messageText,
                source_refs: Array.isArray(context.sourceRefs) && context.sourceRefs.length > 0
                    ? context.sourceRefs
                    : undefined,
                client_request_id: generateIdempotencyKey(),
                scribe_mode: scribeMode,
            }, { signal: controller.signal });
            if (seq !== sendSeqRef.current || !isCurrentRef.current(guard)) return;
            const turn = response?.data;
            if (turn?.conversation_id && turn.conversation_id !== conversationId) return;
            const incomingDrafts = extractDraftListFromTurn(turn);
            const incomingGroups = extractActionGroupsFromTurn(turn);
            // Merge the server's per-step verdict into each draft without
            // copying one step's identity or challenge onto another.
            const stepByActionId = new Map(
                incomingGroups.flatMap((group) => group.steps).map((step) => [step.action_id, step]),
            );
            const mergedDrafts = incomingDrafts.map((draft) => {
                const step = stepByActionId.get(draft.action_id);
                if (!step) return draft;
                if (step.draft_id !== draft.draft_id || step.version !== draft.version) {
                    return { ...draft, confirmation_eligible: false, confirmation_challenge: null };
                }
                return { ...draft, ...step, tool_name: draft.tool_name || step.tool_name };
            });
            const incomingDraft = mergedDrafts.length > 0 ? mergedDrafts[0] : null;
            const isExcludedTurn = isLocalRegistrationTurn(turn);
            const safeFailure = turn?.success === false && (
                turn.outcome_type === 'error' || isCommercialDenial(turn) || isProviderCapacityError(turn)
            );
            const assistantMessage = {
                ...(safeFailure ? {
                    role: 'assistant',
                    type: 'warning',
                    content: visibleAssistantErrorMessage(turn, t),
                } : formatAIResponse(turn, i18n?.language)),
                ...(isExcludedTurn ? { providerExcluded: true } : {}),
            };
            setMessages(prev => [...prev, assistantMessage]);
            if (ttsEnabled && assistantMessage.content) {
                speakText(assistantMessage.content);
            }
            if (incomingDraft) {
                draftGenRef.current += 1;
                attemptKeyRef.current = { key: null, signature: null };
                uncertainChallengeRef.current = null;
                setIsEditingDraft(false);
                setDraftList(mergedDrafts);
                setActionGroups(incomingGroups);
                setActiveDraft(incomingDraft);
            } else if (
                turn?.action_state === 'cancelled'
                || turn?.action_state === 'no_active_draft'
            ) {
                draftGenRef.current += 1;
                attemptKeyRef.current = { key: null, signature: null };
                uncertainChallengeRef.current = null;
                setIsEditingDraft(false);
                setDraftList([]);
                setActionGroups([]);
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
                && (turn?.patient?.id ?? turn?.patient_id ?? turn?.data?.patient?.id ?? turn?.data?.patient_id) != null
                && Number(turn?.patient?.id ?? turn?.patient_id ?? turn?.data?.patient?.id ?? turn?.data?.patient_id)
                    !== Number(activeDraftRef.current.patient_id)
            ) {
                // A different numeric patient in a server turn invalidates the preview.
                draftGenRef.current += 1;
                attemptKeyRef.current = { key: null, signature: null };
                uncertainChallengeRef.current = null;
                setIsEditingDraft(false);
                setDraftList([]);
                setActionGroups([]);
                setActiveDraft(null);
            }
        } catch (err) {
            if (err?.name === 'CanceledError' || err?.name === 'AbortError' || err?.code === 'ERR_CANCELED') {
                return;
            }
            // Use the guard captured BEFORE the I/O. Comparing a freshly
            // captured snapshot against the live store would always pass and
            // let a revoked/stale request restore content.
            if (seq !== sendSeqRef.current || !isCurrentRef.current(guard)) return;
            logger.error('AI query error', getSafeActionErrorMeta('chat_send', err));
            if (isAccessRevokedError(err)) {
                revokeScope();
                useTenantStore.getState().fetchTenant();
                return;
            }
            setMessages(prev => [...prev, {
                role: 'assistant',
                content: visibleAssistantErrorMessage(err, t),
                // Clinic quota and temporary provider capacity are safe,
                // recoverable outcomes, not connection failures.
                type: isProviderCapacityError(err) || isCommercialDenial(err) || isRolloutControlError(err) ? 'warning' : 'error'
            }]);
            if (err?.response?.status === 403 || err?.response?.status === 429) {
                useTenantStore.getState().fetchTenant();
            }
        } finally {
            if (sendAbortRef.current === controller) {
                sendAbortRef.current = null;
            }
            useTenantStore.getState().fetchTenant();
            if (seq === sendSeqRef.current) {
                isChatPendingRef.current = false;
                setIsLoading(false);
            }
        }
    }, [context.kind, context.patientId, context.sourceRefs, input, i18n?.language, isAiSurfaceBlocked, isListening, isLoading, isQuotaExhausted, isScopeBlocked, revokeScope, scopeKey, selectConversation, scribeMode, speakText, stopListening, t, ttsEnabled]);

    const handleCancelPendingRequest = useCallback(() => {
        sendAbortRef.current?.abort();
        sendAbortRef.current = null;
        sendSeqRef.current += 1;
        isChatPendingRef.current = false;
        setIsLoading(false);
        setMessages((prev) => [
            ...prev,
            {
                role: 'assistant',
                type: 'warning',
                content: t('ai_chat.request_cancelled', { defaultValue: 'Request cancelled.' }),
            },
        ]);
    }, [t]);

    // A stale response must never mutate a newer draft generation, a newer
    // action attempt, a pending chat turn or a rebound/revoked scope.
    const isActionStale = useCallback((gen, actionSeq, guard) => (
        gen !== draftGenRef.current
        || actionSeq !== actionSeqRef.current
        || isChatPendingRef.current
        || !isCurrentRef.current(guard)
    ), []);

    // Apply one patch only to the matching canonical action id, across the
    // visible card, its list entry and its grouped-step projection.
    const applyActionPatch = useCallback((actionId, updater) => {
        const patchOf = (prev) => (typeof updater === 'function' ? updater(prev) : updater);
        setActiveDraft(prev => (prev && prev.action_id === actionId ? { ...prev, ...patchOf(prev) } : prev));
        setDraftList(prevList => prevList.map(d => (d.action_id === actionId ? { ...d, ...patchOf(d) } : d)));
    }, []);

    const releaseAction = useCallback((actionSeq, guard) => {
        if (actionSeq !== actionSeqRef.current || !isCurrentRef.current(guard)) return;
        actionInFlightRef.current = false;
        setIsActionLoading(false);
        useTenantStore.getState().fetchTenant();
    }, []);

    const handleActionError = useCallback((err, targetDraft, writeMayHaveStarted = false) => {
        const status = err?.response?.status;
        const detail = err?.response?.data?.detail;
        const serverData = err?.response?.data?.data;
        const detailStr = typeof detail === 'string' ? detail : '';
        const detailCode = detail && typeof detail === 'object' ? detail.code : null;
        const lower = detailStr.toLowerCase();
        const safeDetail = safeVisibleDetail(detailStr);

        if (status === 403 || status === 429) {
            useTenantStore.getState().fetchTenant();
        }

        const isPreflightBlock = Boolean(
            err?.isRestoreEpochUnavailable
            || err?.isFencedOperationError
            || err?.isRecoveryStorageError
            || err?.isOperationRecoveryConflictError,
        );
        if (isPreflightBlock) {
            uncertainChallengeRef.current = null;
            if (err?.isFencedOperationError) {
                applyActionPatch(targetDraft.action_id, {
                    confirmation_eligible: false,
                    confirmation_challenge: null,
                });
            }
            setMessages(prev => [...prev, {
                role: 'assistant',
                content: visibleAssistantErrorMessage(err, t),
                type: 'warning',
            }]);
            return;
        }

        const isRestoreOrUpgradeReject = Boolean(
            err?.restoreEpochMismatch
            || err?.reconciliationRequired
            || err?.payloadConflict
            || status === 426
            || detailCode === 'restore_epoch_mismatch'
            || detailCode === 'financial_intent_reconciliation_required'
            || detailCode === 'client_upgrade_required',
        );
        if (isRestoreOrUpgradeReject) {
            uncertainChallengeRef.current = null;
            applyActionPatch(targetDraft.action_id, {
                confirmation_eligible: false,
                confirmation_challenge: null,
                saved: false,
                executed: false,
            });
            setMessages(prev => [...prev, {
                role: 'assistant',
                content: visibleAssistantErrorMessage(err, t),
                type: 'warning',
            }]);
            return;
        }

        // A server-supplied state is a legitimate receipt (including the 409
        // already_executing / already_finished cancel outcomes). Keep it truthful
        // and never discard it because the transport also reported an error.
        if (serverData && typeof serverData === 'object' && serverData.state) {
            if (serverData.state !== 'uncertain') {
                uncertainChallengeRef.current = null;
            }
            const receipt = {
                state: serverData.state,
                confirmation_eligible: false,
                confirmation_challenge: null,
            };
            if ('saved' in serverData) receipt.saved = Boolean(serverData.saved);
            if ('executed' in serverData) receipt.executed = Boolean(serverData.executed);
            if ('execution_status' in serverData) receipt.execution_status = serverData.execution_status;
            if ('outcome_code' in serverData) receipt.outcome_code = serverData.outcome_code;
            if ('safe_error_code' in serverData) receipt.safe_error_code = serverData.safe_error_code;
            if ('already_executing' in serverData) receipt.already_executing = Boolean(serverData.already_executing);
            if ('already_finished' in serverData) receipt.already_finished = Boolean(serverData.already_finished);
            if ('cancelled' in serverData) receipt.cancelled = Boolean(serverData.cancelled);
            applyActionPatch(targetDraft.action_id, receipt);
            setMessages(prev => [...prev, {
                role: 'assistant',
                content: visibleAssistantErrorMessage(err, t),
                type: 'warning',
            }]);
            return;
        }

        // A timeout/transport cut after a possible write is uncertain, never a
        // success and never an automatic retry.
        if ((writeMayHaveStarted && (status == null || status >= 500))
            || lower.includes('uncertain') || lower.includes('unknown outcome')) {
            applyActionPatch(targetDraft.action_id, {
                state: 'uncertain',
                confirmation_eligible: false,
                confirmation_challenge: null,
            });
        }

        // Confirmed permission loss: purge the revoked view, drafts and opaque
        // selection instead of leaving revoked details on screen. The safe
        // server error detail is still shown as a receipt of what happened.
        if (isActionAccessRevoked(err)) {
            uncertainChallengeRef.current = null;
            revokeScope();
            // Keep only a non-sensitive status receipt so the disabled confirm
            // control stays truthful; no parameters, patient or challenge.
            setActiveDraft({
                action_id: targetDraft.action_id,
                draft_id: targetDraft.draft_id,
                tool_name: targetDraft.tool_name,
                version: targetDraft.version,
                state: 'revoked',
                parameters: {},
                missing_fields: [],
                warnings: [],
                duplicate_candidates: [],
                confirmation_eligible: false,
                confirmation_challenge: null,
                expires_at: null,
                saved: false,
                executed: false,
            });
            setMessages(prev => [...prev, {
                role: 'assistant',
                content: safeDetail || t('ai_chat.access_revoked'),
                type: 'error',
            }]);
            return;
        }

        if (status === 404 || status === 409) {
            uncertainChallengeRef.current = null;
            let nextState = targetDraft.state;
            if (lower.includes('expired')) nextState = 'expired';
            else if (lower.includes('cancelled')) nextState = 'cancelled';
            else if (lower.includes('superseded') || lower.includes('stale')) nextState = 'superseded';
            else if (lower.includes('conflict')) nextState = 'failed';
            else if (status === 404) nextState = 'cancelled';
            applyActionPatch(targetDraft.action_id, {
                state: nextState,
                confirmation_eligible: false,
                confirmation_challenge: null,
            });
        }

        setMessages(prev => [...prev, {
            role: 'assistant',
            content: visibleAssistantErrorMessage(err, t),
            type: status === 403 ? 'error' : 'warning'
        }]);
    }, [applyActionPatch, revokeScope, t]);

    const handleReviewDraft = useCallback(async () => {
        const current = activeDraftRef.current;
        if (!current || isActionLoading || actionInFlightRef.current || isLoading || isChatPendingRef.current) return;
        actionInFlightRef.current = true;
        const gen = draftGenRef.current;
        const actionSeq = ++actionSeqRef.current;
        const guard = captureGuard();
        setIsActionLoading(true);
        setNowMs(Date.now());
        try {
            const res = await getActionDraft(current.action_id);
            if (isActionStale(gen, actionSeq, guard)) return;
            const preview = unwrapApiData(res);
            if (preview && preview.action_id === current.action_id) {
                if (
                    preview.tool_name === 'create_payment'
                    && preview.state === 'succeeded'
                    && preview.saved === true
                    && preview.executed === true
                    && preview.execution_status === 'succeeded'
                ) {
                    uncertainChallengeRef.current = null;
                    const opId = buildAiPaymentOperationId({
                        actionId: preview.action_id,
                        draftId: preview.draft_id,
                        version: preview.version,
                        payloadDigest: preview.payload_digest,
                    });
                    const pending = getUnresolvedOperation(opId);
                    const knownEpoch = useTenantStore.getState?.()?.restoreEpoch;
                    if (
                        pending
                        && (typeof knownEpoch !== 'number' || pending.restoreEpoch === knownEpoch)
                    ) {
                        markOperationResolved(pending.entryKey, {
                            scope: { tenantId: pending.tenantId, userId: pending.userId },
                            idempotencyKey: pending.idempotencyKey,
                            restoreEpoch: pending.restoreEpoch,
                        });
                    }
                }
                // A refetch may only reissue authority for the action it read.
                applyActionPatch(current.action_id, {
                    ...preview,
                    group_id: preview.group_id ?? current.group_id ?? null,
                    step_index: preview.step_index ?? current.step_index ?? 0,
                });
            }
        } catch (err) {
            if (isActionStale(gen, actionSeq, guard)) return;
            logger.error('Action draft error', getSafeActionErrorMeta('review', err));
            handleActionError(err, current);
        } finally {
            releaseAction(actionSeq, guard);
        }
    }, [applyActionPatch, handleActionError, isActionLoading, isActionStale, isLoading, releaseAction]);

    const handleStartEditDraft = useCallback(() => {
        const current = activeDraftRef.current;
        if (!current || isActionLoading || actionInFlightRef.current || isLoading || isChatPendingRef.current) return;
        // Editing opens a new review; the previous confirmation is no longer valid.
        attemptKeyRef.current = { key: null, signature: null };
        uncertainChallengeRef.current = null;
        setEditedParams(getEditableDraftFields(current.parameters, current.missing_fields));
        setIsEditingDraft(true);
    }, [isActionLoading, isLoading]);

    const handleSaveEditDraft = useCallback(async () => {
        const current = activeDraftRef.current;
        if (!current || isActionLoading || actionInFlightRef.current || isLoading || isChatPendingRef.current) return;
        actionInFlightRef.current = true;
        const gen = draftGenRef.current;
        const actionSeq = ++actionSeqRef.current;
        const guard = captureGuard();
        setIsActionLoading(true);
        applyActionPatch(current.action_id, {
            confirmation_challenge: null,
            confirmation_eligible: false,
        });
        try {
            const nextParams = parseEditedDraftParameters(editedParams, current.parameters);
            const res = await patchActionDraft(current.action_id, {
                version: current.version,
                parameters: nextParams,
            });
            if (isActionStale(gen, actionSeq, guard)) return;
            const updated = unwrapApiData(res);
            if (updated?.action_id === current.action_id
                && Number(updated.version) > Number(current.version)
                && updated.draft_id && updated.draft_id !== current.draft_id) {
                // Only the server may issue the replacement version/challenge.
                // Until it does, the prior confirmation stays purged.
                const challenge = updated.confirmation_challenge || null;
                attemptKeyRef.current = { key: null, signature: null };
                uncertainChallengeRef.current = null;
                applyActionPatch(current.action_id, {
                    ...updated,
                    confirmation_challenge: challenge,
                    confirmation_eligible: Boolean(updated.confirmation_eligible) && Boolean(challenge),
                    saved: false,
                    executed: false,
                    execution_status: updated.execution_status ?? null,
                });
                setIsEditingDraft(false);
            }
        } catch (err) {
            if (isActionStale(gen, actionSeq, guard)) return;
            logger.error('Action draft error', getSafeActionErrorMeta('patch', err));
            handleActionError(err, current);
        } finally {
            releaseAction(actionSeq, guard);
        }
    }, [applyActionPatch, editedParams, handleActionError, isActionLoading, isActionStale, isLoading, releaseAction]);

    const dispatchConfirmDraft = useCallback(async (current, activeChallenge) => {
        actionInFlightRef.current = true;
        const gen = draftGenRef.current;
        const actionSeq = ++actionSeqRef.current;
        const guard = captureGuard();
        const isFinancial = current.tool_name === 'create_payment';
        const opId = isFinancial
            ? buildAiPaymentOperationId({
                actionId: current.action_id,
                draftId: current.draft_id,
                version: current.version,
                payloadDigest: current.payload_digest,
            })
            : null;
        const sig = `${current.action_id}:${current.version}:${activeChallenge}`;
        const existingUnresolved = opId ? getUnresolvedOperation(opId) : null;
        const idemKey = existingUnresolved?.idempotencyKey
            || (attemptKeyRef.current.signature === sig && attemptKeyRef.current.key
                ? attemptKeyRef.current.key
                : generateIdempotencyKey());
        attemptKeyRef.current = { key: idemKey, signature: sig };
        if (isFinancial) {
            uncertainChallengeRef.current = {
                actionId: current.action_id,
                draftId: current.draft_id,
                version: current.version,
                challenge: activeChallenge,
                operationId: opId,
            };
        }

        const confirmPayload = {
            version: current.version,
            challenge: activeChallenge,
            idempotency_key: idemKey,
        };
        if (isFinancial) {
            attachAiFinancialOpOptions(confirmPayload, {
                toolName: 'create_payment',
                financial: true,
                draftId: current.draft_id,
                payloadDigest: current.payload_digest,
                patientId: current.patient_id,
                operationId: opId,
            });
        }

        setIsActionLoading(true);
        try {
            const res = await confirmActionDraft(current.action_id, confirmPayload);
            if (isActionStale(gen, actionSeq, guard)) return;
            const result = unwrapApiData(res);
            const claimsSaved = result?.saved === true || result?.executed === true
                || result?.state === 'succeeded' || result?.execution_status === 'succeeded';
            const isActuallySaved = isAuthoritativeSavedReceipt(result, current);
            const receiptUnverified = claimsSaved && !isActuallySaved;
            const state = receiptUnverified ? 'uncertain' : (result?.state || current.state);
            if (isActuallySaved || state !== 'uncertain') {
                uncertainChallengeRef.current = null;
            }
            applyActionPatch(current.action_id, {
                state,
                saved: isActuallySaved,
                executed: isActuallySaved,
                execution_status: receiptUnverified ? 'uncertain' : (result?.execution_status || 'execution_deferred'),
                outcome: result?.outcome ?? null,
                outcome_code: result?.outcome_code ?? null,
                safe_error_code: result?.safe_error_code ?? null,
                execution_id: isActuallySaved ? result.execution_id : null,
                target_entity_type: isActuallySaved ? result.target_entity_type : null,
                target_entity_id: isActuallySaved ? result.target_entity_id : null,
                confirmed_at: result?.completed_at ?? current.confirmed_at ?? null,
                confirmation_eligible: false,
                confirmation_challenge: null,
                current_patient_due: isActuallySaved && current.tool_name === 'create_payment'
                    ? null
                    : current.current_patient_due,
            });
            setMessages(prev => [...prev, {
                role: 'assistant',
                content: receiptUnverified
                    ? t('ai_chat.action_draft.states.uncertain', { defaultValue: 'Execution outcome uncertain' })
                    : (isActuallySaved && result.message) || visibleAssistantErrorMessage(
                        result, t, 'ai_chat.action_draft.states.execution_deferred',
                    ),
                type: isActuallySaved ? 'success' : 'warning',
                ...(current.tool_name === 'create_patient' ? { providerExcluded: true } : {}),
            }]);
            if (isActuallySaved) {
                // T033: only a verified domain commit reaches this point. The
                // plan uses authoritative receipt ids, never draft parameters,
                // and the current owner/context scope decides which patient's
                // view may be refreshed. No global refetch is performed.
                const plan = planSavedActionInvalidations({
                    result,
                    draft: current,
                    scope: {
                        ownerKey,
                        contextKind: context.kind,
                        contextPatientId: context.patientId,
                    },
                });
                invalidateSavedActionQueries(queryClient, plan, ownerKey);
            }
        } catch (err) {
            if (isActionStale(gen, actionSeq, guard)) return;
            logger.error('Action draft error', getSafeActionErrorMeta('confirm', err));
            handleActionError(err, current, true);
        } finally {
            releaseAction(actionSeq, guard);
        }
    }, [applyActionPatch, context.kind, context.patientId, handleActionError, isActionStale, ownerKey, queryClient, releaseAction, t]);

    const handleConfirmDraft = useCallback(async () => {
        const current = activeDraftRef.current;
        const currentNow = Date.now();
        setNowMs(currentNow);
        if (!current || isActionLoading || actionInFlightRef.current || isLoading || isChatPendingRef.current) return;
        if (deriveActionOutcome(current, currentNow) !== 'ready'
            || !current.confirmation_eligible
            || !current.confirmation_challenge
            || !isStepConfirmable(current)) {
            return;
        }
        await dispatchConfirmDraft(current, current.confirmation_challenge);
    }, [dispatchConfirmDraft, isActionLoading, isLoading]);

    const handleRetryUncertainPaymentConfirm = useCallback(async () => {
        const current = activeDraftRef.current;
        if (!current || current.tool_name !== 'create_payment') return;
        if (isActionLoading || actionInFlightRef.current || isLoading || isChatPendingRef.current) return;
        const opId = buildAiPaymentOperationId({
            actionId: current.action_id,
            draftId: current.draft_id,
            version: current.version,
            payloadDigest: current.payload_digest,
        });
        const retained = uncertainChallengeRef.current;
        if (
            !retained
            || retained.operationId !== opId
            || retained.actionId !== current.action_id
            || retained.draftId !== current.draft_id
            || Number(retained.version) !== Number(current.version)
            || !retained.challenge
        ) {
            return;
        }
        const unresolved = getUnresolvedOperation(opId);
        const knownEpoch = useTenantStore.getState?.()?.restoreEpoch;
        if (
            !unresolved
            || (typeof knownEpoch === 'number' && Number.isInteger(knownEpoch) && unresolved.restoreEpoch !== knownEpoch)
        ) {
            return;
        }
        await dispatchConfirmDraft(current, retained.challenge);
    }, [dispatchConfirmDraft, isActionLoading, isLoading]);

    const handleCancelDraft = useCallback(async () => {
        const current = activeDraftRef.current;
        if (!current || isActionLoading || actionInFlightRef.current || isLoading || isChatPendingRef.current) return;
        actionInFlightRef.current = true;
        const gen = draftGenRef.current;
        const actionSeq = ++actionSeqRef.current;
        const guard = captureGuard();
        const cancelKey = generateIdempotencyKey();
        setIsActionLoading(true);
        try {
            const res = await cancelActionDraft(current.action_id, {
                version: current.version,
                idempotency_key: cancelKey,
            });
            if (isActionStale(gen, actionSeq, guard)) return;
            const result = unwrapApiData(res);
            const nextState = result?.state || 'cancelled';
            const wasNotCancelled = Boolean(result?.already_executing || result?.already_finished
                || nextState === 'executing' || nextState === 'succeeded');
            attemptKeyRef.current = { key: null, signature: null };
            uncertainChallengeRef.current = null;
            setIsEditingDraft(false);
            applyActionPatch(current.action_id, {
                state: nextState,
                cancelled: Boolean(result?.cancelled),
                already_executing: Boolean(result?.already_executing),
                already_finished: Boolean(result?.already_finished),
                confirmation_eligible: false,
                confirmation_challenge: null,
            });
            setMessages(prev => [...prev, {
                role: 'assistant',
                content: result?.message || t(`ai_chat.action_draft.states.${nextState}`, { defaultValue: nextState }),
                type: wasNotCancelled ? 'warning' : 'info',
                ...(current.tool_name === 'create_patient' ? { providerExcluded: true } : {}),
            }]);
        } catch (err) {
            if (isActionStale(gen, actionSeq, guard)) return;
            logger.error('Action draft error', getSafeActionErrorMeta('cancel', err));
            handleActionError(err, current);
        } finally {
            releaseAction(actionSeq, guard);
        }
    }, [applyActionPatch, handleActionError, isActionLoading, isActionStale, isLoading, releaseAction, t]);

    // T030 scoped history picker. Opening (or revalidating) a conversation
    // always goes through an authorized detail read; only an id that passes
    // the current owner/context scope check is ever rendered.
    const handleSelectConversation = useCallback(async (event) => {
        const id = event.target.value;
        const isNew = id === '__new__';
        if (!isNew && !conversationList.some((item) => item.id === id)) return;
        const guard = captureGuard();
        if (!isCurrentRef.current(guard) || isScopeBlocked()) return;

        const seq = ++loadSeqRef.current;
        sendSeqRef.current += 1;
        draftGenRef.current += 1;
        actionSeqRef.current += 1;
        isChatPendingRef.current = false;
        actionInFlightRef.current = false;
        conversationIdRef.current = null;
        creationAllowedRef.current = isNew;
        attemptKeyRef.current = { key: null, signature: null };
        stopListening();
        setInput('');
        setActiveDraft(null);
        setDraftList([]);
        setActionGroups([]);
        setIsEditingDraft(false);
        setEditedParams({});
        setIsActionLoading(false);
        setSelectedConversationId(null);
        setMessages(isNew ? greetingMessage(tRef.current, { speechSupported }) : []);
        setReady(isNew);
        setIsLoading(!isNew);
        if (isNew) {
            useAssistantPanelStore.getState().forgetConversation(scopeKey);
            return;
        }
        try {
            const res = await getConversation(id);
            if (seq !== loadSeqRef.current || !isCurrentRef.current(guard)) return;
            const detail = res?.data;
            if (!conversationMatchesScope(detail, context)) {
                // The server returned a conversation outside this scope: fail
                // closed and purge rather than rendering anything from it.
                revokeScope();
                return;
            }
            useAssistantPanelStore.getState().clearScopeRevoked(scopeKey);
            conversationIdRef.current = detail.id;
            setSelectedConversationId(detail.id);
            selectConversation(scopeKey, detail.id);
            setActiveDraft(null);
            setDraftList([]);
            setActionGroups([]);
            setIsEditingDraft(false);
            setEditedParams({});
            const restored = messagesFromDetail(detail);
            setMessages(restored.length > 0 ? restored : greetingMessage(tRef.current, { speechSupported }));
            setReady(true);
        } catch (err) {
            if (seq !== loadSeqRef.current || !isCurrentRef.current(guard)) return;
            logger.error('AI conversation history error', getSafeActionErrorMeta('history_pick', err));
            if (isAccessRevokedError(err)) {
                revokeScope();
            } else {
                setMessages([{
                    role: 'assistant',
                    content: tRef.current('ai_chat.history_error'),
                    type: 'warning',
                }]);
                setReady(true);
            }
        } finally {
            if (seq === loadSeqRef.current) setIsLoading(false);
        }
    }, [context, conversationList, isScopeBlocked, revokeScope, scopeKey, selectConversation, setReady, stopListening, speechSupported]);

    // Sync transcript to input only while the current scope is ready and
    // authorized. Late voice results never leak into a rebound/revoked scope.
    useEffect(() => {
        if (isListening && isOpen && historyReadyRef.current && !isScopeBlocked()) {
            setInput(transcript);
        }
    }, [transcript, isListening, isOpen, isScopeBlocked]);
    // Auto-scroll to bottom
    useEffect(() => {
        messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
    }, [messages, activeDraft]);
    // Focus moves into the panel on open, and back to the launcher that
    // opened it on close (general launcher, patient chart or appointment).
    useEffect(() => {
        if (isOpen) {
            panelRef.current?.focus?.({ preventScroll: true });
            inputRef.current?.focus();
        }
    }, [isOpen, contextKey]);
    useEffect(() => {
        if (isOpen) return;
        const target = returnFocus?.current;
        if (target && typeof target.focus === 'function' && document.contains(target)) {
            target.focus({ preventScroll: true });
        }
    }, [isOpen, returnFocus]);

    // Quick action handler - transmits the exact query to backend
    const handleQuickAction = (displayLabel, queryText) => {
        const guard = captureGuard();
        setInput(queryText);
        setTimeout(() => {
            if (inputRef.current && isCurrentRef.current(guard)) {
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
    // Tab cycles through the dock controls. Escape closes the dock and
    // returns focus to its launcher so keyboard users can resume the page.
    const handlePanelKeyDown = useCallback((event) => {
        if (event.key === 'Escape') {
            event.preventDefault();
            panelClose();
            return;
        }
        if (event.key !== 'Tab') return;
        const root = panelRef.current;
        if (!root) return;
        const focusable = Array.from(root.querySelectorAll(
            'button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
        )).filter((element) => element.getAttribute('aria-hidden') !== 'true');
        if (focusable.length === 0) {
            event.preventDefault();
            root.focus({ preventScroll: true });
            return;
        }
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (event.shiftKey && (document.activeElement === first || document.activeElement === root)) {
            event.preventDefault();
            last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
            event.preventDefault();
            first.focus();
        }
    }, [panelClose]);
    const getMessageStyle = (type) => {
        switch (type) {
            case 'error': return 'bg-red-50 dark:bg-red-900/20 border-red-200 dark:border-red-800';
            case 'warning': return 'bg-amber-50 dark:bg-amber-900/20 border-amber-200 dark:border-amber-800';
            case 'success': return 'bg-emerald-50 dark:bg-emerald-900/20 border-emerald-200 dark:border-emerald-800';
            default: return 'bg-surface border-border';
        }
    };

    const handleFloatingLauncher = () => {
        if (isOpen) {
            panelClose();
            return;
        }
        panelOpen({ context: GENERAL_CONTEXT, ownerKey, returnFocus: floatingLauncherRef });
    };
    const handleSwitchToGeneral = () => {
        panelOpen({ context: GENERAL_CONTEXT, ownerKey, returnFocus: patientSwitchRef });
    };
    const handleSwitchToPatient = (event) => {
        const patientId = Number(event.target.value);
        if (!Number.isFinite(patientId) || patientId <= 0) {
            handleSwitchToGeneral();
            return;
        }
        panelOpen({
            context: {
                kind: 'patient',
                patientId,
                source: 'patient_switch',
                sourceRefs: [{ kind: 'patient', id: patientId }],
            },
            ownerKey,
            returnFocus: patientSwitchRef,
        });
    };

    // Never paint stale PHI in the frame between a scope change and the layout
    // effect that wipes local state.
    const scopeIsCurrent = messagesEpochRef.current === epoch;
    const isDraftBusy = isActionLoading || isLoading;
    // The single truthful outcome for the card: server receipt first, local
    // clock only turns a still-ready draft into `expired`.
    const effectiveDraftState = deriveActionOutcome(activeDraft, nowMs);
    const activePaymentOperationId = activeDraft?.tool_name === 'create_payment'
        ? buildAiPaymentOperationId({
            actionId: activeDraft.action_id,
            draftId: activeDraft.draft_id,
            version: activeDraft.version,
            payloadDigest: activeDraft.payload_digest,
        })
        : null;
    const allFencedAiPaymentOps = useFencedOperations({ operation: AI_PAYMENT_CONFIRM_OPERATION });
    const fencedOpsForActiveDraft = activePaymentOperationId
        ? allFencedAiPaymentOps.filter((entry) => entry.operationId === activePaymentOperationId)
        : [];
    const activeUnresolvedForPayment = activePaymentOperationId
        ? getUnresolvedOperation(activePaymentOperationId)
        : null;
    const knownTenantRestoreEpoch = useTenantStore.getState?.()?.restoreEpoch;
    const activeUnresolvedMatchesEpoch = Boolean(
        activeUnresolvedForPayment
        && (
            typeof knownTenantRestoreEpoch !== 'number'
            || !Number.isInteger(knownTenantRestoreEpoch)
            || activeUnresolvedForPayment.restoreEpoch === knownTenantRestoreEpoch
        ),
    );
    const retainedUncertain = uncertainChallengeRef.current;
    const canRetryUncertainPayment = Boolean(
        activeDraft?.tool_name === 'create_payment'
        && effectiveDraftState === 'uncertain'
        && fencedOpsForActiveDraft.length === 0
        && activeUnresolvedMatchesEpoch
        && retainedUncertain
        && retainedUncertain.operationId === activePaymentOperationId
        && retainedUncertain.actionId === activeDraft.action_id
        && retainedUncertain.draftId === activeDraft.draft_id
        && Number(retainedUncertain.version) === Number(activeDraft.version)
        && Boolean(retainedUncertain.challenge)
        && !isDraftBusy
        && !isAiSurfaceBlocked
        && !isAiWritersPaused,
    );
    const canConfirmDraft = Boolean(
        activeDraft
        && effectiveDraftState === 'ready'
        && fencedOpsForActiveDraft.length === 0
        && activeDraft.confirmation_eligible
        && activeDraft.confirmation_challenge
        && isStepConfirmable(activeDraft)
        && !isEditingDraft
        && !isDraftBusy
        && !isAiSurfaceBlocked
        && !isAiWritersPaused
    );
    // A started execution is never promised as cancellable; Review retrieves
    // its result instead.
    const canEditOrCancelDraft = Boolean(
        activeDraft
        && ['ready', 'collecting'].includes(effectiveDraftState)
        && !isDraftBusy
    );
    const canEditDraft = canEditOrCancelDraft && !isAiSurfaceBlocked && !isAiWritersPaused;
    const canCancelDraft = canEditOrCancelDraft && !isAiGloballyDisabled;
    const paramEntries = activeDraft && activeDraft.parameters && typeof activeDraft.parameters === 'object'
        ? Object.entries(activeDraft.parameters).filter(([key]) => !key.startsWith('snapshot_'))
        : [];

    // Join the server's group projection with the live per-draft state so a
    // succeeded step, a failed step and a blocked dependent stay independent.
    const visibleGroups = scopeIsCurrent ? actionGroups.map((group) => {
        const steps = group.steps.map((step) => {
            const live = draftList.find((draft) => draft.action_id === step.action_id || draft.draft_id === step.draft_id)
                || (activeDraft && (activeDraft.action_id === step.action_id || activeDraft.draft_id === step.draft_id)
                    ? activeDraft
                    : null);
            const merged = live ? { ...step, ...live } : step;
            return { ...merged, outcome: deriveActionOutcome(merged, nowMs) };
        });
        return { ...group, steps, displayStatus: deriveGroupStatus(steps, group.status) };
    }) : [];
    const visibleMessages = scopeIsCurrent ? messages : [];
    const visibleDraft = scopeIsCurrent ? activeDraft : null;
    const scopeBlocked = Boolean(revokedScopes[scopeKey]);
    // Explicit direction on the dialog shell; content fragments already use
    // dir="auto" so mixed Arabic/English patient data stays readable.
    const uiDir = String(i18n?.language || 'ar').toLowerCase().startsWith('ar') ? 'rtl' : 'ltr';
    // Keep the field focusable during history bootstrap: submissions are
    // suppressed in handleSend, not by stealing focus from the owner.
    const inputDisabled = isLoading || isQuotaExhausted || isAiSurfaceBlocked;

    return (
        <>
            {/* Floating Button */}
            <button
                ref={floatingLauncherRef}
                type="button"
                data-testid="assistant-floating-launcher"
                aria-label={t('ai_chat.toggle_assistant', { defaultValue: 'فتح أو إغلاق المساعد / Toggle assistant' })}
                onClick={handleFloatingLauncher}
                className={`fixed bottom-[max(1.5rem,env(safe-area-inset-bottom))] z-50 flex h-12 w-12 items-center justify-center rounded-full shadow-medium transition-colors duration-fast end-6 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/40 ${isOpen
                    ? 'bg-slate-700 hover:bg-slate-800 text-white'
                    : 'bg-primary-700 hover:bg-primary-800 text-white'
                    }`}
            >
                {isOpen ? (
                    <X size={20} aria-hidden="true" />
                ) : (
                    <Bot size={20} aria-hidden="true" />
                )}
            </button>
            {/* Chat Window */}
            {isOpen && (
                <div
                    ref={panelRef}
                    role="dialog"
                    aria-labelledby="ai-assistant-title"
                    dir={uiDir}
                    onKeyDown={handlePanelKeyDown}
                    data-testid="assistant-panel"
                    data-history-ready={historyReady ? 'true' : 'false'}
                    data-dir={uiDir}
                    tabIndex={-1}
                    className="fixed bottom-[max(6rem,env(safe-area-inset-bottom))] z-50 w-96 max-w-[calc(100vw-3rem)] h-[500px] max-h-[70vh] bg-surface-elevated rounded-overlay shadow-high border border-border flex flex-col overflow-hidden end-6"
                >
                    {/* Header */}
                    <div className="bg-surface border-b border-border px-4 py-3 flex items-center gap-3">
                        <div className="bg-primary/10 text-primary-700 dark:text-primary-300 rounded-control w-9 h-9 flex items-center justify-center shrink-0">
                            <Bot size={18} aria-hidden="true" />
                        </div>
                        <div className="flex-1 min-w-0">
                            <h3 id="ai-assistant-title" className="text-sm font-semibold text-text-primary truncate">{t('ai_chat.title')}</h3>
                            {aiQuota && aiQuota.daily_limit > 0 && aiQuota.remaining_quota != null ? (
                                <p className="text-text-secondary text-xs tabular-nums">
                                    {t('ai_chat.quota_status', {
                                        remaining: aiQuota.remaining_quota ?? 0,
                                        total: aiQuota.daily_limit,
                                        defaultValue: `المتبقي اليوم: ${aiQuota.remaining_quota ?? 0} من ${aiQuota.daily_limit}`
                                    })}
                                </p>
                            ) : (
                                <p className="text-text-secondary text-xs truncate">{aiQuota && aiQuota.remaining_quota == null ? t('ai_chat.quota_unavailable', { defaultValue: 'Quota unavailable / الحصة غير متاحة' }) : t('ai_chat.subtitle')}</p>
                            )}
                        </div>
                        {isListening && (
                            <div className="flex items-center gap-1 bg-red-600 text-white px-2 py-1 rounded-full text-xs">
                                <Mic size={12} aria-hidden="true" />
                                <span>{t('ai_chat.listening')}</span>
                            </div>
                        )}
                        {/* TTS Toggle */}
                        <button
                            type="button"
                            onClick={() => setTtsEnabled(!ttsEnabled)}
                            className={`p-2 rounded-control border transition-colors duration-fast ${ttsEnabled ? 'border-emerald-600 bg-emerald-600 text-white' : 'border-border bg-surface-subtle text-text-secondary hover:bg-surface-hover hover:text-text-primary'}`}
                            aria-label={ttsEnabled ? t('ai_chat.toggle_sound_off') : t('ai_chat.toggle_sound_on')}
                            title={ttsEnabled ? t('ai_chat.toggle_sound_off') : t('ai_chat.toggle_sound_on')}
                        >
                            {ttsEnabled ? <Volume2 size={16} /> : <VolumeX size={16} />}
                        </button>
                        <button
                            type="button"
                            data-testid="assistant-panel-close"
                            aria-label={t('ai_chat.close_assistant')}
                            onClick={panelClose}
                            className="p-2 rounded-control border border-border bg-surface-subtle text-text-secondary hover:bg-surface-hover hover:text-text-primary transition-colors duration-fast"
                        >
                            <X size={16} />
                        </button>
                    </div>
                    {/* Context is explicit and never inferred from model output. */}
                    <div className="flex flex-wrap items-center gap-2 border-b border-border bg-surface-subtle px-3 py-2 text-xs">
                        <span
                            data-testid="assistant-context-label"
                            className={`rounded-control px-2 py-1 font-medium tabular-nums ${context.kind === 'patient'
                                ? 'bg-primary/10 text-primary-700 dark:text-primary-300'
                                : 'bg-surface border border-border text-text-secondary'}`}
                        >
                            {context.kind === 'patient'
                                ? `${t('ai_chat.context_patient')} #${context.patientId}`
                                : t('ai_chat.context_general')}
                        </span>
                        <label className="flex min-w-0 flex-1 items-center gap-1 text-text-secondary">
                            <span className="shrink-0">{t('ai_chat.patient_switch_label')}</span>
                            <select
                                ref={patientSwitchRef}
                                data-testid="assistant-patient-switch"
                                aria-label={t('ai_chat.patient_switch_label')}
                                value={context.kind === 'patient' ? String(context.patientId) : ''}
                                onChange={handleSwitchToPatient}
                                className="min-w-0 flex-1 rounded-control border border-border bg-surface px-2 py-1 text-xs text-text-primary"
                            >
                                <option value="">{t('ai_chat.no_patient')}</option>
                                {patients.map((patient) => (
                                    <option key={patient.id} value={String(patient.id)}>#{patient.id} · {patient.name}</option>
                                ))}
                            </select>
                        </label>
                        <button
                            type="button"
                            data-testid="assistant-context-general"
                            onClick={handleSwitchToGeneral}
                            className="rounded-control border border-border bg-surface px-2 py-1 font-medium text-text-secondary hover:bg-surface-hover hover:text-text-primary transition-colors"
                        >
                            {t('ai_chat.context_general')}
                        </button>
                    </div>
                    {/* Bounded, scoped history picker. Opening any entry is
                        revalidated against the server detail endpoint. */}
                    {conversationList.length > 0 && (
                        <div className="flex items-center gap-2 border-b border-border bg-surface px-3 py-2 text-xs">
                            <label className="flex min-w-0 flex-1 items-center gap-1 text-text-secondary">
                                <span className="shrink-0">{t('ai_chat.conversation_history')}</span>
                                <select
                                    data-testid="assistant-conversation-picker"
                                    aria-label={t('ai_chat.conversation_history')}
                                    value={selectedConversationId || '__new__'}
                                    onChange={handleSelectConversation}
                                    className="min-w-0 flex-1 rounded-control border border-border bg-surface px-2 py-1 text-xs text-text-primary"
                                >
                                    {conversationList.slice(0, 50).map((item) => (
                                        <option key={item.id} value={item.id}>
                                            {t('ai_chat.conversation_label', {
                                                id: item.id,
                                                date: item.updated_at || item.last_message_at || item.created_at || '',
                                            })}
                                        </option>
                                    ))}
                                    <option value="__new__">{t('ai_chat.new_conversation')}</option>
                                </select>
                            </label>
                        </div>
                    )}
                    {/* Rollout & Safe Kill-Switch Banner (T039) */}
                    {(isAiGloballyDisabled || isAiRolloutDisabled || isAiWritersPaused) && (
                        <div
                            data-testid="ai-rollout-banner"
                            data-rollout-state={
                                isAiGloballyDisabled
                                    ? 'globally_disabled'
                                    : isAiRolloutDisabled
                                        ? 'rollout_disabled'
                                        : 'writers_paused'
                            }
                            className="bg-amber-50 dark:bg-amber-950/30 border-b border-amber-200 dark:border-amber-800/60 px-3 py-1.5 text-center text-xs text-amber-800 dark:text-amber-300 font-medium"
                        >
                            {isAiGloballyDisabled
                                ? t('ai_chat.rollout.globally_disabled')
                                : isAiRolloutDisabled
                                    ? t('ai_chat.rollout.rollout_disabled')
                                    : aiQuota?.read_only
                                        ? t('ai_chat.rollout.read_only')
                                        : t('ai_chat.rollout.writers_paused')}
                        </div>
                    )}
                    {/* Quota Exhausted Warning (inference disabled; local draft review/confirm/edit/cancel remain available below) */}
                    {isQuotaExhausted && (
                        <div className="bg-amber-50 dark:bg-amber-950/30 border-b border-amber-200 dark:border-amber-800/60 px-3 py-1.5 text-center text-xs text-amber-800 dark:text-amber-300 font-medium">
                            {t('ai_chat.quota_exhausted', {
                                timezone: aiQuota.timezone || 'Africa/Cairo',
                                defaultValue: `تم استهلاك الحصة اليومية بالكامل. تتجدد الحصة تلقائياً عند منتصف الليل (${aiQuota.timezone || 'Africa/Cairo'})`
                            })}
                        </div>
                    )}
                    {/* Quick Actions */}
                    <div className="px-3 py-2 border-b border-border bg-surface flex gap-1.5 overflow-x-auto">
                        <button
                            type="button"
                            disabled={inputDisabled || scopeBlocked}
                            onClick={() => handleQuickAction(t('ai_chat.quick_actions.appointments'), t('ai_chat.quick_queries.appointments'))}
                            className="flex items-center gap-1.5 px-2.5 py-1.5 bg-surface-subtle border border-border text-text-secondary rounded-control text-xs font-medium whitespace-nowrap hover:bg-surface-hover hover:text-text-primary transition-colors duration-fast disabled:opacity-50"
                        >
                            <Calendar size={12} aria-hidden="true" />
                            <span>{t('ai_chat.quick_actions.appointments')}</span>
                        </button>
                        <button
                            type="button"
                            disabled={inputDisabled || scopeBlocked}
                            onClick={() => handleQuickAction(t('ai_chat.quick_actions.debtors'), t('ai_chat.quick_queries.debtors'))}
                            className="flex items-center gap-1.5 px-2.5 py-1.5 bg-surface-subtle border border-border text-text-secondary rounded-control text-xs font-medium whitespace-nowrap hover:bg-surface-hover hover:text-text-primary transition-colors duration-fast disabled:opacity-50"
                        >
                            <DollarSign size={12} aria-hidden="true" />
                            <span>{t('ai_chat.quick_actions.debtors')}</span>
                        </button>
                        <button
                            type="button"
                            disabled={inputDisabled || scopeBlocked}
                            onClick={() => handleQuickAction(t('ai_chat.quick_actions.staff'), t('ai_chat.quick_queries.staff'))}
                            className="flex items-center gap-1.5 px-2.5 py-1.5 bg-surface-subtle border border-border text-text-secondary rounded-control text-xs font-medium whitespace-nowrap hover:bg-surface-hover hover:text-text-primary transition-colors duration-fast disabled:opacity-50"
                        >
                            <Users size={12} aria-hidden="true" />
                            <span>{t('ai_chat.quick_actions.staff')}</span>
                        </button>
                        <button
                            type="button"
                            disabled={inputDisabled || scopeBlocked}
                            onClick={() => handleQuickAction(t('ai_chat.quick_actions.clinic'), t('ai_chat.quick_queries.clinic'))}
                            className="flex items-center gap-1.5 px-2.5 py-1.5 bg-surface-subtle border border-border text-text-secondary rounded-control text-xs font-medium whitespace-nowrap hover:bg-surface-hover hover:text-text-primary transition-colors duration-fast disabled:opacity-50"
                        >
                            <Building2 size={12} aria-hidden="true" />
                            <span>{t('ai_chat.quick_actions.clinic')}</span>
                        </button>
                        {/* Medical Scribe Mode Toggle (requires browser speech recognition) */}
                        {speechSupported && (
                            <button
                                type="button"
                                onClick={() => setScribeMode(!scribeMode)}
                                className={`flex items-center gap-1.5 px-2.5 py-1.5 rounded-control border text-xs font-medium whitespace-nowrap transition-colors duration-fast ${scribeMode
                                    ? 'border-red-700 bg-red-700 text-white'
                                    : 'border-border bg-surface-subtle text-text-secondary hover:bg-surface-hover hover:text-text-primary'
                                    }`}
                                aria-label={t('ai_chat.scribe_mode.tooltip')}
                                aria-pressed={scribeMode ? 'true' : 'false'}
                                title={t('ai_chat.scribe_mode.tooltip')}
                            >
                                <FileEdit size={12} aria-hidden="true" />
                                <span>{scribeMode ? t('ai_chat.scribe_mode.button_active') : t('ai_chat.scribe_mode.button_inactive')}</span>
                            </button>
                        )}
                    </div>
                    {/* Scribe Mode Banner */}
                    {scribeMode && (
                        <div className="px-3 py-2 bg-red-700 text-white text-xs flex items-center justify-between gap-2">
                            <span>{t('ai_chat.scribe_mode.banner')}</span>
                            <button
                                type="button"
                                onClick={() => setScribeMode(false)}
                                className="px-2 py-0.5 bg-white/15 rounded-control hover:bg-white/25 shrink-0 font-medium"
                            >
                                {t('ai_chat.scribe_mode.stop')}
                            </button>
                        </div>
                    )}
                    {/* Messages */}
                    <div
                        role="log"
                        aria-live="polite"
                        aria-label={t('ai_chat.messages_label', { defaultValue: 'Assistant messages' })}
                        data-testid="assistant-message-log"
                        className="flex-1 overflow-y-auto p-4 space-y-3 bg-background"
                    >
                        {visibleMessages.map((msg, idx) => (
                            <div key={idx} className={`flex ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}>
                                <div className={`max-w-[85%] ${msg.role === 'user'
                                    ? 'bg-primary-700 text-white rounded-card rounded-be-sm'
                                    : `${getMessageStyle(msg.type)} border rounded-card rounded-bs-sm`
                                    } p-3`}>
                                    {msg.role === 'assistant' && (
                                        <div className="flex items-center gap-1.5 mb-1.5 text-primary-700 dark:text-primary-300">
                                            <Bot size={14} aria-hidden="true" />
                                            <span className="text-xs font-semibold">{t('ai_chat.chat.assistant_label')}</span>
                                        </div>
                                    )}
                                    <div className={`text-sm whitespace-pre-wrap leading-relaxed ${msg.role === 'user' ? '' : 'text-text-primary'}`}>
                                        {msg.content.split('**').map((part, i) =>
                                            i % 2 === 1 ? <strong key={i}>{part}</strong> : part
                                        )}
                                    </div>
                                    {/* T032: server-owned source provenance for read results */}
                                    {msg.provenance && (
                                        <div
                                            data-testid="ai-read-provenance"
                                            dir="auto"
                                            className="mt-2 pt-2 border-t border-border text-[11px] text-text-muted space-y-0.5 tabular-nums"
                                        >
                                            {msg.provenance.source && (
                                                <div>{t('ai_chat.provenance.source')}: {msg.provenance.source}</div>
                                            )}
                                            {msg.provenance.period && (
                                                <div>{t('ai_chat.provenance.period')}: {typeof msg.provenance.period === 'string'
                                                    ? msg.provenance.period
                                                    : Object.values(msg.provenance.period).filter(Boolean).join(' / ')}</div>
                                            )}
                                            {msg.provenance.policy && (
                                                <div>{t('ai_chat.provenance.policy')}: {msg.provenance.policy}</div>
                                            )}
                                            {msg.provenance.retrievedAt && (
                                                <div>{t('ai_chat.provenance.retrieved_at')}: {msg.provenance.retrievedAt}</div>
                                            )}
                                            {(msg.provenance.missing?.length > 0 || msg.provenance.redacted?.length > 0 || msg.provenance.unavailable?.length > 0) && (
                                                <div className="flex flex-wrap gap-2">
                                                    {msg.provenance.missing?.length > 0 && (
                                                        <span>{t('ai_chat.provenance.missing')}: {msg.provenance.missing.join(', ')}</span>
                                                    )}
                                                    {msg.provenance.redacted?.length > 0 && (
                                                        <span>{t('ai_chat.provenance.redacted')}: {msg.provenance.redacted.join(', ')}</span>
                                                    )}
                                                    {msg.provenance.unavailable?.length > 0 && (
                                                        <span>{t('ai_chat.provenance.unavailable')}: {msg.provenance.unavailable.join(', ')}</span>
                                                    )}
                                                </div>
                                            )}
                                        </div>
                                    )}
                                    {/* Smart Suggestions */}
                                    {msg.suggestions && msg.suggestions.length > 0 && (
                                        <div className="mt-2.5 pt-2 border-t border-border flex flex-wrap gap-1.5">
                                            {msg.suggestions.map((suggestion, si) => (
                                                <button
                                                    type="button"
                                                    key={si}
                                                    disabled={inputDisabled || scopeBlocked}
                                                    onClick={() => handleQuickAction(suggestion, suggestion)}
                                                    className="text-xs px-2.5 py-1 bg-surface-subtle border border-border text-text-secondary rounded-control hover:bg-surface-hover hover:text-text-primary transition-colors duration-fast disabled:opacity-50"
                                                >
                                                    {suggestion}
                                                </button>
                                            ))}
                                        </div>
                                    )}
                                </div>
                            </div>
                        ))}
                        {/* T031: each grouped step keeps its own canonical ids, version,
                            challenge, dependency verdict and truthful outcome. */}
                        {visibleGroups.map((group) => (
                            <div
                                key={group.group_id}
                                data-testid="action-draft-group"
                                data-group-status={group.displayStatus}
                                dir="auto"
                                className="border border-border bg-surface rounded-card p-3 text-xs space-y-2 text-start"
                            >
                                <div className="flex items-center justify-between gap-2 font-semibold text-text-primary">
                                    <span>{t('ai_chat.action_draft.group_title', { defaultValue: 'Grouped actions' })}</span>
                                    <span data-testid="action-group-status" className="rounded-control bg-surface-subtle border border-border px-2 py-0.5 font-medium text-text-secondary">
                                        {t(`ai_chat.action_draft.group_status.${group.displayStatus}`, { defaultValue: group.displayStatus })}
                                    </span>
                                </div>
                                {group.steps.map((step) => {
                                    const isActive = Boolean(activeDraft
                                        && (activeDraft.action_id === step.action_id || activeDraft.draft_id === step.draft_id));
                                    const stepConfirmable = isStepConfirmable(step) && step.outcome === 'ready'
                                        && Boolean(step.confirmation_eligible && step.confirmation_challenge)
                                        && !isAiSurfaceBlocked
                                        && !isAiWritersPaused;
                                    return (
                                        <button
                                            key={step.action_id}
                                            type="button"
                                            data-testid="action-group-step"
                                            data-step-index={step.step_index}
                                            data-outcome={step.outcome}
                                            data-dependency={step.dependency_status}
                                            data-saved={hasSuccessfulReceipt(step) ? 'true' : 'false'}
                                            disabled={isDraftBusy}
                                            aria-pressed={isActive}
                                            onClick={() => {
                                                const target = draftList.find(
                                                    (draft) => draft.action_id === step.action_id || draft.draft_id === step.draft_id,
                                                );
                                                if (!target) return;
                                                attemptKeyRef.current = { key: null, signature: null };
                                                uncertainChallengeRef.current = null;
                                                setIsEditingDraft(false);
                                                setActiveDraft(target);
                                            }}
                                            className={`w-full text-start rounded-control border px-2.5 py-1.5 transition-colors ${
                                                isActive
                                                    ? 'border-primary-700 bg-primary-700 text-white'
                                                    : 'border-border bg-surface-subtle text-text-primary hover:bg-surface-hover'
                                            }`}
                                        >
                                            <span className="font-semibold tabular-nums">{step.step_index + 1}. {step.tool_name}</span>
                                            {' · '}
                                            <span>{t(`ai_chat.action_draft.states.${step.outcome}`, { defaultValue: step.outcome })}</span>
                                            {' · '}
                                            <span className="tabular-nums">{t('ai_chat.action_draft.version', { defaultValue: 'v' })}{step.version}</span>
                                            {step.dependency_status && step.dependency_status !== 'not_applicable' && (
                                                <span data-testid="action-group-dependency" className="block text-[11px] opacity-90">
                                                    {step.dependency_message
                                                        || t(`ai_chat.action_draft.dependency.${step.dependency_status}`, { defaultValue: step.dependency_status })}
                                                </span>
                                            )}
                                            {stepConfirmable && (
                                                <span className="block text-[11px] opacity-90">
                                                    {t('ai_chat.action_draft.step_authorized', { defaultValue: 'Ready for its own confirmation' })}
                                                </span>
                                            )}
                                        </button>
                                    );
                                })}
                            </div>
                        ))}
                        {/* Scoped Action Draft Preview Card (T021/T031) */}
                        {visibleDraft && (
                            <div
                                data-testid="action-draft-preview"
                                data-outcome={effectiveDraftState}
                                dir="auto"
                                className="border border-amber-300 dark:border-amber-700/70 bg-surface rounded-card p-3 text-xs space-y-2 text-start"
                            >
                                <div className="flex items-center justify-between gap-2 pb-1.5 border-b border-border">
                                    <span className="font-semibold text-text-primary">
                                        {t('ai_chat.action_draft.title', { defaultValue: 'معاينة الإجراء / Action preview' })}: {activeDraft.tool_name}
                                    </span>
                                    <span
                                        data-testid="action-draft-state"
                                        data-outcome={effectiveDraftState}
                                        className={`px-2 py-0.5 rounded-control font-medium tabular-nums ${getOutcomeBadgeStyle(effectiveDraftState)}`}
                                    >
                                        {t(`ai_chat.action_draft.states.${effectiveDraftState}`, { defaultValue: effectiveDraftState })}
                                        {' · '}
                                        {t('ai_chat.action_draft.version', { defaultValue: 'v' })}{activeDraft.version}
                                    </span>
                                </div>
                                <div data-testid="action-draft-effect" className="text-text-secondary font-medium">
                                    <span className="font-medium text-text-primary">{t('ai_chat.action_draft.effect', { defaultValue: 'Effect' })}:</span>{' '}
                                    <span>{describeActionEffect(activeDraft)}</span>
                                </div>
                                {activeDraft.dependency_status && activeDraft.dependency_status !== 'not_applicable' && (
                                    <div data-testid="action-draft-dependency" className="text-amber-800 dark:text-amber-200 font-medium">
                                        <span className="font-medium">{t('ai_chat.action_draft.dependency_label', { defaultValue: 'Depends on' })}:</span>{' '}
                                        <span>{activeDraft.dependency_message
                                            || t(`ai_chat.action_draft.dependency.${activeDraft.dependency_status}`, { defaultValue: activeDraft.dependency_status })}</span>
                                    </div>
                                )}
                                {draftList.length > 1 && visibleGroups.length === 0 && (
                                    <div data-testid="action-draft-companion-tabs" className="flex flex-wrap gap-1.5">
                                        {draftList.map((dItem, idx) => (
                                            <button
                                                key={dItem.action_id}
                                                type="button"
                                                disabled={isDraftBusy}
                                                onClick={() => {
                                                    attemptKeyRef.current = { key: null, signature: null };
                                                    uncertainChallengeRef.current = null;
                                                    setIsEditingDraft(false);
                                                    setActiveDraft(dItem);
                                                }}
                                                className={`px-2 py-0.5 rounded-control border text-[11px] font-medium transition-colors ${
                                                    dItem.action_id === activeDraft.action_id
                                                        ? 'bg-primary-700 text-white border-primary-700'
                                                        : 'bg-surface-subtle text-text-secondary border-border hover:bg-surface-hover'
                                                }`}
                                            >
                                                {idx + 1}. {dItem.tool_name}
                                            </button>
                                        ))}
                                    </div>
                                )}
                                {(activeDraft.patient_name || activeDraft.patient_id != null) && (
                                    <div className="text-text-secondary">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.patient', { defaultValue: 'Patient' })}:</span>{' '}
                                        <span>{activeDraft.patient_name || `#${activeDraft.patient_id}`}</span>
                                    </div>
                                )}
                                {activeDraft.care_session_id != null && (
                                    <div className="text-text-secondary tabular-nums">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.target_session', { defaultValue: 'Care session' })}:</span>{' '}
                                        <span>#{activeDraft.care_session_id}</span>
                                    </div>
                                )}
                                {activeDraft.scheduled_at_local && (
                                    <div data-testid="action-draft-schedule" className="text-text-secondary tabular-nums">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.scheduled_at', { defaultValue: 'الموعد / Schedule' })}:</span>{' '}
                                        <span>{activeDraft.scheduled_at_local}</span>
                                        {activeDraft.clinic_timezone ? ` (${activeDraft.clinic_timezone})` : ''}
                                        {activeDraft.duration_minutes != null ? ` · ${activeDraft.duration_minutes}m` : ''}
                                    </div>
                                )}
                                {!activeDraft.scheduled_at_local && activeDraft.clinic_timezone && (
                                    <div data-testid="action-draft-timezone" className="text-text-muted">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.timezone', { defaultValue: 'المنطقة الزمنية / Timezone' })}:</span>{' '}
                                        <span>{activeDraft.clinic_timezone}</span>
                                    </div>
                                )}
                                {(activeDraft.doctor_name || activeDraft.doctor_id != null) && (
                                    <div data-testid="action-draft-doctor" className="text-text-secondary">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.doctor', { defaultValue: 'الطبيب / Doctor' })}:</span>{' '}
                                        <span>{activeDraft.doctor_name || `#${activeDraft.doctor_id}`}</span>
                                    </div>
                                )}
                                {(activeDraft.storage_location_label || activeDraft.storage_location) && (
                                    <div data-testid="action-draft-storage-location" className="text-text-secondary">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.storage_location', { defaultValue: 'موقع الحفظ / Storage location' })}:</span>{' '}
                                        <span>{activeDraft.storage_location_label || activeDraft.storage_location}</span>
                                        {activeDraft.storage_location_label && activeDraft.storage_location ? ` (${activeDraft.storage_location})` : ''}
                                    </div>
                                )}
                                {(activeDraft.procedure_code || activeDraft.work_item_id != null) && (
                                    <div data-testid="action-draft-procedure" className="text-text-secondary tabular-nums">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.procedure', { defaultValue: 'الإجراء / Procedure' })}:</span>{' '}
                                        <span>{activeDraft.procedure_code ? `${activeDraft.procedure_code}${activeDraft.work_item_id != null ? ` (#${activeDraft.work_item_id})` : ''}` : `#${activeDraft.work_item_id}`}</span>
                                    </div>
                                )}
                                {activeDraft.tooth_key && (
                                    <div data-testid="action-draft-tooth" className="text-text-secondary tabular-nums">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.tooth', { defaultValue: 'السن / Tooth' })}:</span>{' '}
                                        <span>{activeDraft.tooth_key}</span>
                                    </div>
                                )}
                                {activeDraft.addendum_reason && (
                                    <div data-testid="action-draft-addendum-reason" className="text-text-secondary">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.addendum_reason', { defaultValue: 'سبب الملحق / Reason' })}:</span>{' '}
                                        <span>{activeDraft.addendum_reason}</span>
                                    </div>
                                )}
                                {activeDraft.reviewed_note_content && (
                                    <div data-testid="action-draft-note-content" className="text-text-primary bg-surface-subtle rounded-control px-2 py-1.5 whitespace-pre-wrap">
                                        <span className="font-medium">{t('ai_chat.action_draft.note_content', { defaultValue: 'النص المراجع / Reviewed note' })}:</span>{' '}
                                        <span>{activeDraft.reviewed_note_content}</span>
                                    </div>
                                )}
                                {(activeDraft.tool_name === 'create_payment' && (activeDraft.amount != null || activeDraft.currency)) && (
                                    <div data-testid="action-draft-payment-amount" className="text-text-primary font-semibold tabular-nums">
                                        <span>{t('ai_chat.action_draft.payment_amount', { defaultValue: 'المبلغ / Amount' })}:</span>{' '}
                                        <span>{activeDraft.amount ?? '—'} {activeDraft.currency || 'EGP'}</span>
                                    </div>
                                )}
                                {activeDraft.current_patient_due != null && (
                                    <div data-testid="action-draft-payment-due" className="text-text-secondary tabular-nums">
                                        <span>{t('ai_chat.action_draft.current_patient_due', { defaultValue: 'الرصيد المستحق الحالي / Current due' })}:</span>{' '}
                                        <span>{activeDraft.current_patient_due} {activeDraft.currency || 'EGP'}</span>
                                    </div>
                                )}
                                {activeDraft.payment_notes && (
                                    <div data-testid="action-draft-payment-notes" className="text-text-secondary bg-surface-subtle rounded-control px-2 py-1.5 whitespace-pre-wrap">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.payment_notes', { defaultValue: 'ملاحظات الدفعة / Payment notes' })}:</span>{' '}
                                        <span>{activeDraft.payment_notes}</span>
                                    </div>
                                )}
                                {activeDraft.treatment_procedure && (
                                    <div data-testid="action-draft-treatment-procedure" className="text-text-primary font-medium">
                                        <span>{t('ai_chat.action_draft.treatment_procedure', { defaultValue: 'الإجراء العلاجي / Treatment' })}:</span>{' '}
                                        <span>{activeDraft.treatment_procedure}</span>
                                    </div>
                                )}
                                {activeDraft.treatment_status && (
                                    <div data-testid="action-draft-treatment-status" className="text-text-secondary">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.treatment_status', { defaultValue: 'الحالة / Status' })}:</span>{' '}
                                        <span>{activeDraft.treatment_status}</span>
                                    </div>
                                )}
                                {activeDraft.treatment_cost != null && (
                                    <div data-testid="action-draft-treatment-cost" className="text-text-secondary tabular-nums">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.treatment_cost', { defaultValue: 'التكلفة / Cost' })}:</span>{' '}
                                        <span>{activeDraft.treatment_cost} {activeDraft.currency || 'EGP'}</span>
                                    </div>
                                )}
                                {activeDraft.treatment_diagnosis && (
                                    <div data-testid="action-draft-treatment-diagnosis" className="text-text-secondary">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.treatment_diagnosis', { defaultValue: 'التشخيص / Diagnosis' })}:</span>{' '}
                                        <span>{activeDraft.treatment_diagnosis}</span>
                                    </div>
                                )}
                                {activeDraft.tooth_condition && (
                                    <div data-testid="action-draft-tooth-condition" className="text-text-primary font-medium">
                                        <span>{t('ai_chat.action_draft.tooth_condition', { defaultValue: 'حالة السن / Tooth condition' })}:</span>{' '}
                                        <span>{activeDraft.tooth_condition}</span>
                                    </div>
                                )}
                                {activeDraft.clinical_notes && (
                                    <div data-testid="action-draft-clinical-notes" className="text-text-secondary bg-surface-subtle rounded-control px-2 py-1.5 whitespace-pre-wrap">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.clinical_notes', { defaultValue: 'الملاحظات / Notes' })}:</span>{' '}
                                        <span>{activeDraft.clinical_notes}</span>
                                    </div>
                                )}
                                {activeDraft.deferred_payment_amount && (
                                    <div data-testid="action-draft-deferred-payment" className="text-amber-800 dark:text-amber-200 bg-amber-50 dark:bg-amber-950/30 rounded-control px-2 py-1.5 tabular-nums">
                                        <span className="font-medium">{t('ai_chat.action_draft.deferred_payment', { defaultValue: 'مراجعة دفع منفصلة مطلوبة / Separate payment review required' })}:</span>{' '}
                                        <span>{activeDraft.deferred_payment_amount} EGP</span>
                                    </div>
                                )}
                                {activeDraft.knowledge_text && (
                                    <div data-testid="action-draft-knowledge-text" className="text-text-secondary bg-surface-subtle rounded-control px-2 py-1.5 whitespace-pre-wrap">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.knowledge_text', { defaultValue: 'المعلومة / Knowledge' })}:</span>{' '}
                                        <span>{activeDraft.knowledge_text}</span>
                                    </div>
                                )}
                                {activeDraft.knowledge_item_id && (
                                    <div data-testid="action-draft-knowledge-item-id" className="text-text-secondary break-all">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.knowledge_item_id', { defaultValue: 'معرف العنصر / Item ID' })}:</span>{' '}
                                        <span>{activeDraft.knowledge_item_id}</span>
                                    </div>
                                )}
                                {activeDraft.knowledge_category && (
                                    <div data-testid="action-draft-knowledge-category" className="text-text-secondary">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.knowledge_category', { defaultValue: 'التصنيف / Category' })}:</span>{' '}
                                        <span>{activeDraft.knowledge_category}</span>
                                    </div>
                                )}
                                {activeDraft.knowledge_source && (
                                    <div data-testid="action-draft-knowledge-source" className="text-text-secondary">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.knowledge_source', { defaultValue: 'المصدر / Source' })}:</span>{' '}
                                        <span>{activeDraft.knowledge_source}</span>
                                    </div>
                                )}
                                {activeDraft.knowledge_created_at && (
                                    <div data-testid="action-draft-knowledge-created-at" className="text-text-secondary tabular-nums">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.knowledge_created_at', { defaultValue: 'التاريخ / Date' })}:</span>{' '}
                                        <span>{activeDraft.knowledge_created_at}</span>
                                    </div>
                                )}
                                {(activeDraft.knowledge_actor_name || activeDraft.knowledge_actor_id != null) && (
                                    <div data-testid="action-draft-knowledge-actor" className="text-text-secondary">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.knowledge_actor', { defaultValue: 'الكاتب / Author' })}:</span>{' '}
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
                                    <div data-testid="action-draft-expires" className="text-text-muted tabular-nums">
                                        <span className="font-medium text-text-secondary">{t('ai_chat.action_draft.expires_at', { defaultValue: 'Expires at' })}:</span>{' '}
                                        <span>{new Date(activeDraft.expires_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}</span>
                                    </div>
                                )}
                                {(activeDraft.execution_id || activeDraft.target_entity_id != null || activeDraft.outcome_code) && (
                                    <div data-testid="action-draft-receipt" className="text-text-secondary bg-surface-subtle rounded-control px-2 py-1.5 tabular-nums">
                                        <span className="font-medium text-text-primary">{t('ai_chat.action_draft.receipt', { defaultValue: 'Receipt' })}:</span>{' '}
                                        <span>
                                            {activeDraft.target_entity_type && activeDraft.target_entity_id != null
                                                ? `${activeDraft.target_entity_type} #${activeDraft.target_entity_id}`
                                                : (activeDraft.execution_id || '')}
                                            {activeDraft.outcome_code ? ` · ${activeDraft.outcome_code}` : ''}
                                        </span>
                                    </div>
                                )}
                                {effectiveDraftState === 'executing' && (
                                    <div data-testid="action-draft-executing" className="flex items-center gap-1 text-amber-700 dark:text-amber-300 font-medium">
                                        <Loader2 size={12} className="animate-spin" />
                                        <span>{t('ai_chat.action_draft.executing_hint', { defaultValue: 'Execution started; review retrieves the result.' })}</span>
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
                                        className="text-amber-800 dark:text-amber-200 bg-amber-50 dark:bg-amber-950/30 rounded-control px-2 py-1.5"
                                    >
                                        <span className="font-medium">{t('ai_chat.action_draft.duplicate_candidates', { defaultValue: 'ملفات مشابهة / Candidate matches' })}:</span>{' '}
                                        <span>
                                            {activeDraft.duplicate_candidates.map((cand) => {
                                                const rawFile = Object.prototype.hasOwnProperty.call(cand, 'clinic_file_number')
                                                    ? cand.clinic_file_number
                                                    : cand.file_number;
                                                const fileLabel = rawFile !== null && rawFile !== undefined && rawFile !== ''
                                                    ? `#${rawFile}`
                                                    : t('patients.unassigned_file', 'Unassigned');
                                                return `${cand.name} (${fileLabel})`;
                                            }).join(' · ')}
                                        </span>
                                    </div>
                                )}
                                {!isEditingDraft ? (
                                    <div className="space-y-1 bg-surface-subtle rounded-control p-2 border border-border">
                                        {paramEntries.length > 0 ? paramEntries.map(([k, v]) => (
                                            <div key={k} className="flex justify-between gap-2">
                                                <span className="text-text-muted">{formatDraftParamLabel(k, t)}:</span>
                                                <span className="font-medium text-text-primary break-all tabular-nums">{String(v ?? '')}</span>
                                            </div>
                                        )) : (
                                            <span className="text-text-muted">{t('ai_chat.action_draft.no_parameters', { defaultValue: 'No fields to display' })}</span>
                                        )}
                                    </div>
                                ) : (
                                    <div className="space-y-2 bg-surface-subtle rounded-control p-2 border border-border">
                                        {Object.entries(editedParams).map(([k, val]) => (
                                            <label key={k} className="block space-y-1">
                                                <span className="text-text-secondary font-medium">{formatDraftParamLabel(k, t)}</span>
                                                <input
                                                    type="text"
                                                    dir="auto"
                                                    aria-label={k}
                                                    value={val}
                                                    onChange={(e) => setEditedParams(prev => ({ ...prev, [k]: e.target.value }))}
                                                    className="w-full px-2 py-1.5 rounded-control border border-border bg-surface text-text-primary focus:outline-none focus:ring-2 focus:ring-primary/30"
                                                />
                                            </label>
                                        ))}
                                        <div className="flex gap-2 justify-end">
                                            <button
                                                type="button"
                                                disabled={isDraftBusy}
                                                onClick={() => setIsEditingDraft(false)}
                                                aria-label={t('ai_chat.action_draft.cancel_edit', { defaultValue: 'إغلاق التعديل / Close edit' })}
                                                className="inline-flex min-h-9 items-center px-3 py-1.5 text-xs font-semibold rounded-control border border-border bg-surface text-text-secondary hover:bg-surface-hover disabled:opacity-50"
                                            >
                                                {t('ai_chat.action_draft.cancel_edit', { defaultValue: 'Close edit' })}
                                            </button>
                                            <button
                                                type="button"
                                                disabled={isDraftBusy}
                                                onClick={handleSaveEditDraft}
                                                aria-label={t('ai_chat.action_draft.save_edit', { defaultValue: 'حفظ التعديل / Save edit' })}
                                                className="inline-flex min-h-9 items-center px-3 py-1.5 text-xs font-semibold rounded-control bg-primary-700 hover:bg-primary-800 text-white disabled:opacity-50"
                                            >
                                                {t('ai_chat.action_draft.save_edit', { defaultValue: 'Save edit' })}
                                            </button>
                                        </div>
                                    </div>
                                )}
                                {fencedOpsForActiveDraft.length > 0 && (
                                    <div
                                        role="alert"
                                        data-testid="ai-fenced-operation-notice"
                                        className="rounded-control border border-amber-300 bg-amber-50 px-2.5 py-2 text-amber-950 dark:border-amber-800/70 dark:bg-amber-950/30 dark:text-amber-100 font-medium"
                                    >
                                        {t('ai_chat.errors.operation_fenced', {
                                            defaultValue: 'A previous payment confirmation for this draft is fenced after a clinic restore. It was not retried automatically.',
                                        })}
                                    </div>
                                )}
                                <div data-testid="action-draft-controls" className="flex flex-wrap gap-2 pt-1">
                                    <button
                                        type="button"
                                        data-testid="action-draft-review"
                                        disabled={isDraftBusy}
                                        onClick={handleReviewDraft}
                                        aria-label={t('ai_chat.action_draft.review', { defaultValue: 'مراجعة المسودة / Review action draft' })}
                                        className="inline-flex min-h-9 items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-control border border-border bg-surface-subtle text-text-primary hover:bg-surface-hover disabled:opacity-50"
                                    >
                                        <RefreshCw size={12} aria-hidden="true" />
                                        <span>{t(effectiveDraftState === 'executing'
                                            ? 'ai_chat.action_draft.retrieve'
                                            : 'ai_chat.action_draft.review', { defaultValue: effectiveDraftState === 'executing' ? 'Retrieve result' : 'Review' })}</span>
                                    </button>
                                    {canEditDraft && Object.keys(getEditableDraftFields(activeDraft.parameters, activeDraft.missing_fields)).length > 0 && !isEditingDraft && (
                                        <button
                                            type="button"
                                            data-testid="action-draft-edit"
                                            disabled={isDraftBusy}
                                            onClick={handleStartEditDraft}
                                            aria-label={t('ai_chat.action_draft.edit', { defaultValue: 'تعديل المسودة / Edit action draft' })}
                                            className="inline-flex min-h-9 items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-control border border-border bg-surface-subtle text-text-primary hover:bg-surface-hover disabled:opacity-50"
                                        >
                                            <Pencil size={12} aria-hidden="true" />
                                            <span>{t('ai_chat.action_draft.edit', { defaultValue: 'Edit' })}</span>
                                        </button>
                                    )}
                                    <button
                                        type="button"
                                        data-testid="action-draft-confirm"
                                        disabled={!canConfirmDraft}
                                        aria-busy={isDraftBusy ? 'true' : 'false'}
                                        onClick={handleConfirmDraft}
                                        aria-label={t('ai_chat.action_draft.confirm', { defaultValue: 'تأكيد الإجراء المعلّق / Confirm pending action' })}
                                        className="inline-flex min-h-9 items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-control bg-emerald-700 text-white hover:bg-emerald-800 disabled:opacity-50"
                                    >
                                        <CheckCircle2 size={12} aria-hidden="true" />
                                        <span>{t('ai_chat.action_draft.confirm', { defaultValue: 'Confirm' })}</span>
                                    </button>
                                    {canRetryUncertainPayment && (
                                        <button
                                            type="button"
                                            data-testid="action-draft-retry-confirm"
                                            disabled={isDraftBusy}
                                            onClick={handleRetryUncertainPaymentConfirm}
                                            aria-label={t('ai_chat.action_draft.retry_confirm', { defaultValue: 'إعادة محاولة التأكيد / Retry confirmation' })}
                                            className="inline-flex min-h-9 items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-control border border-amber-400 bg-amber-100 text-amber-950 hover:bg-amber-200 dark:border-amber-700 dark:bg-amber-900/50 dark:text-amber-100 disabled:opacity-50"
                                        >
                                            <RefreshCw size={12} aria-hidden="true" />
                                            <span>{t('ai_chat.action_draft.retry_confirm', { defaultValue: 'Retry confirmation' })}</span>
                                        </button>
                                    )}
                                    <button
                                        type="button"
                                        data-testid="action-draft-cancel"
                                        disabled={!canCancelDraft}
                                        onClick={handleCancelDraft}
                                        aria-label={t('ai_chat.action_draft.cancel', { defaultValue: 'إلغاء الإجراء المعلّق / Cancel pending action' })}
                                        className="inline-flex min-h-9 items-center gap-1.5 px-3 py-1.5 text-xs font-semibold rounded-control border border-rose-200 dark:border-rose-800/60 bg-rose-50 dark:bg-rose-950/30 text-rose-700 dark:text-rose-300 hover:bg-rose-100 dark:hover:bg-rose-950/50 disabled:opacity-50"
                                    >
                                        <Ban size={12} aria-hidden="true" />
                                        <span>{t(effectiveDraftState === 'executing'
                                            ? 'ai_chat.action_draft.cancel_unavailable'
                                            : 'ai_chat.action_draft.cancel', { defaultValue: effectiveDraftState === 'executing' ? 'Cannot cancel while executing' : 'Cancel' })}</span>
                                    </button>
                                </div>
                            </div>
                        )}
                        {isLoading && (
                            <div className="flex justify-start">
                                <div className="bg-surface border border-border rounded-card rounded-bs-sm px-3.5 py-3 flex flex-wrap items-center gap-2.5">
                                    <Loader2 size={16} className="animate-spin text-primary-700 dark:text-primary-400" aria-hidden="true" />
                                    <span className="text-sm text-text-secondary">{t('ai_chat.processing')}</span>
                                    {elapsedSeconds >= 10 && (
                                        <>
                                            <span className="text-xs font-mono tabular-nums text-text-muted">
                                                {t('ai_chat.elapsed_seconds', { seconds: elapsedSeconds, defaultValue: `${elapsedSeconds}s` })}
                                            </span>
                                            <button
                                                type="button"
                                                data-testid="ai-cancel-request"
                                                onClick={handleCancelPendingRequest}
                                                className="inline-flex min-h-9 items-center rounded-control border border-border bg-surface-subtle px-2.5 py-1 text-xs font-semibold text-text-primary hover:bg-surface-hover transition-colors"
                                            >
                                                {t('ai_chat.cancel_request', { defaultValue: 'Cancel request' })}
                                            </button>
                                        </>
                                    )}
                                </div>
                            </div>
                        )}
                        <div ref={messagesEndRef} />
                    </div>
                    {/* Input with Voice */}
                    <div className="p-3 border-t border-border bg-surface">
                        <div className="flex gap-2">
                            {/* Voice Button */}
                            {speechSupported && (
                                <button
                                    type="button"
                                    onClick={toggleListening}
                                    disabled={!historyReady || scopeBlocked || inputDisabled}
                                    aria-label={t('ai_chat.voice_toggle', { defaultValue: 'Toggle voice input' })}
                                    aria-pressed={isListening ? 'true' : 'false'}
                                    className={`px-3 py-2.5 rounded-control border transition-colors duration-fast ${isListening
                                        ? 'border-red-600 bg-red-600 text-white'
                                        : 'border-border bg-surface-subtle text-text-secondary hover:bg-surface-hover hover:text-text-primary'
                                        } disabled:opacity-50`}
                                >
                                    {isListening ? <MicOff size={18} /> : <Mic size={18} />}
                                </button>
                            )}
                            <input
                                ref={inputRef}
                                type="text"
                                value={scopeIsCurrent ? input : ''}
                                onChange={(e) => setInput(e.target.value)}
                                onKeyPress={handleKeyPress}
                                placeholder={isListening ? t('ai_chat.chat.input_listening') : t('ai_chat.chat.input_placeholder')}
                                className="flex-1 bg-background border border-border rounded-control px-3 py-2.5 text-sm text-text-primary placeholder:text-text-muted focus:outline-none focus:ring-2 focus:ring-primary/30 focus:border-primary disabled:opacity-50"
                                disabled={inputDisabled}
                                dir="auto"
                            />
                            <button
                                type="button"
                                onClick={handleSend}
                                disabled={!input.trim() || inputDisabled || scopeBlocked}
                                aria-label={t('ai_chat.send_message', { defaultValue: 'Send message' })}
                                className="bg-primary-700 hover:bg-primary-800 text-white px-3.5 py-2.5 rounded-control transition-colors duration-fast disabled:opacity-50 md:w-auto"
                            >
                                <Send size={18} />
                            </button>
                        </div>
                        <div className="text-center mt-2">
                            <p className="text-[11px] text-text-muted">
                                {t('ai_chat.chat.powered_by')} • {speechSupported ? t('ai_chat.chat.voice_enabled') : t('ai_chat.chat.voice_unsupported')}
                            </p>
                        </div>
                    </div>
                </div>
            )}
        </>
    );
}
