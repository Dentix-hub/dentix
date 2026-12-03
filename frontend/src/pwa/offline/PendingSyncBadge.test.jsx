import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

// The badge is Capacitor-only; force native mode on.
vi.mock('@/api/capacitorAuth', () => ({
    isCapacitorNative: () => true,
}));

vi.mock('@/api/apiClient', () => ({
    api: {},
}));

// NOTE: the mock deliberately provides NO `i18n` — several existing
// screen tests mock react-i18next with only `t`.
vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key) => `translated:${key}`,
    }),
}));

const mocks = vi.hoisted(() => ({
    status: {
        syncState: 'failed',
        lastSyncAt: Date.now(),
        lastSyncError: null,
        progress: { phase: 'flush', attempted: 1, confirmed: 0, failed: 1, deferred: 0, total: 2 },
        pull: {
            patients: { status: 'done', label: 'المرضى', updatedAt: Date.now(), error: null },
            expenses: { status: 'failed', label: 'المصروفات', updatedAt: Date.now(), error: 'down' },
        },
        authBlocked: false,
        pending: 1,
        failed: 1,
    },
    retrySyncNow: vi.fn().mockResolvedValue({ confirmed: 1 }),
}));

vi.mock('./useOfflineSync', () => ({
    useOfflineSyncStatus: () => mocks.status,
    retrySyncNow: mocks.retrySyncNow,
}));

import PendingSyncBadge from './PendingSyncBadge';
import { getOfflineStore, resetOfflineStoreForTests, newOutboxId, MIRROR_PATIENTS_STORE } from './offlineDb';
import { applyQueuedWriteToMirror } from './mirror';
import { tempIdFor } from './queueable';

function makeConflictItem(overrides = {}) {
    return {
        id: newOutboxId(),
        createdAt: Date.now(),
        method: 'PUT',
        url: '/api/v1/patients/9',
        headers: {},
        body: { phone: '012' },
        bodyKind: 'json',
        label: 'تعديل بيانات مريض',
        entityKind: 'patient',
        entityId: '9',
        status: 'failed',
        retryCount: 1,
        lastError: 'conflict',
        failedAt: Date.now(),
        needsReview: true,
        conflictKind: 'other',
        conflictAt: Date.now(),
        serverVersion: { id: 9, name: 'Ahmed', phone: '011' },
        ...overrides,
    };
}

