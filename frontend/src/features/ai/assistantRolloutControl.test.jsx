import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import AIChat from './AIChat';
import {
    isRolloutControlError,
    visibleAssistantErrorMessage,
} from './safeAssistantErrors';
import { useVoiceInput, VOICE_INPUT_ENABLED } from '@/hooks/useVoiceInput';
import {
    cancelActionDraft,
    confirmActionDraft,
    createConversation,
    getActionDraft,
    getConversation,
    getPatients,
    listConversations,
    sendConversationMessage,
} from '@/api';

const fixture = vi.hoisted(() => ({
    quota: {
        is_enabled: true,
        daily_limit: 20,
        remaining_quota: 15,
        timezone: 'Africa/Cairo',
        globally_disabled: false,
        read_only: false,
        durable_rollout_enabled: true,
        writers_enabled: true,
        clinical_native_writes_enabled: true,
        voice_enabled: false,
    },
    capabilities: {
        ai_insights: { key: 'ai_insights', effective_allowed: true, reason_code: 'active_grant' },
    },
    refresh: vi.fn(),
    noop: vi.fn(),
}));

vi.mock('@/api', () => ({
    sendConversationMessage: vi.fn(),
    listConversations: vi.fn(),
    createConversation: vi.fn(),
    getConversation: vi.fn(),
    getPatients: vi.fn(),
    getActionDraft: vi.fn(),
    patchActionDraft: vi.fn(),
    confirmActionDraft: vi.fn(),
    cancelActionDraft: vi.fn(),
}));

vi.mock('@/store/tenant.store', () => {
    const useTenantStore = () => ({
        entitlements: {
            capacities: { ai: fixture.quota },
            capabilities: fixture.capabilities,
        },
    });
    useTenantStore.getState = () => ({ fetchTenant: fixture.refresh });
    useTenantStore.subscribe = vi.fn();
    return { useTenantStore };
});

vi.mock('@/hooks/useTextToSpeech', () => ({
    useTextToSpeech: () => ({
        ttsEnabled: false,
        setTtsEnabled: fixture.noop,
        speakText: fixture.noop,
    }),
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, options) => options?.defaultValue || key,
        i18n: { language: 'ar' },
    }),
}));

function makeDraft(overrides = {}) {
    const futureExpiry = new Date(Date.now() + 10 * 60 * 1000).toISOString();
    return {
        action_id: 'act-t039-1',
        draft_id: 'draft-t039-1',
        conversation_id: 'conv-t039-new',
        tool_name: 'create_payment',
        version: 1,
        state: 'ready',
        patient_id: 1001,
        patient_name: 'Synthetic Patient',
        care_session_id: null,
        parameters: { patient_name: 'Synthetic Patient', amount: 250 },
        payload_digest: 'digest-t039',
        missing_fields_count: 0,
        missing_fields: [],
        warnings: [],
        blocking_warnings: [],
        confirmation_eligible: true,
        confirmation_challenge: 'chal-t039',
        expires_at: futureExpiry,
        confirmation_expires_at: futureExpiry,
        saved: false,
        approved: false,
        executed: false,
        execution_status: null,
        outcome: null,
        ...overrides,
    };
}

function makeTurnResponse(draftOverrides = {}) {
    const draft = makeDraft(draftOverrides);
    return {
        data: {
            success: true,
            tool: 'response',
            message: 'تم إعداد مسودة الدفعة للمراجعة.',
            risk_level: 'CONFIRMATION_REQUIRED',
            data: {
                required_confirmation: draft.state === 'ready',
                action_drafts: [draft],
            },
        },
    };
}

async function openAndStageDraft(draftOverrides = {}) {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const renderTree = () => (
        <QueryClientProvider client={queryClient}>
            <AIChat />
        </QueryClientProvider>
    );
    sendConversationMessage.mockResolvedValueOnce(makeTurnResponse(draftOverrides));
    const view = render(renderTree());
    fireEvent.click(screen.getByTestId('assistant-floating-launcher'));
    await waitFor(() =>
        expect(screen.getByTestId('assistant-panel')).toHaveAttribute('data-history-ready', 'true'),
    );
    const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
    fireEvent.change(input, { target: { value: 'سجل دفعة 250' } });
    fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
    await waitFor(() => expect(screen.getByTestId('action-draft-preview')).toBeInTheDocument());
    return {
        rerenderWithQuota: (nextQuota) => {
            fixture.quota = nextQuota;
            view.rerender(renderTree());
        },
    };
}

