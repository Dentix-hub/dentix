import { describe, expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import CompensationModelAndPeriodControls from '@/features/finance/compensation/components/CompensationModelAndPeriodControls';
import * as financialsApi from '@/api/financials';

vi.mock('@/api/financials', () => ({
    createDoctorPolicy: vi.fn(),
    closeCommissionPeriod: vi.fn(),
}));

describe('CompensationModelAndPeriodControls (PR-18)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('renders all 6 compensation models and submits selected policy payload', async () => {
        financialsApi.createDoctorPolicy.mockResolvedValueOnce({ data: { data: { id: 1 } } });
        const onPolicyCreated = vi.fn();

        render(
            <CompensationModelAndPeriodControls
                doctorId={42}
                periodLocks={[{ period_month: '2026-02', is_closed: true }]}
                onPolicyCreated={onPolicyCreated}
            />,
        );

        const select = screen.getByLabelText('Compensation Model');
        expect(select.querySelectorAll('option').length).toBe(6);
        expect(screen.getByText('2026-02: Closed')).toBeInTheDocument();

        fireEvent.change(select, { target: { value: 'earned_less_lab' } });
        fireEvent.change(screen.getByLabelText('Rate (0-1)'), { target: { value: '0.25' } });
        fireEvent.change(screen.getByLabelText('Policy Reference'), { target: { value: 'pol-2026-q1' } });
        fireEvent.change(screen.getByLabelText('Post-Departure Policy Ref'), {
            target: { value: 'exit-policy-1' },
        });
        fireEvent.click(screen.getByRole('button', { name: 'Save Policy' }));

        await waitFor(() => {
            expect(financialsApi.createDoctorPolicy).toHaveBeenCalledWith({
                doctor_id: 42,
                model: 'earned_less_lab',
                rate: 0.25,
                monthly_base: 0,
                effective_from: '2026-01-01',
                policy_ref: 'pol-2026-q1',
                post_departure_policy_ref: 'exit-policy-1',
            });
        });
        expect(onPolicyCreated).toHaveBeenCalledTimes(1);
    });

    it('closes the selected commission period', async () => {
        financialsApi.closeCommissionPeriod.mockResolvedValueOnce({
            data: { data: { period_month: '2026-03', is_closed: true } },
        });
        const onPeriodClosed = vi.fn();

        render(
            <CompensationModelAndPeriodControls
                doctorId={42}
                onPeriodClosed={onPeriodClosed}
            />,
        );

        fireEvent.change(screen.getByLabelText('Period Month'), { target: { value: '2026-03' } });
        fireEvent.click(screen.getByRole('button', { name: 'Close Period' }));

        await waitFor(() => {
            expect(financialsApi.closeCommissionPeriod).toHaveBeenCalledWith('2026-03');
        });
        expect(onPeriodClosed).toHaveBeenCalledTimes(1);
    });
});
