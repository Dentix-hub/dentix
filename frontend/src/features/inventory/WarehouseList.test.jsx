import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import WarehouseList from './WarehouseList';
import { getWarehouses } from '@/api/inventory';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key) => key,
    }),
}));

vi.mock('@/api/inventory', () => ({
    getWarehouses: vi.fn(),
    deleteWarehouse: vi.fn(),
}));

vi.mock('./components/AddWarehouseModal', () => ({
    default: () => null,
}));

vi.mock('./components/WarehouseDetailsModal', () => ({
    default: () => null,
}));

function renderWithQueryClient(ui) {
    const queryClient = new QueryClient({
        defaultOptions: {
            queries: { retry: false },
        },
    });
    return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

describe('WarehouseList (PR-12)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('renders localized error state and retries loading warehouses', async () => {
        getWarehouses.mockRejectedValueOnce(new Error('Network error'));

        renderWithQueryClient(<WarehouseList />);

        expect(await screen.findByText('inventory.warehouses.load_error')).toBeInTheDocument();
        const retryBtn = screen.getByRole('button', { name: 'common.retry' });

        getWarehouses.mockResolvedValueOnce({ data: [] });
        fireEvent.click(retryBtn);

        await waitFor(() => {
            expect(screen.getByText('inventory.warehouses.empty_desc')).toBeInTheDocument();
        });
    });

    it('renders empty state when no warehouses exist', async () => {
        getWarehouses.mockResolvedValueOnce({ data: [] });

        renderWithQueryClient(<WarehouseList />);

        expect(await screen.findByText('inventory.warehouses.empty_desc')).toBeInTheDocument();
    });
});
