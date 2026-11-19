import { beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import AIChat from './AIChat';
import {
    confirmActionDraft,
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
    quota: { is_enabled: true, daily_limit: 2, remaining_quota: null },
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
vi.mock('@/hooks/useVoiceInput', () => ({ useVoiceInput: () => ({ isListening: false, stopListening: fixture.noop, startListening: fixture.noop, toggleListening: fixture.noop, speechSupported: false }) }));
vi.mock('@/hooks/useTextToSpeech', () => ({ useTextToSpeech: () => ({ ttsEnabled: false, setTtsEnabled: fixture.noop, speakText: fixture.noop }) }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key, options) => options?.defaultValue || key }) }));

beforeEach(() => {
    vi.clearAllMocks();
    fixture.quota = { is_enabled: true, daily_limit: 2, remaining_quota: null };
    fixture.capabilities = { ai_insights: { key: 'ai_insights', effective_allowed: true, reason_code: 'active_grant' } };
    listConversations.mockResolvedValue({ data: [] });
    getConversation.mockResolvedValue({ data: null });
    createConversation.mockResolvedValue({
        data: { id: 'conv-quota-1', kind: 'general', patient_id: null, version: 1 },
    });
    getPatients.mockResolvedValue({ data: [] });
    Element.prototype.scrollIntoView = vi.fn();
});

async function open() {
    const view = render(<ChatUnderProvider />);
    fireEvent.click(screen.getByRole('button', { name: /Toggle assistant/ }));
    // T030: wait for authorized history readiness before exercising sends.
    await waitFor(() => expect(screen.getByTestId('assistant-panel')).toHaveAttribute('data-history-ready', 'true'));
    return view;
}

it('shows unavailable rather than fabricating zero remaining', async () => {
    await open();
    expect(screen.getByText(/Quota unavailable/)).toBeInTheDocument();
    expect(screen.queryByText('المتبقي اليوم: 0 من 2')).not.toBeInTheDocument();
});

it('keeps an already admitted draft-bound confirmation usable when the daily quota is exhausted', async () => {
    fixture.quota = { is_enabled: true, daily_limit: 2, remaining_quota: 1 };
    const futureExpiry = new Date(Date.now() + 10 * 60 * 1000).toISOString();
    sendAIQuery.mockResolvedValue({
        data: {
            success: true,
            tool: 'response',
            message: 'Draft ready',
            data: {
                action_drafts: [
                    {
                        action_id: 'act-quota-1',
                        draft_id: 'draft-quota-1',
                        tool_name: 'create_payment',
                        version: 1,
                        state: 'ready',
                        patient_id: 1001,
                        patient_name: 'Ahmed Synthetic',
                        parameters: { patient_name: 'Ahmed Synthetic', amount: 250 },
                        expires_at: futureExpiry,
                        confirmation_eligible: true,
                        confirmation_challenge: 'opaque-server-challenge-q1',
                        saved: false,
                        approved: false,
                    },
                ],
            },
        },
    });
    confirmActionDraft.mockResolvedValue({
        data: {
            action_id: 'act-quota-1',
            draft_id: 'draft-quota-1',
            version: 1,
            state: 'ready',
            saved: false,
            executed: false,
            execution_status: 'execution_deferred',
            message: 'Validated (executor pending)',
        },
    });

    const view = await open();
    const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
    fireEvent.change(input, { target: { value: 'سجل دفعة 250' } });
    fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });

    await waitFor(() => expect(screen.getByTestId('action-draft-preview')).toBeInTheDocument());

    // Simulate daily quota reaching 0 after draft was issued
    fixture.quota = { is_enabled: true, daily_limit: 2, remaining_quota: 0 };
    view.rerender(<ChatUnderProvider />);

    expect(screen.getByText(/تم استهلاك الحصة اليومية بالكامل/)).toBeInTheDocument();
    sendAIQuery.mockClear();

    fireEvent.click(screen.getByRole('button', { name: /Confirm pending action/ }));
    await waitFor(() => expect(confirmActionDraft).toHaveBeenCalledWith('act-quota-1', {
        version: 1,
        challenge: 'opaque-server-challenge-q1',
        idempotency_key: expect.any(String),
    }));
    expect(sendAIQuery).not.toHaveBeenCalled();
    await waitFor(() => expect(fixture.refresh).toHaveBeenCalled());
});
