import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Link, MemoryRouter, Route, Routes } from 'react-router-dom';
import Layout from '@/layouts/Layout';
import AssistantLauncherButton from './AssistantLauncherButton';
import { useAssistantPanelStore } from './assistantPanel.store';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';
import { createAssistantTransportFake, envelope } from './assistantTransportFake';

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

function syntheticDraft(overrides = {}) {
    return {
        action_id: 'act-a',
        draft_id: 'draft-a',
        tool_name: 'create_payment',
        version: 1,
        state: 'ready',
        patient_id: 1001,
        patient_name: 'Patient A Synthetic',
        parameters: { amount: 250 },
        expires_at: futureExpiry(),
        confirmation_eligible: true,
        confirmation_challenge: 'challenge-a-synthetic',
        saved: false,
        ...overrides,
    };
}

function createServer() {
    return {
        owner: '1:201',
        nextId: 1,
        conversations: [],
        nextDrafts: [],
        revokeHistory: false,
        revokeSend: false,
        deferredSendText: null,
        deferHistory: false,
        deferDetail: false,
        detailErrorStatus: null,
    };
}

let server;
let transport;

function installRoutes() {
    transport.route('GET', (url) => url === '/api/v1/users/me', () =>
        envelope({ id: fixture.user.id, tenant: { id: fixture.user.tenant_id, name: 'Synthetic Clinic', plan: 'premium' } }));
    transport.route('GET', (url) => url === '/api/v1/settings/entitlements', () => envelope(fixture.snapshot));
    transport.route('GET', (url) => url === '/api/v1/patients', () => envelope([
        { id: 1001, full_name: 'Patient A Synthetic' },
        { id: 1002, full_name: 'Patient B Synthetic' },
    ]));

    transport.route('POST', (url) => url === '/api/v1/ai/conversations', (call) => {
        const id = `conv-${server.nextId++}`;
        const conversation = {
            id,
            kind: call.body.kind,
            patient_id: call.body.patient_id ?? null,
            owner: server.owner,
            messages: [],
            updated_at: new Date().toISOString(),
        };
        server.conversations.push(conversation);
        return { status: 201, payload: envelope(conversation, 'Conversation created') };
    });

    transport.route('GET', (url) => url === '/api/v1/ai/conversations', (call) => {
        if (server.deferHistory) return transport.defer('history-list');
        const list = server.conversations.filter((conversation) => {
            if (conversation.owner !== server.owner) return false;
            if (call.params?.kind && conversation.kind !== call.params.kind) return false;
            if (call.params?.patient_id != null && Number(conversation.patient_id) !== Number(call.params.patient_id)) return false;
            return true;
        });
        return envelope(list, 'Conversations retrieved');
    });

    transport.route('GET', (url) => /\/api\/v1\/ai\/conversations\/[^/]+$/.test(url), (call) => {
        if (server.deferDetail) return transport.defer('history-detail');
        if (server.detailErrorStatus) return { status: server.detailErrorStatus, detail: 'detail temporarily unavailable' };
        if (server.revokeHistory) return { status: 403, detail: 'patient access revoked' };
        const id = call.url.split('/').pop();
        const conversation = server.conversations.find((item) => item.id === id && item.owner === server.owner);
        return conversation
            ? envelope({ ...conversation, messages: conversation.messages }, 'Conversation retrieved')
            : { status: 404, detail: 'not found' };
    });

    transport.route('POST', (url) => /\/api\/v1\/ai\/conversations\/[^/]+\/send$/.test(url), (call) => {
        if (server.revokeSend) return { status: 403, detail: 'patient access revoked' };
        if (server.deferredSendText && call.body.text === server.deferredSendText) {
            return transport.defer('late-send');
        }
        const id = call.url.split('/')[5];
        const conversation = server.conversations.find((item) => item.id === id && item.owner === server.owner);
        if (!conversation) return { status: 404, detail: 'not found' };
        conversation.messages.push({ id: `m-${conversation.messages.length + 1}`, author: 'user', content: call.body.text });
        const answer = `answer for ${call.body.text}`;
        conversation.messages.push({ id: `m-${conversation.messages.length + 1}`, author: 'assistant', content: answer });
        const drafts = server.nextDrafts;
        server.nextDrafts = [];
        return envelope({
            request_id: `req-${server.nextId++}`,
            conversation_id: id,
            request_status: 'committed',
            outcome_type: drafts.length ? 'action_draft' : 'answer',
            success: true,
            message: answer,
            tool: 'response',
            action_drafts: drafts,
            data: {},
        }, 'Conversation turn processed');
    });

    transport.route('POST', (url) => /\/api\/v1\/ai\/actions\/[^/]+\/confirm$/.test(url), () =>
        envelope({ state: 'succeeded', saved: true, executed: true, execution_status: 'succeeded', message: 'saved' }));
    transport.route('GET', (url) => /\/api\/v1\/ai\/actions\/[^/]+$/.test(url), () => envelope(syntheticDraft()));
}

