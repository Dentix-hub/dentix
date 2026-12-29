import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import AIChat from './AIChat';
import {
    cancelActionDraft,
    confirmActionDraft,
    getActionDraft,
    patchActionDraft,
    // T030: the panel now sends through the T015/T020 conversation endpoint.
    // The local alias keeps the existing draft assertions readable; their
    // fixture envelope is still the legacy nested shape, which the component
    // accepts through its adapter alongside the canonical AssistantTurnResult.
    sendConversationMessage as sendAIQuery,
    listConversations,
    createConversation,
    getConversation,
    getPatients,
} from '@/api';

const testQueryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
function ChatUnderProvider() {
    return (
        <QueryClientProvider client={testQueryClient}>
            <AIChat />
        </QueryClientProvider>
    );
}

const fixture = vi.hoisted(() => ({
    quota: { is_enabled: true, daily_limit: 10, remaining_quota: 5, timezone: 'Africa/Cairo' },
    capabilities: { ai_insights: { key: 'ai_insights', effective_allowed: true, reason_code: 'active_grant' } },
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

vi.mock('@/hooks/useVoiceInput', () => ({
    useVoiceInput: () => ({
        isListening: false,
        stopListening: fixture.noop,
        startListening: fixture.noop,
        toggleListening: fixture.noop,
        speechSupported: false,
        transcript: '',
    }),
}));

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
    }),
}));

