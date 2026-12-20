import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import SharedTreatmentPlan from './SharedTreatmentPlan';

const mockGetPublicSharedPlan = vi.fn();
const mockApprovePublicSharedPlan = vi.fn();

vi.mock('@/api/planShare', () => ({
    getPublicSharedPlan: (...args) => mockGetPublicSharedPlan(...args),
    approvePublicSharedPlan: (...args) => mockApprovePublicSharedPlan(...args),
}));

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
    }),
}));

const renderPage = () =>
    render(
        <MemoryRouter initialEntries={['/share/plan/tok-123']}>
            <Routes>
                <Route path="/share/plan/:token" element={<SharedTreatmentPlan />} />
            </Routes>
        </MemoryRouter>
    );

describe('SharedTreatmentPlan', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('renders SVG chart, procedure names, installments, consent disclaimer, and approves', async () => {
        const baseData = {
            gate_required: false,
            patient_first_name: 'Ahmed',
            clinic: { name: 'Dentix Clinic', doctor_name: 'Dr. Eslam' },
            plan: {
                title: 'Plan A',
                currency: 'EGP',
                estimated_total: '1200.00',
                phases: [
                    {
                        name: 'Phase 1',
                        items: [{ procedure_name: 'Root Canal', tooth_keys: ['16'], estimated_price: '1200.00' }],
                    },
                ],
                installment_schedule: {
                    items: [{ sequence_no: 1, due_date: '2027-01-15', amount: '600.00' }],
                },
            },
            teeth_chart: [{ tooth_key: '16', procedure_name: 'Root Canal' }],
            is_approved_current: false,
            plan_changed_since_approval: true,
        };
        mockGetPublicSharedPlan.mockResolvedValue({ data: baseData });
        mockApprovePublicSharedPlan.mockResolvedValue({
            data: { ...baseData, is_approved_current: true, plan_changed_since_approval: false },
        });

        renderPage();

        expect(await screen.findByTestId('shared-treatment-plan')).toBeInTheDocument();
        expect(screen.getByTestId('minimal-tooth-chart-svg')).toBeInTheDocument();
        expect(screen.getByTestId('share-tooth-16')).toHaveAttribute('data-active', 'true');
        expect(screen.getByTestId('plan-share-installments')).toBeInTheDocument();
        expect(screen.getByTestId('plan-share-changed-banner')).toBeInTheDocument();
        expect(screen.getByTestId('plan-share-consent-disclaimer')).toHaveTextContent('ولا يُعد إقراراً طبياً');

        fireEvent.click(screen.getByTestId('btn-preliminary-approve'));
        await waitFor(() => expect(mockApprovePublicSharedPlan).toHaveBeenCalledWith('tok-123', ''));
        expect(await screen.findByTestId('plan-share-approved-badge')).toBeInTheDocument();
    });

    it('renders phone last-4 gate when gate_required is true', async () => {
        mockGetPublicSharedPlan.mockResolvedValue({
            data: { gate_required: true, clinic: { name: 'Dentix Clinic' } },
        });

        renderPage();
        expect(await screen.findByTestId('plan-share-gate-form')).toBeInTheDocument();
        expect(screen.queryByTestId('shared-treatment-plan')).not.toBeInTheDocument();
    });
});
