import { describe, it, expect, vi } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import FinanceReports from './FinanceReports';
import { api } from '@/api';

const mockT = (key) => key;
const mockI18n = { language: 'en' };

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: mockT,
        i18n: mockI18n,
    }),
}));


vi.mock('@/api', () => ({
    api: {
        get: vi.fn(),
    },
}));

vi.mock('@/components/charts/LazyChart', () => ({
    LazyChart: ({ children }) => <div data-testid="lazy-chart">{children}</div>,
    ResponsiveContainer: ({ children }) => <div>{children}</div>,
    BarChart: ({ children }) => <div>{children}</div>,
    Bar: ({ children }) => <div>{children}</div>,
    PieChart: ({ children }) => <div>{children}</div>,
    Pie: () => <div />,
    Cell: () => <div />,
    AreaChart: () => <div />,
    Area: () => <div />,
    XAxis: () => <div />,
    YAxis: () => <div />,
    CartesianGrid: () => <div />,
    Tooltip: () => <div />,
}));

vi.mock('@/shared/ui', () => ({
    toast: {
        success: vi.fn(),
        error: vi.fn(),
    },
}));

describe('FinanceReports Forecast & Null-Safety MS-12', () => {
    it('handles null, undefined, and invalid dates in churn risks and overdue clinics without throwing', async () => {
        api.get.mockResolvedValueOnce({
            data: {
                success: true,
                data: {
                    monthly_forecast: 12500,
                    overdue_clinics: [
                        {
                            id: 1,
                            name: 'Overdue Safe Clinic',
                            expiry_date: null,
                            days_overdue: 15,
                            plan_name: 'Pro',
                        },
                        {
                            id: 2,
                            name: 'Invalid Date Clinic',
                            expiry_date: 'invalid-date-string',
                            days_overdue: null,
                            plan_name: null,
                        },
                    ],
                    churn_risks: [
                        {
                            id: 10,
                            name: 'Null Active Clinic',
                            last_active: null,
                            plan_name: 'Basic',
                        },
                        {
                            id: 11,
                            name: 'Invalid Active Clinic',
                            last_active: 'not-a-valid-date',
                            plan_name: null,
                        },
                    ],
                    revenue_by_plan: [{ name: 'Enterprise', value: 8000 }],
                    growth_trends: [{ month: '2026-02', revenue: 12000 }],
                },
            },
        });


        render(<FinanceReports />);

        await waitFor(() => {
            expect(screen.getByText('Overdue Safe Clinic')).toBeInTheDocument();
            expect(screen.getByText('Invalid Date Clinic')).toBeInTheDocument();
            expect(screen.getByText('Null Active Clinic')).toBeInTheDocument();
            expect(screen.getByText('Invalid Active Clinic')).toBeInTheDocument();
            expect(screen.getByText('12,500')).toBeInTheDocument();
        });
    });

    it('neutralizes CSV formula injection payloads (=1+1 and @SUM(A1)) in exported blobs', async () => {
        api.get.mockResolvedValueOnce({
            data: {
                success: true,
                data: {
                    monthly_forecast: 9000,
                    overdue_clinics: [
                        {
                            id: 1,
                            name: '@SUM(A1)',
                            expiry_date: '2026-01-01',
                            days_overdue: 5,
                            plan_name: 'Pro',
                        },
                    ],
                    churn_risks: [],
                    revenue_by_plan: [{ name: '=1+1', value: 500 }],
                    growth_trends: [],
                },
            },
        });

        const capturedBlobs = [];
        const originalCreateObjectURL = URL.createObjectURL;
        const originalRevokeObjectURL = URL.revokeObjectURL;
        URL.createObjectURL = vi.fn((blob) => {
            capturedBlobs.push(blob);
            return `blob:mock-${capturedBlobs.length}`;
        });
        URL.revokeObjectURL = vi.fn();
        const anchorClickSpy = vi
            .spyOn(HTMLAnchorElement.prototype, 'click')
            .mockImplementation(() => {});

        try {
            render(<FinanceReports />);

            expect(await screen.findByText('@SUM(A1)')).toBeInTheDocument();

            fireEvent.click(screen.getByRole('button', { name: 'Export Revenue by Plan' }));
            fireEvent.click(screen.getByRole('button', { name: 'Export Overdue Clinics' }));

            expect(capturedBlobs).toHaveLength(2);
            const readBlobText = (blob) =>
                typeof blob.text === 'function'
                    ? blob.text()
                    : new Promise((resolve, reject) => {
                          const reader = new FileReader();
                          reader.onload = () => resolve(String(reader.result || ''));
                          reader.onerror = reject;
                          reader.readAsText(blob);
                      });
            const planCsv = await readBlobText(capturedBlobs[0]);
            const overdueCsv = await readBlobText(capturedBlobs[1]);

            expect(planCsv).toContain("'=1+1,500");
            expect(overdueCsv).toContain("'@SUM(A1),2026-01-01,5");
        } finally {
            URL.createObjectURL = originalCreateObjectURL;
            URL.revokeObjectURL = originalRevokeObjectURL;
            anchorClickSpy.mockRestore();
        }
    });
});
