import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import AIChat from './AIChat';
import {
    cancelActionDraft,
    confirmActionDraft,
    getActionDraft,
    patchActionDraft,
    sendAIQuery,
} from '@/api';

const fixture = vi.hoisted(() => ({
    quota: { is_enabled: true, daily_limit: 10, remaining_quota: 5, timezone: 'Africa/Cairo' },
    capabilities: { ai_insights: { key: 'ai_insights', effective_allowed: true, reason_code: 'active_grant' } },
    refresh: vi.fn(),
    noop: vi.fn(),
}));

vi.mock('@/api', () => ({
    sendAIQuery: vi.fn(),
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

async function openAndIssueDraft(draftOverrides = {}) {
    sendAIQuery.mockResolvedValueOnce(makeDraftResponse(draftOverrides));
    const view = render(<AIChat />);
    fireEvent.click(screen.getByRole('button', { name: /Toggle assistant/ }));
    const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
    fireEvent.change(input, { target: { value: 'سجل دفعة 250' } });
    fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
    await waitFor(() => expect(screen.getByTestId('action-draft-preview')).toBeInTheDocument());
    return view;
}

beforeEach(() => {
    vi.clearAllMocks();
    fixture.quota = { is_enabled: true, daily_limit: 10, remaining_quota: 5, timezone: 'Africa/Cairo' };
    Element.prototype.scrollIntoView = vi.fn();
});

describe('T021 AIChat draft-bound preview and button contracts', () => {
    it('renders no demo draft initially and sends draft-bound confirm without prose or confirmed=true', async () => {
        const view = render(<AIChat />);
        fireEvent.click(screen.getByRole('button', { name: /Toggle assistant/ }));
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
            parameters: { patient_name: 'Ahmed Synthetic', amount: 450 },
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
        view.rerender(<AIChat />);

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
        view.rerender(<AIChat />);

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
        qView.rerender(<AIChat />);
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
            await waitFor(() => expect(getActionDraft).toHaveBeenCalledTimes(1));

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

        render(<AIChat />);
        fireEvent.click(screen.getByRole('button', { name: /Toggle assistant/ }));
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

        expect(sendAIQuery).toHaveBeenCalledTimes(3);
        const thirdCallArgs = sendAIQuery.mock.calls[2];
        expect(thirdCallArgs[0]).toBe('Explain brushing frequency.');
        expect(thirdCallArgs[1].last_patient_name).toBeNull();
        const serializedCtx = JSON.stringify(thirdCallArgs[1].context);
        expect(serializedCtx).toContain('What is oral hygiene?');
        expect(serializedCtx).toContain('Oral hygiene keeps teeth clean.');
        expect(serializedCtx).not.toContain(regName);
        expect(serializedCtx).not.toContain('01574447706');
        expect(serializedCtx).not.toContain(regSummary);
    });
});
