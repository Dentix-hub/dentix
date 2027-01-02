import { beforeEach, describe, expect, it, vi } from 'vitest';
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
import { queryKeys } from '@/lib/queryClient';

const fixture = vi.hoisted(() => ({
    quota: { is_enabled: true, daily_limit: 10, remaining_quota: 5, timezone: 'Africa/Cairo' },
    language: 'ar',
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
            capabilities: { ai_insights: { key: 'ai_insights', effective_allowed: true, reason_code: 'active_grant' } },
        },
    });
    useTenantStore.getState = () => ({ fetchTenant: fixture.refresh });
    useTenantStore.subscribe = vi.fn();
    return { useTenantStore };
});

vi.mock('@/hooks/useVoiceInput', () => ({
    useVoiceInput: () => ({
        isListening: false, stopListening: fixture.noop, startListening: fixture.noop,
        toggleListening: fixture.noop, speechSupported: true, transcript: '',
    }),
}));
vi.mock('@/hooks/useTextToSpeech', () => ({
    useTextToSpeech: () => ({ ttsEnabled: false, setTtsEnabled: fixture.noop, speakText: fixture.noop }),
}));
vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, options) => (typeof options === 'string' ? options : options?.defaultValue || key),
        i18n: { language: fixture.language, dir: () => (fixture.language === 'ar' ? 'rtl' : 'ltr') },
    }),
}));

function renderWithCache() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const view = render(
        <QueryClientProvider client={client}>
            <AIChat />
        </QueryClientProvider>,
    );
    return { client, view };
}

async function openPanel() {
    fireEvent.click(screen.getByTestId('assistant-floating-launcher'));
    await waitFor(() => expect(screen.getByTestId('assistant-panel')).toHaveAttribute('data-history-ready', 'true'));
    return screen.getByTestId('assistant-panel');
}

function draftTurn(overrides = {}) {
    return {
        data: {
            success: true,
            tool: 'response',
            message: 'Draft ready',
            data: {
                action_drafts: [{
                    action_id: 'act-a11y',
                    draft_id: 'draft-a11y',
                    conversation_id: 'conv-a11y',
                    tool_name: 'create_payment',
                    version: 1,
                    state: 'ready',
                    patient_id: 1001,
                    patient_name: 'Synthetic Patient',
                    amount: '250',
                    currency: 'EGP',
                    parameters: { amount: 250 },
                    expires_at: new Date(Date.now() + 10 * 60 * 1000).toISOString(),
                    confirmation_eligible: true,
                    confirmation_challenge: 'challenge-a11y',
                    saved: false,
                    executed: false,
                    ...overrides,
                }],
            },
        },
    };
}

beforeEach(() => {
    vi.clearAllMocks();
    fixture.quota = { is_enabled: true, daily_limit: 10, remaining_quota: 5, timezone: 'Africa/Cairo' };
    fixture.language = 'ar';
    listConversations.mockResolvedValue({ data: [] });
    getConversation.mockResolvedValue({ data: null });
    createConversation.mockResolvedValue({ data: { id: 'conv-a11y', kind: 'general', patient_id: null } });
    getPatients.mockResolvedValue({ data: [{ id: 1001, full_name: 'Synthetic Patient' }] });
    Element.prototype.scrollIntoView = vi.fn();
});

describe('AIChat keyboard, dialog and RTL/LTR access', () => {
    it('exposes a labelled modal dialog, accessible icon buttons and a polite log', async () => {
        renderWithCache();
        const panel = await openPanel();
        expect(panel).toHaveAttribute('role', 'dialog');
        expect(panel).not.toHaveAttribute('aria-modal');
        expect(panel).toHaveAttribute('aria-labelledby', 'ai-assistant-title');
        expect(screen.getByText('ai_chat.title')).toHaveAttribute('id', 'ai-assistant-title');
        expect(screen.getByRole('log')).toHaveAttribute('aria-live', 'polite');
        expect(screen.getByRole('button', { name: /Toggle voice input/ })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /Send message/ })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'ai_chat.toggle_sound_on' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /close_assistant/ })).toBeInTheDocument();
    });

    it('moves direction with Arabic/English and keeps a usable mobile-web panel', async () => {
        const { view } = renderWithCache();
        const panel = await openPanel();
        expect(panel).toHaveAttribute('data-dir', 'rtl');
        expect(panel.className).toContain('max-w-[calc(100vw-3rem)]');
        expect(panel.className).toContain('max-h-[70vh]');
        expect(panel.className).toContain('safe-area-inset-bottom');

        fixture.language = 'en';
        view.rerender(
            <QueryClientProvider client={new QueryClient()}>
                <AIChat />
            </QueryClientProvider>,
        );
        expect(screen.getByTestId('assistant-panel')).toHaveAttribute('data-dir', 'ltr');
    });

    it('closes on Escape and returns focus to the launcher', async () => {
        renderWithCache();
        const panel = await openPanel();
        const launcher = screen.getByTestId('assistant-floating-launcher');
        expect(document.activeElement).not.toBe(launcher);
        fireEvent.keyDown(panel, { key: 'Escape' });
        await waitFor(() => expect(screen.queryByTestId('assistant-panel')).not.toBeInTheDocument());
        expect(document.activeElement).toBe(launcher);
    });

    it('keeps Tab focus inside the dialog', async () => {
        renderWithCache();
        const panel = await openPanel();
        const focusables = Array.from(panel.querySelectorAll(
            'button:not([disabled]), [href], input:not([disabled]), select:not([disabled])',
        ));
        expect(focusables.length).toBeGreaterThan(2);
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        last.focus();
        fireEvent.keyDown(panel, { key: 'Tab' });
        expect(document.activeElement).toBe(first);
    });
});

