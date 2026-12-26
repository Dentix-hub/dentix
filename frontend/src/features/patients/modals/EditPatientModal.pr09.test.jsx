import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import EditPatientModal from '@/features/patients/modals/EditPatientModal';

let mockRole = 'doctor';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
    }),
}));

vi.mock('@/store/auth.store', () => ({
    useAuthStore: (selector) => selector({ user: { role: mockRole } }),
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
        </select>
    ),
}));

describe('EditPatientModal PR-09 (T-027)', () => {
    let queryClient;

    beforeEach(() => {
        vi.clearAllMocks();
        mockRole = 'doctor';
        queryClient = new QueryClient({
            defaultOptions: { queries: { retry: false } },
        });
    });

    const renderModal = (props) =>
        render(
            <QueryClientProvider client={queryClient}>
                <EditPatientModal {...props} />
            </QueryClientProvider>,
        );

    it('sends version and preserves unsaved edits when server returns 409 conflict', async () => {
        const conflictErr = new Error('Patient record was modified by another user.');
        conflictErr.response = {
            status: 409,
            data: {
                detail: {
                    code: 'patient_version_conflict',
                    message: 'Patient record was modified by another user.',
                },
            },
        };
        const onSave = vi.fn().mockRejectedValue(conflictErr);

        const { rerender } = renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            initialData: {
                id: 10,
                version: 2,
                name: 'Ali',
                phone: '01011111111',
                medical_history: 'Penicillin allergy',
            },
        });

        const phoneInput = screen.getByDisplayValue('01011111111');
        fireEvent.change(phoneInput, { target: { value: '01099999999' } });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });
        expect(onSave.mock.calls[0][0].version).toBe(2);
        expect(onSave.mock.calls[0][0].phone).toBe('01099999999');

        await waitFor(() => {
            expect(screen.getByRole('alert')).toBeInTheDocument();
        });

        // Rerendering with updated initialData prop must NOT wipe unsaved user edits while modal stays open.
        rerender(
            <QueryClientProvider client={queryClient}>
                <EditPatientModal
                    isOpen={true}
                    onClose={vi.fn()}
                    onSave={onSave}
                    initialData={{
                        id: 10,
                        version: 3,
                        name: 'Ali',
                        phone: '01011111111',
                        medical_history: 'Updated allergy',
                    }}
                />
            </QueryClientProvider>,
        );
        expect(screen.getByDisplayValue('01099999999')).toBeInTheDocument();
    });

    it('hides medical_history and omits it from payload for receptionist role', async () => {
        mockRole = 'receptionist';
        const onSave = vi.fn().mockResolvedValue({});

        renderModal({
            isOpen: true,
            onClose: vi.fn(),
            onSave,
            initialData: {
                id: 10,
                version: 2,
                name: 'Ali',
                phone: '01011111111',
                medical_history: 'Penicillin allergy',
            },
        });

        expect(screen.queryByLabelText('patients.form.medical_history')).not.toBeInTheDocument();

        fireEvent.change(screen.getByDisplayValue('01011111111'), {
            target: { value: '01088888888' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'patient_details.edit_modal.save_changes' }));

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });
        const payload = onSave.mock.calls[0][0];
        expect(payload.version).toBe(2);
        expect(payload.phone).toBe('01088888888');
        expect('medical_history' in payload).toBe(false);
    });
});
