import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import EditPatientModal from '@/features/patients/modals/EditPatientModal';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
    }),
}));

vi.mock('@/api', () => ({
    getDoctors: vi.fn().mockResolvedValue({ data: [] }),
    getPriceLists: vi.fn().mockResolvedValue({ data: [] }),
}));

vi.mock('@/shared/ui/PriceListSelector', () => ({
    default: ({ value, onChange }) => (
        <select
            data-testid="price-list-selector"
            value={value === null || value === undefined ? '' : String(value)}
            onChange={(e) => {
                const v = e.target.value;
                onChange(v ? Number.parseInt(v, 10) : null);
            }}
        >
            <option value="">Default</option>
            <option value="10">VIP Plan</option>
        </select>
    ),
}));

describe('EditPatientModal', () => {
    let queryClient;

    beforeEach(() => {
        vi.clearAllMocks();
        queryClient = new QueryClient({
            defaultOptions: { queries: { retry: false } },
        });
    });

    const renderModal = (props) => {
        return render(
            <QueryClientProvider client={queryClient}>
                <EditPatientModal {...props} />
            </QueryClientProvider>
        );
    };

    it('sanitizes cleared default_price_list_id and age to null on dirty submit', async () => {
        const onSave = vi.fn();
        const initialData = {
            id: 329,
            version: 1,
            name: 'John Doe',
            age: 35,
            phone: '01012345678',
            address: 'Cairo',
            default_price_list_id: 10,
            assigned_doctor_id: null,
        };

        renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            initialData,
        });

        fireEvent.change(screen.getByDisplayValue('35'), { target: { value: '' } });
        fireEvent.change(screen.getByTestId('price-list-selector'), { target: { value: '' } });
        const saveButton = screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' });
        fireEvent.click(saveButton);

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });

        const payload = onSave.mock.calls[0][0];
        expect(payload).toEqual({
            age: null,
            default_price_list_id: null,
            version: 1,
        });
    });

    it('parses numeric values correctly when entered', async () => {
        const onSave = vi.fn();
        const initialData = {
            id: 329,
            version: 2,
            name: 'Jane Doe',
            age: null,
            phone: '01099999999',
            address: 'Alexandria',
            default_price_list_id: null,
            assigned_doctor_id: null,
        };

        renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            initialData,
        });

        const ageInput = screen.getByRole('spinbutton');
        fireEvent.change(ageInput, { target: { value: '25' } });
        fireEvent.change(screen.getByTestId('price-list-selector'), { target: { value: '10' } });
        const saveButton = screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' });
        fireEvent.click(saveButton);

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });

        const payload = onSave.mock.calls[0][0];
        expect(payload).toEqual({
            age: 25,
            default_price_list_id: 10,
            version: 2,
        });
    });

    it('shows an inline validation error and does not submit when the name is blank', () => {
        const onSave = vi.fn();

        renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            initialData: { id: 329, name: '   ', age: null },
        });

        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));

        expect(screen.getByRole('alert')).toHaveTextContent('Patient name is required');
        expect(onSave).not.toHaveBeenCalled();
    });

    it('surfaces save failures inline through formatApiError instead of swallowing them', async () => {
        const onSave = vi.fn().mockRejectedValue(new Error('Server exploded'));

        renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            initialData: { id: 329, version: 1, name: 'John Doe', phone: '01011112222', age: null },
        });

        fireEvent.change(screen.getByDisplayValue('01011112222'), { target: { value: '01099998888' } });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));

        await waitFor(() => {
            expect(screen.getByRole('alert')).toHaveTextContent('Server exploded');
        });
        expect(onSave).toHaveBeenCalledTimes(1);
    });
});
