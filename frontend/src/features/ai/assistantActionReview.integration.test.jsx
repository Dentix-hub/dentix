import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import Layout from '@/layouts/Layout';
import AssistantLauncherButton from './AssistantLauncherButton';
import { useAssistantPanelStore } from './assistantPanel.store';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';
import { resetRestoreEpochDiscovery } from '@/pwa/restoreEpoch';
import { createAssistantTransportFake, envelope } from './assistantTransportFake';

// T031 — production-path review-card checks. The real apiClient, envelope
// unwrapping, action contracts and panel store run against a synthetic
// transport; no model, purchase or real clinic data is involved.

const fixture = vi.hoisted(() => ({
    user: { id: 1, username: 'dr_one', role: 'doctor', tenant_id: 201, full_name: 'Dr One' },
    snapshot: {
        tenant_id: 201,
        effective_subscription_status: 'active',
        can_read_clinical: true,
        can_write_clinical: true,
        can_create_appointments: true,
        can_write_billable: true,
        capacities: { seats: { is_enabled: true }, ai: { is_enabled: true, daily_limit: 10, remaining_quota: 9 } },
        capabilities: { ai_insights: { key: 'ai_insights', effective_allowed: true, reason_code: 'active_grant' } },
    },
    snapshotRef: null,
}));

vi.mock('@/api/settings', () => ({
    getTenantEntitlements: vi.fn(() => Promise.resolve({ data: { data: fixture.snapshotRef } })),
}));
vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({ user: fixture.user, logout: vi.fn() }),
}));
vi.mock('@/store/ui.store', () => ({
    useUIStore: () => ({ sidebarOpen: false, setSidebarOpen: vi.fn(), darkMode: false, toggleDarkMode: vi.fn() }),
}));
vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, options) => (typeof options === 'string' ? options : options?.defaultValue || key),
        i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    }),
}));
vi.mock('@/shared/ui/GlobalSearch', () => ({ default: () => <div data-testid="global-search" /> }));
vi.mock('@/shared/ui/NotificationBell', () => ({ default: () => <div data-testid="notification-bell" /> }));
vi.mock('@/shared/ui/GlobalBanner', () => ({ default: () => null }));
vi.mock('@/shared/ui/SubscriptionBanner', () => ({ default: () => null }));
vi.mock('@/shared/ui/CommandPalette', () => ({ default: () => null }));
vi.mock('@/features/admin/SuperAdmin/SuperAdminCommandPalette', () => ({ default: () => null }));
vi.mock('@/shared/ui/modals/KeyboardShortcutsModal', () => ({ default: () => null }));
vi.mock('@/hooks/usePatients', () => ({ usePatients: () => ({ data: [] }), usePrefetchPatients: () => vi.fn() }));
vi.mock('@/hooks/useAppointments', () => ({ useAppointments: () => ({ data: [] }), usePrefetchAppointments: () => vi.fn() }));
vi.mock('@/hooks/useDashboard', () => ({ usePrefetchDashboard: () => vi.fn() }));
vi.mock('@/hooks/useVoiceInput', () => ({
    useVoiceInput: () => ({
        isListening: false, stopListening: vi.fn(), startListening: vi.fn(),
        toggleListening: vi.fn(), speechSupported: false, transcript: '',
    }),
}));
vi.mock('@/hooks/useTextToSpeech', () => ({
    useTextToSpeech: () => ({ ttsEnabled: false, setTtsEnabled: vi.fn(), speakText: vi.fn() }),
}));

const futureExpiry = () => new Date(Date.now() + 10 * 60 * 1000).toISOString();

function draftSeed(overrides = {}) {
    return {
        action_id: 'act-a',
        draft_id: 'draft-a',
        conversation_id: 'conv-1',
        tool_name: 'create_payment',
        version: 1,
        state: 'ready',
        patient_id: 1001,
        patient_name: 'Patient A Synthetic',
        amount: '250',
        currency: 'EGP',
        parameters: { amount: 250 },
        expires_at: futureExpiry(),
        confirmation_eligible: true,
        confirmation_challenge: 'challenge-a-v1',
        saved: false,
        executed: false,
        ...overrides,
    };
}

