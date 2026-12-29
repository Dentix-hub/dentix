import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import Layout from '@/layouts/Layout';
import AssistantLauncherButton from './AssistantLauncherButton';
import { useAssistantPanelStore } from './assistantPanel.store';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';
import { resetRestoreEpochDiscovery } from '@/pwa/restoreEpoch';
import { createAssistantTransportFake, envelope } from './assistantTransportFake';

// PR439 R-006 — real apiClient, confirmActionDraft, executeFinancialOperation,
// operationRecoveryStore, restoreEpoch discovery, and AIChat panel against a
// transport-level fake. Zero mocked business/billing helpers.

const STORAGE_KEY = 'dentix:v2:unresolved-ops';

const fixture = vi.hoisted(() => ({
    user: { id: 10, username: 'adm_r006', role: 'admin', tenant_id: 301, full_name: 'Admin R006' },
    snapshot: {
        tenant_id: 301,
        effective_subscription_status: 'active',
        can_read_clinical: true,
        can_write_clinical: true,
        can_create_appointments: true,
        can_write_billable: true,
        capacities: { seats: { is_enabled: true }, ai: { is_enabled: true, daily_limit: 20, remaining_quota: 19 } },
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

function headerValue(headers, name) {
    if (!headers) return undefined;
    if (typeof headers.get === 'function') return headers.get(name);
    const target = name.toLowerCase();
    for (const [k, v] of Object.entries(headers)) {
        if (k.toLowerCase() === target) return v;
    }
    return undefined;
}

function readStoredOps() {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    return raw ? JSON.parse(raw) : {};
}

function storedText() {
    return `${window.localStorage.getItem(STORAGE_KEY) || ''}|${JSON.stringify(window.sessionStorage)}`;
}

function draftSeed(overrides = {}) {
    return {
        action_id: 'act-pay-r006',
        draft_id: 'draft-pay-r006-v1',
        conversation_id: 'conv-r006-1',
        tool_name: 'create_payment',
        version: 1,
        state: 'ready',
        patient_id: 2001,
        patient_name: 'Secret Patient Name',
        amount: '275.50',
        currency: 'EGP',
        payment_notes: 'Confidential receipt note',
        parameters: { amount: '275.50', notes: 'Confidential receipt note' },
        payload_digest: 'abcdef0123456789fedcba9876543210',
        expires_at: futureExpiry(),
        confirmation_eligible: true,
        confirmation_challenge: 'SENSITIVE_CHAL_TOKEN_XYZ',
        saved: false,
        executed: false,
        ...overrides,
    };
}

function successReceipt(draft, overrides = {}) {
    return {
        action_id: draft.action_id,
        draft_id: draft.draft_id,
        conversation_id: draft.conversation_id,
        version: draft.version,
        execution_id: 'exec-r006-99',
        state: 'succeeded',
        saved: true,
        approved: true,
        executed: true,
        execution_status: 'succeeded',
        outcome: 'payment_recorded',
        message: 'Payment recorded',
        target_entity_type: 'payment',
        target_entity_id: '99',
        ...overrides,
    };
}

let server;
let transport;

function createServer(epoch = 0) {
    return {
        epoch,
        sessionError: null,
        tenantSettingsError: null,
        omitSessionEpoch: false,
        omitTenantEpoch: false,
        conversations: [],
        drafts: new Map(),
        nextDrafts: [],
        confirmHandler: null,
        getHandler: null,
        patchHandler: null,
        nextId: 1,
    };
}

function installRoutes() {
    transport.route('GET', (url) => url === '/api/auth/session', () => {
        if (server.sessionError) return server.sessionError;
        return envelope({
            id: fixture.user.id,
            tenant_id: fixture.user.tenant_id,
            ...(server.omitSessionEpoch ? {} : { restore_epoch: server.epoch }),
        });
    });
    transport.route('GET', (url) => url === '/api/v1/settings/tenant', () => {
        if (server.tenantSettingsError) return server.tenantSettingsError;
        return envelope({
            id: fixture.user.tenant_id,
            name: 'Synthetic R006 Clinic',
            ...(server.omitTenantEpoch ? {} : { restore_epoch: server.epoch }),
        });
    });
    transport.route('GET', (url) => url === '/api/v1/users/me', () =>
        envelope({
            id: fixture.user.id,
            tenant: {
                id: fixture.user.tenant_id,
                name: 'Synthetic R006 Clinic',
                plan: 'business',
                ...(server.omitSessionEpoch ? {} : { restore_epoch: server.epoch }),
            },
        }));
    transport.route('GET', (url) => url === '/api/v1/settings/entitlements', () => envelope(fixture.snapshot));
    transport.route('GET', (url) => url === '/api/v1/patients', () => envelope([
        { id: 2001, full_name: 'Secret Patient Name' },
    ]));

    transport.route('POST', (url) => url === '/api/v1/ai/conversations', (call) => {
        const id = `conv-r006-${server.nextId++}`;
        const conv = {
            id,
            kind: call.body.kind,
            patient_id: call.body.patient_id ?? null,
            messages: [],
            updated_at: new Date().toISOString(),
        };
        server.conversations.push(conv);
        return { status: 201, payload: envelope(conv) };
    });
    transport.route('GET', (url) => url === '/api/v1/ai/conversations', (call) => {
        const list = server.conversations.filter((conv) => {
            if (call.params?.kind && conv.kind !== call.params.kind) return false;
            if (call.params?.patient_id != null && Number(conv.patient_id) !== Number(call.params.patient_id)) return false;
            return true;
        });
        return envelope(list);
    });
    transport.route('GET', (url) => /\/api\/v1\/ai\/conversations\/[^/]+$/.test(url), (call) => {
        const id = call.url.split('/').pop();
        const conv = server.conversations.find((c) => c.id === id);
        return conv ? envelope(conv) : { status: 404, detail: 'not found' };
    });
    transport.route('POST', (url) => /\/api\/v1\/ai\/conversations\/[^/]+\/send$/.test(url), (call) => {
        const id = call.url.split('/')[5];
        const conv = server.conversations.find((c) => c.id === id);
        if (!conv) return { status: 404, detail: 'not found' };
        conv.messages.push({ id: `m-${conv.messages.length + 1}`, author: 'user', content: call.body.text });
        conv.messages.push({ id: `m-${conv.messages.length + 1}`, author: 'assistant', content: 'Review draft' });
        const drafts = server.nextDrafts.map((d) => ({ ...d, conversation_id: id }));
        server.nextDrafts = [];
        drafts.forEach((d) => server.drafts.set(d.action_id, { ...d }));
        return envelope({
            request_id: `req-${server.nextId++}`,
            conversation_id: id,
            request_status: 'committed',
            outcome_type: drafts.length ? 'action_draft' : 'answer',
            success: true,
            message: 'Review draft',
            tool: 'response',
            action_drafts: drafts,
            action_groups: [],
            data: {},
        });
    });

    transport.route('GET', (url) => /\/api\/v1\/ai\/actions\/[^/]+$/.test(url), (call) => {
        const id = call.url.split('/').pop();
        if (server.getHandler) return server.getHandler(call, id);
        const draft = server.drafts.get(id);
        return draft ? envelope(draft) : { status: 404, detail: 'not found' };
    });
    transport.route('PATCH', (url) => /\/api\/v1\/ai\/actions\/[^/]+$/.test(url), (call) => {
        const id = call.url.split('/').pop();
        if (server.patchHandler) return server.patchHandler(call, id);
        const prev = server.drafts.get(id);
        const version = Number(prev.version) + 1;
        const updated = {
            ...prev,
            version,
            draft_id: `${prev.draft_id}-v${version}`,
            payload_digest: `9999888877776666v${version}`,
            confirmation_challenge: `SENSITIVE_CHAL_V${version}`,
            confirmation_eligible: true,
            expires_at: futureExpiry(),
            parameters: { ...prev.parameters, ...call.body.parameters },
            amount: call.body.parameters?.amount ?? prev.amount,
        };
        server.drafts.set(id, updated);
        return envelope(updated);
    });
    transport.route('POST', (url) => /\/api\/v1\/ai\/actions\/[^/]+\/confirm$/.test(url), (call) => {
        const id = call.url.split('/')[5];
        if (server.confirmHandler) return server.confirmHandler(call, id);
        const draft = server.drafts.get(id);
        return envelope(successReceipt(draft));
    });
}

function LauncherPage() {
    return (
        <AssistantLauncherButton
            testId="launcher-r006-pat"
            context={{ kind: 'patient', patientId: 2001, source: 'patient_chart', sourceRefs: [{ kind: 'patient', id: 2001 }] }}
        />
    );
}

function renderApp() {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
        <QueryClientProvider client={queryClient}>
            <MemoryRouter initialEntries={['/patients/2001']}>
                <Routes>
                    <Route element={<Layout />}>
                        <Route path="/patients/:id" element={<LauncherPage />} />
                    </Route>
                </Routes>
            </MemoryRouter>
        </QueryClientProvider>,
    );
}

async function openPanel() {
    const launcher = await screen.findByTestId('launcher-r006-pat');
    fireEvent.click(launcher);
    await screen.findByTestId('assistant-panel');
    await waitFor(() => expect(screen.getByTestId('assistant-panel')).toHaveAttribute('data-history-ready', 'true'));
}

async function issueDraft(draft) {
    server.nextDrafts = [draft];
    const input = screen.getByPlaceholderText('ai_chat.chat.input_placeholder');
    fireEvent.change(input, { target: { value: 'issue draft' } });
    fireEvent.keyPress(input, { key: 'Enter', code: 'Enter', charCode: 13 });
    await screen.findByTestId('action-draft-preview');
}

beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.clear();
    window.sessionStorage.clear();
    resetRestoreEpochDiscovery();
    fixture.snapshotRef = fixture.snapshot;
    server = createServer(0);
    transport = createAssistantTransportFake();
    installRoutes();
    transport.install();
    useTenantStore.getState().clearTenant();
    useTenantStore.getState().setEntitlements(fixture.snapshot);
    useAuthStore.getState().setUser(fixture.user);
    useAssistantPanelStore.getState().resetForOwner('10:301');
    Element.prototype.scrollIntoView = vi.fn();
});

afterEach(() => {
    transport.restore();
    useAssistantPanelStore.getState().resetForOwner(null);
});

describe('PR439 R-006 web AI create_payment restore-epoch & recovery hardening', () => {
    it('sends matched header + body Idempotency-Key and authoritative epoch=1, then clears recovery store on 200', async () => {
        server.epoch = 1;
        renderApp();
        await openPanel();
        await issueDraft(draftSeed());

        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));
        const call = transport.callsFor('/confirm', 'POST')[0];
        expect(headerValue(call.headers, 'X-Client-Contract-Version')).toBe('2');
        expect(headerValue(call.headers, 'X-Tenant-Restore-Epoch')).toBe('1');
        const hdrKey = headerValue(call.headers, 'Idempotency-Key');
        expect(hdrKey).toBeTruthy();
        expect(call.body.idempotency_key).toBe(hdrKey);
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'succeeded'));
        expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
    });

    it('fails closed with zero POST requests when authoritative restore_epoch is unknown', async () => {
        server.omitSessionEpoch = true;
        server.omitTenantEpoch = true;
        renderApp();
        await openPanel();
        await issueDraft(draftSeed());
        useTenantStore.setState({ restoreEpoch: null, restoreEpochTenantId: null, tenant: null });

        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/api/auth/session', 'GET').length).toBeGreaterThan(0));
        expect(transport.callsFor('/confirm', 'POST')).toHaveLength(0);
        expect(screen.getByTestId('action-draft-state')).not.toHaveAttribute('data-outcome', 'succeeded');
        expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
    });

    it('persists non-PII unresolved entry on lost response, supports same-tab retry and reload recovery without auto-submit', async () => {
        server.epoch = 0;
        let attempt = 0;
        server.confirmHandler = () => {
            attempt += 1;
            if (attempt <= 2) {
                const err = new Error('Network lost');
                throw err;
            }
            return envelope(successReceipt(server.drafts.get('act-pay-r006'), { replayed: true }));
        };

        renderApp();
        await openPanel();
        await issueDraft(draftSeed());

        // Attempt 1: lost response -> uncertain, key + epoch=0 persisted, ZERO PII/challenge.
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));
        const call1 = transport.callsFor('/confirm', 'POST')[0];
        const key1 = headerValue(call1.headers, 'Idempotency-Key');
        expect(key1).toBeTruthy();
        expect(call1.body.idempotency_key).toBe(key1);
        expect(headerValue(call1.headers, 'X-Tenant-Restore-Epoch')).toBe('0');
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'uncertain'));
        expect(screen.getByTestId('action-draft-confirm')).toBeDisabled();

        const stored1 = readStoredOps();
        const entries1 = Object.values(stored1);
        expect(entries1).toHaveLength(1);
        expect(entries1[0].operation).toBe('ai_action.create_payment');
        expect(entries1[0].idempotencyKey).toBe(key1);
        expect(entries1[0].restoreEpoch).toBe(0);
        expect(entries1[0].tenantId).toBe('301');
        expect(entries1[0].userId).toBe('10');
        const dump = storedText();
        expect(dump).not.toContain('Secret Patient Name');
        expect(dump).not.toContain('275.50');
        expect(dump).not.toContain('Confidential receipt note');
        expect(dump).not.toContain('SENSITIVE_CHAL_TOKEN_XYZ');

        // Attempt 2: same-tab manual retry button reuses EXACT key1 + epoch=0.
        fireEvent.click(screen.getByTestId('action-draft-retry-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(2));
        const call2 = transport.callsFor('/confirm', 'POST')[1];
        expect(headerValue(call2.headers, 'Idempotency-Key')).toBe(key1);
        expect(call2.body.idempotency_key).toBe(key1);
        expect(headerValue(call2.headers, 'X-Tenant-Restore-Epoch')).toBe('0');

        // Simulate full reload: unmount, reset in-memory stores, KEEP localStorage.
        cleanup();
        resetRestoreEpochDiscovery();
        useTenantStore.getState().clearTenant();
        useTenantStore.getState().setEntitlements(fixture.snapshot);
        useAuthStore.getState().setUser(fixture.user);
        useAssistantPanelStore.getState().resetForOwner('10:301');

        renderApp();
        await openPanel();

        // Read-only GET recovers draft without auto-confirming (still 2 POSTs total).
        await waitFor(() => expect(screen.getByTestId('action-draft-preview')).toBeInTheDocument());
        expect(transport.callsFor('/confirm', 'POST')).toHaveLength(2);

        // Attempt 3: manual confirm after reload reuses EXACT key1 + epoch=0 and clears store.
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(3));
        const call3 = transport.callsFor('/confirm', 'POST')[2];
        expect(headerValue(call3.headers, 'Idempotency-Key')).toBe(key1);
        expect(call3.body.idempotency_key).toBe(key1);
        expect(headerValue(call3.headers, 'X-Tenant-Restore-Epoch')).toBe('0');
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'succeeded'));
        expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
    });

    it('fences unresolved epoch=0 entry on restore epoch advance and never relabels or auto-resubmits', async () => {
        server.epoch = 0;
        server.confirmHandler = (call) => {
            if (headerValue(call.headers, 'X-Tenant-Restore-Epoch') === '0') {
                return {
                    status: 409,
                    detail: {
                        code: 'restore_epoch_mismatch',
                        message: 'Tenant restore epoch mismatch: expected 0, current 1.',
                    },
                };
            }
            return envelope(successReceipt(server.drafts.get(call.url.split('/')[5])));
        };

        renderApp();
        await openPanel();
        await issueDraft(draftSeed());

        // Trigger in-session restore advance before confirm returns 409.
        server.epoch = 1;
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));
        await waitFor(() => expect(screen.getByTestId('action-draft-confirm')).toBeDisabled());
        const oldKey = headerValue(transport.callsFor('/confirm', 'POST')[0].headers, 'Idempotency-Key');

        // Zero auto-retries; entry is fenced at original epoch=0 with fencedByEpoch=1.
        const entries = Object.values(readStoredOps());
        expect(entries).toHaveLength(1);
        expect(entries[0].idempotencyKey).toBe(oldKey);
        expect(entries[0].status).toBe('fenced');
        expect(entries[0].restoreEpoch).toBe(0);
        expect(entries[0].fencedByEpoch).toBe(1);

        // Fresh post-restore draft succeeds at epoch=1 with a distinct key; fenced entry preserved.
        await issueDraft(draftSeed({
            action_id: 'act-pay-r006-new',
            draft_id: 'draft-pay-r006-new-v1',
            payload_digest: '1111222233334444new',
            confirmation_challenge: 'SENSITIVE_CHAL_NEW',
        }));
        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(2));
        const freshCall = transport.callsFor('/confirm', 'POST')[1];
        expect(headerValue(freshCall.headers, 'X-Tenant-Restore-Epoch')).toBe('1');
        expect(headerValue(freshCall.headers, 'Idempotency-Key')).not.toBe(oldKey);
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'succeeded'));

        const remaining = Object.values(readStoredOps());
        expect(remaining).toHaveLength(1);
        expect(remaining[0].status).toBe('fenced');
        expect(remaining[0].idempotencyKey).toBe(oldKey);
        expect(remaining[0].restoreEpoch).toBe(0);
    });

    it('creates a distinct key when draft is edited to v2', async () => {
        server.epoch = 0;
        let attempt = 0;
        server.confirmHandler = () => {
            attempt += 1;
            if (attempt === 1) throw new Error('Network cut');
            return envelope(successReceipt(server.drafts.get('act-pay-r006')));
        };
        renderApp();
        await openPanel();
        await issueDraft(draftSeed());

        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));
        const v1Key = headerValue(transport.callsFor('/confirm', 'POST')[0].headers, 'Idempotency-Key');

        // Review to restore editable draft, edit amount -> v2 with new draft_id & payload_digest.
        fireEvent.click(screen.getByTestId('action-draft-review'));
        await waitFor(() => expect(screen.getByTestId('action-draft-edit')).toBeInTheDocument());
        fireEvent.click(screen.getByTestId('action-draft-edit'));
        fireEvent.change(screen.getByLabelText('amount'), { target: { value: '300.00' } });
        fireEvent.click(screen.getByRole('button', { name: /Save edit/ }));
        await waitFor(() => expect(screen.getByTestId('action-draft-preview')).toHaveTextContent('v2'));

        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(2));
        const v2Key = headerValue(transport.callsFor('/confirm', 'POST')[1].headers, 'Idempotency-Key');
        expect(v2Key).not.toBe(v1Key);
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'succeeded'));
    });

    it('does not block non-financial create_patient when restore_epoch is unknown', async () => {
        server.omitSessionEpoch = true;
        server.omitTenantEpoch = true;
        renderApp();
        await openPanel();
        await issueDraft(draftSeed({
            action_id: 'act-pat-nf',
            draft_id: 'draft-pat-nf-v1',
            tool_name: 'create_patient',
            patient_id: null,
            patient_name: 'NonFin Patient',
            amount: null,
            parameters: { patient_name: 'NonFin Patient', phone: '01055550705', age: 29 },
        }));
        useTenantStore.setState({ restoreEpoch: null, restoreEpochTenantId: null, tenant: null });

        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));
        const call = transport.callsFor('/confirm', 'POST')[0];
        expect(headerValue(call.headers, 'X-Tenant-Restore-Epoch')).toBeUndefined();
        expect(window.localStorage.getItem(STORAGE_KEY)).toBeNull();
        await waitFor(() => expect(screen.getByTestId('action-draft-state')).toHaveAttribute('data-outcome', 'succeeded'));
    });

    it('shows safe manual-reconciliation message on 503 restore_epoch_unknown and does not claim saved', async () => {
        server.epoch = 1;
        server.confirmHandler = () => ({
            status: 503,
            detail: {
                code: 'restore_epoch_unknown',
                message: 'Stored action confirmation has no verified restore epoch; reconcile before retrying.',
            },
        });
        renderApp();
        await openPanel();
        await issueDraft(draftSeed());

        fireEvent.click(screen.getByTestId('action-draft-confirm'));
        await waitFor(() => expect(transport.callsFor('/confirm', 'POST')).toHaveLength(1));
        await waitFor(() => expect(screen.getByTestId('assistant-message-log')).toHaveTextContent(/no verified restore epoch|نسخة استعادة السجل السابق/i));
        expect(screen.getByTestId('action-draft-state')).not.toHaveAttribute('data-outcome', 'succeeded');
    });
});
