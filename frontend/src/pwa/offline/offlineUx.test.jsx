// Phase D — pending-sync chip and offline-blocked notice.
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

// NOTE: the mock deliberately provides NO `i18n` — several existing
// screen tests mock react-i18next with only `t`.
vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key) => `translated:${key}`,
    }),
}));

import PendingChip from './PendingChip';
import OfflineBlockedNotice from './OfflineBlockedNotice';

describe('PendingChip', () => {
    it('renders the pending chip for a record tagged _pending', () => {
        render(<PendingChip record={{ id: 1, name: 'Ahmed', _pending: true }} />);
        expect(screen.getByTestId('pending-sync-chip')).toBeInTheDocument();
        expect(screen.getByText('translated:offline.pending_chip')).toBeInTheDocument();
    });

    it('renders nothing for a live record', () => {
        const { container } = render(<PendingChip record={{ id: 1, name: 'Ahmed' }} />);
        expect(container).toBeEmptyDOMElement();
    });

    it('renders nothing without a record', () => {
        const { container } = render(<PendingChip />);
        expect(container).toBeEmptyDOMElement();
    });

    it('the explicit pending prop wins over the record flag', () => {
        const { container, rerender } = render(
            <PendingChip record={{ _pending: true }} pending={false} />,
        );
        expect(container).toBeEmptyDOMElement();
        rerender(<PendingChip record={{ _pending: false }} pending />);
        expect(screen.getByTestId('pending-sync-chip')).toBeInTheDocument();
    });
});

describe('OfflineBlockedNotice', () => {
    it('renders the shared title and the specific message', () => {
        render(<OfflineBlockedNotice message="Printing needs a connection." />);
        expect(screen.getByTestId('offline-blocked-notice')).toBeInTheDocument();
        expect(screen.getByText('translated:offline.needs_internet')).toBeInTheDocument();
        expect(screen.getByText('Printing needs a connection.')).toBeInTheDocument();
    });

    it('renders a custom title when one is given', () => {
        render(<OfflineBlockedNotice title="AI is offline" message="Try again later." />);
        expect(screen.getByText('AI is offline')).toBeInTheDocument();
        expect(screen.queryByText('translated:offline.needs_internet')).not.toBeInTheDocument();
    });
});
