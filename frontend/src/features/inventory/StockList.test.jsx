import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import StockList from './StockList';
import { getStockSummary, getActiveSessions } from '@/api/inventory';

const mockPermissions = vi.hoisted(() => ({ canEditModule: vi.fn() }));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key) => key,
        i18n: { language: 'en' },
    }),
}));

vi.mock('@/auth/usePermissions', () => ({
    usePermissions: () => mockPermissions,
}));

vi.mock('@/api/inventory', () => ({
    getStockSummary: vi.fn(),
    getActiveSessions: vi.fn(),
    deleteMaterial: vi.fn(),
}));

vi.mock('./components/SmartLearningModal', () => ({ default: () => null }));
vi.mock('./components/TrackSessionModal', () => ({ default: () => null }));
vi.mock('./components/MaterialDetailsModal', () => ({ default: () => null }));

function renderWithQueryClient(ui) {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false } },
    });
    return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

describe('StockList permissions', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        getStockSummary.mockResolvedValue({ data: [] });
        getActiveSessions.mockResolvedValue({ data: [] });
    });

    it('hides inventory write actions when the module is read-only', async () => {
        mockPermissions.canEditModule.mockReturnValue(false);

        renderWithQueryClient(<StockList onAddMaterial={vi.fn()} onReceiveStock={vi.fn()} />);

        expect(await screen.findAllByText('inventory.table.empty')).not.toHaveLength(0);
        expect(screen.queryByRole('button', { name: 'inventory.actions.new_material' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'inventory.actions.receive_stock' })).not.toBeInTheDocument();
    });

    it('shows inventory write actions when the module is writable', async () => {
        mockPermissions.canEditModule.mockReturnValue(true);

        renderWithQueryClient(<StockList onAddMaterial={vi.fn()} onReceiveStock={vi.fn()} />);

        expect(await screen.findByRole('button', { name: 'inventory.actions.new_material' })).toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'inventory.actions.receive_stock' })).toBeInTheDocument();
    });

    it('shows Out of Stock for critical stock, labels reusable materials, and disables delete when stock remains', async () => {
        mockPermissions.canEditModule.mockReturnValue(true);
        getStockSummary.mockResolvedValue({
            data: [{
                material_id: 11,
                material_name: 'Reusable Probe',
                material_type: 'REUSABLE',
                total_quantity: 5,
                unit: 'box',
                alert_status: 'CRITICAL',
                standard_price: 10,
                packaging_ratio: 1,
                category_name_en: 'Instruments',
            }],
        });

        renderWithQueryClient(<StockList onAddMaterial={vi.fn()} onReceiveStock={vi.fn()} />);

        expect((await screen.findAllByText('inventory.status.out_of_stock')).length).toBeGreaterThan(0);
        expect(screen.getAllByText('inventory.types.reusable').length).toBeGreaterThan(0);

        const deleteButtons = screen.getAllByRole('button', { name: 'inventory.messages.delete_requires_empty' });
        expect(deleteButtons.length).toBeGreaterThan(0);
        deleteButtons.forEach((button) => expect(button).toBeDisabled());
    });
});
