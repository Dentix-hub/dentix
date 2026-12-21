import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import QuickTreatmentSheet from '../components/QuickTreatmentSheet';

const mockEvaluateMedicalAlerts = vi.fn();
const mockConfirmMedicalAlert = vi.fn();

vi.mock('@/api/inventory', () => ({
    getStockSummary: vi.fn().mockResolvedValue({ data: [] }),
    getMaterials: vi.fn().mockResolvedValue({ data: [] }),
    getActiveSessions: vi.fn().mockResolvedValue({ data: [] }),
}));

vi.mock('@/api', () => ({
    getLaboratories: vi.fn().mockResolvedValue({ data: [] }),
    getPatientLabOrders: vi.fn().mockResolvedValue({ data: [] }),
    createLabPayment: vi.fn(),
    updateLabOrder: vi.fn(),
    evaluateMedicalAlerts: (...args) => mockEvaluateMedicalAlerts(...args),
    confirmMedicalAlert: (...args) => mockConfirmMedicalAlert(...args),
}));

vi.mock('@/features/inventory/components/EnhancedMaterialConsumption', () => ({
    EnhancedMaterialConsumption: () => null,
}));

vi.mock('@/features/inventory/MaterialConsumptionPanel', () => ({
    default: () => null,
}));

vi.mock('@/features/inventory/components/TrackSessionModal', () => ({
    default: () => null,
}));

vi.mock('@/shared/ui', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        toast: Object.assign(vi.fn(), {
            error: vi.fn(),
            success: vi.fn(),
            dismiss: vi.fn(),
        }),
    };
});

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback) => (typeof fallback === 'string' ? fallback : key),
        i18n: { language: 'ar' },
    }),
}));

const surgicalProcedures = [
    {
        id: 77,
        name: 'خلع عادي - Simple Extraction',
        canonical_code: 'SURG_EXT_SIMPLE',
        category: 'surgical',
        price: 300,
        suggestedMaterials: [],
    },
];

const bloodThinnerPatient = {
    id: 765,
    name: 'مريض اختبار QA',
    medical_history: 'بياخد ماريفان (وارفارين)',
    medical_alert: { has_alert: true, kinds: ['blood_thinners'] },
};

const confirmAlertPayload = {
    data: {
        enabled: true,
        requires_confirmation: true,
        alerts: [
            {
                alert_key: 'blood_thinners_surgical',
                severity: 'CONFIRM',
                procedure_ref: 'proc:SURG_EXT_SIMPLE',
                title_key: 'medical_alerts.rules.blood_thinners_surgical.title',
                message_key: 'medical_alerts.rules.blood_thinners_surgical.message',
            },
        ],
    },
};

function renderSheet(overrides = {}) {
    const qc = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    const props = {
        isOpen: true,
        onClose: vi.fn(),
        onSave: vi.fn().mockResolvedValue(undefined),
        initialData: {
            patient_id: 765,
            tooth_number: '',
            prefill_source: 'tooth_picker_no_tooth',
            diagnosis: '',
            procedure: '',
            cost: '0',
            discount: '0',
            status: 'Done',
            notes: '',
            consumedMaterials: [],
        },
        procedures: surgicalProcedures,
        patient: bloodThinnerPatient,
        ...overrides,
    };
    return {
        ...render(
            <QueryClientProvider client={qc}>
                <QuickTreatmentSheet {...props} />
            </QueryClientProvider>
        ),
        props,
    };
}

describe('QuickTreatmentSheet Phase 1B medical alerts', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mockConfirmMedicalAlert.mockResolvedValue({ data: { confirmed: true } });
    });

    it('renders pre-save CONFIRM banner beside procedure selector after choosing surgical procedure', async () => {
        mockEvaluateMedicalAlerts.mockImplementation(async (payload) => {
            if (payload.procedure_name === 'خلع عادي - Simple Extraction') {
                return confirmAlertPayload;
            }
            return { data: { enabled: true, alerts: [], requires_confirmation: false } };
        });

        renderSheet();

        const procSelect = screen.getByLabelText('الإجراء العلاجي');
        fireEvent.change(procSelect, { target: { value: 'خلع عادي - Simple Extraction' } });

        const banner = await screen.findByTestId('medical-alert-safety-banner');
        expect(banner).toBeInTheDocument();
        expect(banner).toHaveTextContent('يتطلب تأكيداً قبل الحفظ');
        // Verify banner lives inside the same procedure card immediately after the selector.
        expect(procSelect.closest('div').nextElementSibling).toBe(banner);
    });

    it('evaluates inline on rapid Save while background evaluation is still pending and opens confirm modal', async () => {
        let evalCalls = 0;
        mockEvaluateMedicalAlerts.mockImplementation((payload) => {
            if (payload.procedure_name === 'خلع عادي - Simple Extraction') {
                evalCalls += 1;
                if (evalCalls === 1) {
                    // Background effect call stays pending when user clicks Save immediately.
                    return new Promise(() => {});
                }
                return Promise.resolve(confirmAlertPayload);
            }
            return Promise.resolve({ data: { enabled: true, alerts: [], requires_confirmation: false } });
        });

        const { props } = renderSheet();
        const procSelect = screen.getByLabelText('الإجراء العلاجي');
        fireEvent.change(procSelect, { target: { value: 'خلع عادي - Simple Extraction' } });

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        expect(await screen.findByTestId('medical-alert-confirm-modal')).toBeInTheDocument();
        expect(props.onSave).not.toHaveBeenCalled();
    });
});
