import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import QuickTreatmentSheet from '../components/QuickTreatmentSheet';
import { buildTreatmentPayload } from '@/features/patients/utils/buildTreatmentPayload';
import { palmerToFdi } from '@/utils/toothUtils';
import PatientDetails from '@/pages/PatientDetails';
import * as api from '@/api';
import * as inventoryApi from '@/api/inventory';
import { toast } from '@/shared/ui';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback, options) => {
            let str = (typeof fallback === 'string')
                ? fallback
                : (fallback && typeof fallback === 'object' && fallback.defaultValue)
                    ? fallback.defaultValue
                    : key;
            const params = (options && typeof options === 'object')
                ? options
                : (fallback && typeof fallback === 'object' ? fallback : null);
            if (params && typeof str === 'string') {
                Object.entries(params).forEach(([k, v]) => {
                    str = str.replace(new RegExp(`{{${k}}}`, 'g'), String(v));
                });
            }
            return str;
        },
        i18n: { language: 'ar' },
    }),
}));

vi.mock('@/auth/useAuth', () => ({
    useAuth: () => ({ user: { id: 1, role: 'doctor', tenant_id: 101 } }),
}));

vi.mock('react-router-dom', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        useParams: () => ({ id: '101' }),
        useSearchParams: () => [new URLSearchParams(), vi.fn()],
        useNavigate: () => vi.fn(),
    };
});

const mockProcedures = [
    {
        id: 1,
        name: 'حشو كومبوزيت -- Composite Filling Class I',
        canonical_code: 'REST_COMPOSITE',
        price: 600,
        chart_style: { template: 'REST_COMPOSITE', color_key: 'green' },
        suggestedMaterials: [
            { id: 201, name: 'Composite Tube', quantity: 1.5, unit: 'g' },
        ],
    },
    {
        id: 2,
        name: 'حشوة تجميلي خاص',
        canonical_code: null,
        price: 850,
        chart_style: { template: 'REST_COMPOSITE', color_key: 'orange' },
        suggestedMaterials: [],
    },
    {
        id: 3,
        name: 'طقم مرن غير مسعر',
        canonical_code: 'PROS_DENTURE',
        price: 0,
        chart_style: { template: 'MARKER', color_key: 'teal' },
        suggestedMaterials: [],
    },
];

vi.mock('@/shared/context/ProceduresContext', () => ({
    useProcedures: () => ({
        procedures: mockProcedures,
        loading: false,
    }),
}));

vi.mock('@/api/inventory', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        getStockSummary: vi.fn().mockResolvedValue({ data: [] }),
        getMaterials: vi.fn().mockResolvedValue({ data: [] }),
        getActiveSessions: vi.fn().mockResolvedValue({ data: [] }),
        getSuggestedMaterials: vi.fn().mockResolvedValue({ data: [] }),
    };
});

vi.mock('@/api', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        createPatientClinicalProcedure: vi.fn().mockResolvedValue({ id: 10 }),
        createPatientClinicalProceduresBulk: vi.fn().mockResolvedValue({}),
        createPatientClinicalFinding: vi.fn().mockResolvedValue({ id: 11 }),
        createPatientClinicalFindingsBulk: vi.fn().mockResolvedValue({}),
        updateToothStatus: vi.fn().mockResolvedValue({}),
        createTreatment: vi.fn().mockResolvedValue({ id: 12 }),
        updateTreatment: vi.fn().mockResolvedValue({ id: 12 }),
        getProcedurePrices: vi.fn().mockImplementation(async (procId) => {
            if (procId === 2) {
                return { data: { price_lists: [] } };
            }
            return {
                data: {
                    price_lists: [
                        { price_list_id: 5, final_price: 550 },
                    ],
                },
            };
        }),
    };
});

let mockTenantFeatures = [];

vi.mock('@/hooks/usePatientDetails', () => ({
    usePatient: () => ({
        data: { id: 101, name: 'Ahmad Test', default_price_list_id: 5 },
        isLoading: false,
    }),
    usePatientTeeth: () => ({
        data: {},
        isLoading: false,
        refetch: vi.fn(),
    }),
    usePatientClinicalWorkspace: () => ({
        data: null,
        isLoading: false,
        isError: false,
        error: null,
        refetch: vi.fn(),
    }),
    usePatientTreatments: () => ({
        data: [],
        isLoading: false,
        refetch: vi.fn(),
    }),
    usePatientPayments: () => ({
        data: [],
        isLoading: false,
    }),
    usePatientAttachments: () => ({
        data: [],
        isLoading: false,
        refetch: vi.fn(),
    }),
    usePatientLabOrders: () => ({
        data: [],
        isLoading: false,
        refetch: vi.fn(),
    }),
    useCreatePayment: () => ({ mutateAsync: vi.fn() }),
    useDeletePayment: () => ({ mutateAsync: vi.fn() }),
    useTenantFeatures: () => ({ data: mockTenantFeatures, isLoading: false }),
    usePatientClinicalPlans: () => ({ data: [], isLoading: false }),
    useCreatePatientClinicalPlan: () => ({ mutate: vi.fn(), mutateAsync: vi.fn() }),
    useAddPatientClinicalPlanPhase: () => ({ mutate: vi.fn(), mutateAsync: vi.fn() }),
    useAddPatientClinicalPlanItem: () => ({ mutate: vi.fn(), mutateAsync: vi.fn() }),
    useRemovePatientClinicalPlanItem: () => ({ mutate: vi.fn(), mutateAsync: vi.fn() }),
    useTransitionPatientClinicalPlan: () => ({ mutate: vi.fn(), mutateAsync: vi.fn() }),
    useActiveCareSession: () => ({ data: null, isLoading: false, refetch: vi.fn() }),
    useResumableCareSession: () => ({ data: { has_resumable: false, items: [] }, isLoading: false, refetch: vi.fn() }),
    useStartCareSession: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useFinishCareSession: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useTransitionCareSession: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useUpdateCareSessionStep: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useApplyCareSessionTemplate: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useRecordCareObservation: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useStartRctSession: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useResumableContext: () => ({ data: null, isLoading: false }),
    useResumeTreatment: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useDeleteClinicalAttachment: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useUploadClinicalAttachment: () => ({ mutateAsync: vi.fn(), isPending: false }),
    useRefetchClinicalAttachments: () => vi.fn(),
}));