describe('AIChat safe outcomes and scoped cache refresh', () => {
    it('shows clinic quota exhaustion as a distinct local state', async () => {
        fixture.quota = { is_enabled: true, daily_limit: 10, remaining_quota: 0, timezone: 'Africa/Cairo' };
        renderWithCache();
        await openPanel();
        expect(screen.getByText(/تم استهلاك الحصة اليومية/)).toBeInTheDocument();
        expect(screen.getByPlaceholderText('ai_chat.chat.input_placeholder')).toBeDisabled();
    });

    it('shows temporary provider capacity without echoing technical details', async () => {
        renderWithCache();
        await openPanel();
        sendAIQuery.mockRejectedValueOnce({
            response: { status: 429, data: {
                error: 'provider_capacity_unavailable',
                detail: 'Traceback provider_capacity_unavailable at /app/x.py',
            } },
        });
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'status' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
        await waitFor(() => expect(screen.getByText(/provider temporarily unavailable/i)).toBeInTheDocument());
        expect(screen.queryByText(/Traceback/)).not.toBeInTheDocument();
    });

    it.each([
        ['capacity_blocked', 'provider_capacity_unavailable', /provider temporarily unavailable/i],
        ['denied', 'limit_exceeded', /daily quota fully consumed/i],
    ])('shows a typed %s turn returned with HTTP 200', async (requestStatus, error, label) => {
        renderWithCache();
        await openPanel();
        sendAIQuery.mockResolvedValueOnce({
            data: {
                conversation_id: 'conv-a11y', request_status: requestStatus,
                outcome_type: 'error', success: false, error,
                message: 'Nadia Clinic owes 125 EGP',
            },
        });
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'status' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
        expect(await screen.findByText(label)).toBeInTheDocument();
        expect(screen.queryByText(/Nadia Clinic owes/)).not.toBeInTheDocument();
    });

    it('refreshes only the saved entity view through a real QueryClientProvider', async () => {
        const { client } = renderWithCache();
        const target = [queryKeys.patientPayments(1001)];
        const otherPatient = [queryKeys.patientPayments(2002)];
        const unrelated = [queryKeys.expenses];
        for (const key of [...target, ...otherPatient, ...unrelated]) client.setQueryData(key, { synthetic: true });

        sendAIQuery.mockResolvedValueOnce(draftTurn());
        await openPanel();
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'record a payment' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
        await screen.findByTestId('action-draft-preview');

        confirmActionDraft.mockResolvedValueOnce({
            data: {
                action_id: 'act-a11y', draft_id: 'draft-a11y', conversation_id: 'conv-a11y',
                version: 1, state: 'succeeded', saved: true, executed: true,
                execution_status: 'succeeded', execution_id: 'exec-a11y',
                target_entity_type: 'payment', target_entity_id: '77', patient_id: 1001,
                message: 'Payment recorded',
            },
        });
        fireEvent.click(screen.getByRole('button', { name: /Confirm pending action/ }));
        await waitFor(() => expect(client.getQueryState(target[0])?.isInvalidated).toBe(true));
        expect(client.getQueryState(otherPatient[0])?.isInvalidated).toBeFalsy();
        expect(client.getQueryState(unrelated[0])?.isInvalidated).toBeFalsy();
    });
});

describe('AIChat read results on small screens', () => {
    it('shows each balance once, keeps the full count and discloses sources on demand', async () => {
        renderWithCache();
        await openPanel();
        sendAIQuery.mockResolvedValueOnce({ data: {
            success: true, tool: 'get_patients_with_balance',
            data: {
                message: '💳 المرضى المدينين: 31 مريض\n💰 إجمالي المستحق: 9,000 جنيه\n• مثال تجريبي: 240 جنيه',
                patients: [{ name: 'مثال تجريبي', balance: 240 }],
                display: {
                    total_outstanding: { state: 'ok', value: '9000.25' },
                    balances: [{ state: 'ok', value: '240.01' }],
                },
                provenance: { source: 'patient_service:bilateral_balance_aggregate', policy: 'RECEIVABLE_READ', retrieved_at: '2027-01-02T03:04:05Z' },
            },
        } });
        const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
        fireEvent.change(input, { target: { value: 'balances' } });
        fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
        const log = screen.getByRole('log');
        await waitFor(() => expect(log).toHaveTextContent('مثال تجريبي'));
        expect(log.textContent.match(/مثال تجريبي/g)).toHaveLength(1);
        expect(log).toHaveTextContent('31');
        expect(log).toHaveTextContent('9,000.25');
        expect(log).toHaveTextContent('240.01');
        expect(log).not.toHaveTextContent(/patient_service|RECEIVABLE_READ|2027-01-02|💳/);
        const info = screen.getByTestId('ai-source-toggle');
        expect(info).toHaveAttribute('aria-expanded', 'false');
        fireEvent.click(info);
        expect(info).toHaveAttribute('aria-expanded', 'true');
        expect(screen.getByTestId('ai-read-provenance').querySelector('time')).toHaveAttribute('dateTime', '2027-01-02T03:04:05Z');
        expect(log.textContent.match(/مثال تجريبي/g)).toHaveLength(1);
        fireEvent.click(info);
        expect(screen.queryByTestId('ai-read-provenance')).toBeNull();
    });
});