function makeDraftResponse(overrides = {}) {
    const futureExpiry = new Date(Date.now() + 10 * 60 * 1000).toISOString();
    const draft = {
        action_id: 'act-t021-1',
        draft_id: 'draft-t021-1',
        conversation_id: 'conv-t021-1',
        tool_name: 'create_payment',
        version: 1,
        state: 'ready',
        patient_id: 1001,
        patient_name: 'Ahmed Synthetic',
        care_session_id: null,
        parameters: { patient_name: 'Ahmed Synthetic', amount: 250 },
        payload_digest: 'abc123digest',
        missing_fields_count: 0,
        expires_at: futureExpiry,
        confirmation_eligible: true,
        confirmation_challenge: 'opaque-chal-v1',
        saved: false,
        approved: false,
        executed: false,
        ...overrides,
    };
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

// T030: the panel now bootstraps authorized history before a send may create
// a conversation. Wait for that readiness so the original draft assertions
// keep testing the same send behaviour rather than transport timing.
async function waitForHistoryReady() {
    await waitFor(() => expect(screen.getByTestId('assistant-panel')).toHaveAttribute('data-history-ready', 'true'));
}

async function openAndIssueDraft(draftOverrides = {}) {
    sendAIQuery.mockResolvedValueOnce(makeDraftResponse(draftOverrides));
    const view = render(<ChatUnderProvider />);
    fireEvent.click(screen.getByRole('button', { name: /Toggle assistant/ }));
    await waitForHistoryReady();
    const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
    fireEvent.change(input, { target: { value: 'سجل دفعة 250' } });
    fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
    await waitFor(() => expect(screen.getByTestId('action-draft-preview')).toBeInTheDocument());
    return view;
}

beforeEach(() => {
    vi.clearAllMocks();
    fixture.quota = { is_enabled: true, daily_limit: 10, remaining_quota: 5, timezone: 'Africa/Cairo' };
    // Empty authorized history: the panel installs a greeting and lazily
    // creates a conversation on the first send.
    listConversations.mockResolvedValue({ data: [] });
    getConversation.mockResolvedValue({ data: null });
    createConversation.mockResolvedValue({
        data: { id: 'conv-t021-1', kind: 'general', patient_id: null, version: 1 },
    });
    getPatients.mockResolvedValue({ data: [] });
    Element.prototype.scrollIntoView = vi.fn();
});

describe('T021 AIChat draft-bound preview and button contracts', () => {
    it('renders no demo draft initially and sends draft-bound confirm without prose or confirmed=true', async () => {
        const view = render(<ChatUnderProvider />);
        fireEvent.click(screen.getByRole('button', { name: /Toggle assistant/ }));
        await waitForHistoryReady();
        expect(screen.queryByTestId('action-draft-preview')).not.toBeInTheDocument();

        sendAIQuery.mockResolvedValueOnce(makeDraftResponse({
            tool_name: 'record_medical_note',
            care_session_id: 701,
            parameters: { patient_name: 'Ahmed Synthetic', note_type: 'procedure', content: 'Root canal' },
        }));
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'سجل ملاحظة للجلسة' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });

        const preview = await screen.findByTestId('action-draft-preview');
        expect(preview).toHaveAttribute('dir', 'auto');
        expect(preview).toHaveTextContent('record_medical_note');
        expect(preview).toHaveTextContent('Ahmed Synthetic');
        expect(preview).toHaveTextContent('#701');
        expect(preview).toHaveTextContent('Root canal');

        confirmActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t021-1',
                draft_id: 'draft-t021-1',
                version: 1,
                state: 'ready',
                saved: false,
                approved: false,
                executed: false,
                execution_status: 'execution_deferred',
                message: 'تم التحقق من التأكيد؛ المنفذ غير مفعّل بعد.',
            },
        });

        sendAIQuery.mockClear();
        fireEvent.click(screen.getByRole('button', { name: /Confirm pending action/ }));
        await waitFor(() => expect(confirmActionDraft).toHaveBeenCalledTimes(1));
        const [calledId, calledBody] = confirmActionDraft.mock.calls[0];
        expect(calledId).toBe('act-t021-1');
        expect(calledBody).toEqual({
            version: 1,
            challenge: 'opaque-chal-v1',
            idempotency_key: expect.any(String),
        });
        expect(calledBody).not.toHaveProperty('confirmed');
        expect(sendAIQuery).not.toHaveBeenCalled();
        expect(screen.getByText(/تم التحقق من التأكيد؛ المنفذ غير مفعّل بعد/)).toBeInTheDocument();
        view.unmount();
    });

    it('routes PATCH edit to create version 2 and binds confirm to the new challenge/version', async () => {
        await openAndIssueDraft();

        fireEvent.click(screen.getByRole('button', { name: /Edit action draft/ }));
        const amountInput = screen.getByLabelText('amount');
        fireEvent.change(amountInput, { target: { value: '450' } });

        const newExpiry = new Date(Date.now() + 10 * 60 * 1000).toISOString();
        patchActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t021-1',
                draft_id: 'draft-t021-2',
                tool_name: 'create_payment',
                version: 2,
                state: 'ready',
                patient_id: 1001,
                patient_name: 'Ahmed Synthetic',
                parameters: { patient_name: 'Ahmed Synthetic', amount: 450 },
                expires_at: newExpiry,
                confirmation_eligible: true,
                confirmation_challenge: 'opaque-chal-v2',
                saved: false,
            },
        });

        fireEvent.click(screen.getByRole('button', { name: /Save edit/ }));
        await waitFor(() => expect(patchActionDraft).toHaveBeenCalledWith('act-t021-1', {
            version: 1,
            parameters: { patient_name: 'Ahmed Synthetic', amount: '450' },
        }));

        expect(screen.getByTestId('action-draft-preview')).toHaveTextContent('450');
        expect(screen.getByTestId('action-draft-preview')).toHaveTextContent('v2');

        confirmActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t021-1',
                draft_id: 'draft-t021-2',
                version: 2,
                state: 'ready',
                saved: false,
                executed: false,
                execution_status: 'execution_deferred',
                message: 'Validated v2',
            },
        });
        fireEvent.click(screen.getByRole('button', { name: /Confirm pending action/ }));
        await waitFor(() => expect(confirmActionDraft).toHaveBeenCalledWith('act-t021-1', {
            version: 2,
            challenge: 'opaque-chal-v2',
            idempotency_key: expect.any(String),
        }));
    });

    it('disables confirm on expired state and on revoked 403 review/confirm responses even when quota is exhausted', async () => {
        const view = await openAndIssueDraft();

        // Exhaust quota: Review and Cancel must still work locally
        fixture.quota = { is_enabled: true, daily_limit: 10, remaining_quota: 0, timezone: 'Africa/Cairo' };
        view.rerender(<ChatUnderProvider />);

        getActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t021-1',
                draft_id: 'draft-t021-1',
                tool_name: 'create_payment',
                version: 1,
                state: 'expired',
                expires_at: new Date(Date.now() - 1000).toISOString(),
                confirmation_eligible: false,
                confirmation_challenge: null,
            },
        });

        fireEvent.click(screen.getByRole('button', { name: /Review action draft/ }));
        await waitFor(() => expect(getActionDraft).toHaveBeenCalledWith('act-t021-1'));
        expect(screen.getByRole('button', { name: /Confirm pending action/ })).toBeDisabled();

        // Now test revoked 403 on review of a fresh draft
        view.unmount();
        fixture.quota = { is_enabled: true, daily_limit: 10, remaining_quota: 2, timezone: 'Africa/Cairo' };
        await openAndIssueDraft({ action_id: 'act-revoked-1', confirmation_challenge: 'chal-rev' });

        getActionDraft.mockRejectedValueOnce({
            response: { status: 403, data: { detail: 'Patient access is no longer available.' } },
        });
        fireEvent.click(screen.getByRole('button', { name: /Review action draft/ }));
        await waitFor(() => expect(screen.getByText(/Patient access is no longer available/)).toBeInTheDocument());
        expect(screen.getByRole('button', { name: /Confirm pending action/ })).toBeDisabled();
        expect(fixture.refresh).toHaveBeenCalled();
    });

    it('supports explicit cancel button at exhausted quota and clears confirmation authority', async () => {
        const view = await openAndIssueDraft();
        fixture.quota = { is_enabled: true, daily_limit: 10, remaining_quota: 0, timezone: 'Africa/Cairo' };
        view.rerender(<ChatUnderProvider />);

        cancelActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t021-1',
                draft_id: 'draft-t021-1',
                version: 1,
                state: 'cancelled',
                cancelled: true,
                message: 'تم إلغاء المسودة المعلقة.',
            },
        });

        fireEvent.click(screen.getByRole('button', { name: /Cancel pending action/ }));
        await waitFor(() => expect(cancelActionDraft).toHaveBeenCalledWith('act-t021-1', {
            version: 1,
            idempotency_key: expect.any(String),
        }));
        expect(screen.getByRole('button', { name: /Confirm pending action/ })).toBeDisabled();
        expect(sendAIQuery).toHaveBeenCalledTimes(1);
    });

    it('prevents stale or context-switched query responses from confirming an old patient draft', async () => {
        await openAndIssueDraft({
            action_id: 'act-patient-a',
            patient_id: 1001,
            patient_name: 'Ahmed Synthetic',
            confirmation_challenge: 'chal-patient-a',
        });

        // Switch context to Patient B
        sendAIQuery.mockResolvedValueOnce({
            data: {
                success: true,
                tool: 'get_patient_file',
                message: 'ملف المريض',
                data: {
                    patient: { id: 1002, name: 'Omar Other' },
                },
            },
        });
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'افتح ملف Omar Other' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });

        await waitFor(() => expect(screen.queryByTestId('action-draft-preview')).not.toBeInTheDocument());
    });

    it('disables draft controls while a new chat request is pending and ignores delayed pre-chat action responses', async () => {
        const view = await openAndIssueDraft({ confirmation_challenge: 'chal-inflight' });

        // Start a delayed review action before issuing a new chat turn
        let finishDelayedReview;
        getActionDraft.mockImplementationOnce(() => new Promise((resolve) => {
            finishDelayedReview = resolve;
        }));
        fireEvent.click(screen.getByRole('button', { name: /Review action draft/ }));
        await waitFor(() => expect(getActionDraft).toHaveBeenCalledTimes(1));

        // While delayed review is unresolved, user sends a new context query
        // Wait: wait for review button to finish? Actually test BOTH:
        // First resolve review normally, then test in-flight send disabling confirm/edit/cancel/review
        finishDelayedReview({
            data: {
                action_id: 'act-t021-1',
                draft_id: 'draft-t021-1',
                tool_name: 'create_payment',
                version: 1,
                state: 'ready',
                patient_id: 1001,
                patient_name: 'Ahmed Synthetic',
                parameters: { patient_name: 'Ahmed Synthetic', amount: 250 },
                expires_at: new Date(Date.now() + 9 * 60 * 1000).toISOString(),
                confirmation_eligible: true,
                confirmation_challenge: 'chal-refreshed',
            },
        });
        await waitFor(() => expect(screen.getByRole('button', { name: /Confirm pending action/ })).not.toBeDisabled());

        // Start a second delayed review, then immediately submit a pending context-changing query
        let finishStaleReview;
        getActionDraft.mockImplementationOnce(() => new Promise((resolve) => {
            finishStaleReview = resolve;
        }));
        fireEvent.click(screen.getByRole('button', { name: /Review action draft/ }));
        await waitFor(() => expect(getActionDraft).toHaveBeenCalledTimes(2));

        let finishContextQuery;
        sendAIQuery.mockImplementationOnce(() => new Promise((resolve) => {
            finishContextQuery = resolve;
        }));
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'افتح ملف مريض آخر' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });

        await waitFor(() => expect(sendAIQuery).toHaveBeenCalledTimes(2));
        expect(screen.getByRole('button', { name: /Confirm pending action/ })).toBeDisabled();
        expect(screen.getByRole('button', { name: /Cancel pending action/ })).toBeDisabled();
        expect(screen.getByRole('button', { name: /Review action draft/ })).toBeDisabled();

        // Delayed pre-chat review settles with a new patient/challenge AFTER new chat started -> MUST be ignored
        finishStaleReview({
            data: {
                action_id: 'act-t021-1',
                draft_id: 'draft-t021-1',
                version: 1,
                state: 'ready',
                patient_name: 'Ahmed Synthetic',
                parameters: { patient_name: 'Ahmed Synthetic', amount: 999 },
                confirmation_eligible: true,
                confirmation_challenge: 'chal-should-never-apply',
            },
        });

        finishContextQuery({
            data: {
                success: true,
                tool: 'get_patient_file',
                message: 'ملف المريض الجديد',
                data: { patient: { id: 1002, name: 'Omar Other' } },
            },
        });
        await waitFor(() => expect(screen.queryByTestId('action-draft-preview')).not.toBeInTheDocument());

        // Quota exhaustion still preserves local actions when no chat request is pending
        view.unmount();
        const qView = await openAndIssueDraft({ action_id: 'act-quota-local', confirmation_challenge: 'chal-q' });
        fixture.quota = { is_enabled: true, daily_limit: 10, remaining_quota: 0, timezone: 'Africa/Cairo' };
        qView.rerender(<ChatUnderProvider />);
        expect(screen.getByRole('button', { name: /Confirm pending action/ })).not.toBeDisabled();
        expect(screen.getByRole('button', { name: /Review action draft/ })).not.toBeDisabled();
        expect(screen.getByRole('button', { name: /Cancel pending action/ })).not.toBeDisabled();
    });

    it('logs closed operation/status metadata only without raw Axios config, challenge, or clinical parameters on error', async () => {
        await openAndIssueDraft({
            confirmation_challenge: 'SYNTHETIC_CHAL_SECRET_999',
            parameters: { patient_name: 'Ahmed Synthetic', amount: 777, clinical_secret: 'SENSITIVE_NOTE' },
        });
        const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => {});
        try {
            confirmActionDraft.mockRejectedValueOnce({
                response: { status: 503, data: { challenge: 'SYNTHETIC_CHAL_SECRET_999' } },
                config: { data: '{"challenge":"SYNTHETIC_CHAL_SECRET_999","amount":777}' },
                code: 'ERR_BAD_RESPONSE',
            });
            fireEvent.click(screen.getByRole('button', { name: /Confirm pending action/ }));
            await waitFor(() => expect(confirmActionDraft).toHaveBeenCalledTimes(1));
            expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'uncertain');
            const reviewed = makeDraftResponse({
                confirmation_challenge: 'SYNTHETIC_CHAL_SECRET_999',
                parameters: { patient_name: 'Ahmed Synthetic', amount: 777, clinical_secret: 'SENSITIVE_NOTE' },
            }).data.data.action_drafts[0];
            getActionDraft.mockResolvedValueOnce({ data: reviewed });
            fireEvent.click(screen.getByRole('button', { name: /Review action draft/ }));
            await screen.findByRole('button', { name: /Edit action draft/ });

            patchActionDraft.mockRejectedValueOnce({
                response: { status: 409 },
                config: { data: '{"parameters":{"clinical_secret":"SENSITIVE_NOTE"}}' },
            });
            fireEvent.click(screen.getByRole('button', { name: /Edit action draft/ }));
            fireEvent.click(screen.getByRole('button', { name: /Save edit/ }));
            await waitFor(() => expect(patchActionDraft).toHaveBeenCalledTimes(1));

            getActionDraft.mockRejectedValueOnce({
                response: { status: 500 },
                config: { headers: { Authorization: 'Bearer SECRET_TOK' } },
            });
            fireEvent.click(screen.getByRole('button', { name: /Review action draft/ }));
            await waitFor(() => expect(getActionDraft).toHaveBeenCalledTimes(2));

            const loggedText = JSON.stringify(errorSpy.mock.calls);
            expect(loggedText).not.toContain('SYNTHETIC_CHAL_SECRET_999');
            expect(loggedText).not.toContain('SENSITIVE_NOTE');
            expect(loggedText).not.toContain('Bearer SECRET_TOK');
            expect(loggedText).not.toContain('config');
            expect(loggedText).toContain('"operation":"confirm"');
            expect(loggedText).toContain('"operation":"patch"');
            expect(loggedText).toContain('"operation":"review"');
        } finally {
            errorSpy.mockRestore();
        }
    });

    it('renders missing_fields and duplicate_candidates on create_patient drafts and enables editing missing fields', async () => {
        await openAndIssueDraft({
            action_id: 'act-t023-patient',
            draft_id: 'draft-t023-patient',
            tool_name: 'create_patient',
            version: 1,
            state: 'collecting',
            patient_id: null,
            patient_name: 'سارة محمود',
            parameters: { patient_name: 'سارة محمود', phone: '+201012345678' },
            missing_fields_count: 1,
            missing_fields: ['age'],
            warnings: ['duplicate_candidate_review'],
            duplicate_candidates: [
                { id: 1001, file_number: 1001, name: 'سارة محمود', match_type: 'similar_name' },
            ],
            confirmation_eligible: false,
            confirmation_challenge: null,
        });

        expect(screen.getByTestId('action-draft-missing-fields')).toHaveTextContent('age');
        expect(screen.getByTestId('action-draft-duplicate-candidates')).toHaveTextContent('سارة محمود (#1001)');
        expect(screen.getByRole('button', { name: /Confirm pending action/ })).toBeDisabled();

        // Click Edit and fill in missing 'age' field
        fireEvent.click(screen.getByRole('button', { name: /Edit action draft/ }));
        const ageInput = screen.getByLabelText('age');
        fireEvent.change(ageInput, { target: { value: '29' } });

        patchActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t023-patient',
                draft_id: 'draft-t023-patient-v2',
                tool_name: 'create_patient',
                version: 2,
                state: 'ready',
                patient_id: null,
                patient_name: 'سارة محمود',
                parameters: { patient_name: 'سارة محمود', phone: '+201012345678', age: 29 },
                missing_fields_count: 0,
                missing_fields: [],
                warnings: ['duplicate_candidate_review'],
                duplicate_candidates: [
                    { id: 1001, file_number: 1001, name: 'سارة محمود', match_type: 'similar_name' },
                ],
                expires_at: new Date(Date.now() + 9 * 60 * 1000).toISOString(),
                confirmation_eligible: true,
                confirmation_challenge: 'chal-t023-ready',
            },
        });
        fireEvent.click(screen.getByRole('button', { name: /Save edit/ }));
        await waitFor(() => expect(patchActionDraft).toHaveBeenCalledWith('act-t023-patient', {
            version: 1,
            parameters: { patient_name: 'سارة محمود', phone: '+201012345678', age: 29 },
        }));
        await waitFor(() => expect(screen.getByRole('button', { name: /Confirm pending action/ })).not.toBeDisabled());
    });

    it('renders unassigned duplicate candidates without falling back to internal id', async () => {
        await openAndIssueDraft({
            action_id: 'act-r001-unassigned-dup',
            draft_id: 'draft-r001-unassigned-dup',
            tool_name: 'create_patient',
            version: 1,
            state: 'collecting',
            patient_id: null,
            patient_name: 'نادية عادل',
            parameters: { patient_name: 'نادية عادل', phone: '+201099990001' },
            missing_fields_count: 1,
            missing_fields: ['age'],
            warnings: ['duplicate_candidate_review'],
            duplicate_candidates: [
                { id: 987, clinic_file_number: null, file_number: null, name: 'نادية عادل', match_type: 'similar_name' },
            ],
            confirmation_eligible: false,
            confirmation_challenge: null,
        });

        const dupBanner = screen.getByTestId('action-draft-duplicate-candidates');
        expect(dupBanner).toHaveTextContent('نادية عادل');
        expect(dupBanner.textContent).not.toContain('#987');
        expect(dupBanner.textContent).toMatch(/Unassigned|غير مخصص/i);
    });

    it('excludes local patient registration turns and summaries from replayed AIChat context while keeping local UI history', async () => {
        const regName = 'Adel Hana Synthetic';
        const regInput = `Register new patient ${regName}, phone 01574447706, DOB 1993-12-17`;
        const regSummary = `✅ تم تجهيز مسودة تسجيل المريض (${regName} - 32 سنة (تاريخ الميلاد: 1993-12-17)). يرجى مراجعة البيانات في بطاقة المعاينة والضغط على تأكيد لحفظ الملف.`;

        sendAIQuery
            .mockResolvedValueOnce({
                data: {
                    success: true,
                    tool: 'response',
                    message: 'Oral hygiene keeps teeth clean.',
                    data: {},
                },
            })
            .mockResolvedValueOnce({
                data: {
                    success: true,
                    tool: 'response',
                    message: regSummary,
                    risk_level: 'CONFIRMATION_REQUIRED',
                    data: {
                        provider_excluded: true,
                        pending_tool: 'create_patient',
                        action_drafts: [{
                            action_id: 'act-t023-ctx',
                            draft_id: 'draft-t023-ctx',
                            tool_name: 'create_patient',
                            version: 1,
                            state: 'ready',
                            patient_id: null,
                            patient_name: regName,
                            parameters: { patient_name: regName, phone: '01574447706', age: 32, date_of_birth: '1993-12-17' },
                            payload_digest: 'dig-t023',
                            missing_fields_count: 0,
                            missing_fields: [],
                            warnings: [],
                            duplicate_candidates: [],
                            expires_at: new Date(Date.now() + 10 * 60 * 1000).toISOString(),
                            confirmation_eligible: true,
                            confirmation_challenge: 'chal-t023',
                            saved: false,
                            approved: false,
                            executed: false,
                        }],
                    },
                },
            })
            .mockResolvedValueOnce({
                data: {
                    success: true,
                    tool: 'response',
                    message: 'Brushing twice daily is recommended.',
                    data: {},
                },
            });

        render(<ChatUnderProvider />);
        fireEvent.click(screen.getByRole('button', { name: /Toggle assistant/ }));
        await waitForHistoryReady();
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');

        // 1. Normal unrelated turn before registration
        fireEvent.change(input, { target: { value: 'What is oral hygiene?' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
        await waitFor(() => expect(screen.getByText('Oral hygiene keeps teeth clean.')).toBeInTheDocument());

        // 2. Local registration turn
        fireEvent.change(input, { target: { value: regInput } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
        await waitFor(() => expect(screen.getByText(regSummary)).toBeInTheDocument());
        // Local UI still displays both registration input and summary
        expect(screen.getByText(regInput)).toBeInTheDocument();

        // 3. Subsequent unrelated turn must omit registration user/assistant turns and unregistered patient name
        fireEvent.change(input, { target: { value: 'Explain brushing frequency.' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
        await waitFor(() => expect(screen.getByText('Brushing twice daily is recommended.')).toBeInTheDocument());

        // T030 migration: the server owns canonical history (T015/T020), so
        // the client never sends a context array or last_patient_name at all.
        // The intent of the former assertions — that registration text and the
        // unregistered patient name are never replayed as trusted context — is
        // preserved more strongly by asserting those fields are absent.
        expect(sendAIQuery).toHaveBeenCalledTimes(3);
        const thirdCallArgs = sendAIQuery.mock.calls[2];
        const serializedBody = JSON.stringify(thirdCallArgs[1]);
        expect(thirdCallArgs[1].text).toBe('Explain brushing frequency.');
        expect(thirdCallArgs[1]).not.toHaveProperty('context');
        expect(thirdCallArgs[1]).not.toHaveProperty('last_patient_name');
        expect(thirdCallArgs[1]).not.toHaveProperty('messages');
        expect(serializedBody).not.toContain(regName);
        expect(serializedBody).not.toContain('01574447706');
        expect(serializedBody).not.toContain(regSummary);
    });

    it('renders appointment timezone, schedule, duration, doctor, and slot conflict warning accurately', async () => {
        sendAIQuery.mockResolvedValueOnce({
            data: {
                success: true,
                tool: 'response',
                message: 'يرجى مراجعة وتأكيد حجز الموعد.',
                data: {
                    action_id: 'act-t024-appt',
                    draft_id: 'draft-t024-appt',
                    pending_tool: 'smart_book_appointment',
                    draft_state: 'ready',
                    draft_version: 1,
                    patient_id: 401,
                    patient_name: 'Nadia Clinic',
                    clinic_timezone: 'Africa/Cairo',
                    scheduled_at_local: '2026-12-01T14:30',
                    duration_minutes: 45,
                    doctor_id: 12,
                    doctor_name: 'Dr. Karim',
                    confirmation_eligible: true,
                    confirmation_challenge: 'chal-t024',
                    parameters: { patient_name: 'Nadia Clinic', date: '2026-12-01', time: '14:30', duration: 45, doctor_id: 12 },
                    expires_at: new Date(Date.now() + 10 * 60 * 1000).toISOString(),
                    warnings: [],
                    saved: false,
                    approved: false,
                    action_drafts: [{
                        action_id: 'act-t024-appt',
                        draft_id: 'draft-t024-appt',
                        tool_name: 'smart_book_appointment',
                        version: 1,
                        state: 'ready',
                        patient_id: 401,
                        patient_name: 'Nadia Clinic',
                        clinic_timezone: 'Africa/Cairo',
                        scheduled_at_local: '2026-12-01T14:30',
                        duration_minutes: 45,
                        doctor_id: 12,
                        doctor_name: 'Dr. Karim',
                        parameters: { patient_name: 'Nadia Clinic', date: '2026-12-01', time: '14:30', duration: 45, doctor_id: 12 },
                        payload_digest: 'dig-t024',
                        missing_fields_count: 0,
                        missing_fields: [],
                        warnings: [],
                        duplicate_candidates: [],
                        expires_at: new Date(Date.now() + 10 * 60 * 1000).toISOString(),
                        confirmation_eligible: true,
                        confirmation_challenge: 'chal-t024',
                        saved: false,
                        approved: false,
                        executed: false,
                    }],
                },
            },
        });

        render(<ChatUnderProvider />);
        fireEvent.click(screen.getByRole('button', { name: /Toggle assistant/ }));
        await waitForHistoryReady();
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'احجز موعد لـ Nadia Clinic يوم 2026-12-01 الساعة 14:30' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });

        await screen.findByTestId('action-draft-preview');
        expect(screen.getByTestId('action-draft-schedule')).toHaveTextContent('2026-12-01T14:30 (Africa/Cairo) · 45m');
        expect(screen.getByTestId('action-draft-doctor')).toHaveTextContent('Dr. Karim');

        // Confirm rejection on 409 slot_conflict keeps saved=false and reports actionable error
        confirmActionDraft.mockRejectedValueOnce({
            response: {
                status: 409,
                data: {
                    detail: 'تعذر حجز الموعد لوجود تعارض مع موعد آخر في نفس التوقيت.',
                    data: {
                        action_id: 'act-t024-appt',
                        draft_id: 'draft-t024-appt',
                        tool_name: 'smart_book_appointment',
                        version: 1,
                        state: 'failed',
                        execution_status: 'failed',
                        outcome_code: 'slot_conflict',
                        safe_error_code: 'slot_conflict',
                        saved: false,
                        executed: false,
                    },
                },
            },
        });
        fireEvent.click(screen.getByRole('button', { name: /Confirm pending action/ }));
        await waitFor(() => expect(screen.getByText(/تعارض مع موعد آخر/)).toBeInTheDocument());
    });

    it('edits collecting booking draft without sending server-owned clinic_timezone and confirms v2', async () => {
        const futureExpiry = new Date(Date.now() + 10 * 60 * 1000).toISOString();
        sendAIQuery.mockResolvedValueOnce({
            data: {
                success: true,
                tool: 'response',
                message: 'يرجى تحديد الطبيب والوقت لإكمال مسودة الحجز.',
                data: {
                    action_id: 'act-t024-collect',
                    draft_id: 'draft-t024-collect-v1',
                    pending_tool: 'create_appointment',
                    draft_state: 'collecting',
                    draft_version: 1,
                    patient_id: 401,
                    patient_name: 'Nadia Clinic',
                    clinic_timezone: 'Africa/Cairo',
                    scheduled_at_local: null,
                    duration_minutes: 40,
                    doctor_id: null,
                    doctor_name: null,
                    confirmation_eligible: false,
                    confirmation_challenge: null,
                    missing_fields: ['doctor_id'],
                    warnings: ['ambiguous_time'],
                    parameters: {
                        patient_name: 'Nadia Clinic',
                        date: '2026-12-29',
                        time: '14:30',
                        duration: 40,
                        clinic_timezone: 'Africa/Cairo',
                    },
                    expires_at: futureExpiry,
                    saved: false,
                    approved: false,
                    action_drafts: [{
                        action_id: 'act-t024-collect',
                        draft_id: 'draft-t024-collect-v1',
                        tool_name: 'create_appointment',
                        version: 1,
                        state: 'collecting',
                        patient_id: 401,
                        patient_name: 'Nadia Clinic',
                        clinic_timezone: 'Africa/Cairo',
                        scheduled_at_local: null,
                        duration_minutes: 40,
                        doctor_id: null,
                        doctor_name: null,
                        parameters: {
                            patient_name: 'Nadia Clinic',
                            date: '2026-12-29',
                            time: '14:30',
                            duration: 40,
                            clinic_timezone: 'Africa/Cairo',
                        },
                        payload_digest: 'dig-t024-collect-v1',
                        missing_fields_count: 1,
                        missing_fields: ['doctor_id'],
                        warnings: ['ambiguous_time'],
                        duplicate_candidates: [],
                        expires_at: futureExpiry,
                        confirmation_eligible: false,
                        confirmation_challenge: null,
                        saved: false,
                        approved: false,
                        executed: false,
                    }],
                },
            },
        });

        render(<ChatUnderProvider />);
        fireEvent.click(screen.getByRole('button', { name: /Toggle assistant/ }));
        await waitForHistoryReady();
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'احجز موعد لـ Nadia Clinic يوم 2026-12-29' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });

        await screen.findByTestId('action-draft-preview');
        expect(screen.getByTestId('action-draft-timezone')).toHaveTextContent('Africa/Cairo');
        expect(screen.getByRole('button', { name: /Confirm pending action/ })).toBeDisabled();

        fireEvent.click(screen.getByRole('button', { name: /Edit action draft/ }));
        expect(screen.queryByLabelText('clinic_timezone')).not.toBeInTheDocument();
        expect(screen.queryByLabelText('patient_id')).not.toBeInTheDocument();
        fireEvent.change(screen.getByLabelText('time'), { target: { value: '16:00' } });
        fireEvent.change(screen.getByLabelText('doctor_id'), { target: { value: '101' } });

        patchActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t024-collect',
                draft_id: 'draft-t024-collect-v2',
                tool_name: 'create_appointment',
                version: 2,
                state: 'ready',
                patient_id: 401,
                patient_name: 'Nadia Clinic',
                clinic_timezone: 'Africa/Cairo',
                scheduled_at_local: '2026-12-29T16:00',
                duration_minutes: 40,
                doctor_id: 101,
                doctor_name: 'Dr. First',
                parameters: {
                    patient_name: 'Nadia Clinic',
                    date: '2026-12-29',
                    time: '16:00',
                    duration: 40,
                    doctor_id: 101,
                    clinic_timezone: 'Africa/Cairo',
                },
                missing_fields_count: 0,
                missing_fields: [],
                warnings: [],
                expires_at: futureExpiry,
                confirmation_eligible: true,
                confirmation_challenge: 'chal-t024-v2',
                saved: false,
                approved: false,
                executed: false,
            },
        });

        fireEvent.click(screen.getByRole('button', { name: /Save edit/ }));
        await waitFor(() => expect(patchActionDraft).toHaveBeenCalledTimes(1));
        const [patchActionId, patchBody] = patchActionDraft.mock.calls[0];
        expect(patchActionId).toBe('act-t024-collect');
        expect(patchBody).toEqual({
            version: 1,
            parameters: {
                patient_name: 'Nadia Clinic',
                date: '2026-12-29',
                time: '16:00',
                duration: 40,
                doctor_id: 101,
            },
        });
        expect(patchBody.parameters).not.toHaveProperty('clinic_timezone');

        await waitFor(() => expect(screen.getByTestId('action-draft-schedule')).toHaveTextContent('2026-12-29T16:00 (Africa/Cairo) · 40m'));
        expect(screen.getByTestId('action-draft-doctor')).toHaveTextContent('Dr. First');
        expect(screen.getByTestId('action-draft-preview')).toHaveTextContent('v2');

        confirmActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t024-collect',
                draft_id: 'draft-t024-collect-v2',
                tool_name: 'create_appointment',
                version: 2,
                state: 'succeeded',
                saved: true,
                executed: true,
                execution_status: 'succeeded',
                execution_id: 'synthetic-execution',
                conversation_id: 'conv-t021-1',
                target_entity_type: 'appointment',
                target_entity_id: '8801',
                message: 'تم تنفيذ وحفظ الإجراء (create_appointment) بنجاح.',
            },
        });
        fireEvent.click(screen.getByRole('button', { name: /Confirm pending action/ }));
        await waitFor(() => expect(confirmActionDraft).toHaveBeenCalledWith('act-t024-collect', {
            version: 2,
            challenge: 'chal-t024-v2',
            idempotency_key: expect.any(String),
        }));
    });

    it('renders reviewed clinical note storage location, procedure, tooth, addendum reason, and exact wording', async () => {
        sendAIQuery.mockResolvedValueOnce({
            data: {
                success: true,
                tool: 'response',
                message: 'يرجى مراجعة الملاحظة السريرية قبل الحفظ.',
                data: {
                    action_id: 'act-t025-note',
                    draft_id: 'draft-t025-note',
                    pending_tool: 'record_medical_note',
                    draft_state: 'ready',
                    draft_version: 1,
                    patient_id: 401,
                    patient_name: 'Nadia Clinic',
                    care_session_id: 7001,
                    storage_location: 'session_procedure',
                    storage_location_label: 'ملاحظة إجراء في الجلسة',
                    work_item_id: 910,
                    procedure_code: 'RCT-36',
                    tooth_key: '36',
                    reviewed_note_content: 'No active bleeding; suspected cracked cusp on #36, 4 mm pocket',
                    addendum_reason: 'Post-visit documentation correction',
                    confirmation_eligible: true,
                    confirmation_challenge: 'chal-t025-v1',
                    parameters: {
                        patient_name: 'Nadia Clinic',
                        note_type: 'procedure',
                        content: 'No active bleeding; suspected cracked cusp on #36, 4 mm pocket',
                        storage_location: 'session_procedure',
                        work_item_id: 910,
                        tooth_number: '36',
                        reason: 'Post-visit documentation correction',
                    },
                    expires_at: new Date(Date.now() + 10 * 60 * 1000).toISOString(),
                    warnings: [],
                    saved: false,
                    approved: false,
                    action_drafts: [{
                        action_id: 'act-t025-note',
                        draft_id: 'draft-t025-note',
                        tool_name: 'record_medical_note',
                        version: 1,
                        state: 'ready',
                        patient_id: 401,
                        patient_name: 'Nadia Clinic',
                        care_session_id: 7001,
                        storage_location: 'session_procedure',
                        storage_location_label: 'ملاحظة إجراء في الجلسة',
                        work_item_id: 910,
                        procedure_code: 'RCT-36',
                        tooth_key: '36',
                        reviewed_note_content: 'No active bleeding; suspected cracked cusp on #36, 4 mm pocket',
                        addendum_reason: 'Post-visit documentation correction',
                        confirmation_eligible: true,
                        confirmation_challenge: 'chal-t025-v1',
                        parameters: {
                            patient_name: 'Nadia Clinic',
                            note_type: 'procedure',
                            content: 'No active bleeding; suspected cracked cusp on #36, 4 mm pocket',
                            storage_location: 'session_procedure',
                            work_item_id: 910,
                            tooth_number: '36',
                            reason: 'Post-visit documentation correction',
                        },
                        expires_at: new Date(Date.now() + 10 * 60 * 1000).toISOString(),
                        warnings: [],
                        saved: false,
                        approved: false,
                    }],
                },
            },
        });

        render(<ChatUnderProvider />);
        fireEvent.click(screen.getByRole('button', { name: /Toggle assistant/ }));
        await waitForHistoryReady();
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'Record clinical note' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });

        await waitFor(() => expect(screen.getByTestId('action-draft-storage-location')).toBeInTheDocument());
        expect(screen.getByTestId('action-draft-storage-location')).toHaveTextContent('ملاحظة إجراء في الجلسة (session_procedure)');
        expect(screen.getByTestId('action-draft-procedure')).toHaveTextContent('RCT-36 (#910)');
        expect(screen.getByTestId('action-draft-tooth')).toHaveTextContent('36');
        expect(screen.getByTestId('action-draft-addendum-reason')).toHaveTextContent('Post-visit documentation correction');
        expect(screen.getByTestId('action-draft-note-content')).toHaveTextContent(
            'No active bleeding; suspected cracked cusp on #36, 4 mm pocket'
        );
    });

    it('renders create_payment Decimal/EGP preview, preserves exact string amount on edit (including trailing zero & Arabic-Indic digits), and clears stale due after confirm', async () => {
        const expiry = new Date(Date.now() + 10 * 60 * 1000).toISOString();
        await openAndIssueDraft({
            action_id: 'act-t026-pay-1',
            draft_id: 'draft-t026-pay-1',
            tool_name: 'create_payment',
            version: 1,
            state: 'ready',
            patient_id: 2001,
            patient_name: 'Mona Hassan',
            amount: '250.50',
            currency: 'EGP',
            payment_notes: 'Cash desk receipt #88',
            current_patient_due: '1000.00',
            parameters: {
                patient_name: 'Mona Hassan',
                amount: '250.50',
                notes: 'Cash desk receipt #88',
            },
            expires_at: expiry,
            confirmation_eligible: true,
            confirmation_challenge: 'chal-t026-v1',
            warnings: [],
            saved: false,
            approved: false,
        });

        expect(screen.getByTestId('action-draft-payment-amount')).toHaveTextContent('250.50 EGP');
        expect(screen.getByTestId('action-draft-payment-due')).toHaveTextContent('1000.00 EGP');
        expect(screen.getByTestId('action-draft-payment-notes')).toHaveTextContent('Cash desk receipt #88');

        fireEvent.click(screen.getByRole('button', { name: /Edit action draft/ }));
        const amountInput = screen.getByDisplayValue('250.50');
        fireEvent.change(amountInput, { target: { value: '200.50' } });

        patchActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t026-pay-1',
                draft_id: 'draft-t026-pay-2',
                tool_name: 'create_payment',
                version: 2,
                state: 'ready',
                patient_id: 2001,
                patient_name: 'Mona Hassan',
                amount: '200.50',
                currency: 'EGP',
                payment_notes: 'Cash desk receipt #88',
                current_patient_due: '1000.00',
                parameters: {
                    patient_name: 'Mona Hassan',
                    amount: '200.50',
                    notes: 'Cash desk receipt #88',
                },
                expires_at: expiry,
                confirmation_eligible: true,
                confirmation_challenge: 'chal-t026-v2',
                saved: false,
            },
        });

        fireEvent.click(screen.getByRole('button', { name: /Save edit/ }));
        await waitFor(() => expect(patchActionDraft).toHaveBeenCalledWith('act-t026-pay-1', {
            version: 1,
            parameters: {
                patient_name: 'Mona Hassan',
                amount: '200.50',
                notes: 'Cash desk receipt #88',
            },
        }));
        expect(screen.getByTestId('action-draft-payment-amount')).toHaveTextContent('200.50 EGP');

        // Also verify Arabic-Indic decimal string does not get coerced or NaN-corrupted
        fireEvent.click(screen.getByRole('button', { name: /Edit action draft/ }));
        fireEvent.change(screen.getByDisplayValue('200.50'), { target: { value: '٢٠٠٫٥٠' } });
        patchActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t026-pay-1',
                draft_id: 'draft-t026-pay-3',
                tool_name: 'create_payment',
                version: 3,
                state: 'ready',
                patient_id: 2001,
                patient_name: 'Mona Hassan',
                amount: '200.50',
                currency: 'EGP',
                current_patient_due: '1000.00',
                parameters: {
                    patient_name: 'Mona Hassan',
                    amount: '200.50',
                    notes: 'Cash desk receipt #88',
                },
                expires_at: expiry,
                confirmation_eligible: true,
                confirmation_challenge: 'chal-t026-v3',
                saved: false,
            },
        });
        fireEvent.click(screen.getByRole('button', { name: /Save edit/ }));
        await waitFor(() => expect(patchActionDraft).toHaveBeenLastCalledWith('act-t026-pay-1', {
            version: 2,
            parameters: {
                patient_name: 'Mona Hassan',
                amount: '٢٠٠٫٥٠',
                notes: 'Cash desk receipt #88',
            },
        }));

        confirmActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t026-pay-1',
                draft_id: 'draft-t026-pay-3',
                version: 3,
                state: 'succeeded',
                saved: true,
                executed: true,
                execution_status: 'succeeded',
                execution_id: 'synthetic-execution',
                conversation_id: 'conv-t021-1',
                target_entity_type: 'payment',
                target_entity_id: '551',
                message: 'Payment recorded',
            },
        });
        fireEvent.click(screen.getByRole('button', { name: /Confirm pending action/ }));
        await waitFor(() => expect(confirmActionDraft).toHaveBeenCalledWith('act-t026-pay-1', {
            version: 3,
            challenge: 'chal-t026-v3',
            idempotency_key: expect.any(String),
        }));
        expect(screen.queryByTestId('action-draft-payment-due')).not.toBeInTheDocument();
    });

    it('renders explicit treatment preview, tooth status preview, deferred payment review banner, and independent companion draft tabs (T027)', async () => {
        const expiry = new Date(Date.now() + 9 * 60 * 1000).toISOString();
        sendAIQuery.mockResolvedValueOnce({
            data: {
                success: true,
                tool: 'response',
                message: '⚠️ تم إعداد مسودة العلاج فقط؛ المبلغ المدفوع يتطلب مراجعة دفع منفصلة.',
                risk_level: 'CONFIRMATION_REQUIRED',
                data: {
                    action_id: 'act-t027-tx-1',
                    draft_id: 'draft-t027-tx-1',
                    tool_name: 'add_treatment_voice',
                    draft_version: 1,
                    draft_state: 'ready',
                    patient_id: 3001,
                    patient_name: 'Salma Clinical',
                    tooth_key: '14',
                    treatment_procedure: 'Composite Filling',
                    treatment_status: 'Pending',
                    treatment_cost: '1200.50',
                    currency: 'EGP',
                    treatment_diagnosis: 'Deep Caries',
                    clinical_notes: 'Post-op sensitivity check',
                    deferred_payment_amount: '400.00',
                    warnings: ['payment_requires_authorized_review'],
                    parameters: {
                        patient_name: 'Salma Clinical',
                        procedure: 'Composite Filling',
                        tooth_number: '14',
                        status: 'Pending',
                        cost: '1200.50',
                        diagnosis: 'Deep Caries',
                        notes: 'Post-op sensitivity check',
                    },
                    expires_at: expiry,
                    confirmation_eligible: true,
                    confirmation_challenge: 'chal-t027-tx-1',
                },
            },
        });

        render(<ChatUnderProvider />);
        fireEvent.click(screen.getByLabelText(/Toggle assistant/i));
        await waitForHistoryReady();
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'Plan Composite Filling tooth #14 cost 1200.50 paid 400' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });

        await waitFor(() => expect(screen.getByTestId('action-draft-preview')).toBeInTheDocument());
        expect(screen.getByTestId('action-draft-tooth')).toHaveTextContent('14');
        expect(screen.getByTestId('action-draft-treatment-procedure')).toHaveTextContent('Composite Filling');
        expect(screen.getByTestId('action-draft-treatment-status')).toHaveTextContent('Pending');
        expect(screen.getByTestId('action-draft-treatment-cost')).toHaveTextContent('1200.50 EGP');
        expect(screen.getByTestId('action-draft-treatment-diagnosis')).toHaveTextContent('Deep Caries');
        expect(screen.getByTestId('action-draft-clinical-notes')).toHaveTextContent('Post-op sensitivity check');
        expect(screen.getByTestId('action-draft-deferred-payment')).toHaveTextContent('400.00 EGP');

        // Companion treatment + separate payment drafts allow explicit manual switching without auto-confirm
        sendAIQuery.mockResolvedValueOnce({
            data: {
                success: true,
                tool: 'response',
                message: '⚠️ تم إعداد مسودة العلاج ومسودة الدفعة المنفصلة.',
                risk_level: 'CONFIRMATION_REQUIRED',
                data: {
                    action_drafts: [
                        {
                            action_id: 'act-t027-tx-2',
                            draft_id: 'draft-t027-tx-2',
                            tool_name: 'add_treatment_voice',
                            version: 1,
                            state: 'ready',
                            patient_id: 3001,
                            patient_name: 'Salma Clinical',
                            tooth_key: '36',
                            treatment_procedure: 'Root Canal',
                            treatment_status: 'Done',
                            treatment_cost: '1500.00',
                            currency: 'EGP',
                            parameters: {
                                patient_name: 'Salma Clinical',
                                procedure: 'Root Canal',
                                tooth_number: '36',
                                status: 'Done',
                                cost: '1500.00',
                            },
                            expires_at: expiry,
                            confirmation_eligible: true,
                            confirmation_challenge: 'chal-t027-tx-2',
                        },
                        {
                            action_id: 'act-t027-pay-2',
                            draft_id: 'draft-t027-pay-2',
                            tool_name: 'create_payment',
                            version: 1,
                            state: 'ready',
                            patient_id: 3001,
                            patient_name: 'Salma Clinical',
                            amount: '500.00',
                            currency: 'EGP',
                            current_patient_due: '1500.00',
                            parameters: {
                                patient_id: 3001,
                                patient_name: 'Salma Clinical',
                                amount: '500.00',
                            },
                            expires_at: expiry,
                            confirmation_eligible: true,
                            confirmation_challenge: 'chal-t027-pay-2',
                        },
                    ],
                },
            },
        });

        fireEvent.change(input, { target: { value: 'Root Canal tooth #36 cost 1500 paid 500' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });

        await waitFor(() => expect(screen.getByTestId('action-draft-companion-tabs')).toBeInTheDocument());
        expect(screen.getByTestId('action-draft-treatment-procedure')).toHaveTextContent('Root Canal');
        expect(screen.queryByTestId('action-draft-payment-amount')).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: /2\. create_payment/ }));
        expect(screen.getByTestId('action-draft-payment-amount')).toHaveTextContent('500.00 EGP');

        confirmActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t027-pay-2',
                draft_id: 'draft-t027-pay-2',
                version: 1,
                state: 'succeeded',
                saved: true,
                executed: true,
                execution_status: 'succeeded',
                execution_id: 'synthetic-execution',
                conversation_id: 'conv-t021-1',
                message: 'Payment recorded',
            },
        });
        fireEvent.click(screen.getByRole('button', { name: /Confirm pending action/ }));
        await waitFor(() => expect(confirmActionDraft).toHaveBeenLastCalledWith('act-t027-pay-2', {
            version: 1,
            challenge: 'chal-t027-pay-2',
            idempotency_key: expect.any(String),
        }));

        // Explicit tooth status chart preview renders tooth condition without defaulting to Healthy
        sendAIQuery.mockResolvedValueOnce({
            data: {
                success: true,
                tool: 'response',
                message: '⚠️ مراجعة تحديث حالة السن.',
                risk_level: 'CONFIRMATION_REQUIRED',
                data: {
                    action_id: 'act-t027-tooth-1',
                    draft_id: 'draft-t027-tooth-1',
                    tool_name: 'update_tooth_status',
                    draft_version: 1,
                    draft_state: 'ready',
                    patient_id: 3001,
                    patient_name: 'Salma Clinical',
                    tooth_key: '14',
                    tooth_condition: 'Fractured',
                    clinical_notes: 'Mesial cusp chip',
                    parameters: {
                        patient_name: 'Salma Clinical',
                        tooth_number: '14',
                        condition: 'Fractured',
                        notes: 'Mesial cusp chip',
                    },
                    expires_at: expiry,
                    confirmation_eligible: true,
                    confirmation_challenge: 'chal-t027-tooth-1',
                },
            },
        });
        fireEvent.change(input, { target: { value: 'Tooth #14 is fractured' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
        await waitFor(() => expect(screen.getByTestId('action-draft-tooth-condition')).toBeInTheDocument());
        expect(screen.getByTestId('action-draft-tooth')).toHaveTextContent('14');
        expect(screen.getByTestId('action-draft-tooth-condition')).toHaveTextContent('Fractured');
        expect(screen.getByTestId('action-draft-clinical-notes')).toHaveTextContent('Mesial cusp chip');
    });

    it('renders learn_clinic_info and forget_info preview provenance and keeps snapshot_* fields read-only', async () => {
        const expiry = new Date(Date.now() + 10 * 60 * 1000).toISOString();
        sendAIQuery.mockResolvedValueOnce({
            data: {
                success: true,
                tool: 'response',
                message: '⚠️ مراجعة حفظ معلومة العيادة.',
                risk_level: 'CONFIRMATION_REQUIRED',
                data: {
                    action_id: 'act-t028-learn-1',
                    draft_id: 'draft-t028-learn-1',
                    tool_name: 'learn_clinic_info',
                    draft_version: 1,
                    draft_state: 'ready',
                    knowledge_text: 'ساعات العمل من 9 صباحاً حتى 9 مساءً',
                    knowledge_category: 'hours',
                    knowledge_source: 'confirmed_assistant',
                    knowledge_actor_name: 'Admin User',
                    knowledge_actor_id: 102,
                    parameters: {
                        info_text: 'ساعات العمل من 9 صباحاً حتى 9 مساءً',
                        category: 'hours',
                    },
                    expires_at: expiry,
                    confirmation_eligible: true,
                    confirmation_challenge: 'chal-t028-learn-1',
                },
            },
        });

        render(<ChatUnderProvider />);
        fireEvent.click(screen.getByLabelText(/Toggle assistant/i));
        await waitForHistoryReady();
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'احفظ ساعات العمل من 9 صباحاً حتى 9 مساءً' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });

        await waitFor(() => expect(screen.getByTestId('action-draft-knowledge-text')).toBeInTheDocument());
        expect(screen.getByTestId('action-draft-knowledge-text')).toHaveTextContent('ساعات العمل من 9 صباحاً حتى 9 مساءً');
        expect(screen.getByTestId('action-draft-knowledge-category')).toHaveTextContent('hours');
        expect(screen.getByTestId('action-draft-knowledge-source')).toHaveTextContent('confirmed_assistant');
        expect(screen.getByTestId('action-draft-knowledge-actor')).toHaveTextContent('Admin User');

        confirmActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-t028-learn-1',
                draft_id: 'draft-t028-learn-1',
                version: 1,
                state: 'succeeded',
                saved: true,
                executed: true,
                execution_status: 'succeeded',
                execution_id: 'synthetic-execution',
                conversation_id: 'conv-t021-1',
                message: 'تم تنفيذ وحفظ الإجراء (learn_clinic_info) بنجاح.',
            },
        });
        fireEvent.click(screen.getByRole('button', { name: /Confirm pending action/ }));
        await waitFor(() => expect(confirmActionDraft).toHaveBeenCalledWith('act-t028-learn-1', {
            version: 1,
            challenge: 'chal-t028-learn-1',
            idempotency_key: expect.any(String),
        }));

        // forget_info renders resolved item provenance and hides server snapshot_* fields in edit mode
        sendAIQuery.mockResolvedValueOnce({
            data: {
                success: true,
                tool: 'response',
                message: '⚠️ مراجعة حذف معلومة العيادة.',
                risk_level: 'CONFIRMATION_REQUIRED',
                data: {
                    action_id: 'act-t028-forget-1',
                    draft_id: 'draft-t028-forget-1',
                    tool_name: 'forget_info',
                    draft_version: 1,
                    draft_state: 'ready',
                    knowledge_item_id: '11111111-2222-3333-4444-555555555555',
                    knowledge_text: 'ساعات العمل من 9 صباحاً حتى 9 مساءً',
                    knowledge_category: 'hours',
                    knowledge_source: 'confirmed_assistant',
                    knowledge_created_at: '2026-11-18T10:00:00+00:00',
                    knowledge_actor_name: 'Admin User',
                    knowledge_actor_id: 102,
                    parameters: {
                        item_id: '11111111-2222-3333-4444-555555555555',
                        snapshot_digest: 'abc123',
                        snapshot_text: 'ساعات العمل من 9 صباحاً حتى 9 مساءً',
                        snapshot_source: 'confirmed_assistant',
                    },
                    expires_at: expiry,
                    confirmation_eligible: true,
                    confirmation_challenge: 'chal-t028-forget-1',
                },
            },
        });

        fireEvent.change(input, { target: { value: 'انسي معلومة 11111111-2222-3333-4444-555555555555' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });

        await waitFor(() => expect(screen.getByTestId('action-draft-knowledge-item-id')).toBeInTheDocument());
        expect(screen.getByTestId('action-draft-knowledge-item-id')).toHaveTextContent('11111111-2222-3333-4444-555555555555');
        expect(screen.getByTestId('action-draft-knowledge-created-at')).toHaveTextContent('2026-11-18T10:00:00+00:00');
        expect(screen.getByTestId('action-draft-knowledge-actor')).toHaveTextContent('Admin User');

        fireEvent.click(screen.getByRole('button', { name: /Edit action draft/ }));
        expect(screen.getByLabelText('item_id')).toBeInTheDocument();
        expect(screen.queryByLabelText('snapshot_digest')).not.toBeInTheDocument();
        expect(screen.queryByLabelText('snapshot_text')).not.toBeInTheDocument();
    });
});