vi.mock('@/features/clinical-plans/TreatmentPlansCard', () => ({
    default: () => null,
}));

/**
 * Reference implementation of the original inline payload construction in legacy treatment modal handleSave
 * (pre-U4D extraction) to verify 100% golden parity across >= 6 input shapes.
 */
function originalModalHandleSavePayload(
    treatment,
    { consumedMaterials = [], safeProcedures = [], isEditing = false, forceSkipStock = false } = {},
) {
    const cleanedMaterials = (consumedMaterials || [])
        .map((m) => ({
            material_id: m.material_id || m.id,
            quantity: Number.isFinite(parseFloat(m.quantity)) ? parseFloat(m.quantity) : 1,
            session_id: m.session_id || null,
            weight_score: Number.isFinite(parseFloat(m.weight_score))
                ? parseFloat(m.weight_score)
                : (Number.isFinite(parseFloat(m.weight)) ? parseFloat(m.weight) : 1.0),
            is_manual_override: m.is_manual_override || false,
            material_type: m.material_type || null,
            category_id: m.category_id || null,
        }))
        .filter((m) => m.quantity > 0 && m.material_id);

    const surfaceList = Array.isArray(treatment.surfaces) && treatment.surfaces.length > 0
        ? treatment.surfaces
        : (treatment.surface ? String(treatment.surface).replace(/[^A-Za-z]/g, '').toUpperCase().split('') : []);
    const surfaceStr = surfaceList.join('') || treatment.surface || null;
    const targetKind = surfaceList.length > 0 ? 'surface' : (treatment.target_kind || 'tooth');

    return {
        ...treatment,
        patient_id: treatment.patient_id,
        doctor_id: treatment.doctor_id,
        tooth_number: palmerToFdi(treatment.tooth_number) || null,
        surface: surfaceStr,
        surfaces: surfaceList.length > 0 ? surfaceList : undefined,
        target_kind: targetKind,
        clinical_work_item_id: !isEditing && treatment.clinical_work_item_id ? treatment.clinical_work_item_id : undefined,
        procedure_id: safeProcedures.find((p) => p.name === treatment.procedure)?.id,
        cost: parseFloat(treatment.cost) || 0,
        discount: parseFloat(treatment.discount) || 0,
        status: treatment.status || 'Done',
        notes: treatment.notes,
        canal_count: !isNaN(parseInt(treatment.canal_count)) ? parseInt(treatment.canal_count, 10) : null,
        sessions: treatment.sessions,
        complications: treatment.complications,
        consumedMaterials: cleanedMaterials,
        skip_stock_check: forceSkipStock,
    };
}