describe('T039 assistant rollout controls & deferred local voice safety', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        fixture.quota = {
            is_enabled: true,
            daily_limit: 20,
            remaining_quota: 15,
            timezone: 'Africa/Cairo',
            globally_disabled: false,
            read_only: false,
            durable_rollout_enabled: true,
            writers_enabled: true,
            clinical_native_writes_enabled: true,
            voice_enabled: false,
        };
        listConversations.mockResolvedValue({ data: [] });
        getConversation.mockResolvedValue({ data: null });
        createConversation.mockResolvedValue({
            data: { id: 'conv-t039-new', kind: 'general', patient_id: null, version: 1 },
        });
        getPatients.mockResolvedValue({ data: [] });
        getActionDraft.mockResolvedValue({ data: makeDraft() });
        confirmActionDraft.mockResolvedValue({ data: { executed: true } });
        cancelActionDraft.mockResolvedValue({
            data: { state: 'cancelled', cancelled: true },
        });
        Element.prototype.scrollIntoView = vi.fn();
    });

    it('keeps local voice fail-closed OFF even when browser SpeechRecognition exists', () => {
        const speechSpy = vi.fn();
        const prevSR = window.SpeechRecognition;
        const prevWebkit = window.webkitSpeechRecognition;
        window.SpeechRecognition = speechSpy;
        window.webkitSpeechRecognition = speechSpy;
        try {
            expect(VOICE_INPUT_ENABLED).toBe(false);
            const { result } = renderHook(() => useVoiceInput());
            expect(result.current.speechSupported).toBe(false);
            expect(result.current.isListening).toBe(false);
            expect(result.current.transcript).toBe('');

            act(() => {
                result.current.toggleListening();
                result.current.startListening();
                result.current.stopListening();
            });

            expect(speechSpy).not.toHaveBeenCalled();
            expect(result.current.speechSupported).toBe(false);
            expect(result.current.isListening).toBe(false);
        } finally {
            window.SpeechRecognition = prevSR;
            window.webkitSpeechRecognition = prevWebkit;
        }
    });

    it('maps X-Dentix-Error-Code headers and rollout codes without leaking raw details', () => {
        const translate = (key) => key;
        const writerPausedErr = {
            response: {
                status: 403,
                headers: { 'x-dentix-error-code': 'assistant_writers_disabled' },
                data: { detail: 'PRIVATE DB TRACE MUST NOT LEAK' },
            },
        };
        expect(isRolloutControlError(writerPausedErr)).toBe(true);
        expect(visibleAssistantErrorMessage(writerPausedErr, translate)).toBe('ai_chat.rollout.writers_paused');

        const emergencyErr = {
            response: {
                status: 403,
                headers: { get: (k) => (k === 'X-Dentix-Error-Code' ? 'ai_emergency_disabled' : null) },
                data: { detail: 'Internal detail' },
            },
        };
        expect(isRolloutControlError(emergencyErr)).toBe(true);
        expect(visibleAssistantErrorMessage(emergencyErr, translate)).toBe('ai_chat.rollout.globally_disabled');

        expect(
            visibleAssistantErrorMessage(
                { response: { status: 403, data: { error_code: 'read_only_mode' } } },
                translate,
            ),
        ).toBe('ai_chat.rollout.read_only');
        expect(
            visibleAssistantErrorMessage(
                { response: { status: 403, data: { error_code: 'assistant_rollout_disabled' } } },
                translate,
            ),
        ).toBe('ai_chat.rollout.rollout_disabled');
        expect(
            visibleAssistantErrorMessage(
                { response: { status: 403, data: { error_code: 'rollout_restricted' } } },
                translate,
            ),
        ).toBe('ai_chat.rollout.clinical_rollout_disabled');
        expect(
            visibleAssistantErrorMessage(
                { response: { status: 403, data: { error_code: 'rollout_check_failed' } } },
                translate,
            ),
        ).toBe('ai_chat.rollout.check_failed');
        expect(isRolloutControlError({ response: { status: 403, data: { error: 'permission_denied' } } })).toBe(false);
    });

    it('disables surface, quick actions, and draft buttons under globally_disabled without exposing voice', async () => {
        const { rerenderWithQuota } = await openAndStageDraft();
        rerenderWithQuota({ ...fixture.quota, globally_disabled: true });

        const banner = screen.getByTestId('ai-rollout-banner');
        expect(banner).toHaveAttribute('data-rollout-state', 'globally_disabled');
        expect(banner).toHaveTextContent('ai_chat.rollout.globally_disabled');

        expect(screen.queryByRole('button', { name: /Toggle voice input/i })).not.toBeInTheDocument();
        expect(screen.getByPlaceholderText('ai_chat.chat.input_placeholder')).toBeDisabled();
        expect(screen.getByRole('button', { name: 'ai_chat.quick_actions.appointments' })).toBeDisabled();
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();
        expect(screen.getByTestId('action-draft-cancel')).toBeDisabled();
        expect(screen.queryByTestId('action-draft-edit')).not.toBeInTheDocument();
    });

    it('blocks new turns and confirm when durable_rollout_enabled=false while allowing unexecuted cancel', async () => {
        const { rerenderWithQuota } = await openAndStageDraft();
        rerenderWithQuota({ ...fixture.quota, durable_rollout_enabled: false });

        const banner = screen.getByTestId('ai-rollout-banner');
        expect(banner).toHaveAttribute('data-rollout-state', 'rollout_disabled');
        expect(screen.getByPlaceholderText('ai_chat.chat.input_placeholder')).toBeDisabled();
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();
        expect(screen.queryByTestId('action-draft-edit')).not.toBeInTheDocument();

        const cancelBtn = screen.getByTestId('action-draft-cancel');
        expect(cancelBtn).not.toBeDisabled();
        fireEvent.click(cancelBtn);
        await waitFor(() => expect(cancelActionDraft).toHaveBeenCalledTimes(1));
        expect(sendConversationMessage).toHaveBeenCalledTimes(1);
    });

    it('pauses confirm/edit under writers_paused/read_only while keeping read/review/cancel functional', async () => {
        const { rerenderWithQuota } = await openAndStageDraft();
        rerenderWithQuota({ ...fixture.quota, read_only: true, writers_enabled: false });

        const banner = screen.getByTestId('ai-rollout-banner');
        expect(banner).toHaveAttribute('data-rollout-state', 'writers_paused');
        expect(banner).toHaveTextContent('ai_chat.rollout.read_only');
        expect(screen.getByPlaceholderText('ai_chat.chat.input_placeholder')).not.toBeDisabled();
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();
        expect(screen.queryByTestId('action-draft-edit')).not.toBeInTheDocument();
        expect(screen.getByTestId('action-draft-cancel')).not.toBeDisabled();

        // Transition displayed draft to executing via review button during writer pause
        getActionDraft.mockResolvedValueOnce({
            data: makeDraft({
                state: 'executing',
                confirmation_eligible: false,
                execution_status: 'executing',
                outcome: 'executing',
            }),
        });
        fireEvent.click(screen.getByTestId('action-draft-review'));
        await waitFor(() => expect(getActionDraft).toHaveBeenCalledTimes(1));
        await waitFor(() =>
            expect(screen.getByTestId('action-draft-preview')).toHaveAttribute('data-outcome', 'executing'),
        );
        expect(confirmActionDraft).not.toHaveBeenCalled();
    });

    it('does not revoke scope when confirm receives a stale-UI 403 assistant_writers_disabled response', async () => {
        await openAndStageDraft();
        confirmActionDraft.mockRejectedValueOnce({
            response: {
                status: 403,
                headers: { 'x-dentix-error-code': 'assistant_writers_disabled' },
                data: { detail: 'Writers paused' },
            },
        });

        fireEvent.click(screen.getByTestId('action-draft-confirm'));

        await waitFor(() => expect(confirmActionDraft).toHaveBeenCalledTimes(1));
        await waitFor(() =>
            expect(
                screen.getByText(/Assistant write actions are paused|ai_chat\.rollout\.writers_paused/),
            ).toBeInTheDocument(),
        );
        expect(screen.getByTestId('action-draft-preview')).toBeInTheDocument();
        expect(screen.queryByText('ai_chat.access_revoked')).not.toBeInTheDocument();
    });
});