describe('PendingSyncBadge — Phase C NEEDS-REVIEW UI', () => {
    let store;

    beforeEach(async () => {
        vi.clearAllMocks();
        // C1 (PR #391): the panel is authenticated-only — tests render
        // it as a signed-in user unless the test says otherwise.
        const { useAuthStore } = await import('@/store/auth.store');
        useAuthStore.getState().setUser({ id: 2, role: 'admin', tenant_id: 7 });
        // Phase D: discarding asks for confirmation first.
        vi.spyOn(window, 'confirm').mockReturnValue(true);
        mocks.retrySyncNow.mockResolvedValue({ confirmed: 1 });
        mocks.status = {
            syncState: 'failed',
            lastSyncAt: Date.now(),
            lastSyncError: null,
            progress: { phase: 'flush', attempted: 1, confirmed: 0, failed: 1, deferred: 0, total: 2 },
            pull: {
                patients: { status: 'done', label: 'المرضى', updatedAt: Date.now(), error: null },
                expenses: { status: 'failed', label: 'المصروفات', updatedAt: Date.now(), error: 'down' },
            },
            authBlocked: false,
            pending: 1,
            failed: 1,
        };
        resetOfflineStoreForTests();
        store = await getOfflineStore();
    });

    // Phase D: the persistent status bar is the single trigger for the
    // panel — it dispatches dentix:open-sync-panel and the badge opens.
    async function openPanel() {
        render(<PendingSyncBadge />);
        window.dispatchEvent(new CustomEvent('dentix:open-sync-panel'));
        await screen.findByText(/translated:offline\.pending_title/);
    }

    it('shows both versions of a conflicted item with the three user choices', async () => {
        await store.enqueueOutbox(makeConflictItem({}));
        await openPanel();

        expect(await screen.findByText(/translated:offline\.needs_review$/)).toBeInTheDocument();
        expect(screen.getByText(/translated:offline\.local_version/)).toBeInTheDocument();
        expect(screen.getByText(/translated:offline\.server_version/)).toBeInTheDocument();
        // Local version (queued body) vs server version, side by side.
        // The value text is split across nodes ("phone: 012"), so assert
        // on the panel text rather than a single element.
        expect(screen.getAllByText('phone').length).toBeGreaterThanOrEqual(2);
        expect(document.body.textContent).toContain('012');
        expect(document.body.textContent).toContain('011');
        expect(screen.getByRole('button', { name: /translated:offline\.retry_conflicted/ })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /translated:offline\.keep_server_version/ })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: /translated:offline\.discard_local_change/ })).toBeInTheDocument();
    });

    it('does not offer "keep server version" for a rejected create (no server version)', async () => {
        await store.enqueueOutbox(makeConflictItem({
            method: 'POST',
            url: '/api/v1/payments',
            body: { patient_id: 1, amount: 100 },
            serverVersion: null,
        }));
        await openPanel();

        expect(await screen.findByText(/translated:offline\.create_rejected_note/)).toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /translated:offline\.keep_server_version/ })).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: /translated:offline\.retry_conflicted/ })).toBeInTheDocument();
    });

    it('keep-server-version discards the local change and mirrors the server record', async () => {
        await store.enqueueOutbox(makeConflictItem({}));
        await openPanel();

        fireEvent.click(screen.getByRole('button', { name: /translated:offline\.keep_server_version/ }));
        await screen.findByText(/translated:offline\.no_pending/);
        expect(await store.countOutbox()).toBe(0);
        const kept = await store.getMirror(MIRROR_PATIENTS_STORE, '9');
        expect(kept.data).toEqual({ id: 9, name: 'Ahmed', phone: '011' });
    });

    it('retry re-queues the conflicted item and re-runs sync', async () => {
        await store.enqueueOutbox(makeConflictItem({}));
        await openPanel();

        fireEvent.click(screen.getByRole('button', { name: /translated:offline\.retry_conflicted/ }));
        await vi.waitFor(() => expect(mocks.retrySyncNow).toHaveBeenCalled());
        const [item] = await store.listOutbox();
        expect(item.status).toBe('pending');
        expect(item.needsReview).toBe(false);
    });

    it('shows flush progress, last-sync time and per-collection pull status', async () => {
        mocks.status.syncState = 'syncing';
        await store.enqueueOutbox(makeConflictItem({ status: 'pending', needsReview: false, serverVersion: null }));
        await openPanel();

        expect(screen.getByText(/translated:offline\.syncing_progress/)).toBeInTheDocument();
        expect(screen.getByText(/translated:offline\.last_sync/)).toBeInTheDocument();
        expect(screen.getByText('المرضى')).toBeInTheDocument();
        expect(screen.getByText('المصروفات')).toBeInTheDocument();
        expect(screen.getByText(/translated:offline\.pull_failed_count/)).toBeInTheDocument();
    });

    it('shows the auth-blocked note when sync stopped on 401', async () => {
        mocks.status.authBlocked = true;
        await store.enqueueOutbox(makeConflictItem({ status: 'pending', needsReview: false, serverVersion: null }));
        await openPanel();

        expect(screen.getByText(/translated:offline\.auth_blocked_note/)).toBeInTheDocument();
    });

    it('groups items into needs-review / failed / pending sections', async () => {
        await store.enqueueOutbox(makeConflictItem({}));
        await store.enqueueOutbox(makeConflictItem({
            id: newOutboxId(),
            status: 'pending',
            needsReview: false,
            serverVersion: null,
            label: 'إنشاء مريض',
        }));
        await openPanel();

        expect(screen.getByText(/translated:offline\.review_section \(1\)/)).toBeInTheDocument();
        expect(screen.getByText(/translated:offline\.pending_section \(1\)/)).toBeInTheDocument();
    });

    it('discard asks for confirmation — cancelling keeps the item queued', async () => {
        window.confirm.mockReturnValue(false);
        await store.enqueueOutbox(makeConflictItem({ status: 'pending', needsReview: false, serverVersion: null }));
        await openPanel();

        fireEvent.click(screen.getByRole('button', { name: 'translated:offline.discard' }));
        expect(window.confirm).toHaveBeenCalledTimes(1);
        expect(await store.countOutbox()).toBe(1);
    });

    it('discard with confirmation removes the item and reverts its pending mirror record', async () => {
        // A real queued create carries tempId: offline:<queueId> — the
        // pending mirror record is keyed by it, and the discard revert
        // removes it by that tag.
        const queueId = newOutboxId();
        const item = makeConflictItem({
            id: queueId,
            tempId: tempIdFor(queueId),
            method: 'POST',
            url: '/api/v1/patients',
            body: { name: 'Ahmed' },
            entityId: null,
            status: 'pending',
            needsReview: false,
            serverVersion: null,
        });
        const saved = await store.enqueueOutbox(item);
        await applyQueuedWriteToMirror(store, saved);
        expect((await store.listMirror(MIRROR_PATIENTS_STORE)).length).toBe(1);
        await openPanel();

        fireEvent.click(screen.getByRole('button', { name: 'translated:offline.discard' }));
        await screen.findByText(/translated:offline\.no_pending/);
        expect(await store.countOutbox()).toBe(0);
        expect(await store.listMirror(MIRROR_PATIENTS_STORE)).toEqual([]);
    });

    it('PR #391 C1 — opens nothing before login, even with queued items', async () => {
        const { useAuthStore } = await import('@/store/auth.store');
        useAuthStore.getState().clearAuth();
        await store.enqueueOutbox(makeConflictItem({}));
        render(<PendingSyncBadge />);
        window.dispatchEvent(new CustomEvent('dentix:open-sync-panel'));
        expect(screen.queryByText(/translated:offline\.pending_title/)).not.toBeInTheDocument();
    });
});
