import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import SharePlanModal from './SharePlanModal';

const mockGetPlanShareLinks = vi.fn();
const mockCreatePlanShareLink = vi.fn();
const mockRevokePlanShareLink = vi.fn();

vi.mock('@/api/planShare', () => ({
    getPlanShareLinks: (...args) => mockGetPlanShareLinks(...args),
    createPlanShareLink: (...args) => mockCreatePlanShareLink(...args),
    revokePlanShareLink: (...args) => mockRevokePlanShareLink(...args),
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
    }),
}));

const renderWithClient = (ui) => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
};

describe('SharePlanModal immediate cache updates', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('immediately prepends created link and marks revoked link before background refetch resolves', async () => {
        mockGetPlanShareLinks
            .mockResolvedValueOnce({ data: { enabled: true, links: [] } })
            // Keep background refetches pending to verify synchronous cache patches.
            .mockImplementation(() => new Promise(() => {}));

        mockCreatePlanShareLink.mockResolvedValueOnce({
            data: {
                id: 91,
                plan_id: 7,
                share_token: 'tok-91',
                share_path: '/share/plan/tok-91',
                expires_at: '2026-12-28T00:00:00+00:00',
                require_phone_last4: false,
            },
        });
        mockRevokePlanShareLink.mockResolvedValueOnce({
            data: {
                id: 91,
                revoked_at: '2026-12-21T10:00:00+00:00',
            },
        });

        renderWithClient(
            <SharePlanModal
                isOpen
                onClose={vi.fn()}
                plan={{ id: 7, title: 'QA Plan' }}
            />
        );

        fireEvent.click(screen.getByRole('button', { name: 'إنشاء رابط مشاركة' }));

        expect(await screen.findByText(/#91/)).toBeInTheDocument();
        const revokeBtn = screen.getByRole('button', { name: 'إلغاء' });
        expect(revokeBtn).toBeInTheDocument();

        fireEvent.click(revokeBtn);

        await waitFor(() => {
            expect(mockRevokePlanShareLink).toHaveBeenCalledWith(91, expect.anything());
        });
        expect(await screen.findByText('ملغي')).toBeInTheDocument();
    });
});