function successReceipt(overrides = {}) {
    return {
        action_id: 'act-a',
        draft_id: 'draft-a',
        conversation_id: 'conv-1',
        version: 1,
        execution_id: 'execution-77',
        state: 'succeeded',
        saved: true,
        approved: true,
        executed: true,
        execution_status: 'succeeded',
        outcome: 'domain_commit_succeeded',
        message: 'Payment recorded',
        target_entity_type: 'payment',
        target_entity_id: '77',
        ...overrides,
    };
}

function createServer() {
    return {
        owner: '1:201',
        nextId: 1,
        conversations: [],
        drafts: new Map(),
        nextDrafts: [],
        nextGroups: [],
        confirmHandler: null,
        cancelHandler: null,
        patchHandler: null,
        getHandler: null,
        deferConfirmFor: null,
        deferReviewFor: null,
    };
}

let server;
let transport;

function installRoutes() {
    transport.route('GET', (url) => url === '/api/auth/session', () =>
        envelope({ id: fixture.user.id, tenant_id: fixture.user.tenant_id, restore_epoch: 0 }));
    transport.route('GET', (url) => url === '/api/v1/users/me', () =>
        envelope({ id: fixture.user.id, tenant: { id: fixture.user.tenant_id, name: 'Synthetic Clinic', plan: 'premium', restore_epoch: 0 } }));
    transport.route('GET', (url) => url === '/api/v1/settings/entitlements', () => envelope(fixture.snapshot));
    transport.route('GET', (url) => url === '/api/v1/patients', () => envelope([
        { id: 1001, full_name: 'Patient A Synthetic' },
        { id: 1002, full_name: 'Patient B Synthetic' },
    ]));

    transport.route('POST', (url) => url === '/api/v1/ai/conversations', (call) => {
        const id = `conv-${server.nextId++}`;
        const conversation = {
            id, kind: call.body.kind, patient_id: call.body.patient_id ?? null,
            owner: server.owner, messages: [], updated_at: new Date().toISOString(),
        };
        server.conversations.push(conversation);
        return { status: 201, payload: envelope(conversation) };
    });
    transport.route('GET', (url) => url === '/api/v1/ai/conversations', (call) => {
        const list = server.conversations.filter((conversation) => {
            if (conversation.owner !== server.owner) return false;
            if (call.params?.kind && conversation.kind !== call.params.kind) return false;
            if (call.params?.patient_id != null && Number(conversation.patient_id) !== Number(call.params.patient_id)) return false;
            return true;
        });
        return envelope(list);
    });
    transport.route('GET', (url) => /\/api\/v1\/ai\/conversations\/[^/]+$/.test(url), (call) => {
        const id = call.url.split('/').pop();
        const conversation = server.conversations.find((item) => item.id === id && item.owner === server.owner);
        return conversation
            ? envelope({ ...conversation, messages: conversation.messages })
            : { status: 404, detail: 'not found' };
    });
    transport.route('POST', (url) => /\/api\/v1\/ai\/conversations\/[^/]+\/send$/.test(url), (call) => {
        const id = call.url.split('/')[5];
        const conversation = server.conversations.find((item) => item.id === id && item.owner === server.owner);
        if (!conversation) return { status: 404, detail: 'not found' };
        conversation.messages.push({ id: `m-${conversation.messages.length + 1}`, author: 'user', content: call.body.text });
        const answer = 'review this action';
        conversation.messages.push({ id: `m-${conversation.messages.length + 1}`, author: 'assistant', content: answer });
        const drafts = server.nextDrafts;
        const groups = server.nextGroups;
        server.nextDrafts = [];
        server.nextGroups = [];
        drafts.forEach((draft) => server.drafts.set(draft.action_id, { ...draft }));
        return envelope({
            request_id: `req-${server.nextId++}`,
            conversation_id: id,
            request_status: 'committed',
            outcome_type: drafts.length ? 'action_draft' : 'answer',
            success: true,
            message: answer,
            tool: 'response',
            action_drafts: drafts,
            action_groups: groups,
            data: {},
        });
    });

    transport.route('GET', (url) => /\/api\/v1\/ai\/actions\/[^/]+$/.test(url), (call) => {
        const id = call.url.split('/').pop();
        if (server.deferReviewFor === id) return transport.defer('review-late');
        if (server.getHandler) return server.getHandler(call, id);
        const draft = server.drafts.get(id);
        return draft ? envelope(draft) : { status: 404, detail: 'not found' };
    });
    transport.route('PATCH', (url) => /\/api\/v1\/ai\/actions\/[^/]+$/.test(url), (call) => {
        const id = call.url.split('/').pop();
        if (server.patchHandler) return server.patchHandler(call, id);
        const previous = server.drafts.get(id) || draftSeed({ action_id: id });
        const version = Number(previous.version) + 1;
        const challenge = `challenge-${id}-v${version}`;
        const updated = {
            ...previous,
            version,
            draft_id: `${previous.draft_id}-v${version}`,
            confirmation_challenge: challenge,
            confirmation_eligible: true,
            saved: false,
            executed: false,
            expires_at: futureExpiry(),
            parameters: { ...previous.parameters, ...call.body.parameters },
            amount: call.body.parameters?.amount ?? previous.amount,
        };
        server.drafts.set(id, updated);
        return envelope(updated);
    });
    transport.route('POST', (url) => /\/api\/v1\/ai\/actions\/[^/]+\/confirm$/.test(url), (call) => {
        const id = call.url.split('/')[5];
        if (server.deferConfirmFor === id) return transport.defer('confirm-late');
        if (server.confirmHandler) return server.confirmHandler(call, id);
        return envelope(successReceipt({ ...server.drafts.get(id), action_id: id, state: 'succeeded', saved: true, executed: true }));
    });
    transport.route('POST', (url) => /\/api\/v1\/ai\/actions\/[^/]+\/cancel$/.test(url), (call) => {
        const id = call.url.split('/')[5];
        if (server.cancelHandler) return server.cancelHandler(call, id);
        return envelope({
            action_id: id, state: 'cancelled', cancelled: true,
            message: 'Cancelled',
        });
    });
}