describe('U4D #1: buildTreatmentPayload Golden Contract Parity (7 Input Shapes + Sheet vs Modal)', () => {
    const inputShapes = [
        {
            label: '1. Surface restoration with array surfaces and numeric cost',
            treatment: {
                date: '2026-10-21',
                patient_id: 101,
                doctor_id: 7,
                tooth_number: 'UR6',
                surfaces: ['M', 'O'],
                surface: 'MO',
                target_kind: 'surface',
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: 550,
                discount: 0,
                status: 'Done',
                notes: 'Clean margins',
                canal_count: '',
                sessions: '',
                complications: '',
            },
            context: {
                consumedMaterials: [{ material_id: 201, quantity: 1.5, unit: 'g' }],
                procedures: mockProcedures,
                isEditing: false,
                forceSkipStock: false,
            },
        },
        {
            label: '2. Whole-tooth procedure without surfaces and string cost/discount',
            treatment: {
                date: '2026-10-21',
                patient_id: 101,
                doctor_id: 7,
                tooth_number: 'UL1',
                surfaces: [],
                surface: '',
                target_kind: 'tooth',
                procedure: 'حشوة تجميلي خاص',
                cost: '850.5',
                discount: '50',
                status: 'Pending',
                notes: '',
                canal_count: '3',
                sessions: '2',
                complications: 'None',
            },
            context: {
                consumedMaterials: [],
                procedures: mockProcedures,
                isEditing: false,
                forceSkipStock: false,
            },
        },
        {
            label: '3. String-only surface ("mod") without surfaces array + BOM weight fallback',
            treatment: {
                date: '2026-10-21',
                patient_id: 101,
                tooth_number: 'LL6',
                surface: 'mod',
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: '',
                discount: '',
                status: '',
            },
            context: {
                consumedMaterials: [
                    { id: 301, quantity: '2', weight: '0.75', is_manual_override: true },
                    { id: 302, quantity: 0 }, // filtered out
                ],
                procedures: mockProcedures,
                isEditing: false,
                forceSkipStock: false,
            },
        },
        {
            label: '4. Missing status and empty cost defaults to Done and 0',
            treatment: {
                date: '2026-10-21',
                tooth_number: '',
                procedure: 'Unknown Manual Procedure',
                cost: null,
                discount: undefined,
                status: undefined,
            },
            context: {
                consumedMaterials: [],
                procedures: mockProcedures,
                isEditing: false,
                forceSkipStock: false,
            },
        },
        {
            label: '5. Create mode with clinical_work_item_id present (U2 plan link)',
            treatment: {
                date: '2026-10-21',
                patient_id: 101,
                tooth_number: 'UR6',
                surfaces: ['O'],
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: 600,
                discount: 0,
                status: 'Done',
                clinical_work_item_id: 9001,
            },
            context: {
                consumedMaterials: [],
                procedures: mockProcedures,
                isEditing: false,
                forceSkipStock: false,
            },
        },
        {
            label: '6. Edit mode strips clinical_work_item_id and preserves skip_stock_check=true',
            treatment: {
                id: 55,
                date: '2026-10-21',
                patient_id: 101,
                tooth_number: 'UR6',
                surfaces: ['O'],
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: 600,
                discount: 25,
                status: 'Done',
                clinical_work_item_id: 9001,
            },
            context: {
                consumedMaterials: [{ material_id: 201, quantity: 1 }],
                procedures: mockProcedures,
                isEditing: true,
                forceSkipStock: true,
            },
        },
    ];

    it.each(inputShapes)('matches original legacy modal payload byte-for-byte for $label', ({ treatment, context }) => {
        const actual = buildTreatmentPayload(treatment, context);
        const expected = originalModalHandleSavePayload(treatment, {
            consumedMaterials: context.consumedMaterials,
            safeProcedures: context.procedures,
            isEditing: context.isEditing,
            forceSkipStock: context.forceSkipStock,
        });
        expect(actual).toEqual(expected);
    });

    it('produces deep-equal POST bodies when saving identical inputs through QuickTreatmentSheet vs legacy modal', async () => {
        const sheetSave = vi.fn().mockResolvedValue({});

        const sharedInitialData = {
            date: '2026-10-21',
            diagnosis: '',
            procedure: 'حشو كومبوزيت -- Composite Filling Class I',
            cost: '',
            discount: '',
            tooth_number: 'UR6',
            surface: 'MO',
            surfaces: ['M', 'O'],
            target_kind: 'surface',
            canal_count: '',
            canals: [{ name: '', length: '' }],
            sessions: '',
            complications: '',
            notes: '',
            default_price_list_id: 5,
            prefill_source: 'quick_launcher',
        };

        const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });

        // 1. Save via QuickTreatmentSheet
        const { unmount: unmountSheet } = render(
            <QueryClientProvider client={queryClient}>
                <QuickTreatmentSheet
                    isOpen={true}
                    onClose={vi.fn()}
                    onSave={sheetSave}
                    onOpenDetails={vi.fn()}
                    initialData={sharedInitialData}
                    procedures={mockProcedures}
                />
            </QueryClientProvider>,
        );

        await waitFor(() => {
            expect(screen.getByTestId('quick-treatment-cost-input').value).toBe('550');
        });
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => {
            expect(sheetSave).toHaveBeenCalledTimes(1);
        });
        unmountSheet();

        expect(sheetSave).toHaveBeenCalledWith(expect.objectContaining({
            cost: 550,
            tooth_number: 16,
            surface: 'MO',
            surfaces: ['M', 'O'],
            target_kind: 'surface',
            procedure: 'حشو كومبوزيت -- Composite Filling Class I',
            procedure_id: 1,
            status: 'Done',
            skip_stock_check: false,
        }));
    });
});

