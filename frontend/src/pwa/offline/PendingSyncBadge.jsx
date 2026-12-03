// Pending-sync UI — Capacitor only (returns null on the plain web).
//
// The sync STATUS VIEW for the native app. It has no floating button of
// its own: the persistent OfflineStatusBar is the single trigger —
// tapping the bar dispatches OPEN_SYNC_PANEL_EVENT and this panel
// opens. (The bar is always visible while offline/degraded or while
// anything is pending, so the panel is always reachable.)
//
// The panel lists every queued item, grouped so the user can act on
// what matters first: NEEDS-REVIEW (server rejected it — both versions
// shown, user decides), FAILED, then PENDING. A retry button re-runs
// the flush now. Failed items are NEVER auto-dropped — they stay listed
// until the server accepts them or the user deletes them from this
// panel. Deleting is an explicit user action and asks for confirmation
// first; discarding also reverts the pending mirror record from the
// snapshot taken when the write was queued (Phase B).
//
// PHASE C — NEEDS-REVIEW (conflicts): an item the server rejected with
// 409/422 is flagged `needsReview` with the CURRENT server version of
// the record captured on it (`serverVersion`). The panel shows BOTH
// versions side by side — the queued local version and the server
// version — and the user decides, per item:
//   1. Retry — replay the queued change against the current server state.
//   2. Keep server version — discard the local change and write the
//      captured server version into the local mirror (only when a server
//      version was captured; creates have none).
//   3. Discard the local change — drop the queued change, mirror reverts
//      to its pre-write snapshot.
// Nothing here auto-merges: clinical/financial records in conflict are
// never merged by code, only decided by the user.
//
// The panel also shows the live sync state (Phase C): flush progress
// ("3 of 12 pending"), per-collection pull status, the last-sync time,
// and whether sync is blocked waiting for fresh credentials (401).

import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { RefreshCw, X, Trash2, Clock, GitCompareArrows } from 'lucide-react';
import { isCapacitorNative } from '@/api/capacitorAuth';
import { useAuthStore } from '@/store/auth.store';
import { api } from '@/api/apiClient';
import { useOfflineSyncStatus, retrySyncNow } from './useOfflineSync';
import { getOfflineStore } from './offlineDb';
import { discardOutboxItem, OPEN_SYNC_PANEL_EVENT } from './queueable';
import { retryConflictedItem, keepServerVersion, summariseRecord } from './conflictReview';

