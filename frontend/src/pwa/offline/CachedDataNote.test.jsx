import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

// NOTE: the mock deliberately provides NO `i18n` — several existing
// screen tests (e.g. LabOrdersTab.test.jsx) mock react-i18next with
// only `t`, and CachedDataNote must not crash on `i18n.language`.
vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, options) => `translated:${key}${options?.time || ''}`,
    }),
}));

import CachedDataNote from './CachedDataNote';
import { getCachedMeta } from './cachedMeta';

describe('getCachedMeta', () => {
    it('reads the offline flags off arrays and objects, and false otherwise', () => {
        const arr = [{ id: 1 }];
        Object.defineProperty(arr, '_offlineCached', { value: true, enumerable: false });
        Object.defineProperty(arr, '_cachedAt', { value: 123, enumerable: false });
        expect(getCachedMeta(arr)).toEqual({ fromCache: true, cachedAt: 123 });
        expect(getCachedMeta({ _offlineCached: true, _cachedAt: 456 })).toEqual({ fromCache: true, cachedAt: 456 });
        expect(getCachedMeta([{ id: 1 }])).toEqual({ fromCache: false, cachedAt: null });
        expect(getCachedMeta(null)).toEqual({ fromCache: false, cachedAt: null });
        expect(getCachedMeta('x')).toEqual({ fromCache: false, cachedAt: null });
    });
});

describe('CachedDataNote', () => {
    it('renders nothing for live data', () => {
        const { container } = render(<CachedDataNote data={[{ id: 1 }]} />);
        expect(container).toBeEmptyDOMElement();
    });

    it('renders the stale note for cached data, with the cache time', () => {
        const arr = [{ id: 1 }];
        const cachedAt = new Date('2026-12-02T10:30:00').getTime();
        Object.defineProperty(arr, '_offlineCached', { value: true, enumerable: false });
        Object.defineProperty(arr, '_cachedAt', { value: cachedAt, enumerable: false });
        render(<CachedDataNote data={arr} />);
        expect(screen.getByText(/translated:offline\.cached_list_note/)).toBeInTheDocument();
    });

    it('renders from explicit props when the hook already extracted the flags', () => {
        render(<CachedDataNote fromCache cachedAt={null} />);
        expect(screen.getByText(/translated:offline\.cached_list_note/)).toBeInTheDocument();
    });

    it('does not crash when the i18n mock provides no i18n object (falls back to Arabic formatting)', () => {
        const arr = [{ id: 1 }];
        Object.defineProperty(arr, '_offlineCached', { value: true, enumerable: false });
        Object.defineProperty(arr, '_cachedAt', { value: Date.now(), enumerable: false });
        render(<CachedDataNote data={arr} />);
        expect(screen.getByText(/translated:offline\.cached_list_note/)).toBeInTheDocument();
    });

    it('renders nothing when explicitly not from cache', () => {
        const { container } = render(<CachedDataNote fromCache={false} cachedAt={null} />);
        expect(container).toBeEmptyDOMElement();
    });
});
