import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import StockList from './StockList';
import { getStockSummary, getActiveSessions } from '@/api/inventory';

const mockPermissions = vi.hoisted(() => ({
    canEditModule: vi.fn(),
    hasPermission: vi.fn(() => false),
}));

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
        mockPermissions.hasPermission.mockReturnValue(false);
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

    it('shows open/close package buttons for read-only users with inventory:session:use while hiding manage actions', async () => {
        mockPermissions.canEditModule.mockReturnValue(false);
        mockPermissions.hasPermission.mockImplementation((perm) => perm === 'inventory:session:use');
        getStockSummary.mockResolvedValue({
            data: [{
                material_id: 22,
                material_name: 'Composite A2',
                material_type: 'DIVISIBLE',
                total_quantity: 4,
                unit: 'g',
                alert_status: 'OK',
                standard_price: 100,
                packaging_ratio: 4,
            }],
        });

        renderWithQueryClient(<StockList onAddMaterial={vi.fn()} onReceiveStock={vi.fn()} />);

        expect((await screen.findAllByRole('button', { name: 'inventory.actions.open_package' })).length).toBeGreaterThan(0);
        expect(screen.queryByRole('button', { name: 'inventory.actions.new_material' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'inventory.actions.receive_stock' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'inventory.actions.edit' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'inventory.actions.delete' })).not.toBeInTheDocument();
    });

    it('renders em-dash instead of 0.00 when standard_price is redacted (null)', async () => {
        mockPermissions.canEditModule.mockReturnValue(false);
        getStockSummary.mockResolvedValue({
            data: [{
                material_id: 33,
                material_name: 'Redacted Material',
                material_type: 'NON_DIVISIBLE',
                total_quantity: 5,
                unit: 'box',
                alert_status: 'OK',
                standard_price: null,
                packaging_ratio: 1,
            }],
        });

        renderWithQueryClient(<StockList onAddMaterial={vi.fn()} onReceiveStock={vi.fn()} />);

        expect((await screen.findAllByText('Redacted Material')).length).toBeGreaterThan(0);
        expect(screen.queryByText('0.00')).not.toBeInTheDocument();
        expect(screen.getAllByText('—').length).toBeGreaterThan(0);
    });
});
