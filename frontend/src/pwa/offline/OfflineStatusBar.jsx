// Persistent offline status bar — Phase D (Capacitor only).
//
// ONE coherent status area, replacing the old connectivity banner in
// the native app (NetworkStatusBanner renders this component instead of
// its own banner when `isCapacitorNative()`; the plain web keeps the
// old banner byte-for-byte). While the old banner only said "offline /
// degraded", this bar always shows, while offline or degraded:
//   * the connectivity state,
//   * the last-sync time (persisted across restarts — see offlineStatus),
//   * the pending-sync count (live from the outbox — see useOfflineSync),
// and it stays visible while ONLINE whenever there are pending/failed
// items or a sync is running, so the count is never hidden. Tapping the
// bar opens the sync status panel (PendingSyncBadge listens for
// OPEN_SYNC_PANEL_EVENT). The retry button re-probes the backend.
//
// It renders nothing when online with nothing pending and no sync in
// flight — there is nothing to warn about then.
import { useTranslation } from 'react-i18next';
import {
    CloudOff,
    ServerCrash,
    Loader2,
    RefreshCw,
    CloudUpload,
    AlertTriangle,
} from 'lucide-react';
import { useAuthStore } from '@/store/auth.store';
import {
    CONNECTION_STATES,
    useConnectivityStore,
} from '../connectivity/connectivityStore';
import { evaluateConnectivity } from '../connectivity/useConnectivity';
import { useOfflineSyncStatus } from './useOfflineSync';
import { OPEN_SYNC_PANEL_EVENT } from './queueable';

const BAR_STYLES = {
    [CONNECTION_STATES.OFFLINE]: 'bg-red-700 text-white',
    [CONNECTION_STATES.DEGRADED]: 'bg-amber-500 text-slate-950',
    [CONNECTION_STATES.RECOVERING]: 'bg-sky-700 text-white',
};

export default function OfflineStatusBar() {
    const { t } = useTranslation();
    // C1 (PR #391): the bar (pending counts + tap-to-open sync panel)
    // is authenticated-only. Before login there is no session whose
    // queue this could show, and the counts would leak another user's
    // pending work on a shared device.
    const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
    const state = useConnectivityStore((s) => s.state);
    const {
        syncState,
        lastSyncAt,
        progress,
        authBlocked,
        pending,
        failed,
    } = useOfflineSyncStatus();

    const total = pending + failed;
    const syncing = syncState === 'syncing';
    if (!isAuthenticated) return null;
    const visible = state !== CONNECTION_STATES.ONLINE
        || total > 0
        || syncing
        || authBlocked;
    if (!visible) return null;

    const formatTime = (ms) => {
        try {
            return new Date(ms).toLocaleString();
        } catch {
            return '';
        }
    };

    const isOnline = state === CONNECTION_STATES.ONLINE;
    const container = isOnline
        ? (failed > 0 ? 'bg-red-600 text-white' : 'bg-amber-500 text-slate-950')
        : BAR_STYLES[state];
    const Icon = !isOnline && state === CONNECTION_STATES.OFFLINE
        ? CloudOff
        : !isOnline && state === CONNECTION_STATES.DEGRADED
            ? ServerCrash
            : !isOnline && state === CONNECTION_STATES.RECOVERING
                ? Loader2
                : syncing
                    ? RefreshCw
                    : failed > 0
                        ? AlertTriangle
                        : CloudUpload;

    const openPanel = () => {
        window.dispatchEvent(new CustomEvent(OPEN_SYNC_PANEL_EVENT));
    };

    const statusText = !isOnline
        ? t(state === CONNECTION_STATES.OFFLINE
            ? 'connectivity.offline'
            : state === CONNECTION_STATES.DEGRADED
                ? 'connectivity.degraded'
                : 'connectivity.recovering')
        : syncing
            ? (progress && progress.total > 0
                ? t('offline.syncing_progress', { attempted: progress.attempted, total: progress.total, defaultValue: `جارٍ المزامنة {{attempted}} من {{total}}` })
                : t('offline.syncing', { defaultValue: 'جارٍ المزامنة…' }))
            : failed > 0
                ? t('offline.sync_failed_count', { count: failed, defaultValue: `فشل مزامنة {{count}} — اضغط لعرضها` })
                : t('offline.pending_sync_count', { count: total, defaultValue: `بانتظار المزامنة: {{count}}` });

    const detailParts = [];
    if (!isOnline && total > 0) {
        detailParts.push(
            failed > 0
                ? t('offline.sync_failed_count', { count: failed, defaultValue: `فشل مزامنة {{count}} — اضغط لعرضها` })
                : t('offline.pending_sync_count', { count: total, defaultValue: `بانتظار المزامنة: {{count}}` }),
        );
    }
    if (authBlocked) {
        detailParts.push(t('offline.auth_blocked_note', { defaultValue: 'توقفت المزامنة بسبب انتهاء الجلسة — ستستأنف تلقائيًا بعد تحديث الجلسة أو تسجيل الدخول من جديد.' }));
    }
    if (lastSyncAt) {
        detailParts.push(t('offline.last_sync', { time: formatTime(lastSyncAt), defaultValue: `آخر مزامنة: {{time}}` }));
    }

    return (
        <div
            role="status"
            data-testid="offline-status-bar"
            // H1 (PR #391): docked at the BOTTOM, never the top — the
            // old fixed top bar covered the nav menu button on web and
            // Android alike.
            className={`fixed bottom-[max(0.5rem,env(safe-area-inset-bottom))] start-4 end-4 md:start-auto md:w-96 z-system
                        flex items-center gap-3 rounded-xl px-4 py-3 shadow-lg ${container}`}
        >
            <Icon
                size={18}
                className={`shrink-0 ${state === CONNECTION_STATES.RECOVERING || syncing ? 'animate-spin' : ''}`}
                aria-hidden="true"
            />
            <button
                type="button"
                onClick={openPanel}
                aria-label={t('offline.open_sync_status', { defaultValue: 'عرض حالة المزامنة' })}
                className="min-w-0 flex-1 text-start"
            >
                <span className="block truncate text-sm font-medium">{statusText}</span>
                {detailParts.length > 0 && (
                    <span className="mt-0.5 block truncate text-xs opacity-80">
                        {detailParts.join(' · ')}
                    </span>
                )}
            </button>
            {!isOnline && state !== CONNECTION_STATES.RECOVERING && (
                <button
                    type="button"
                    onClick={() => evaluateConnectivity()}
                    className="flex shrink-0 items-center gap-1 rounded-lg bg-slate-900 px-2.5 py-1.5 text-xs font-bold text-white transition-colors hover:bg-slate-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-white"
                >
                    <RefreshCw size={12} aria-hidden="true" />
                    {t('connectivity.retry')}
                </button>
            )}
        </div>
    );
}