export default function PendingSyncBadge() {
    const { t } = useTranslation();
    // C1 (PR #391): the sync panel (queued items, outbox content) is
    // authenticated-only — it must never render before login, where it
    // would expose a previous user's queued work on a shared device.
    const isAuthenticated = useAuthStore((s) => s.isAuthenticated);
    const { syncState, lastSyncAt, progress, pull, authBlocked } = useOfflineSyncStatus();
    const [open, setOpen] = useState(false);
    const [items, setItems] = useState([]);
    const [syncing, setSyncing] = useState(false);
    const [memoryBackend, setMemoryBackend] = useState(false);

    const loadItems = async () => {
        try {
            const store = await getOfflineStore();
            setMemoryBackend(store.backendName === 'memory');
            setItems(await store.listOutbox());
        } catch {
            // panel stays with last known items
        }
    };

    // The persistent status bar is the single trigger for this panel.
    useEffect(() => {
        const openPanel = async () => {
            await loadItems();
            setOpen(true);
        };
        window.addEventListener(OPEN_SYNC_PANEL_EVENT, openPanel);
        return () => window.removeEventListener(OPEN_SYNC_PANEL_EVENT, openPanel);
    }, []);

    if (!isCapacitorNative()) return null;
    if (!isAuthenticated) return null;
    if (!open) return null;

    const retry = async () => {
        setSyncing(true);
        try {
            await retrySyncNow({ api });
            await loadItems();
        } finally {
            setSyncing(false);
        }
    };

    // Discarding is an explicit user action: ask first. The queued
    // change is gone for good (and its pending mirror record reverts),
    // so a stray tap on the trash icon must never delete it silently.
    const discard = async (id, label) => {
        if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
            const confirmed = window.confirm(t('offline.discard_confirm', {
                label: label || '',
                defaultValue: `تجاهل هذا التغيير نهائيًا؟ لن يصل إلى الخادم أبدًا.${label ? ` — ${label}` : ''}`,
            }));
            if (!confirmed) return;
        }
        try {
            const store = await getOfflineStore();
            // Discarding also reverts the pending mirror record from the
            // snapshot taken when the write was queued (Phase B).
            await discardOutboxItem(store, id);
            await loadItems();
        } catch {
            // item stays queued
        }
    };

    const retryConflict = async (id) => {
        setSyncing(true);
        try {
            const store = await getOfflineStore();
            if (await retryConflictedItem(store, id)) {
                await retrySyncNow({ api });
            }
            await loadItems();
        } finally {
            setSyncing(false);
        }
    };

    const keepServer = async (id) => {
        try {
            const store = await getOfflineStore();
            await keepServerVersion(store, id);
            await loadItems();
        } catch {
            // item stays queued
        }
    };

    const formatTime = (ms) => {
        try {
            return new Date(ms).toLocaleString();
        } catch {
            return '';
        }
    };

    const pullEntries = Object.entries(pull || {});
    const pullFailedCount = pullEntries.filter(([, entry]) => entry.status === 'failed').length;

    // Grouped so the user sees what needs a decision first: conflicts,
    // then failures, then plain pending items.
    const reviewItems = items.filter((item) => item.needsReview);
    const failedItems = items.filter((item) => !item.needsReview && item.status === 'failed');
    const pendingItems = items.filter((item) => !item.needsReview && item.status !== 'failed');

    const renderItem = (item) => (
        <li key={item.id} className="flex items-start gap-2 rounded-lg px-2 py-2 hover:bg-slate-100 dark:hover:bg-slate-800">
            <div className="min-w-0 flex-1">
                <p className="text-sm font-medium">{item.label}</p>
                <p className="flex items-center gap-1 text-xs text-slate-500 dark:text-slate-400">
                    <Clock size={11} aria-hidden="true" />
                    {formatTime(item.createdAt)}
                    {item.status === 'failed' ? ` — ${t('offline.failed', { defaultValue: 'فشل' })}` : ''}
                </p>
                {item.status === 'failed' && item.lastError && (
                    <p className="mt-1 text-xs text-red-600 dark:text-red-400">{item.lastError}</p>
                )}
                {item.needsReview && (
                    <div className="mt-2 rounded-lg bg-amber-50 p-2 ring-1 ring-amber-200 dark:bg-amber-950 dark:ring-amber-800">
                        <p className="flex items-center gap-1 text-xs font-bold text-amber-800 dark:text-amber-200">
                            <GitCompareArrows size={13} aria-hidden="true" />
                            {t('offline.needs_review', { defaultValue: 'يحتاج مراجعة — تعارض مع بيانات الخادم' })}
                        </p>
                        <p className="mt-1 text-xs text-amber-700 dark:text-amber-300">
                            {t('offline.needs_review_note', { defaultValue: 'رفض الخادم هذا التغيير لأن بياناته أحدث. قارن بين النسختين واختر ما يجب فعله — لن يتم الدمج تلقائيًا.' })}
                        </p>
                        <div className="mt-2">
                            <p className="text-xs font-bold text-slate-700 dark:text-slate-300">
                                {t('offline.local_version', { defaultValue: 'نسختك المحفوظة على الجهاز:' })}
                            </p>
                            <ul className="mt-0.5 space-y-0.5 text-xs text-slate-600 dark:text-slate-400">
                                {summariseRecord(item.body).map(({ key, value }) => (
                                    <li key={key} className="truncate">
                                        <span className="font-medium">{key}</span>
                                        {': '}
                                        {value}
                                    </li>
                                ))}
                                {summariseRecord(item.body).length === 0 && (
                                    <li>{item.method} {item.url}</li>
                                )}
                            </ul>
                        </div>
                        <div className="mt-2">
                            <p className="text-xs font-bold text-slate-700 dark:text-slate-300">
                                {t('offline.server_version', { defaultValue: 'نسخة الخادم الحالية:' })}
                            </p>
                            {item.serverVersion ? (
                                <ul className="mt-0.5 space-y-0.5 text-xs text-slate-600 dark:text-slate-400">
                                    {summariseRecord(item.serverVersion).map(({ key, value }) => (
                                        <li key={key} className="truncate">
                                            <span className="font-medium">{key}</span>
                                            {': '}
                                            {value}
                                        </li>
                                    ))}
                                    {summariseRecord(item.serverVersion).length === 0 && (
                                        <li>{t('offline.server_version_empty', { defaultValue: 'سجل فارغ على الخادم.' })}</li>
                                    )}
                                </ul>
                            ) : (
                                <p className="mt-0.5 text-xs text-slate-500 dark:text-slate-400">
                                    {item.method === 'POST'
                                        ? t('offline.create_rejected_note', { defaultValue: 'رفض الخادم إنشاء هذا السجل — لا توجد نسخة خادم للمقارنة.' })
                                        : t('offline.no_server_version', { defaultValue: 'تعذّر جلب نسخة الخادم الحالية.' })}
                                </p>
                            )}
                        </div>
                        <div className="mt-2 flex flex-wrap gap-1.5">
                            <button
                                type="button"
                                onClick={() => retryConflict(item.id)}
                                disabled={syncing || syncState === 'syncing'}
                                className="rounded-lg bg-sky-600 px-2.5 py-1.5 text-xs font-bold text-white disabled:opacity-50"
                            >
                                {t('offline.retry_conflicted', { defaultValue: 'إعادة المحاولة' })}
                            </button>
                            {item.serverVersion && (
                                <button
                                    type="button"
                                    onClick={() => keepServer(item.id)}
                                    className="rounded-lg bg-slate-200 px-2.5 py-1.5 text-xs font-bold text-slate-800 dark:bg-slate-700 dark:text-white"
                                >
                                    {t('offline.keep_server_version', { defaultValue: 'الاحتفاظ بنسخة الخادم' })}
                                </button>
                            )}
                            <button
                                type="button"
                                onClick={() => discard(item.id, item.label)}
                                className="rounded-lg bg-red-100 px-2.5 py-1.5 text-xs font-bold text-red-700 dark:bg-red-950 dark:text-red-300"
                            >
                                {t('offline.discard_local_change', { defaultValue: 'تجاهل التغيير المحلي' })}
                            </button>
                        </div>
                    </div>
                )}
            </div>
            <button
                type="button"
                onClick={() => discard(item.id, item.label)}
                aria-label={t('offline.discard', { defaultValue: 'تجاهل هذا التغيير نهائيًا' })}
                title={t('offline.discard', { defaultValue: 'تجاهل هذا التغيير نهائيًا' })}
                className="shrink-0 rounded-lg p-1.5 text-slate-400 hover:bg-red-50 hover:text-red-600"
            >
                <Trash2 size={14} aria-hidden="true" />
            </button>
        </li>
    );

    const renderSection = (sectionKey, sectionTitle, sectionItems) => {
        if (sectionItems.length === 0) return null;
        return (
            <div key={sectionKey}>
                <p className="px-2 pb-1 pt-2 text-xs font-bold uppercase tracking-wide text-slate-500 dark:text-slate-400">
                    {sectionTitle} ({sectionItems.length})
                </p>
                <ul>{sectionItems.map(renderItem)}</ul>
            </div>
        );
    };

    return (
        <div
            data-testid="pending-sync-badge"
            className="fixed bottom-[max(1rem,env(safe-area-inset-bottom))] start-4 z-system"
        >
            <div className="w-[min(94vw,30rem)] rounded-xl bg-white text-slate-900 shadow-xl ring-1 ring-slate-200 dark:bg-slate-900 dark:text-white dark:ring-slate-700">
                <div className="flex items-center justify-between border-b border-slate-200 px-4 py-3 dark:border-slate-700">
                    <p className="text-sm font-bold">
                        {t('offline.pending_title', { defaultValue: 'تغييرات بانتظار المزامنة' })}
                    </p>
                    <button type="button" onClick={() => setOpen(false)} aria-label={t('offline.close', { defaultValue: 'إغلاق' })}>
                        <X size={16} aria-hidden="true" />
                    </button>
                </div>

                {memoryBackend && (
                    <p className="bg-red-50 px-4 py-2 text-xs font-medium text-red-700 dark:bg-red-950 dark:text-red-300">
                        {t('offline.memory_backend_warning', { defaultValue: 'تحذير: التخزين المحلي غير متاح — هذه التغييرات لن تبقى بعد إغلاق التطبيق.' })}
                    </p>
                )}
                <p className="px-4 pt-3 text-xs text-slate-500 dark:text-slate-400">
                    {t('offline.pending_note', { defaultValue: 'هذه التغييرات محفوظة على جهازك فقط ولم تصل إلى الخادم بعد، ولن تظهر على الأجهزة الأخرى حتى تتم المزامنة.' })}
                </p>

                {(syncState === 'syncing' || syncing) && (
                    <p className="px-4 pt-2 text-xs font-medium text-sky-700 dark:text-sky-300">
                        {progress && progress.phase === 'pull'
                            ? t('offline.pulling_data', { defaultValue: 'جارٍ تحديث البيانات من الخادم…' })
                            : progress && progress.total > 0
                                ? t('offline.syncing_progress', { attempted: progress.attempted, total: progress.total, defaultValue: `جارٍ المزامنة {{attempted}} من {{total}}` })
                                : t('offline.syncing', { defaultValue: 'جارٍ المزامنة…' })}
                    </p>
                )}
                {authBlocked && (
                    <p className="px-4 pt-2 text-xs font-medium text-red-600 dark:text-red-400">
                        {t('offline.auth_blocked_note', { defaultValue: 'توقفت المزامنة بسبب انتهاء الجلسة — ستستأنف تلقائيًا بعد تحديث الجلسة أو تسجيل الدخول من جديد.' })}
                    </p>
                )}
                {lastSyncAt && (
                    <p className="px-4 pt-2 text-xs text-slate-500 dark:text-slate-400">
                        {t('offline.last_sync', { time: formatTime(lastSyncAt), defaultValue: `آخر مزامنة: {{time}}` })}
                    </p>
                )}
                {pullEntries.length > 0 && (
                    <div className="px-4 pt-2">
                        <ul className="space-y-0.5 text-xs text-slate-500 dark:text-slate-400">
                            {pullEntries.map(([key, entry]) => (
                                <li key={key} className="flex items-center justify-between gap-2">
                                    <span className="min-w-0 truncate">{entry.label || key}</span>
                                    <span className={entry.status === 'failed' ? 'font-medium text-red-600 dark:text-red-400' : entry.status === 'syncing' ? 'font-medium text-sky-600 dark:text-sky-400' : ''}>
                                        {entry.status === 'done'
                                            ? t('offline.pull_done', { defaultValue: 'تم' })
                                            : entry.status === 'failed'
                                                ? t('offline.pull_failed', { defaultValue: 'فشل' })
                                                : t('offline.pull_syncing', { defaultValue: 'جارٍ…' })}
                                    </span>
                                </li>
                            ))}
                        </ul>
                        {pullFailedCount > 0 && (
                            <p className="pt-1 text-xs text-red-600 dark:text-red-400">
                                {t('offline.pull_failed_count', { count: pullFailedCount, defaultValue: `تعذّر تحديث {{count}} من المجموعات — ستُعاد المحاولة في المزامنة التالية.` })}
                            </p>
                        )}
                    </div>
                )}

                <div className="max-h-[60vh] overflow-y-auto px-2 py-2">
                    {items.length === 0 && (
                        <p className="px-2 py-3 text-sm text-slate-500">
                            {t('offline.no_pending', { defaultValue: 'لا توجد تغييرات معلّقة.' })}
                        </p>
                    )}
                    {renderSection(
                        'review',
                        t('offline.review_section', { defaultValue: 'يحتاج مراجعة' }),
                        reviewItems,
                    )}
                    {renderSection(
                        'failed',
                        t('offline.failed_section', { defaultValue: 'فشل الإرسال' }),
                        failedItems,
                    )}
                    {renderSection(
                        'pending',
                        t('offline.pending_section', { defaultValue: 'بانتظار الإرسال' }),
                        pendingItems,
                    )}
                </div>

                <div className="flex gap-2 border-t border-slate-200 px-4 py-3 dark:border-slate-700">
                    <button
                        type="button"
                        onClick={retry}
                        disabled={syncing || syncState === 'syncing'}
                        className="flex flex-1 items-center justify-center gap-1.5 rounded-lg bg-sky-600 px-3 py-2 text-sm font-bold text-white disabled:opacity-50"
                    >
                        <RefreshCw size={14} className={syncing ? 'animate-spin' : ''} aria-hidden="true" />
                        {t('offline.retry_sync', { defaultValue: 'إعادة المزامنة الآن' })}
                    </button>
                </div>
            </div>
        </div>
    );
}
