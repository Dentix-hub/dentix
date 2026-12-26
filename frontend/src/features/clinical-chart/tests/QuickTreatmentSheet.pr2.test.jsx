import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { buildTreatmentPayload } from '@/features/patients/utils/buildTreatmentPayload';
import QuickTreatmentInventorySection from '../components/QuickTreatmentInventorySection';

vi.mock('@/features/inventory/MaterialConsumptionPanel', () => ({
    default: ({ disableAutoSync }) => (
        <div data-testid="mock-mcp" data-disable-auto-sync={String(Boolean(disableAutoSync))} />
    ),
}));

const t = (_key, fallback, vars) => {
    let text = fallback || _key;
    if (vars && typeof text === 'string') {
        Object.entries(vars).forEach(([k, v]) => {
            text = text.replace(new RegExp(`\\{\\{${k}\\}\\}`, 'g'), String(v));
        });
    }
    return text;
};

describe('PR2 QuickTreatment payload & inventory section', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('omits consumedMaterials when includeConsumedMaterials is false (edit without material changes)', () => {
        const payload = buildTreatmentPayload(
            {
                id: 50,
                patient_id: 1,
                procedure: 'Filling',
                tooth_number: 'UR6',
                cost: 400,
                notes: 'updated note',
            },
            {
                consumedMaterials: [{ material_id: 9, quantity: 1 }],
                isEditing: true,
                includeConsumedMaterials: false,
            }
        );

        expect(Object.prototype.hasOwnProperty.call(payload, 'consumedMaterials')).toBe(false);
        expect(payload.notes).toBe('updated note');
    });

    it('renders relative weight label for DIVISIBLE materials and per-tooth notice for separate multi-tooth', () => {
        render(
            <QuickTreatmentInventorySection
                consumedMaterials={[
                    { material_id: 1, name: 'Composite', quantity: 1.5, unit: 'g', material_type: 'DIVISIBLE' },
                ]}
                setConsumedMaterials={vi.fn()}
                availableMaterials={[]}
                queryClient={{}}
                treatment={{ id: 50, procedure: 'Filling' }}
                safeProcedures={[{ id: 1, name: 'Filling' }]}
                onOpenManualMaterial={vi.fn()}
                disableAutoSync
                isMultiToothSeparate
                multiToothCount={2}
                t={t}
            />
        );

        expect(screen.getByText('1.5 وزن')).toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-bom-summary')).toHaveTextContent('لكل سن (×2 أسنان)');
        expect(screen.getByTestId('quick-treatment-multi-tooth-notice')).toHaveTextContent('لكل سن منفصل');
        expect(screen.getByTestId('mock-mcp')).toHaveAttribute('data-disable-auto-sync', 'true');
        fireEvent.click(screen.getByRole('button', { name: /حذف Composite/ }));
    });
});
