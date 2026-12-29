import { describe, it, expect, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import AccrualSummarySection from '../features/finance/overview/components/AccrualSummarySection';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback, opts) => {
            let text = typeof fallback === 'string' ? fallback : key;
            if (opts && typeof opts === 'object') {
                Object.entries(opts).forEach(([k, v]) => {
                    text = text.replace(`{{${k}}}`, String(v));
                });
            }
            return text;
        },
        i18n: { language: 'en', resolvedLanguage: 'en' },
    }),
}));

describe('<AccrualSummarySection /> (R-014)', () => {
    it('renders verified R-014 accrual breakdown (7940) alongside independent cash view (800 / 5000)', () => {
        render(
            <AccrualSummarySection
                accrualView={{
                    gross_production: 10000,
                    discounts: 0,
                    net_production: 10000,
                    doctor_dues_accrued: 0,
                    staff_dues_accrued: 0,
                    expenses: 0,
                    operating_expenses: 0,
                    incurred_lab_costs: 2000,
                    material_cogs: 60,
                    excluded_inventory_purchase_expenses: 5000,
                    total_accrual_costs: 2060,
                    net_accrual_result: 7940,
                    result_status: 'verified',
                    is_verified: true,
                    is_estimated_or_incomplete: false,
                    material_cost_completeness: 'verified',
                    unknown_cost_count: 0,
                    reconciliation_gaps: [],
                    has_reconciliation_gaps: false,
                }}
                cashView={{
                    external_collections_net: 0,
                    salaries_paid: 0,
                    lab_payments: 800,
                    expenses: 5000,
                    net_cash_movement: -5800,
                }}
            />,
        );

        expect(screen.getByTestId('accrual-status-badge').textContent).toContain('موثّق');
        expect(within(screen.getByTestId('accrual-net-result')).getByLabelText('7940 EGP')).toBeDefined();
        expect(within(screen.getByTestId('accrual-incurred-lab-costs')).getByLabelText('2000 EGP')).toBeDefined();
        expect(within(screen.getByTestId('accrual-material-cogs')).getByLabelText('60 EGP')).toBeDefined();
        expect(within(screen.getByTestId('accrual-excluded-stock-purchases')).getByLabelText('5000 EGP')).toBeDefined();
        expect(within(screen.getByTestId('cash-lab-payments')).getByLabelText('800 EGP')).toBeDefined();
        expect(within(screen.getByTestId('cash-expenses')).getByLabelText('5000 EGP')).toBeDefined();
        expect(within(screen.getByTestId('cash-net-movement')).getByLabelText('-5800 EGP')).toBeDefined();
        expect(screen.queryByTestId('accrual-reconciliation-warning')).toBeNull();
    });

    it('renders explicit incomplete warning when unknown historical material costs or gaps exist', () => {
        render(
            <AccrualSummarySection
                accrualView={{
                    net_production: 3000,
                    doctor_dues_accrued: 0,
                    staff_dues_accrued: 0,
                    operating_expenses: 0,
                    incurred_lab_costs: 0,
                    material_cogs: 0,
                    excluded_inventory_purchase_expenses: 0,
                    net_accrual_result: 3000,
                    result_status: 'incomplete',
                    is_verified: false,
                    is_estimated_or_incomplete: true,
                    material_cost_completeness: 'incomplete',
                    unknown_cost_count: 2,
                    reconciliation_gaps: [{ code: 'unknown_historical_material_costs', severity: 'incomplete', count: 2 }],
                    has_reconciliation_gaps: true,
                }}
                cashView={{
                    external_collections_net: 0,
                    lab_payments: 0,
                    expenses: 0,
                    net_cash_movement: 0,
                }}
            />,
        );

        expect(screen.getByTestId('accrual-status-badge').textContent).toContain('غير مكتمل');
        const warning = screen.getByTestId('accrual-reconciliation-warning');
        expect(warning.textContent).toContain('2');
        expect(warning.textContent).toContain('1');
    });

    it('renders loading skeleton when isLoading is true and null when no data', () => {
        const { container, rerender } = render(<AccrualSummarySection isLoading />);
        expect(container.querySelectorAll('.animate-pulse').length).toBeGreaterThan(0);

        rerender(<AccrualSummarySection isLoading={false} accrualView={null} />);
        expect(screen.queryByTestId('accrual-summary-section')).toBeNull();
    });
});
