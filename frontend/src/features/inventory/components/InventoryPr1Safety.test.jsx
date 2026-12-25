import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import MaterialDetailsModal from './MaterialDetailsModal';
import { SmartMaterialRow } from './SmartMaterialRow';
import SmartLearningModal from './SmartLearningModal';
import { api } from '@/api';
import { getMaterialStock, getProcedureWeights, setProcedureWeight, deleteProcedureWeight } from '@/api/inventory';

const mockPermissions = vi.hoisted(() => ({ canEditModule: vi.fn() }));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
        i18n: { language: 'ar', resolvedLanguage: 'ar' },
    }),
}));

vi.mock('@/auth/usePermissions', () => ({
    usePermissions: () => mockPermissions,
}));

vi.mock('@/store/tenant.store', () => ({
    useTenantStore: (selector) => selector({ tenant: { timezone: 'Africa/Cairo' } }),
}));

vi.mock('@/shared/context/ProceduresContext', () => ({
    useProcedures: () => ({ procedures: [] }),
}));

vi.mock('@/api', () => ({
    api: { post: vi.fn() },
}));

vi.mock('@/api/inventory', () => ({
    getMaterialStock: vi.fn(),
    updateMaterial: vi.fn(),
    getProcedureWeights: vi.fn(),
    setProcedureWeight: vi.fn(),
    deleteProcedureWeight: vi.fn(),
}));

function renderWithQuery(ui) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

describe('PR1 inventory component safety', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        getMaterialStock.mockResolvedValue({ data: [] });
        getProcedureWeights.mockResolvedValue({
            data: [{ id: 77, procedure_id: 1, procedure: { name: 'Filling' }, weight: 1.5, current_average_usage: 0 }],
        });
        deleteProcedureWeight.mockResolvedValue({});
        api.post.mockResolvedValue({ data: {} });
    });

    it('hides edit button for read-only users and locks attributes when material has history', async () => {
        const material = {
            id: 5,
            name: 'Composite',
            type: 'DIVISIBLE',
            base_unit: 'g',
            packaging_ratio: 4,
            standard_price: 200,
            has_history: true,
        };

        mockPermissions.canEditModule.mockReturnValue(false);
        const { unmount } = renderWithQuery(
            <MaterialDetailsModal isOpen onClose={vi.fn()} material={material} />
        );
        expect(screen.queryByRole('button', { name: 'inventory.material_details.settings.edit' })).not.toBeInTheDocument();
        unmount();

        mockPermissions.canEditModule.mockReturnValue(true);
        renderWithQuery(<MaterialDetailsModal isOpen onClose={vi.fn()} material={material} />);
        fireEvent.click(screen.getByRole('button', { name: 'inventory.material_details.settings.edit' }));

        expect(await screen.findByRole('note')).toBeInTheDocument();
        expect(screen.getByDisplayValue('4')).toBeDisabled();
        expect(screen.getByDisplayValue('g')).toBeDisabled();
    });

    it('sends disposal_reason and updated message when disposing a reusable tool', async () => {
        const onRefresh = vi.fn();
        renderWithQuery(
            <SmartMaterialRow
                material={{ material_id: 10, name: 'Endo File', unit: 'pcs', quantity: 1 }}
                stockInfo={{ has_active_session: true, material_type: 'REUSABLE', current_uses: 2, session_id: 88 }}
                onChange={vi.fn()}
                onRemove={vi.fn()}
                onRefresh={onRefresh}
            />
        );

        fireEvent.click(screen.getByRole('button', { name: /إتلاف الأداة الآن/ }));
        expect(await screen.findByText(/سيتم إغلاق الجلسة وخصم الأداة من المخزون/)).toBeInTheDocument();
        expect(screen.queryByText(/التكلفة النهائية/)).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'إتلاف الأداة' }));
        await waitFor(() => {
            expect(api.post).toHaveBeenCalledWith('/api/v1/inventory/sessions/88/close', {
                disposal_reason: 'Manual Disposal during treatment',
            });
        });
    });

    it('deletes a procedure weight via DELETE endpoint instead of POST weight=0', async () => {
        renderWithQuery(
            <SmartLearningModal isOpen onClose={vi.fn()} material={{ id: 5, name: 'Composite', unit: 'g' }} />
        );

        const deleteBtn = await screen.findByRole('button', { name: 'inventory.smart_learning.actions.delete' });
        fireEvent.click(deleteBtn);

        const confirmButtons = await screen.findAllByRole('button', { name: 'inventory.smart_learning.actions.delete' });
        fireEvent.click(confirmButtons[confirmButtons.length - 1]);

        await waitFor(() => {
            expect(deleteProcedureWeight).toHaveBeenCalledWith(77);
        });
        expect(setProcedureWeight).not.toHaveBeenCalled();
    });

    it('displays em-dash instead of 0 EGP and reference package price label when standard_price is null', async () => {
        mockPermissions.canEditModule.mockReturnValue(false);
        renderWithQuery(
            <MaterialDetailsModal
                isOpen
                onClose={vi.fn()}
                material={{
                    id: 9,
                    name: 'Bond',
                    type: 'DIVISIBLE',
                    base_unit: 'ml',
                    packaging_ratio: 5,
                    standard_price: null,
                    has_history: false,
                }}
            />
        );

        expect(await screen.findByText('سعر العبوة المرجعي')).toBeInTheDocument();
        expect(screen.getByText('—')).toBeInTheDocument();
        expect(screen.queryByText(/0 EGP/)).not.toBeInTheDocument();
    });
});
