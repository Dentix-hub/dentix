import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ParkedRevenueCard from './ParkedRevenueCard';
import TreatmentRecovery from '@/pages/TreatmentRecovery';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, arg2, arg3) => {
            if (typeof arg2 === 'object' && arg2 !== null && 'defaultValue' in arg2) {
                return arg2.defaultValue;
            }
            if (typeof arg2 === 'string') return arg2;
            if (typeof arg3 === 'string') return arg3;
            return key;
        },
        i18n: { language: 'ar', resolvedLanguage: 'ar' },
    }),
}));

const mockRecordMutateAsync = vi.fn();
const mockUpdateMutateAsync = vi.fn();
const mockUseCandidates = vi.fn();

vi.mock('@/hooks/useTreatmentMining', () => ({
    useTreatmentMiningCandidates: (...args) => mockUseCandidates(...args),
    useRecordTreatmentOutreach: () => ({ mutateAsync: mockRecordMutateAsync, isPending: false }),
    useUpdateTreatmentOutreach: () => ({ mutateAsync: mockUpdateMutateAsync, isPending: false }),
}));

vi.mock('@/shared/ui', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        toast: { success: vi.fn(), error: vi.fn() },
    };
});

const SAMPLE_SUMMARY = {
    enabled: true,
    mode: 'vnext',
    is_approximate: false,
    days_threshold: 14,
    attribution_window_days: 30,
    parked_value_egp: '4500.00',
    patients_count: 2,
    candidates_count: 2,
    contacted_count: 1,
    booked_count: 0,
    converted_count: 0,
    attributed_revenue_egp: '0.00',
};

const SAMPLE_CANDIDATES = [
    {
        rule_key: 'rct_no_crown',
        target_key: 'wi:10:tooth:16',
        patient_id: 7,
        patient_name: 'Ahmed Hassan',
        patient_phone: '01012345678',
        work_item_id: 10,
        legacy_treatment_id: null,
        procedure_code: 'PROS_CROWN',
        procedure_label_ar: 'تركيبة / طربوش',
        procedure_label_en: 'Crown Restoration',
        priority_score: 82,
        priority_tier: 'high',
        tooth_key: '16',
        days_elapsed: 20,
        estimated_value: '3000.00',
        outreach_status: 'pending',
        outreach: null,
    },
];

describe('ParkedRevenueCard', () => {
    it('renders nothing when mining is disabled', () => {
        const { container } = render(
            <MemoryRouter>
                <ParkedRevenueCard summary={{ enabled: false }} />
            </MemoryRouter>,
        );
        expect(container.firstChild).toBeNull();
    });

    it('renders parked value, attributed label, approximate badge, and recovery link', () => {
        render(
            <MemoryRouter>
                <ParkedRevenueCard summary={{ ...SAMPLE_SUMMARY, is_approximate: true }} />
            </MemoryRouter>,
        );
        expect(screen.getByTestId('parked-revenue-card')).toBeInTheDocument();
        expect(screen.getByText('تقدير تقريبي')).toBeInTheDocument();
        expect(screen.getByText(/إيراد منسوب للمتابعة/)).toBeInTheDocument();
        expect(screen.getByRole('link', { name: /فتح قائمة المتابعة/ })).toHaveAttribute('href', '/recovery');
    });
});

