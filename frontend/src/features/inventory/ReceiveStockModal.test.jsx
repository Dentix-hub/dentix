import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import ReceiveStockModal from './ReceiveStockModal';

const inventoryApi = vi.hoisted(() => ({
    getMaterials: vi.fn(),
    getWarehouses: vi.fn(),
    receiveStock: vi.fn(),
}));
const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock('@/api/inventory', () => inventoryApi);
vi.mock('@/shared/ui', () => ({
    Modal: ({ isOpen, children }) => (isOpen ? <div>{children}</div> : null),
    Button: ({ children, isLoading: _isLoading, icon: _icon, variant: _variant, ...props }) => <button {...props}>{children}</button>,
    toast,
    DateTimePicker: ({ value, onChange, placeholder }) => (
        <input aria-label="expiry" value={value} onChange={onChange} placeholder={placeholder} />
    ),
}));
vi.mock('react-i18next', () => ({
    useTranslation: () => ({ t: (key) => key, i18n: { language: 'en' } }),
}));
vi.mock('./components/AddWarehouseModal', () => ({ default: () => null }));

function renderModal() {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    return render(
        <QueryClientProvider client={queryClient}>
            <ReceiveStockModal isOpen onClose={vi.fn()} />
        </QueryClientProvider>
    );
}

describe('ReceiveStockModal', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        inventoryApi.getMaterials.mockResolvedValue({
            data: [
                { id: 1, name: 'Composite', base_unit: 'box', packaging_ratio: 1, standard_price: 100 },
                { id: 2, name: 'Gloves', base_unit: 'box', packaging_ratio: 1, standard_price: 0 },
            ],
        });
        inventoryApi.getWarehouses.mockResolvedValue({ data: [{ id: 7, name: 'Main', type: 'MAIN' }] });
        inventoryApi.receiveStock.mockResolvedValue({ data: {} });
    });

    it('shows a live packages × price = total preview', async () => {
        const { container } = renderModal();
        await screen.findByText(/Composite/);

        const [materialSelect] = container.querySelectorAll('select');
        fireEvent.change(materialSelect, { target: { value: '1' } });

        const preview = screen.getByTestId('receive-total-preview');
        expect(preview).toHaveTextContent('1 × 100.00 = 100.00');

        const [quantityInput] = container.querySelectorAll('input[type="number"]');
        fireEvent.change(quantityInput, { target: { value: '3' } });

        await waitFor(() => expect(preview).toHaveTextContent('3 × 100.00 = 300.00'));
    });

    it('keeps an entered package price when the next material has no standard price', async () => {
        const { container } = renderModal();
        await screen.findByText(/Composite/);

        const [materialSelect] = container.querySelectorAll('select');
        const numberInputs = container.querySelectorAll('input[type="number"]');
        const priceInput = numberInputs[1];

        fireEvent.change(materialSelect, { target: { value: '1' } });
        expect(priceInput).toHaveValue(100);

        fireEvent.change(priceInput, { target: { value: '75' } });
        fireEvent.change(materialSelect, { target: { value: '2' } });

        expect(priceInput).toHaveValue(75);
    });

    it('rejects fractional package counts inline', async () => {
        const { container } = renderModal();
        await screen.findByText(/Composite/);

        const [quantityInput] = container.querySelectorAll('input[type="number"]');
        fireEvent.change(quantityInput, { target: { value: '1.5' } });

        expect(await screen.findByRole('alert')).toHaveTextContent('inventory.receive.quantity_integer_error');
    });
});