function PatientLaunchers() {
    return (
        <div>
            <Link to="/patients/1002">open chart B</Link>
            <AssistantLauncherButton
                testId="launcher-patient-a"
                context={{ kind: 'patient', patientId: 1001, source: 'patient_chart', sourceRefs: [{ kind: 'patient', id: 1001 }] }}
            />
            <AssistantLauncherButton
                testId="launcher-patient-b"
                context={{ kind: 'patient', patientId: 1002, source: 'appointment', sourceRefs: [{ kind: 'patient', id: 1002 }] }}
            />
        </div>
    );
}

function renderLayout() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter initialEntries={['/']}>
                <Routes>
                    <Route element={<Layout />}>
                        <Route index element={<PatientLaunchers />} />
                        <Route path="patients/:id" element={<PatientLaunchers />} />
                    </Route>
                </Routes>
            </MemoryRouter>
        </QueryClientProvider>,
    );
}

async function openFromLauncher(testId) {
    const launcher = await screen.findByTestId(testId);
    fireEvent.click(launcher);
    await screen.findByTestId('assistant-panel');
    await waitFor(() => expect(screen.getByTestId('assistant-panel')).toHaveAttribute('data-history-ready', 'true'));
}

async function sendText(text = 'issue a review card') {
    const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
    fireEvent.change(input, { target: { value: text } });
    fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
}

async function issueTurn({ drafts = [draftSeed()], groups = [] } = {}) {
    server.nextDrafts = drafts;
    server.nextGroups = groups;
    await sendText();
    await screen.findByTestId('action-draft-preview');
}

function storedContains(fragment) {
    for (const store of [window.localStorage, window.sessionStorage]) {
        for (let index = 0; index < store.length; index += 1) {
            if ((store.getItem(store.key(index)) || '').includes(fragment)) return true;
        }
    }
    return false;
}

beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    resetRestoreEpochDiscovery();
    fixture.user = { id: 1, username: 'dr_one', role: 'doctor', tenant_id: 201, full_name: 'Dr One' };
    fixture.snapshot = { ...fixture.snapshot, tenant_id: 201, capacities: { ...fixture.snapshot.capacities, ai: { ...fixture.snapshot.capacities.ai, remaining_quota: 9 } } };
    fixture.snapshotRef = fixture.snapshot;
    server = createServer();
    transport = createAssistantTransportFake();
    installRoutes();
    transport.install();
    useTenantStore.getState().clearTenant();
    useTenantStore.getState().setEntitlements(fixture.snapshot);
    useAuthStore.getState().setUser(fixture.user);
    useAssistantPanelStore.getState().resetForOwner('1:201');
    Element.prototype.scrollIntoView = vi.fn();
    renderLayout();
});

afterEach(() => {
    transport.restore();
    useAssistantPanelStore.getState().resetForOwner(null);
});