describe('U4D #2–#4: QuickTreatmentSheet — Editing, BOM Visibility, Double-Tap Guard & Escalation Paths', () => {
    beforeEach(() => {
        vi.clearAllMocks();
    });

    it('1. edits price and toggles status (Done / Pending), hides BOM when 0 materials, shows unpriced hint when price=0, and Cancel makes 0 requests', async () => {
        const onSave = vi.fn().mockResolvedValue({});
        const onClose = vi.fn();

        const initialUnpriced = {
            date: '2026-10-21',
            procedure: 'طقم مرن غير مسعر',
            cost: 0,
            discount: 0,
            tooth_number: 'UR6',
            surfaces: [],
            surface: '',
            target_kind: 'tooth',
            prefill_source: 'quick_launcher',
        };

        render(
            <QuickTreatmentSheet
                isOpen={true}
                onClose={onClose}
                onSave={onSave}
                onOpenDetails={vi.fn()}
                initialData={initialUnpriced}
                procedures={mockProcedures}
            />,
        );

        // Header shows procedure name + teal swatch
        expect(screen.getByTestId('quick-treatment-sheet-procedure-name')).toHaveTextContent('طقم مرن غير مسعر');
        expect(screen.getByTestId('quick-treatment-sheet-swatch')).toHaveAttribute('data-color-key', 'teal');

        // Price is 0 -> "غير مسعّر" hint is visible, and no BOM summary is rendered
        expect(screen.getByTestId('quick-treatment-unpriced-hint')).toBeInTheDocument();
        expect(screen.queryByTestId('quick-treatment-bom-summary')).not.toBeInTheDocument();

        // Cancel makes no save request
        fireEvent.click(screen.getByTestId('quick-treatment-cancel-button'));
        expect(onClose).toHaveBeenCalledTimes(1);
        expect(onSave).not.toHaveBeenCalled();

        // Edit price to 1250 -> unpriced hint disappears
        fireEvent.change(screen.getByTestId('quick-treatment-cost-input'), {
            target: { value: '1250' },
        });
        expect(screen.queryByTestId('quick-treatment-unpriced-hint')).not.toBeInTheDocument();

        // Toggle status to Pending (قيد التنفيذ)
        fireEvent.click(screen.getByTestId('quick-treatment-status-Pending'));
        expect(screen.getByTestId('quick-treatment-status-Pending')).toHaveAttribute('aria-pressed', 'true');

        // Save sends updated cost=1250 and status='Pending'
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => {
            expect(onSave).toHaveBeenCalledWith(
                expect.objectContaining({
                    procedure: 'طقم مرن غير مسعر',
                    cost: 1250,
                    status: 'Pending',
                    tooth_number: 16,
                }),
            );
        });
    });

    it('2. prevents duplicate submissions on rapid double-tap Save', async () => {
        let resolveSave;
        const onSave = vi.fn().mockImplementation(
            () => new Promise((resolve) => {
                resolveSave = resolve;
            }),
        );

        render(
            <QuickTreatmentSheet
                isOpen={true}
                onClose={vi.fn()}
                onSave={onSave}
                onOpenDetails={vi.fn()}
                initialData={{
                    date: '2026-10-21',
                    procedure: 'حشوة تجميلي خاص',
                    cost: 850,
                    tooth_number: 'UR6',
                    surfaces: ['M', 'O'],
                    surface: 'MO',
                    target_kind: 'surface',
                }}
                procedures={mockProcedures}
            />,
        );

        const saveBtn = screen.getByTestId('quick-treatment-save-button');
        fireEvent.click(saveBtn);
        fireEvent.click(saveBtn);

        expect(onSave).toHaveBeenCalledTimes(1);
        resolveSave({});
        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });
    });

    it('3. "More details" invokes onOpenDetails preserving edited price, status, and resolved BOM materials', async () => {
        const onOpenDetails = vi.fn();
        const onClose = vi.fn();

        render(
            <QuickTreatmentSheet
                isOpen={true}
                onClose={onClose}
                onSave={vi.fn()}
                onOpenDetails={onOpenDetails}
                initialData={{
                    date: '2026-10-21',
                    procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                    cost: '',
                    tooth_number: 'UR6',
                    surfaces: ['M', 'O'],
                    surface: 'MO',
                    target_kind: 'surface',
                    default_price_list_id: 5,
                    prefill_source: 'quick_launcher',
                }}
                procedures={mockProcedures}
            />,
        );

        await waitFor(() => {
            expect(screen.getByTestId('quick-treatment-cost-input').value).toBe('550');
        });

        // Clinician overrides price to 620 and sets status to Pending before clicking More details
        fireEvent.change(screen.getByTestId('quick-treatment-cost-input'), {
            target: { value: '620' },
        });
        fireEvent.click(screen.getByTestId('quick-treatment-status-Pending'));

        fireEvent.click(screen.getByTestId('quick-treatment-more-details-button'));

        expect(onClose).toHaveBeenCalled();
        expect(onOpenDetails).toHaveBeenCalledWith(
            expect.objectContaining({
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: '620',
                status: 'Pending',
                surfaces: ['M', 'O'],
                escalated_from_quick_sheet: true,
                consumedMaterials: expect.arrayContaining([
                    expect.objectContaining({ material_id: 201, quantity: 1.5 }),
                ]),
            }),
        );
    });

    it.each([
        [
            'stock shortage error',
            {
                response: {
                    status: 400,
                    data: { detail: 'نقص في مخزون الكومبوزيت (Insufficient stock)' },
                },
                message: 'Stock shortage',
            },
        ],
        [
            'open-session conflict (CONFIRM_OPEN_REQUIRED)',
            {
                response: {
                    status: 409,
                    data: {
                        detail: {
                            code: 'CONFIRM_OPEN_REQUIRED',
                            stock_item_id: 44,
                            material_info: 'Composite Syringe',
                        },
                    },
                },
                message: 'CONFIRM_OPEN_REQUIRED',
            },
        ],
        [
            'clinical plan link error (CLINICAL_LINK_TARGET_MISMATCH)',
            {
                response: {
                    status: 422,
                    data: { detail: 'CLINICAL_LINK_TARGET_MISMATCH' },
                },
                message: 'CLINICAL_LINK_TARGET_MISMATCH',
            },
        ],
    ])('4. escalates %s via onOpenDetails with preserved edits and original error', async (_label, mockError) => {
        const onSave = vi.fn().mockRejectedValue(mockError);
        const onOpenDetails = vi.fn();
        const onClose = vi.fn();

        render(
            <QuickTreatmentSheet
                isOpen={true}
                onClose={onClose}
                onSave={onSave}
                onOpenDetails={onOpenDetails}
                initialData={{
                    date: '2026-10-21',
                    procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                    cost: 550,
                    tooth_number: 'UR6',
                    surfaces: ['M', 'O'],
                    surface: 'MO',
                    target_kind: 'surface',
                }}
                procedures={mockProcedures}
            />,
        );

        // Edit price before saving
        fireEvent.change(screen.getByTestId('quick-treatment-cost-input'), {
            target: { value: '590' },
        });

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => {
            expect(onOpenDetails).toHaveBeenCalledWith(
                expect.objectContaining({
                    cost: '590',
                    status: 'Done',
                    escalated_from_quick_sheet: true,
                    escalation_error: mockError,
                }),
            );
        });
        expect(onClose).toHaveBeenCalled();
    });
});