describe('TreatmentRecovery Page', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        window.localStorage.clear();
        mockRecordMutateAsync.mockResolvedValue({ data: { id: 1 } });
        mockUseCandidates.mockReturnValue({
            isLoading: false,
            isError: false,
            refetch: vi.fn(),
            data: { summary: SAMPLE_SUMMARY, candidates: SAMPLE_CANDIDATES },
        });
    });

    it('supports rule filters, editable wa.me template with Egyptian prefix, and 1-tap Mark Contacted', async () => {
        render(
            <MemoryRouter>
                <TreatmentRecovery />
            </MemoryRouter>,
        );

        expect(screen.getByText('Ahmed Hassan')).toBeInTheDocument();

        const templateBox = screen.getByLabelText(/قالب رسالة واتساب/);
        fireEvent.change(templateBox, { target: { value: 'مرحباً {patient_name} - {procedure}' } });

        const waLink = screen.getByRole('link', { name: /واتساب/ });
        expect(waLink.getAttribute('href')).toBe(
            `https://wa.me/201012345678?text=${encodeURIComponent('مرحباً Ahmed Hassan - تركيبة / طربوش')}`,
        );
        expect(waLink.getAttribute('href')).not.toContain('PROS_CROWN');

        fireEvent.click(screen.getByRole('button', { name: 'rct_no_crown' }));
        expect(mockUseCandidates).toHaveBeenLastCalledWith(
            expect.objectContaining({ ruleKey: 'rct_no_crown' }),
        );

        fireEvent.click(screen.getByRole('button', { name: 'تم التواصل' }));
        await waitFor(() => {
            expect(mockRecordMutateAsync).toHaveBeenCalledWith(
                expect.objectContaining({
                    patient_id: 7,
                    rule_key: 'rct_no_crown',
                    target_key: 'wi:10:tooth:16',
                    status: 'contacted',
                }),
            );
        });
    });

    it('renders retry state instead of disabled notice when query errors', () => {
        const mockRefetch = vi.fn();
        mockUseCandidates.mockReturnValue({
            isLoading: false,
            isError: true,
            refetch: mockRefetch,
            data: undefined,
        });

        render(
            <MemoryRouter>
                <TreatmentRecovery />
            </MemoryRouter>,
        );

        expect(screen.getByText('تعذر تحميل قائمة العلاجات المتوقفة')).toBeInTheDocument();
        expect(screen.queryByText('محرك العلاجات المتوقفة غير مفعّل')).not.toBeInTheDocument();

        fireEvent.click(screen.getByRole('button', { name: 'إعادة المحاولة' }));
        expect(mockRefetch).toHaveBeenCalledTimes(1);
    });

    it('groups multiple candidates per patient by default and toggles back to individual rows', () => {
        mockUseCandidates.mockReturnValue({
            isLoading: false,
            isError: false,
            refetch: vi.fn(),
            data: {
                summary: SAMPLE_SUMMARY,
                candidates: [
                    ...SAMPLE_CANDIDATES,
                    {
                        rule_key: 'started_no_next_visit',
                        target_key: 'wi:11:tooth:26',
                        patient_id: 7,
                        patient_name: 'Ahmed Hassan',
                        patient_phone: '01012345678',
                        work_item_id: 11,
                        legacy_treatment_id: null,
                        procedure_code: 'ENDO_RCT',
                        procedure_label_ar: 'علاج عصب',
                        procedure_label_en: 'Root Canal Treatment',
                        priority_score: 88,
                        priority_tier: 'high',
                        tooth_key: '26',
                        days_elapsed: 25,
                        estimated_value: '1500.00',
                        outreach_status: 'pending',
                        outreach: null,
                    },
                ],
            },
        });

        render(
            <MemoryRouter>
                <TreatmentRecovery />
            </MemoryRouter>,
        );

        expect(screen.getAllByText('Ahmed Hassan')).toHaveLength(1);
        const waHref = screen.getByRole('link', { name: /واتساب/ }).getAttribute('href');
        const decoded = decodeURIComponent(waHref || '');
        expect(decoded).toContain('تركيبة / طربوش');
        expect(decoded).toContain('علاج عصب');
        expect(decoded).not.toContain('PROS_CROWN');
        expect(decoded).not.toContain('ENDO_RCT');

        fireEvent.click(screen.getByTestId('toggle-group-by-patient'));
        expect(screen.getAllByText('Ahmed Hassan')).toHaveLength(2);
    });

    it('filters candidates by search input and persists/resets custom WhatsApp template', () => {
        mockUseCandidates.mockReturnValue({
            isLoading: false,
            isError: false,
            refetch: vi.fn(),
            data: {
                summary: SAMPLE_SUMMARY,
                candidates: [
                    ...SAMPLE_CANDIDATES,
                    {
                        rule_key: 'started_no_next_visit',
                        target_key: 'wi:20',
                        patient_id: 9,
                        patient_name: 'Mona Ali',
                        patient_phone: '01099998888',
                        work_item_id: 20,
                        legacy_treatment_id: null,
                        procedure_code: 'ENDO_RCT',
                        tooth_key: '36',
                        days_elapsed: 30,
                        estimated_value: '900.00',
                        outreach_status: 'pending',
                        outreach: null,
                    },
                ],
            },
        });

        const { unmount } = render(
            <MemoryRouter>
                <TreatmentRecovery />
            </MemoryRouter>,
        );

        fireEvent.change(screen.getByTestId('mining-search-input'), { target: { value: 'Mona' } });
        expect(screen.getByText('Mona Ali')).toBeInTheDocument();
        expect(screen.queryByText('Ahmed Hassan')).not.toBeInTheDocument();

        const templateBox = screen.getByLabelText(/قالب رسالة واتساب/);
        fireEvent.change(templateBox, { target: { value: 'تذكير مخصص: {patient_name} - {procedure}' } });
        unmount();

        render(
            <MemoryRouter>
                <TreatmentRecovery />
            </MemoryRouter>,
        );
        expect(screen.getByLabelText(/قالب رسالة واتساب/)).toHaveValue(
            'تذكير مخصص: {patient_name} - {procedure}',
        );
        fireEvent.click(screen.getByTestId('reset-wa-template'));
        expect(screen.getByLabelText(/قالب رسالة واتساب/).value).toContain('أهلاً {patient_name}');
    });
});