describe('T031 action review cards through the wired panel', () => {
    it('replaces the version and challenge after an amount edit and purges the prior confirmation', async () => {
        await openFromLauncher('launcher-patient-a');
        await issueTurn();

        fireEvent.click(screen.getByTestId('action-draft-edit'));
        fireEvent.change(screen.getByLabelText('amount'), { target: { value: '450' } });
        fireEvent.click(screen.getByRole('button', { name: /Save edit/ }));
        await waitFor(() => expect(transport.callsFor('/api/v1/ai/actions/act-a', 'PATCH')).toHaveLength(1));
        expect(transport.callsFor('/api/v1/ai/actions/act-a', 'PATCH')[0].body).toEqual({
            version: 1,
            parameters: { amount: '450' },
        });
        const preview = screen.getByTestId('action-draft-preview');
        await waitFor(() => expect(preview).toHaveTextContent('v2'));
        expect(preview).toHaveTextContent('450');

        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));
        const confirmCall = transport.callsFor('/confirm', 'POST')[0];
        expect(confirmCall.body).toEqual({
            version: 2,
            challenge: 'challenge-act-a-v2',
            idempotency_key: expect.any(String),
        });
        expect(confirmCall.body.challenge).not.toBe('challenge-a-v1');
        expect(confirmCall.url).toBe('/api/v1/ai/actions/act-a/confirm');
    });

    it('shows expiry from the server deadline and refuses confirmation', async () => {
        await openFromLauncher('launcher-patient-a');
        await issueTurn({ drafts: [draftSeed({
            expires_at: new Date(Date.now() - 60 * 1000).toISOString(),
        })] });

        const state = screen.getByTestId('action-draft-state');
        expect(state).toHaveAttribute('data-outcome', 'expired');
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        expect(transport.callsFor('/confirm', 'POST')).toHaveLength(0);

        // A server-reported expiry is equally truthful for a still-fresh clock.
        server.getHandler = (call, id) => envelope(draftSeed({
            action_id: id, state: 'expired', expires_at: new Date(Date.now() - 1000).toISOString(),
        }));
        await issueTurn({ drafts: [draftSeed({ action_id: 'act-expired-2', amount: '321' })] });
        await waitFor(() => expect(screen.getByTestId('action-draft-preview')).toHaveTextContent('321'));
        fireEvent.click(screen.getByTestId('action-draft-review'));
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'expired'));
    });

    it('ignores a rapid second confirm click and keeps the server idempotency key', async () => {
        await openFromLauncher('launcher-patient-a');
        await issueTurn();
        server.deferConfirmFor = 'act-a';

        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));
        const firstKey = transport.callsFor('/confirm', 'POST')[0].body.idempotency_key;

        transport.settle('confirm-late', { payload: envelope(successReceipt()) });
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'succeeded'));
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();
        expect(transport.callsFor('/confirm', 'POST')[0].body.idempotency_key).toBe(firstKey);
    });

    it('never promises cancellation after execution starts and shows saved only after a receipt', async () => {
        await openFromLauncher('launcher-patient-a');
        await issueTurn();
        server.confirmHandler = () => envelope({
            state: 'executing', saved: false, executed: false,
            execution_status: 'executing', message: 'Execution started',
        });

        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'executing'));
        expect(screen.getByTestId('action-draft-executing')).toBeInTheDocument();
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();
        expect(screen.getByTestId('action-draft-cancel')).toBeDisabled();
        expect(screen.queryByTestId('action-draft-receipt')).not.toBeInTheDocument();
        expect(screen.getByTestId('action-draft-state')).not.toHaveTextContent('Saved');

        server.getHandler = () => envelope(draftSeed(successReceipt()));
        fireEvent.click(screen.getByTestId('action-draft-review'));
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'succeeded'));
        expect(screen.getByTestId('action-draft-receipt')).toHaveTextContent('payment #77');
    });

    it('treats an already-executing cancel as executing, never as cancelled', async () => {
        await openFromLauncher('launcher-patient-a');
        await issueTurn({ drafts: [draftSeed({ action_id: 'act-cancel' })] });
        server.cancelHandler = () => ({
            status: 409,
            detail: 'الإجراء قيد التنفيذ بالفعل ولا يمكن إلغاؤه.',
            data: { action_id: 'act-cancel', state: 'executing', cancelled: false, already_executing: true, version: 1 },
        });

        fireEvent.click(screen.getByTestId('action-draft-cancel'));
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'executing'));
        expect(screen.getByTestId('action-draft-state')).not.toHaveTextContent('cancelled');
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();
    });

    it('renders a genuine partial group with a blocked dependent and confirms only the authorized step', async () => {
        await openFromLauncher('launcher-patient-a');
        const root = draftSeed({
            action_id: 'act-root', draft_id: 'draft-root', tool_name: 'create_patient',
            state: 'succeeded', saved: true, executed: true, execution_status: 'succeeded',
            confirmation_eligible: false, confirmation_challenge: null,
            target_entity_type: 'patient', target_entity_id: '5001',
        });
        const book = draftSeed({
            action_id: 'act-book', draft_id: 'draft-book', tool_name: 'create_appointment',
            version: 2, confirmation_challenge: 'challenge-book-v2',
            dependency_status: 'satisfied', step_index: 1, group_id: 'grp-1',
        });
        const pay = draftSeed({
            action_id: 'act-pay', draft_id: 'draft-pay', tool_name: 'create_payment',
            dependency_status: 'blocked_failed', dependency_message: 'Book failed with a slot conflict',
            confirmation_eligible: false, confirmation_challenge: null, step_index: 2, group_id: 'grp-1',
        });
        const groups = [{
            group_id: 'grp-1', status: 'partial',
            steps: [
                { action_id: 'act-root', draft_id: 'draft-root', step_index: 0, tool_name: 'create_patient', version: 1, state: 'succeeded', dependency_status: 'not_applicable', confirmation_eligible: false, execution_status: 'succeeded', saved: true, executed: true, target_entity_type: 'patient', target_entity_id: '5001' },
                { action_id: 'act-book', draft_id: 'draft-book', step_index: 1, tool_name: 'create_appointment', version: 2, state: 'ready', dependency_status: 'satisfied', confirmation_eligible: true, execution_status: 'not_executed' },
                { action_id: 'act-pay', draft_id: 'draft-pay', step_index: 2, tool_name: 'create_payment', version: 1, state: 'ready', dependency_status: 'blocked_failed', dependency_message: 'Book failed with a slot conflict', confirmation_eligible: false, execution_status: 'not_executed' },
            ],
        }];
        await issueTurn({ drafts: [root, book, pay], groups });

        const group = screen.getByTestId('action-draft-group');
        expect(group).toHaveAttribute('data-group-status', 'partial');
        const steps = screen.getAllByTestId('action-group-step');
        expect(steps.map((step) => step.getAttribute('data-outcome'))).toEqual(['succeeded', 'ready', 'blocked']);
        expect(screen.getByText('Book failed with a slot conflict')).toBeInTheDocument();
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();

        fireEvent.click(steps[2]);
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();
        expect(screen.getByTestId('action-draft-dependency')).toHaveTextContent('Book failed with a slot conflict');

        fireEvent.click(steps[1]);
        expect(screen.getByTestId('action-draft-confirm')).not.toBeDisabled();
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));
        const confirmCall = transport.callsFor('/confirm', 'POST')[0];
        expect(confirmCall.url).toBe('/api/v1/ai/actions/act-book/confirm');
        expect(confirmCall.body).toMatchObject({ version: 2, challenge: 'challenge-book-v2' });
        expect(transport.callsFor('/confirm', 'POST').some((call) => call.url.includes('act-pay'))).toBe(false);
    });

    it('discards a confirm receipt that arrives after a patient switch', async () => {
        await openFromLauncher('launcher-patient-a');
        await issueTurn();
        server.deferConfirmFor = 'act-a';
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));

        await openFromLauncher('launcher-patient-b');
        await waitFor(() => expect(screen.queryByTestId('action-draft-preview')).not.toBeInTheDocument());

        transport.settle('confirm-late', { payload: envelope(successReceipt()) });
        await waitFor(() => expect(screen.queryByText('Payment recorded')).not.toBeInTheDocument());
        expect(screen.queryByTestId('action-draft-preview')).not.toBeInTheDocument();
        expect(storedContains('challenge-a-v1')).toBe(false);

        await issueTurn({ drafts: [draftSeed({ action_id: 'act-b', patient_id: 1002, confirmation_challenge: 'challenge-b-v1' })] });
        server.confirmHandler = () => envelope(successReceipt({ action_id: 'act-b' }));
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(2));
        const secondCall = transport.callsFor('/confirm', 'POST')[1];
        expect(secondCall.url).toBe('/api/v1/ai/actions/act-b/confirm');
        expect(secondCall.body.challenge).toBe('challenge-b-v1');
    });

    it('reports conflict and uncertain outcomes truthfully without a green save', async () => {
        await openFromLauncher('launcher-patient-a');
        server.confirmHandler = () => ({
            status: 409,
            detail: 'تعذر حجز الموعد لوجود تعارض مع موعد آخر.',
            data: {
                action_id: 'act-a', state: 'failed', saved: false, executed: false,
                execution_status: 'failed', outcome_code: 'slot_conflict', safe_error_code: 'slot_conflict',
            },
        });
        await issueTurn();
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'conflict'));
        expect(screen.getByTestId('action-draft-receipt')).toHaveTextContent('slot_conflict');
        expect(screen.getByTestId('action-draft-state')).not.toHaveTextContent('Saved');

        server.confirmHandler = () => envelope({
            state: 'uncertain', saved: false, executed: false,
            execution_status: 'uncertain', message: 'Outcome could not be confirmed',
        });
        await issueTurn({ drafts: [draftSeed({ action_id: 'act-u' })] });
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'uncertain'));
        expect(screen.queryByText('Payment recorded')).not.toBeInTheDocument();
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();
    });

    it('reports uncertainty when confirmation transport is lost before the receipt arrives', async () => {
        await openFromLauncher('launcher-patient-a');
        await issueTurn();
        server.deferConfirmFor = 'act-a';
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));
        transport.settle('confirm-late', { networkError: true });
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'uncertain'));
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();
    });

    it('keeps an older challenge disabled when a PATCH does not return a replacement version', async () => {
        await openFromLauncher('launcher-patient-a');
        await issueTurn();
        server.patchHandler = () => envelope(draftSeed({ amount: '450' }));
        fireEvent.click(screen.getByTestId('action-draft-edit'));
        fireEvent.click(screen.getByRole('button', { name: /Save edit/ }));
        await waitFor(() => expect(transport.callsFor('/api/v1/ai/actions/act-a', 'PATCH')).toHaveLength(1));
        await waitFor(() => expect(screen.getByTestId('action-draft-confirm')).toHaveAttribute('aria-busy', 'false'));
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();
    });

    it('does not claim success if the confirm reply lacks an execution receipt ID', async () => {
        await openFromLauncher('launcher-patient-a');
        await issueTurn();
        server.confirmHandler = () => envelope(successReceipt({ execution_id: null, message: 'Unverified success message' }));
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'uncertain'));
        expect(screen.queryByText('Unverified success message')).not.toBeInTheDocument();
    });

    it('keeps action ids, versions and challenges scoped to the owning patient and owner', async () => {
        await openFromLauncher('launcher-patient-a');
        await issueTurn();
        server.deferReviewFor = 'act-a';
        fireEvent.click(screen.getByTestId('action-draft-review'));
        await waitFor(() => expect(transport.callsFor('/api/v1/ai/actions/act-a', 'GET')).toHaveLength(1));

        await openFromLauncher('launcher-patient-b');
        transport.settle('review-late', {
            payload: envelope(draftSeed({
                action_id: 'act-a', confirmation_challenge: 'challenge-a-stale',
                amount: '9999', parameters: { amount: 9999 },
            })),
        });
        await waitFor(() => expect(screen.queryByTestId('action-draft-preview')).not.toBeInTheDocument());
        expect(storedContains('challenge-a-stale')).toBe(false);
        expect(storedContains('challenge-a-v1')).toBe(false);

        await issueTurn({ drafts: [draftSeed({
            action_id: 'act-b', patient_id: 1002, patient_name: 'Patient B Synthetic',
            confirmation_challenge: 'challenge-b-v1',
        })] });
        expect(screen.getByTestId('action-draft-preview')).toHaveTextContent('Patient B Synthetic');
        expect(screen.getByTestId('action-draft-preview')).toHaveAttribute('data-outcome', 'ready');
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));
        const confirmCall = transport.callsFor('/confirm', 'POST')[0];
        expect(confirmCall.url).toBe('/api/v1/ai/actions/act-b/confirm');
        expect(confirmCall.body.challenge).toBe('challenge-b-v1');
        expect(confirmCall.body).not.toHaveProperty('patient_id');
    });
});