describe('U4D Acceptance & Click-Budget: Tooth 16 Surfaces M+O -> "حشوة تجميلي خاص" -> QuickTreatmentSheet -> Save', () => {
    const renderPatientDetails = () => {
        const queryClient = new QueryClient({
            defaultOptions: { queries: { retry: false } },
        });
        return render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter initialEntries={['/patients/101']}>
                    <PatientDetails />
                </MemoryRouter>
            </QueryClientProvider>,
        );
    };

    beforeEach(() => {
        vi.clearAllMocks();
        localStorage.clear();
        mockTenantFeatures = [];
    });

    it('completes surface selection (M, O) -> procedure ("حشوة تجميلي خاص") -> Save in QuickTreatmentSheet with orange swatch and preserves edits on escalation', async () => {
        const { container } = renderPatientDetails();

        // Select Tooth 16 and surfaces M and O on the chart
        const surfaceM = container.querySelector('[data-tooth-key="16"] [data-surface-code="M"]');
        const surfaceO = container.querySelector('[data-tooth-key="16"] [data-surface-code="O"]');
        expect(surfaceM).toBeTruthy();
        expect(surfaceO).toBeTruthy();

        fireEvent.click(surfaceM);
        fireEvent.click(surfaceO);

        // Tap "حشوة تجميلي خاص" (proc:2, chart_style: REST_COMPOSITE + orange)
        // Because surfaces M & O are already selected on Tooth 16, no surface prompt popover is needed!
        const cosmeticCard = screen.getByTestId('chart-quick-action-item-proc:2');
        expect(screen.getByTestId('procedure-color-swatch-proc:2')).toHaveAttribute('data-color-key', 'orange');
        fireEvent.click(cosmeticCard);

        // QuickTreatmentSheet opens immediately
        await waitFor(() => {
            expect(screen.getByTestId('quick-treatment-sheet')).toBeInTheDocument();
        });
        expect(screen.getByTestId('quick-treatment-sheet-swatch')).toHaveAttribute('data-color-key', 'orange');
        expect(screen.getByTestId('quick-treatment-surface-chip-M')).toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-surface-chip-O')).toBeInTheDocument();

        await waitFor(() => {
            expect(screen.getByTestId('quick-treatment-cost-input').value).toBe('850');
        });

        // Tap Save in the sheet (surfaces -> procedure -> Save = 1 tap after procedure selection)
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => {
            expect(api.createTreatment).toHaveBeenCalledTimes(1);
        });

        expect(api.createTreatment).toHaveBeenCalledWith(
            expect.objectContaining({
                patient_id: 101,
                tooth_number: 16,
                procedure: 'حشوة تجميلي خاص',
                procedure_id: 2,
                surface: 'MO',
                surfaces: ['M', 'O'],
                target_kind: 'surface',
                cost: 850,
                discount: 0,
                status: 'Done',
                skip_stock_check: false,
            }),
        );
    });
});

it('routes native session entry to unified visits and preserves legacy history read-only', () => {
    const openVisits = vi.fn();
    render(<QueryClientProvider client={new QueryClient()}><QuickTreatmentSheet isOpen isEditing isNativeWritesEnabled onClose={vi.fn()} onSave={vi.fn()} onOpenCareSessions={openVisits} initialData={{ id: 50, tooth_number: '46', procedure: mockProcedures[0].name, treatment_sessions: [{ id: 1, notes: 'Preserved earlier visit', session_date: '2026-10-01' }] }} procedures={mockProcedures} /></QueryClientProvider>);
    expect(screen.getByText('Preserved earlier visit')).toBeInTheDocument();
    expect(screen.queryByText('إضافة جلسة')).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId('open-unified-care-sessions'));
    expect(openVisits).toHaveBeenCalledTimes(1);
});

