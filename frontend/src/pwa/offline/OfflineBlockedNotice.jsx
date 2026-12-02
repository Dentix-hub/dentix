// Honest "needs internet" notice — Phase D.
//
// For things that genuinely cannot work offline — auth, file uploads,
// AI calls, invoice/receipt printing — a dead error or an endless
// spinner tells the user nothing. Render this instead: what the action
// needs and why it cannot run now. The caller passes the specific
// message (e.g. `offline.print_needs_internet`); the title is shared.
import { useTranslation } from 'react-i18next';
import { CloudOff } from 'lucide-react';

export default function OfflineBlockedNotice({ message, title = null }) {
    const { t } = useTranslation();
    return (
        <div
            role="status"
            data-testid="offline-blocked-notice"
            className="rounded-xl bg-amber-50 px-4 py-3 text-start ring-1 ring-amber-200 dark:bg-amber-950 dark:ring-amber-800"
        >
            <p className="flex items-center gap-2 text-sm font-bold text-amber-800 dark:text-amber-200">
                <CloudOff size={16} aria-hidden="true" />
                {title ?? t('offline.needs_internet', { defaultValue: 'يحتاج إلى اتصال بالإنترنت' })}
            </p>
            {message && (
                <p className="mt-1 text-sm text-amber-700 dark:text-amber-300">{message}</p>
            )}
        </div>
    );
}
