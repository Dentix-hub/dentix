// Phase D — persistent offline status bar: one coherent status area.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

vi.mock('@/api/capacitorAuth', () => ({
    isCapacitorNative: () => true,
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key) => `translated:${key}`,
    }),
}));

const mocks = vi.hoisted(() => ({
    status: {
        syncState: 'idle',
        lastSyncAt: null,
        lastSyncError: null,
        progress: null,
        pull: {},
        authBlocked: false,
        pending: 0,
        failed: 0,
    },
    evaluateConnectivity: vi.fn(),
}));

vi.mock('./useOfflineSync', () => ({
    useOfflineSyncStatus: () => mocks.status,
    retrySyncNow: vi.fn(),
}));

vi.mock('../connectivity/useConnectivity', () => ({
    evaluateConnectivity: mocks.evaluateConnectivity,
}));

import OfflineStatusBar from './OfflineStatusBar';
import { useConnectivityStore, CONNECTION_STATES } from '../connectivity/connectivityStore';

function setConnection(state) {
    useConnectivityStore.setState({ state });
}

describe('OfflineStatusBar', () => {
    beforeEach(async () => {
        vi.clearAllMocks();
        // C1 (PR #391): the bar is authenticated-only — tests render it
        // as a signed-in user unless the test says otherwise.
        const { useAuthStore } = await import('@/store/auth.store');
        useAuthStore.getState().setUser({ id: 2, role: 'admin', tenant_id: 7 });
        mocks.status = {
            syncState: 'idle',
            lastSyncAt: Date.now(),
            lastSyncError: null,
            progress: null,
            pull: {},
            authBlocked: false,
            pending: 0,
            failed: 0,
        };
        useConnectivityStore.getState().resetForTests();
    });

    it('shows connectivity state, last-sync time and pending count while offline', () => {
        mocks.status.pending = 2;
        setConnection(CONNECTION_STATES.OFFLINE);
        render(<OfflineStatusBar />);

        expect(screen.getByTestId('offline-status-bar')).toBeInTheDocument();
        expect(screen.getByText('translated:connectivity.offline')).toBeInTheDocument();
        // The detail line joins count + last-sync with ' · ' in one node.
        expect(screen.getByText(/translated:offline\.pending_sync_count/)).toBeInTheDocument();
        expect(screen.getByText(/translated:offline\.last_sync/)).toBeInTheDocument();
    });

    it('shows the failed count instead of the pending count when sync failed', () => {
        mocks.status.failed = 1;
        mocks.status.pending = 1;
        setConnection(CONNECTION_STATES.ONLINE);
        render(<OfflineStatusBar />);

        expect(screen.getByTestId('offline-status-bar')).toBeInTheDocument();
        expect(screen.getByText('translated:offline.sync_failed_count')).toBeInTheDocument();
    });

    it('renders nothing when online with nothing pending and no sync running', () => {
        mocks.status.lastSyncAt = Date.now();
        setConnection(CONNECTION_STATES.ONLINE);
        const { container } = render(<OfflineStatusBar />);
        expect(container).toBeEmptyDOMElement();
    });

    it('stays visible while online whenever items are pending', () => {
        mocks.status.pending = 3;
        setConnection(CONNECTION_STATES.ONLINE);
        render(<OfflineStatusBar />);

        expect(screen.getByTestId('offline-status-bar')).toBeInTheDocument();
        expect(screen.getByText('translated:offline.pending_sync_count')).toBeInTheDocument();
        // No retry button while online: there is nothing to re-probe.
        expect(screen.queryByText('translated:connectivity.retry')).not.toBeInTheDocument();
    });

    it('shows syncing progress while a sync is running', () => {
        mocks.status.syncState = 'syncing';
        mocks.status.progress = { phase: 'flush', attempted: 2, total: 5 };
        setConnection(CONNECTION_STATES.ONLINE);
        render(<OfflineStatusBar />);

        expect(screen.getByText('translated:offline.syncing_progress')).toBeInTheDocument();
    });

    it('shows the auth-blocked note when sync stopped on 401', () => {
        mocks.status.authBlocked = true;
        setConnection(CONNECTION_STATES.DEGRADED);
        render(<OfflineStatusBar />);

        expect(screen.getByText(/translated:offline\.auth_blocked_note/)).toBeInTheDocument();
    });

    it('tapping the bar opens the sync status panel', () => {
        mocks.status.pending = 1;
        setConnection(CONNECTION_STATES.OFFLINE);
        const onOpen = vi.fn();
        window.addEventListener('dentix:open-sync-panel', onOpen);
        render(<OfflineStatusBar />);

        fireEvent.click(screen.getByRole('button', { name: 'translated:offline.open_sync_status' }));
        expect(onOpen).toHaveBeenCalledTimes(1);
        window.removeEventListener('dentix:open-sync-panel', onOpen);
    });

    it('the retry button re-probes the backend while offline', () => {
        setConnection(CONNECTION_STATES.OFFLINE);
        render(<OfflineStatusBar />);

        fireEvent.click(screen.getByRole('button', { name: 'translated:connectivity.retry' }));
        expect(mocks.evaluateConnectivity).toHaveBeenCalledTimes(1);
    });

    it('shows the recovering state with no retry button while recovering', () => {
        setConnection(CONNECTION_STATES.RECOVERING);
        render(<OfflineStatusBar />);

        expect(screen.getByText('translated:connectivity.recovering')).toBeInTheDocument();
        expect(screen.queryByText('translated:connectivity.retry')).not.toBeInTheDocument();
    });

    it('PR #391 C1 — renders nothing before login, even with pending items', async () => {
        const { useAuthStore } = await import('@/store/auth.store');
        useAuthStore.getState().clearAuth();
        mocks.status.pending = 2;
        setConnection(CONNECTION_STATES.OFFLINE);
        const { container } = render(<OfflineStatusBar />);
        expect(container).toBeEmptyDOMElement();
    });
});
