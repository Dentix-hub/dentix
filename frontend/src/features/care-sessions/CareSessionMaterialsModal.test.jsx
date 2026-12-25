import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import CareSessionMaterialsModal from './CareSessionMaterialsModal';
import { getMaterials } from '@/api/inventory';
import {
    getCareSessionMaterialSuggestions,
    getCareSessionMaterialCost,
    recordCareSessionMaterials,
} from '@/api/patients';

vi.mock('@/api/inventory', () => ({
    getMaterials: vi.fn(),
}));

vi.mock('@/api/patients', () => ({
    getCareSessionMaterialSuggestions: vi.fn(),
    getCareSessionMaterialCost: vi.fn(),
    recordCareSessionMaterials: vi.fn(),
}));

const t = (_key, fallback) => fallback || _key;

function renderModal() {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return render(
        <QueryClientProvider client={qc}>
            <CareSessionMaterialsModal patientId={1} sessionId={10} workItemId={20} onClose={vi.fn()} t={t} />
        </QueryClientProvider>
    );
}

describe('CareSessionMaterialsModal PR2', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        getMaterials.mockResolvedValue({
            data: [
                { id: 5, name: 'Composite A2', base_unit: 'g', type: 'DIVISIBLE' },
                { id: 6, name: 'Carpule', base_unit: 'pcs', type: 'NON_DIVISIBLE' },
            ],
        });
        getCareSessionMaterialSuggestions.mockResolvedValue({
            data: {
                suggestions: [
                    { material: { id: 5, name: 'Composite A2' } },
                ],
            },
        });
        getCareSessionMaterialCost.mockResolvedValue({ data: { sessions: [] } });
        recordCareSessionMaterials.mockResolvedValue({ data: [] });
    });

    it('displays item.material?.name in suggestions and submits weight_score for DIVISIBLE materials', async () => {
        renderModal();

        expect(await screen.findByText(/Suggestions\s*:\s*Composite A2/)).toBeInTheDocument();

        const select = screen.getByLabelText('Material');
        fireEvent.change(select, { target: { value: '5' } });

        const weightInput = await screen.findByLabelText('Relative weight');
        fireEvent.change(weightInput, { target: { value: '1.5' } });

        fireEvent.click(screen.getByRole('button', { name: 'Record usage' }));

        await waitFor(() => {
            expect(recordCareSessionMaterials).toHaveBeenCalledWith(1, 10, {
                work_item_id: 20,
                items: [{ material_id: 5, quantity: 1.5, weight_score: 1.5 }],
            });
        });
    });
});