function storageContains(fragment) {
    const values = [];
    for (const store of [window.localStorage, window.sessionStorage]) {
        for (let index = 0; index < store.length; index += 1) {
            values.push(store.getItem(store.key(index)) || '');
        }
    }
    return values.some((value) => value.includes(fragment));
}

function storedSelections() {
    try {
        return JSON.parse(window.sessionStorage.getItem('dentix.assistant.selection.v1') || '{}');
    } catch {
        return {};
    }
}

function seedConversation({ id, patientId, updatedAt, messages }) {
    server.conversations.push({
        id,
        kind: patientId == null ? 'general' : 'patient',
        patient_id: patientId ?? null,
        owner: server.owner,
        messages,
        updated_at: updatedAt,
    });
}

// Simulate a fresh JS state (no in-memory marker) while web storage survives,
// as in a real page refresh.
function freshJsStateKeepingStorage() {
    useAssistantPanelStore.setState((prev) => ({
        isOpen: false,
        context: { kind: 'general', patientId: null, source: 'launcher', sourceRefs: [] },
        ownerKey: null,
        returnFocus: null,
        epoch: prev.epoch + 1,
        selectionByScope: {},
        revokedScopes: {},
    }));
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
                context={{ kind: 'patient', patientId: 1002, source: 'appointment', sourceRefs: [{ kind: 'appointment', id: 55 }, { kind: 'patient', id: 1002 }] }}
            />
        </div>
    );
}

function renderLayout(path = '/') {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter initialEntries={[path]}>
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
    return launcher;
}

async function sendText(text) {
    const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
    fireEvent.change(input, { target: { value: text } });
    fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
}

