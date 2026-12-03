// Shared "data may be old" note for screens served from the on-device
// mirror / read cache (UPDATE 4 stale-label pattern, extended beyond
// Patients to every mirrored screen).
//
// The offline flags travel on the served data itself: arrays carry
// `_offlineCached` / `_cachedAt` non-enumerably (see readCache.js
// toCachedResponse), objects carry them enumerably. This component
// reads them off `data`, or accepts explicit `fromCache` / `cachedAt`
// props when the hook already extracted them (usePayments/useExpenses).
// It renders nothing when the data is live.
import { useMemo } from 'react';
import { useTranslation } from 'react-i18next';
import { getCachedMeta } from './cachedMeta';

export default function CachedDataNote({ data = null, fromCache: fromCacheProp, cachedAt: cachedAtProp }) {
    const { t, i18n } = useTranslation();
    const meta = data ? getCachedMeta(data) : { fromCache: false, cachedAt: null };
    const fromCache = fromCacheProp ?? meta.fromCache;
    const cachedAt = cachedAtProp ?? meta.cachedAt;
    // i18n may be absent in tests that mock react-i18next with only `t`
    // — never crash the screen over the locale of a stale-data note.
    const language = i18n?.language || 'ar';
    const cachedAtLabel = useMemo(() => {
        if (!cachedAt) return '';
        try {
            return new Date(cachedAt).toLocaleString(
                language.startsWith('ar') ? 'ar-EG' : 'en-GB',
                { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' },
            );
        } catch {
            return '';
        }
    }, [cachedAt, language]);
    if (!fromCache) return null;
    return (
        <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800 dark:bg-amber-950 dark:text-amber-200">
            {t('offline.cached_list_note', { time: cachedAtLabel ? ` — ${cachedAtLabel}` : '' })}
        </p>
    );
}
