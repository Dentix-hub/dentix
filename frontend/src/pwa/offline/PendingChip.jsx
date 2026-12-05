// "Pending sync" chip — Phase D.
//
// Marks a record that exists only on the device so far: the mirror tags
// queued creates/updates with `_pending: true` (see mirror.js
// applyQueuedWriteToMirror) until the sync confirms them and the server
// record replaces the pending entry. Renders nothing for live records,
// so it is safe to drop next to any record name/id in a list or detail
// screen. The chip itself needs no Capacitor gate: `_pending` is only
// ever set by the native mirror.
import { useTranslation } from 'react-i18next';
import { CloudUpload } from 'lucide-react';

export default function PendingChip({ record = null, pending = null, className = '' }) {
    const { t } = useTranslation();
    const isPending = pending ?? record?._pending === true;
    if (!isPending) return null;
    return (
        <span
            data-testid="pending-sync-chip"
            className={`inline-flex shrink-0 items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-bold text-amber-800 dark:bg-amber-950 dark:text-amber-300 ${className}`}
        >
            <CloudUpload size={11} aria-hidden="true" />
            {t('offline.pending_chip', { defaultValue: 'بانتظار المزامنة' })}
        </span>
    );
}