describe('T030 shared assistant panel through the Layout-wired path', () => {
    beforeEach(async () => {
        vi.clearAllMocks();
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

    it('uses real conversation endpoints and envelope, restores focus, and never stores chat content in web storage', async () => {
        const launcher = await openFromLauncher('assistant-floating-launcher');
        expect(screen.getByTestId('assistant-context-label')).toHaveTextContent('ai_chat.context_general');
        expect(screen.getByPlaceholderText('ai_chat.chat.input_placeholder')).toHaveFocus();

        await sendText('هل يوجد موعد اليوم؟');
        await waitFor(() => expect(screen.getByText('answer for هل يوجد موعد اليوم؟')).toBeInTheDocument());

        const listCall = transport.callsFor('/api/v1/ai/conversations', 'GET')[0];
        expect(listCall.params).toMatchObject({ kind: 'general', limit: 50, offset: 0 });
        expect(listCall.params).not.toHaveProperty('patient_id');
        const createCall = transport.callsFor('/api/v1/ai/conversations', 'POST')[0];
        expect(createCall.url).toBe('/api/v1/ai/conversations');
        expect(createCall.body).toEqual({ kind: 'general' });
        const sendCall = transport.callsFor('/send', 'POST')[0];
        expect(sendCall.url).toBe('/api/v1/ai/conversations/conv-1/send');
        expect(sendCall.body.text).toBe('هل يوجد موعد اليوم؟');
        expect(sendCall.body).not.toHaveProperty('context');
        expect(sendCall.body).not.toHaveProperty('last_patient_name');
        expect(sendCall.body).not.toHaveProperty('messages');
        expect(sendCall.body.client_request_id).toMatch(/^[A-Za-z0-9_.:-]+$/);
        expect(storageContains('answer for')).toBe(false);
        expect(screen.getAllByTestId('assistant-panel')).toHaveLength(1);

        fireEvent.click(screen.getByTestId('assistant-panel-close'));
        await waitFor(() => expect(screen.queryByTestId('assistant-panel')).not.toBeInTheDocument());
        expect(launcher).toHaveFocus();
    });

    it('keeps patient context distinct with numeric identity, source refs and a clear patient switch', async () => {
        server.nextDrafts = [syntheticDraft()];
        const launcherA = await openFromLauncher('launcher-patient-a');
        expect(screen.getByTestId('assistant-context-label')).toHaveTextContent('#1001');

        await sendText('سجل دفعة');
        await waitFor(() => expect(screen.getByTestId('action-draft-preview')).toBeInTheDocument());
        expect(transport.callsFor('/api/v1/ai/conversations', 'POST')[0].body).toEqual({ kind: 'patient', patient_id: 1001 });
        expect(transport.callsFor('/send', 'POST')[0].body.source_refs).toEqual([{ kind: 'patient', id: 1001 }]);

        const launcherB = screen.getByTestId('launcher-patient-b');
        fireEvent.click(launcherB);
        await waitFor(() => expect(screen.getByTestId('assistant-context-label')).toHaveTextContent('#1002'));
        expect(screen.queryByTestId('action-draft-preview')).not.toBeInTheDocument();
        expect(screen.queryByText('answer for سجل دفعة')).not.toBeInTheDocument();
        expect(screen.getAllByTestId('assistant-panel')).toHaveLength(1);
        await waitFor(() => expect(transport.callsFor('/api/v1/ai/conversations', 'GET').at(-1).params).toMatchObject({ kind: 'patient', patient_id: 1002 }));
        expect(transport.callsFor('/send', 'POST')[0].body.source_refs).not.toEqual(
            transport.callsFor('/send', 'POST')[1]?.body?.source_refs,
        );

        fireEvent.click(screen.getByTestId('assistant-panel-close'));
        await waitFor(() => expect(screen.queryByTestId('assistant-panel')).not.toBeInTheDocument());
        expect(launcherB).toHaveFocus();
        expect(launcherA).not.toHaveFocus();
    });

    it('discards a late send completion after a patient switch', async () => {
        server.deferredSendText = 'late patient A answer';
        await openFromLauncher('launcher-patient-a');
        await sendText('late patient A answer');
        await waitFor(() => expect(transport.callsFor('/send', 'POST')).toHaveLength(1));

        fireEvent.click(screen.getByTestId('launcher-patient-b'));
        await waitFor(() => expect(screen.getByTestId('assistant-context-label')).toHaveTextContent('#1002'));

        transport.settle('late-send', {
            payload: envelope({
                request_id: 'late-req', conversation_id: 'conv-1', success: true,
                message: 'LATE PATIENT A ANSWER', tool: 'response', action_drafts: [], data: {},
            }, 'late'),
        });
        await waitFor(() => expect(transport.callsFor('/send', 'POST')).toHaveLength(1));
        expect(screen.queryByText('LATE PATIENT A ANSWER')).not.toBeInTheDocument();
    });

    it('restores the selected owner conversation from authorized history after refresh', async () => {
        await openFromLauncher('assistant-floating-launcher');
        await sendText('first turn');
        await waitFor(() => expect(screen.getByText('answer for first turn')).toBeInTheDocument());
        const conversationId = server.conversations[0].id;

        // Simulate a browser refresh: unmount the app and drop in-memory panel
        // state. Only the authorized server history may restore the conversation.
        cleanup();
        useAssistantPanelStore.getState().close();
        renderLayout();
        const launcher = await screen.findByTestId('assistant-floating-launcher');
        fireEvent.click(launcher);
        await screen.findByTestId('assistant-panel');
        await waitFor(() => expect(screen.getByText('answer for first turn')).toBeInTheDocument());
        expect(transport.callsFor(conversationId, 'GET')).toHaveLength(1);
        expect(transport.callsFor('/api/v1/ai/conversations', 'GET').length).toBeGreaterThan(1);
    });

    it('never shows one authenticated user\'s conversation to another user/tenant', async () => {
        await openFromLauncher('assistant-floating-launcher');
        await sendText('owner one private turn');
        await waitFor(() => expect(screen.getByText('answer for owner one private turn')).toBeInTheDocument());
        const ownerOneConversation = server.conversations[0].id;

        fixture.user = { id: 2, username: 'dr_two', role: 'doctor', tenant_id: 302, full_name: 'Dr Two' };
        fixture.snapshot = { ...fixture.snapshot, tenant_id: 302 };
        fixture.snapshotRef = fixture.snapshot;
        server.owner = '2:302';
        useAuthStore.getState().setUser(fixture.user);
        useTenantStore.getState().setEntitlements(fixture.snapshot);

        const launcher = await screen.findByTestId('assistant-floating-launcher');
        fireEvent.click(launcher);
        await waitFor(() => expect(screen.getByTestId('assistant-context-label')).toBeInTheDocument());
        expect(screen.queryByText('answer for owner one private turn')).not.toBeInTheDocument();
        expect(useAssistantPanelStore.getState().selectionByScope).toEqual({});
        expect(storedSelections()).toEqual({});
        expect(transport.callsFor(ownerOneConversation, 'GET')).toHaveLength(0);
    });

    it('clears the persisted selection on logout after Layout unmounts', async () => {
        await openFromLauncher('launcher-patient-a');
        await sendText('synthetic history');
        await screen.findByText('answer for synthetic history');
        expect(Object.keys(storedSelections())).toContain('1:201|patient:1001');
        cleanup();
        useAuthStore.getState().clearAuth();
        expect(storedSelections()).toEqual({});
        expect(useAssistantPanelStore.getState().selectionByScope).toEqual({});
    });

    it('clears view, drafts and confirmations when access is revoked', async () => {
        server.nextDrafts = [syntheticDraft()];
        await openFromLauncher('launcher-patient-a');
        await sendText('issue draft');
        await waitFor(() => expect(screen.getByTestId('action-draft-preview')).toBeInTheDocument());

        server.revokeHistory = true;
        server.revokeSend = true;
        fireEvent.click(screen.getByTestId('assistant-panel-close'));
        const launcher = await screen.findByTestId('launcher-patient-a');
        fireEvent.click(launcher);
        await screen.findByTestId('assistant-panel');
        await waitFor(() => expect(screen.getByText('ai_chat.access_revoked')).toBeInTheDocument());
        expect(screen.queryByTestId('action-draft-preview')).not.toBeInTheDocument();

        // T030 corrective: a confirmed revocation keeps the scope blocked
        // until access is revalidated. No further submission may reach the
        // server or re-create a conversation with the revoked details.
        const sendsBefore = transport.callsFor('/send', 'POST').length;
        const createsBefore = transport.callsFor('/api/v1/ai/conversations', 'POST').length;
        await sendText('blocked turn');
        await waitFor(() => expect(screen.queryByText('blocked turn')).not.toBeInTheDocument());
        expect(transport.callsFor('/send', 'POST')).toHaveLength(sendsBefore);
        expect(transport.callsFor('/api/v1/ai/conversations', 'POST')).toHaveLength(createsBefore);
        expect(screen.queryByTestId('action-draft-preview')).not.toBeInTheDocument();
        expect(storageContains('challenge-a-synthetic')).toBe(false);
        expect(storedSelections()).toEqual({});
    });

    it('switches between general and authorized patients from the panel without creating a second panel', async () => {
        await openFromLauncher('assistant-floating-launcher');
        const patientSwitch = screen.getByTestId('assistant-patient-switch');
        await waitFor(() => expect(patientSwitch.querySelectorAll('option').length).toBeGreaterThan(1));
        fireEvent.change(patientSwitch, { target: { value: '1002' } });
        await waitFor(() => expect(screen.getByTestId('assistant-context-label')).toHaveTextContent('#1002'));
        expect(screen.getAllByTestId('assistant-panel')).toHaveLength(1);

        fireEvent.click(screen.getByTestId('assistant-context-general'));
        await waitFor(() => expect(screen.getByTestId('assistant-context-label')).toHaveTextContent('ai_chat.context_general'));
        expect(screen.getAllByTestId('assistant-panel')).toHaveLength(1);
    });

    it('restores the selected older conversation with delayed list and detail after a fresh state', async () => {
        const olderAt = '2026-01-01T00:00:00.000Z';
        const newerAt = '2026-02-01T00:00:00.000Z';
        seedConversation({
            id: 'conv-older', patientId: 1002, updatedAt: olderAt,
            messages: [
                { author: 'user', content: 'older private question' },
                { author: 'assistant', content: 'older private answer' },
            ],
        });
        seedConversation({
            id: 'conv-newer', patientId: 1002, updatedAt: newerAt,
            messages: [{ author: 'assistant', content: 'newer private answer' }],
        });
        useAssistantPanelStore.getState().selectConversation('1:201|patient:1002', 'conv-older');
        expect(storedSelections()).toEqual({ '1:201|patient:1002': 'conv-older' });

        cleanup();
        freshJsStateKeepingStorage();
        renderLayout();
        server.deferHistory = true;
        server.deferDetail = true;
        await openFromLauncher('launcher-patient-b');
        await waitFor(() => expect(transport.callsFor('/api/v1/ai/conversations', 'GET').length).toBeGreaterThan(0));

        await sendText('while restoring');
        await waitFor(() => expect(transport.callsFor('/api/v1/ai/conversations', 'POST')).toHaveLength(0));
        expect(transport.callsFor('/send', 'POST')).toHaveLength(0);

        transport.settle('history-list', {
            payload: envelope([
                { id: 'conv-older', kind: 'patient', patient_id: 1002, updated_at: olderAt },
                { id: 'conv-newer', kind: 'patient', patient_id: 1002, updated_at: newerAt },
            ]),
        });
        await waitFor(() => expect(transport.callsFor('/api/v1/ai/conversations/conv-older', 'GET')).toHaveLength(1));
        expect(transport.callsFor('/api/v1/ai/conversations/conv-newer', 'GET')).toHaveLength(0);

        transport.settle('history-detail', {
            payload: envelope({
                id: 'conv-older', kind: 'patient', patient_id: 1002, updated_at: olderAt,
                messages: [
                    { author: 'user', content: 'older private question' },
                    { author: 'assistant', content: 'older private answer' },
                ],
            }),
        });
        await waitFor(() => expect(screen.getByText('older private answer')).toBeInTheDocument());
        expect(screen.queryByText('newer private answer')).not.toBeInTheDocument();
        expect(screen.queryByText('while restoring')).not.toBeInTheDocument();
        expect(transport.callsFor('/api/v1/ai/conversations', 'POST')).toHaveLength(0);
        expect(transport.callsFor('/send', 'POST')).toHaveLength(0);
        expect(useAssistantPanelStore.getState().selectedConversationFor('1:201|patient:1002')).toBe('conv-older');
        expect(storageContains('older private answer')).toBe(false);
        expect(storageContains('Patient B Synthetic')).toBe(false);
        expect(storedSelections()).toEqual({ '1:201|patient:1002': 'conv-older' });
    });

    it('offers a bounded scoped picker that revalidates a selection and can start a new conversation', async () => {
        seedConversation({
            id: 'conv-older', patientId: 1002, updatedAt: '2026-01-01T00:00:00.000Z',
            messages: [{ author: 'assistant', content: 'older private answer' }],
        });
        seedConversation({
            id: 'conv-newer', patientId: 1002, updatedAt: '2026-02-01T00:00:00.000Z',
            messages: [{ author: 'assistant', content: 'newer private answer' }],
        });
        await openFromLauncher('launcher-patient-b');
        await waitFor(() => expect(screen.getByText('newer private answer')).toBeInTheDocument());

        const picker = screen.getByTestId('assistant-conversation-picker');
        expect(picker.querySelectorAll('option')).toHaveLength(3);
        fireEvent.change(picker, { target: { value: 'conv-older' } });
        await waitFor(() => expect(screen.getByText('older private answer')).toBeInTheDocument());
        expect(screen.queryByText('newer private answer')).not.toBeInTheDocument();
        expect(transport.callsFor('/api/v1/ai/conversations/conv-older', 'GET').length).toBeGreaterThan(0);
        expect(screen.getByTestId('assistant-conversation-picker')).toHaveValue('conv-older');

        fireEvent.change(picker, { target: { value: '__new__' } });
        await waitFor(() => expect(screen.getByText(/^ai_chat\.welcome_message(_text_only)?$/)).toBeInTheDocument());
        await sendText('fresh turn');
        await waitFor(() => expect(screen.getByText('answer for fresh turn')).toBeInTheDocument());
        const creates = transport.callsFor('/api/v1/ai/conversations', 'POST')
            .filter((call) => call.url === '/api/v1/ai/conversations');
        expect(creates).toHaveLength(1);
        expect(creates[0].body).toEqual({ kind: 'patient', patient_id: 1002 });
    });

    it('rebinds to the routed patient chart without another launcher click', async () => {
        cleanup();
        renderLayout('/patients/1001');
        await openFromLauncher('launcher-patient-a');
        await sendText('patient A only');
        await waitFor(() => expect(screen.getByText('answer for patient A only')).toBeInTheDocument());

        fireEvent.click(screen.getByText('open chart B'));
        await waitFor(() => expect(screen.getByTestId('assistant-context-label')).toHaveTextContent('#1002'));
        expect(screen.queryByText('answer for patient A only')).not.toBeInTheDocument();
        expect(screen.getAllByTestId('assistant-panel')).toHaveLength(1);
        await waitFor(() => expect(screen.getByTestId('assistant-panel')).toHaveAttribute('data-history-ready', 'true'));
    });

    it('lets the owner choose general context while viewing a patient chart', async () => {
        cleanup();
        renderLayout('/patients/1001');
        await openFromLauncher('assistant-floating-launcher');
        expect(screen.getByTestId('assistant-context-label')).toHaveTextContent('ai_chat.context_general');
    });

    it('keeps the new conversation selected when an older history read finishes late', async () => {
        seedConversation({ id: 'conv-older', patientId: 1002, updatedAt: '2026-01-01T00:00:00.000Z' });
        seedConversation({ id: 'conv-newer', patientId: 1002, updatedAt: '2026-02-01T00:00:00.000Z' });
        await openFromLauncher('launcher-patient-b');
        await waitFor(() => expect(screen.getByTestId('assistant-panel')).toHaveAttribute('data-history-ready', 'true'));
        server.deferDetail = true;
        const picker = screen.getByTestId('assistant-conversation-picker');
        fireEvent.change(picker, { target: { value: 'conv-older' } });
        await waitFor(() => expect(transport.callsFor('/api/v1/ai/conversations/conv-older', 'GET')).toHaveLength(1));
        fireEvent.change(picker, { target: { value: '__new__' } });
        transport.settle('history-detail', {
            payload: envelope({
                id: 'conv-older', kind: 'patient', patient_id: 1002,
                messages: [{ author: 'assistant', content: 'older delayed history' }],
            }),
        });
        await sendText('a separate conversation');
        await screen.findByText('answer for a separate conversation');
        expect(screen.queryByText('older delayed history')).not.toBeInTheDocument();
        expect(transport.callsFor('/api/v1/ai/conversations', 'POST').filter((call) => call.url === '/api/v1/ai/conversations')).toHaveLength(1);
    });

    it('does not create a parallel conversation when an authorized detail read fails', async () => {
        seedConversation({
            id: 'conv-detail-fail', patientId: 1002, updatedAt: '2026-03-01T00:00:00.000Z', messages: [],
        });
        server.detailErrorStatus = 500;
        await openFromLauncher('launcher-patient-b');
        await waitFor(() => expect(transport.callsFor('/api/v1/ai/conversations/conv-detail-fail', 'GET')).toHaveLength(1));
        await waitFor(() => expect(screen.getByText('ai_chat.history_error')).toBeInTheDocument());
        await sendText('after failed detail');
        expect(transport.callsFor('/api/v1/ai/conversations', 'POST')
            .filter((call) => call.url === '/api/v1/ai/conversations')).toHaveLength(0);
        expect(transport.callsFor('/send', 'POST')).toHaveLength(0);
    });

    it('closes the single panel when its Layout host unmounts', async () => {
        await openFromLauncher('launcher-patient-a');
        expect(useAssistantPanelStore.getState().isOpen).toBe(true);
        expect(screen.getAllByTestId('assistant-panel')).toHaveLength(1);
        cleanup();
        expect(useAssistantPanelStore.getState().isOpen).toBe(false);
    });

    it('invalidates an in-flight send when the same patient gets different source refs', async () => {
        server.deferredSendText = 'late appointment answer';
        await openFromLauncher('launcher-patient-b');
        await sendText('late appointment answer');
        await waitFor(() => expect(transport.callsFor('/send', 'POST')).toHaveLength(1));

        const before = useAssistantPanelStore.getState().snapshot().epoch;
        useAssistantPanelStore.getState().rebindToContext({
            kind: 'patient', patientId: 1002, source: 'patient_chart',
            sourceRefs: [{ kind: 'patient', id: 1002 }],
        });
        expect(useAssistantPanelStore.getState().snapshot().epoch).toBe(before + 1);

        transport.settle('late-send', {
            payload: envelope({
                request_id: 'late', conversation_id: 'conv-1', success: true,
                message: 'LATE APPOINTMENT ANSWER', tool: 'response', action_drafts: [], data: {},
            }),
        });
        await waitFor(() => expect(transport.callsFor('/send', 'POST')).toHaveLength(1));
        expect(screen.queryByText('LATE APPOINTMENT ANSWER')).not.toBeInTheDocument();
        expect(screen.getByTestId('assistant-context-label')).toHaveTextContent('#1002');
    });
});