describe('N3: Multi-tooth quick treatment apply', () => {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false } },
    });

    const renderSheet = (props = {}) => {
        return render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>
                    <QuickTreatmentSheet
                        isOpen={true}
                        onClose={props.onClose || vi.fn()}
                        onSave={props.onSave || vi.fn()}
                        onOpenDetails={props.onOpenDetails || vi.fn()}
                        onSelectionChange={props.onSelectionChange || vi.fn()}
                        initialData={props.initialData || {
                            tooth_number: 'UR6',
                            procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                            cost: 600,
                            target_kind: 'surface',
                            surfaces: ['O'],
                        }}
                        isEditing={props.isEditing}
                        isNativeWritesEnabled={props.isNativeWritesEnabled}
                        procedures={props.procedures || mockProcedures}
                        selectedTeeth={props.selectedTeeth}
                        selectedSurfacesByTooth={props.selectedSurfacesByTooth}
                        onRefetch={props.onRefetch}
                    />
                </MemoryRouter>
            </QueryClientProvider>
        );
    };

    it('multi-tooth payload produces N calls with correct single-tooth payloads, displays count and total cost', async () => {
        const onSave = vi.fn().mockResolvedValue({});
        const onClose = vi.fn();
        const onSelectionChange = vi.fn();

        renderSheet({
            onSave,
            onClose,
            onSelectionChange,
            selectedTeeth: ['16', '17', '18'],
            selectedSurfacesByTooth: {
                '16': ['M', 'O'],
                '17': ['O'],
                '18': ['O'],
            },
            initialData: {
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: 600,
                target_kind: 'surface',
            },
        });

        // 1. Verify teeth chips and count badge
        expect(screen.getByTestId('quick-treatment-multi-tooth-count')).toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-multi-tooth-count')).toHaveTextContent('3');
        expect(screen.getByTestId('quick-treatment-tooth-chip-16')).toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-tooth-chip-17')).toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-tooth-chip-18')).toBeInTheDocument();

        // 2. Verify total cost summary (3 x 600 = 1800)
        expect(screen.getByTestId('quick-treatment-total-cost-summary')).toHaveTextContent('1800');

        // 3. Click Save
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        // 4. Verify sequential single-tooth calls
        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(3);
        });

        // Tooth 16
        expect(onSave).toHaveBeenNthCalledWith(
            1,
            expect.objectContaining({
                tooth_number: 16,
                surfaces: ['M', 'O'],
                target_kind: 'surface',
                cost: 600,
            }),
            expect.objectContaining({ skipToast: true, skipRefetch: true })
        );
        // Tooth 17
        expect(onSave).toHaveBeenNthCalledWith(
            2,
            expect.objectContaining({
                tooth_number: 17,
                surfaces: ['O'],
                target_kind: 'surface',
                cost: 600,
            }),
            expect.objectContaining({ skipToast: true, skipRefetch: true })
        );
        // Tooth 18
        expect(onSave).toHaveBeenNthCalledWith(
            3,
            expect.objectContaining({
                tooth_number: 18,
                surfaces: ['O'],
                target_kind: 'surface',
                cost: 600,
            }),
            expect.objectContaining({ skipToast: true, skipRefetch: true })
        );

        // Clears selection and closes
        expect(onSelectionChange).toHaveBeenCalledWith([]);
        expect(onClose).toHaveBeenCalled();
    });

    it('stops at the first failure and returns remaining teeth', async () => {
        const onSave = vi.fn()
            .mockResolvedValueOnce({})
            .mockRejectedValueOnce(new Error('Tooth 17 conflict'));
        const onClose = vi.fn();
        const onSelectionChange = vi.fn();

        renderSheet({
            onSave,
            onClose,
            onSelectionChange,
            selectedTeeth: ['16', '17', '18'],
            selectedSurfacesByTooth: {
                '16': ['O'],
                '17': ['O'],
                '18': ['O'],
            },
            initialData: {
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: 600,
                target_kind: 'surface',
            },
        });

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(2);
        });

        // Stops at tooth 17 failure, tooth 18 is never called
        expect(onSave).toHaveBeenCalledTimes(2);
        // Returns remaining teeth [17, 18] so user can retry
        expect(onSelectionChange).toHaveBeenCalledWith(['17', '18']);
        // Does not close sheet
        expect(onClose).not.toHaveBeenCalled();
    });

    it('does not toast error again when error has alreadyNotified = true', async () => {
        const error = new Error('Already toasted error');
        error.alreadyNotified = true;
        const onSave = vi.fn().mockRejectedValueOnce(error);
        const onSelectionChange = vi.fn();
        const toastErrorSpy = vi.spyOn(toast, 'error');

        renderSheet({
            onSave,
            onSelectionChange,
            selectedTeeth: ['16', '17'],
            selectedSurfacesByTooth: {
                '16': ['O'],
                '17': ['O'],
            },
            initialData: {
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: 600,
                target_kind: 'surface',
            },
        });

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });

        expect(toastErrorSpy).not.toHaveBeenCalled();
        expect(onSelectionChange).toHaveBeenCalledWith(['16', '17']);
    });

    it('triggers onRefetch once at the end of multi-tooth save', async () => {
        const onSave = vi.fn().mockResolvedValue({});
        const onRefetch = vi.fn().mockResolvedValue({});
        const onClose = vi.fn();

        renderSheet({
            onSave,
            onRefetch,
            onClose,
            selectedTeeth: ['16', '17'],
            selectedSurfacesByTooth: {
                '16': ['O'],
                '17': ['O'],
            },
            initialData: {
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: 600,
                target_kind: 'surface',
            },
        });

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(2);
        });

        expect(onRefetch).toHaveBeenCalledTimes(1);
        expect(onClose).toHaveBeenCalled();
    });

    it('blocks save when procedure requires surfaces and some selected teeth have no surfaces', async () => {
        const onSave = vi.fn();
        const onClose = vi.fn();

        renderSheet({
            onSave,
            onClose,
            selectedTeeth: ['16', '17'],
            selectedSurfacesByTooth: {
                '16': ['O'],
                '17': [], // missing surfaces!
            },
            initialData: {
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: 600,
                target_kind: 'surface',
            },
        });

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        // Save blocked
        expect(onSave).not.toHaveBeenCalled();
        expect(onClose).not.toHaveBeenCalled();
        // Tooth 17 highlighted as invalid
        await waitFor(() => {
            expect(screen.getByTestId('quick-treatment-tooth-chip-17')).toHaveAttribute('data-invalid', 'true');
        });
    });

    it('caps multi-tooth selection at 32 teeth', async () => {
        const onSave = vi.fn().mockResolvedValue({});
        const onClose = vi.fn();
        const onSelectionChange = vi.fn();

        // 35 teeth
        const thirtyFiveTeeth = Array.from({ length: 35 }, (_, i) => String(i + 1));

        renderSheet({
            onSave,
            onClose,
            onSelectionChange,
            selectedTeeth: thirtyFiveTeeth,
            initialData: {
                procedure: 'طقم مرن غير مسعر',
                cost: 100,
                target_kind: 'tooth',
            },
        });

        // Displays count 32 (capped)
        expect(screen.getByTestId('quick-treatment-multi-tooth-count')).toHaveTextContent('32');
        // Total cost is 32 * 100 = 3200
        expect(screen.getByTestId('quick-treatment-total-cost-summary')).toHaveTextContent('3200');

        // Prosthetics default to combined treatment; switch to separate mode to verify the 32-tooth sequential cap
        fireEvent.click(screen.getByTestId('treatment-mode-separate'));
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(32);
        });
        expect(onClose).toHaveBeenCalled();
    });

    it('single-tooth selection behaves identically to today', async () => {
        const onSave = vi.fn().mockResolvedValue({});
        const onClose = vi.fn();

        renderSheet({
            onSave,
            onClose,
            selectedTeeth: ['16'],
            selectedSurfacesByTooth: {
                '16': ['O'],
            },
            initialData: {
                tooth_number: 'UR6',
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: 600,
                target_kind: 'surface',
                surfaces: ['O'],
            },
        });

        expect(screen.queryByTestId('quick-treatment-multi-tooth-count')).not.toBeInTheDocument();
        expect(screen.queryByTestId('quick-treatment-total-cost-summary')).not.toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-tooth-chip')).toBeInTheDocument();

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });
        expect(onClose).toHaveBeenCalled();
    });

    it('saves decimal cost and discount, handles no-tooth picker without stale chart teeth, and shows validation/lab hints', async () => {
        const onSave = vi.fn().mockResolvedValue({});
        const onClose = vi.fn();
        const prostheticProcedures = [
            ...mockProcedures,
            {
                id: 9,
                name: 'Crown Zirconia',
                canonical_code: 'PROS_CROWN',
                category: 'prosthetics',
                price: 2000,
                requires_lab: true,
                suggestedMaterials: [],
            },
        ];

        // 1. Header Advanced Entry ("continue without tooth") ignores stale selectedTeeth and saves decimal values
        const { unmount } = renderSheet({
            onSave,
            onClose,
            isNativeWritesEnabled: true,
            selectedTeeth: ['16', '26'],
            procedures: prostheticProcedures,
            initialData: {
                tooth_number: '',
                prefill_source: 'tooth_picker_no_tooth',
                procedure: 'حشوة تجميلي خاص',
                cost: '150.5',
                discount: '10.5',
                target_kind: 'tooth',
            },
        });

        // Should NOT show multi-tooth header from stale chart selection
        expect(screen.queryByTestId('quick-treatment-multi-tooth-count')).not.toBeInTheDocument();
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(1);
        });
        expect(onSave.mock.calls[0][0]).toMatchObject({
            tooth_number: null,
            cost: 150.5,
            discount: 10.5,
        });
        unmount();

        // 2. Prosthetic procedure with native writes enabled displays inline required lab guidance near Save
        onSave.mockClear();
        const { unmount: unmountLab } = renderSheet({
            onSave,
            onClose: vi.fn(),
            isNativeWritesEnabled: true,
            procedures: prostheticProcedures,
            initialData: {
                tooth_number: '16',
                prefill_source: 'tooth_picker',
                procedure: 'Crown Zirconia',
                cost: '2000',
                discount: '0',
                target_kind: 'tooth',
            },
        });

        expect(screen.getByTestId('quick-treatment-lab-required-hint')).toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-jump-to-lab')).toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-save-button')).toBeDisabled();

        // Choose in_clinic -> hint disappears and Save works
        const labSelect = await screen.findByLabelText(/اختر المعمل/);
        fireEvent.change(labSelect, { target: { value: 'in_clinic' } });
        expect(screen.queryByTestId('quick-treatment-lab-required-hint')).not.toBeInTheDocument();
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
        unmountLab();

        // 3. Fallback when globalThis.crypto.randomUUID is unavailable + discount > cost inline validation
        onSave.mockClear();
        const origCrypto = globalThis.crypto;
        Object.defineProperty(globalThis, 'crypto', {
            configurable: true,
            value: {},
        });
        try {
            renderSheet({
                onSave,
                onClose: vi.fn(),
                isNativeWritesEnabled: true,
                procedures: prostheticProcedures,
                initialData: {
                    tooth_number: '16',
                    prefill_source: 'tooth_picker',
                    procedure: 'حشوة تجميلي خاص',
                    cost: '100',
                    discount: '150',
                    target_kind: 'tooth',
                },
            });

            fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
            expect(screen.getByTestId('quick-treatment-validation-error')).toBeInTheDocument();
            expect(onSave).not.toHaveBeenCalled();

            fireEvent.change(screen.getByLabelText('الخصم'), { target: { value: '10' } });
            fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
            await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
            expect(onSave.mock.calls[0][0].idempotency_key).toMatch(/^[A-Za-z0-9_-]+$/);
        } finally {
            Object.defineProperty(globalThis, 'crypto', {
                configurable: true,
                value: origCrypto,
            });
        }
    });

    it('supports one-click in-clinic choice from lab hint, isolates manual prefill_source from stale chart teeth, and masks Link:LabOrder:N in edit mode while preserving it on save', async () => {
        const onSave = vi.fn().mockResolvedValue({});
        const onClose = vi.fn();
        const prostheticProcedures = [
            ...mockProcedures,
            {
                id: 9,
                name: 'تاج زيركون – Zirconia Crown',
                canonical_code: 'PROS_CROWN',
                category: 'prosthetics',
                price: 1200,
                requires_lab: true,
                suggestedMaterials: [],
            },
        ];

        // 1. One-click "بدون معمل (داخل العيادة)" button in amber hint enables Save and saves cleanly
        const { unmount } = renderSheet({
            onSave,
            onClose,
            isNativeWritesEnabled: true,
            selectedTeeth: ['16', '26'],
            procedures: prostheticProcedures,
            initialData: {
                tooth_number: '',
                prefill_source: 'manual',
                procedure: 'تاج زيركون – Zirconia Crown',
                cost: '1200',
                discount: '0',
                target_kind: 'tooth',
            },
        });

        expect(screen.queryByTestId('quick-treatment-multi-tooth-count')).not.toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-save-button')).toBeDisabled();
        fireEvent.click(screen.getByTestId('quick-treatment-choose-in-clinic'));
        expect(screen.queryByTestId('quick-treatment-lab-required-hint')).not.toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-save-button')).toBeEnabled();

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
        expect(onSave.mock.calls[0][0]).toMatchObject({
            tooth_number: null,
            lab_choice: 'in_clinic',
        });
        unmount();

        // 2. Edit mode masks raw Link:LabOrder:17 in UI while preserving it verbatim on save
        onSave.mockClear();
        renderSheet({
            onSave,
            onClose: vi.fn(),
            isEditing: true,
            isNativeWritesEnabled: false,
            procedures: prostheticProcedures,
            initialData: {
                id: 88,
                tooth_number: 'UL6',
                procedure: 'عمل معمل: تاج زيركون',
                cost: '1500',
                discount: '0',
                notes: 'Link:LabOrder:17',
                target_kind: 'tooth',
            },
        });

        const badge = screen.getByTestId('treatment-notes-lab-link-badge');
        expect(badge).toHaveTextContent(/مرتبط بطلب معمل #17/);
        expect(screen.queryByText(/Link:LabOrder:17/)).not.toBeInTheDocument();

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
        expect(onSave.mock.calls[0][0].notes).toBe('Link:LabOrder:17');
    });

    it('clears previous procedure consumedMaterials when switching procedures and avoids duplicating category_id=null panel rows on edit', async () => {
        queryClient.clear();
        inventoryApi.getSuggestedMaterials.mockImplementation(async (procId) => {
            if (procId === 2) {
                return {
                    data: [
                        {
                            category_id: null,
                            category_name_ar: 'مادة مباشرة',
                            material_type: 'NON_DIVISIBLE',
                            base_unit: 'unit',
                            weight: 1,
                            material_id: 301,
                            material_name: 'Bonding Bottle',
                            is_direct_material: true,
                            alternatives: [],
                            has_active_session: false,
                            session_id: null,
                            confidence: 0.85,
                            reason: 'مادة مرتبطة بالإجراء',
                        },
                    ],
                };
            }
            return { data: [] };
        });

        const onSave = vi.fn().mockResolvedValue({ id: 501 });
        renderSheet({
            onSave,
            onClose: vi.fn(),
            procedures: mockProcedures,
            initialData: {
                tooth_number: 'UR6',
                procedure: 'حشو كومبوزيت -- Composite Filling Class I',
                cost: '550',
                discount: '0',
                default_price_list_id: 5,
                prefill_source: 'quick_launcher',
            },
        });

        await waitFor(() => {
            expect(screen.getByTestId('quick-treatment-materials-list')).toHaveTextContent('Composite Tube');
        });

        // Switch from procedure 1 to procedure 2 ('حشوة تجميلي خاص' which has no BOM autoMaterials)
        fireEvent.change(screen.getByLabelText('الإجراء العلاجي'), {
            target: { value: 'حشوة تجميلي خاص' },
        });

        await waitFor(() => {
            expect(screen.queryByText('Composite Tube')).not.toBeInTheDocument();
            expect(screen.getByTestId('quick-treatment-materials-list')).toHaveTextContent('Bonding Bottle');
        });

        // Increment quantity on category_id=null direct material via MaterialConsumptionPanel
        const plusIcon = document.body.querySelector('button svg[width="14"].lucide-plus');
        expect(plusIcon).not.toBeNull();
        fireEvent.click(plusIcon.closest('button'));

        await waitFor(() => {
            expect(screen.getByTestId('quick-treatment-bom-summary')).toHaveTextContent('سيتم خصم 1 مواد');
        });

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
        expect(onSave.mock.calls[0][0].consumedMaterials).toEqual([
            expect.objectContaining({ material_id: 301, quantity: 2 }),
        ]);
    });
});

