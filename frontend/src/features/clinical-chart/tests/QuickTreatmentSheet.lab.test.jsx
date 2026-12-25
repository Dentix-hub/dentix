import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import QuickTreatmentSheet from '../components/QuickTreatmentSheet';
import * as api from '@/api';

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback, options) => {
            const template = typeof fallback === 'string' ? fallback : key;
            if (!options || typeof options !== 'object') return template;
            return template.replace(/\{\{(\w+)\}\}/g, (_, k) => (options[k] != null ? String(options[k]) : `{{${k}}}`));
        },
        i18n: { language: 'ar', changeLanguage: vi.fn() },
    }),
}));

vi.mock('@/api', () => ({
    getQuickProcedures: vi.fn(),
    getPriceLists: vi.fn(),
    getQuickPriceLists: vi.fn(),
    getLaboratories: vi.fn(),
    getPatientDiagnosisHistory: vi.fn(),
    getMaterialEstimates: vi.fn(),
    createLabPayment: vi.fn(),
    createMultiToothTreatment: vi.fn(),
    evaluateMedicalAlerts: vi.fn(),
    confirmMedicalAlert: vi.fn(),
    getPatientTreatments: vi.fn(),
    getPatientLabOrders: vi.fn(),
    getPatientPayments: vi.fn(),
    createLabOrder: vi.fn(),
    updateLabOrder: vi.fn(),
    deleteLabOrder: vi.fn(),
}));

vi.mock('@/api/inventory', () => ({
    getStockSummary: vi.fn().mockResolvedValue({ data: [] }),
    getMaterials: vi.fn().mockResolvedValue({ data: [] }),
    getActiveSessions: vi.fn().mockResolvedValue({ data: [] }),
    getTreatmentMaterials: vi.fn().mockResolvedValue({ data: [] }),
}));

vi.mock('@/shared/ui', () => ({
    toast: Object.assign(vi.fn(), {
        error: vi.fn(),
        success: vi.fn(),
        dismiss: vi.fn(),
    }),
}));

const mockLaboratories = [
    { id: 1, name: 'Dental Art Lab' },
    { id: 2, name: 'Apex Ceramics' },
];

const defaultInitialData = {
    id: 42,
    patient_id: 10,
    doctor_id: 2,
    tooth_number: '16',
    diagnosis: 'Caries',
    procedure: 'Crown Zirconia',
    cost: '1500',
    discount: '0',
    status: 'Done',
    notes: 'Lab crown preparation',
    consumedMaterials: [],
};

const procedures = [
    { id: 1, name: 'Crown Zirconia', category: 'prosthetics', price: 1500, suggestedMaterials: [] },
];

function renderSheet(overrides = {}) {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    return render(
        <QueryClientProvider client={queryClient}>
            <QuickTreatmentSheet
                isOpen={true}
                onClose={vi.fn()}
                initialData={defaultInitialData}
                procedures={procedures}
                onSave={vi.fn().mockResolvedValue(undefined)}
                {...overrides}
            />
        </QueryClientProvider>
    );
}

describe('QuickTreatmentSheet Lab Cost & Payment UI (L4)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        api.getLaboratories.mockResolvedValue({ data: mockLaboratories });
        api.getPatientLabOrders.mockResolvedValue({ data: [] });
        api.createLabPayment.mockResolvedValue({ data: { id: 777 } });
    });

    it('requires an explicit choice and omits lab fields for in-clinic work', async () => {
        const onSave = vi.fn().mockResolvedValue(undefined);
        renderSheet({ isNativeWritesEnabled: true, onSave, procedures: [{ ...procedures[0], requires_lab: true }] });
        const select = await screen.findByLabelText(/quick_treatment_sheet.lab_select|اختر المعمل/i);
        const save = screen.getByTestId('quick-treatment-save-button');
        expect(save).toBeDisabled();
        fireEvent.change(select, { target: { value: 'in_clinic' } });
        expect(screen.queryByLabelText(/quick_treatment_sheet.lab_cost_label|تكلفة المعمل/i)).toBeNull();
        fireEvent.click(save);
        await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
        expect(onSave.mock.calls[0][0]).toMatchObject({ lab_choice: 'in_clinic', idempotency_key: expect.any(String) });
        expect(onSave.mock.calls[0][0].lab_order).toBeUndefined();
    });

    it('renders lab cost and shows paid_now only when cost > 0 with accounting note', async () => {
        renderSheet();

        // Lab Cost input exists
        const costInput = await screen.findByLabelText(/quick_treatment_sheet.lab_cost_label|تكلفة المعمل/i);
        expect(costInput).toBeInTheDocument();

        // paid_now input is not visible when cost is 0 / empty
        expect(screen.queryByLabelText(/quick_treatment_sheet.paid_now_label|دفعت الآن/i)).toBeNull();

        // Enter cost 600
        fireEvent.change(costInput, { target: { value: '600' } });

        // Now paid_now input is rendered
        const paidNowInput = await screen.findByLabelText(/quick_treatment_sheet.paid_now_label|دفعت الآن/i);
        expect(paidNowInput).toBeInTheDocument();

        // Accounting note is rendered
        expect(screen.getByText(/التكلفة بتتسجل مديونية على المعمل/i)).toBeInTheDocument();

        // Enter paid_now > cost (700) -> inline error
        fireEvent.change(paidNowInput, { target: { value: '700' } });
        expect(screen.getByText(/المبلغ المدفوع الآن لا يمكن أن يتجاوز تكلفة الطلب/i)).toBeInTheDocument();
    });

    it('renders read-only lab order details with payment status chip and records inline payment when linkedLabOrder exists', async () => {
        const mockLinkedOrder = {
            id: 88,
            treatment_id: 42,
            laboratory_id: 1,
            cost: 800,
            paid_amount: 300,
            remaining_amount: 500,
            payment_status: 'partial',
            status: 'in_progress',
        };

        api.getPatientLabOrders.mockResolvedValue({ data: [mockLinkedOrder] });

        renderSheet();

        // Verify both status chips rendered: order status + payment status
        expect(await screen.findByText('قيد التنفيذ')).toBeInTheDocument();
        expect(await screen.findByText('جزئي')).toBeInTheDocument();

        // Verify read-only values
        expect(screen.getByText('800')).toBeInTheDocument();
        expect(screen.getByText('300')).toBeInTheDocument();
        expect(screen.getByText('500')).toBeInTheDocument();

        // Click تسجيل دفعة button to toggle inline payment form
        const togglePayBtn = screen.getByRole('button', { name: /quick_treatment_sheet.record_payment|تسجيل دفعة/i });
        fireEvent.click(togglePayBtn);

        // Form appears: amount input pre-filled with remaining (500)
        const payAmountInput = await screen.findByLabelText(/labs.details.payments.form.amount|المبلغ/i);
        expect(payAmountInput.value).toBe('500');

        // Submit payment
        const submitPayBtn = screen.getByRole('button', { name: /تسجيل الدفعة|quick_treatment_sheet.record_payment/i });
        fireEvent.click(submitPayBtn);

        await waitFor(() => {
            expect(api.createLabPayment).toHaveBeenCalledTimes(1);
        });

        expect(api.createLabPayment).toHaveBeenCalledWith(1, expect.objectContaining({
            amount: 500,
            lab_order_id: 88,
        }));
    });

    it('defaults multi-tooth prosthetic to combined treatment + single shared lab order via onSaveMultiTooth', async () => {
        const onSave = vi.fn().mockResolvedValue(undefined);
        const onSaveMultiTooth = vi.fn().mockResolvedValue({ data: { treatments: [], lab_order: { id: 301 } } });
        const onClose = vi.fn();
        const onSelectionChange = vi.fn();

        renderSheet({
            isNativeWritesEnabled: true,
            selectedTeeth: ['16', '14', '15'],
            initialData: {
                patient_id: 10,
                doctor_id: 2,
                diagnosis: 'Missing tooth',
                procedure: 'Bridge',
                cost: '2000',
                discount: '500',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 2, name: 'Bridge', category: 'prosthetics', price: 2000, requires_lab: true, suggestedMaterials: [] },
            ],
            onSave,
            onSaveMultiTooth,
            onClose,
            onSelectionChange,
        });

        expect(await screen.findByTestId('multi-tooth-treatment-mode-toggle')).toBeInTheDocument();
        expect(screen.getByTestId('treatment-mode-combined')).toHaveAttribute('aria-pressed', 'true');

        const labSelect = await screen.findByLabelText(/quick_treatment_sheet.lab_select|اختر المعمل/i);
        fireEvent.change(labSelect, { target: { value: '1' } });

        expect(await screen.findByTestId('lab-order-combined-auto-note')).toBeInTheDocument();
        expect(screen.queryByTestId('lab-order-mode-toggle')).toBeNull();

        const costInput = screen.getByLabelText(/إجمالي تكلفة المعمل للتركيبة/i);
        fireEvent.change(costInput, { target: { value: '1800' } });
        const paidNowInput = await screen.findByLabelText(/quick_treatment_sheet.paid_now_label|دفعت الآن/i);
        fireEvent.change(paidNowInput, { target: { value: '600' } });

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => {
            expect(onSaveMultiTooth).toHaveBeenCalledTimes(1);
        });
        expect(onSave).not.toHaveBeenCalled();
        expect(onSaveMultiTooth.mock.calls[0][0]).toMatchObject({
            patient_id: 10,
            procedure: 'Bridge',
            combine_treatment: true,
            cost: 6000,
            discount: 500,
            lab_choice: 'external_lab',
            teeth: [
                expect.objectContaining({ tooth_number: 16 }),
                expect.objectContaining({ tooth_number: 14 }),
                expect.objectContaining({ tooth_number: 15 }),
            ],
            lab_order: expect.objectContaining({
                laboratory_id: 1,
                work_type: 'Bridge',
                tooth_number: '14, 15, 16',
                cost: 1800,
                paid_now: 600,
                price_to_patient: 0,
            }),
        });
        expect(onSelectionChange).toHaveBeenCalledWith([]);
        expect(onClose).toHaveBeenCalled();
    });

    it('defaults combined in-clinic bridge to single combined treatment with total cost', async () => {
        const onSave = vi.fn().mockResolvedValue(undefined);
        const onSaveMultiTooth = vi.fn().mockResolvedValue({ data: { treatments: [{}] } });

        renderSheet({
            isNativeWritesEnabled: true,
            selectedTeeth: ['14', '15', '16'],
            initialData: {
                patient_id: 10,
                doctor_id: 2,
                procedure: 'Bridge',
                cost: '1500',
                discount: '0',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 2, name: 'Bridge', category: 'prosthetics', price: 1500, requires_lab: true, suggestedMaterials: [] },
            ],
            onSave,
            onSaveMultiTooth,
        });

        const labSelect = await screen.findByLabelText(/quick_treatment_sheet.lab_select|اختر المعمل/i);
        fireEvent.change(labSelect, { target: { value: 'in_clinic' } });
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => expect(onSaveMultiTooth).toHaveBeenCalledTimes(1));
        expect(onSave).not.toHaveBeenCalled();
        expect(onSaveMultiTooth.mock.calls[0][0]).toMatchObject({
            combine_treatment: true,
            cost: 4500,
            lab_choice: 'in_clinic',
        });
        expect(onSaveMultiTooth.mock.calls[0][0].lab_order).toBeUndefined();
    });

    it('hides combine toggle for non-prosthetic procedure and saves separately per tooth', async () => {
        const onSave = vi.fn().mockResolvedValue(undefined);
        const onSaveMultiTooth = vi.fn().mockResolvedValue(undefined);

        renderSheet({
            selectedTeeth: ['14', '15'],
            initialData: {
                patient_id: 10,
                doctor_id: 2,
                procedure: 'Composite Filling',
                cost: '500',
                discount: '0',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 3, name: 'Composite Filling', category: 'restorative', price: 500, requires_lab: false, suggestedMaterials: [] },
            ],
            onSave,
            onSaveMultiTooth,
        });

        await waitFor(() => expect(screen.queryByTestId('multi-tooth-treatment-mode-toggle')).toBeNull());
        expect(screen.queryByTestId('multi-tooth-separate-only-note')).toBeNull();
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2));
        expect(onSaveMultiTooth).not.toHaveBeenCalled();
    });

    it('supports lump-sum total pricing for combined bridge without multiplying by tooth count', async () => {
        const onSave = vi.fn().mockResolvedValue(undefined);
        const onSaveMultiTooth = vi.fn().mockResolvedValue({ data: { treatments: [{}] } });

        renderSheet({
            isNativeWritesEnabled: true,
            selectedTeeth: ['14', '15', '16'],
            initialData: {
                patient_id: 10,
                doctor_id: 2,
                procedure: 'Bridge',
                cost: '5000',
                discount: '5000',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 2, name: 'Bridge', canonical_code: 'PROS_BRIDGE', category: 'prosthetics', price: 2000, requires_lab: true, suggestedMaterials: [] },
            ],
            onSave,
            onSaveMultiTooth,
        });

        expect(await screen.findByTestId('combined-pricing-mode-toggle')).toBeInTheDocument();
        fireEvent.click(screen.getByTestId('pricing-mode-lump-sum'));
        expect(screen.getByTestId('pricing-mode-lump-sum')).toHaveAttribute('aria-pressed', 'true');
        expect(screen.getByTestId('quick-treatment-total-cost-summary')).toHaveTextContent('5000.00');

        const labSelect = await screen.findByLabelText(/quick_treatment_sheet.lab_select|اختر المعمل/i);
        fireEvent.change(labSelect, { target: { value: 'in_clinic' } });
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => expect(onSaveMultiTooth).toHaveBeenCalledTimes(1));
        expect(onSaveMultiTooth.mock.calls[0][0]).toMatchObject({
            combine_treatment: true,
            cost: 5000,
            discount: 5000,
            lab_choice: 'in_clinic',
        });
    });

    it('keeps multi-tooth Crown treatments separate while defaulting lab order to combined', async () => {
        const onSave = vi.fn().mockResolvedValue(undefined);
        const onSaveMultiTooth = vi.fn().mockResolvedValue({ data: { treatments: [], lab_order: { id: 401 } } });

        renderSheet({
            isNativeWritesEnabled: true,
            selectedTeeth: ['14', '15', '16'],
            initialData: {
                patient_id: 10,
                doctor_id: 2,
                procedure: 'Crown Zirconia',
                cost: '2000',
                discount: '0',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 1, name: 'Crown Zirconia', canonical_code: 'PROS_CROWN', category: 'prosthetics', price: 2000, requires_lab: true, suggestedMaterials: [] },
            ],
            onSave,
            onSaveMultiTooth,
        });

        expect(await screen.findByTestId('multi-tooth-separate-only-note')).toBeInTheDocument();
        expect(screen.queryByTestId('multi-tooth-treatment-mode-toggle')).toBeNull();
        expect(screen.queryByTestId('combined-pricing-mode-toggle')).toBeNull();

        const labSelect = await screen.findByLabelText(/quick_treatment_sheet.lab_select|اختر المعمل/i);
        fireEvent.change(labSelect, { target: { value: '1' } });
        expect(await screen.findByTestId('lab-order-mode-toggle')).toBeInTheDocument();
        expect(screen.getByTestId('lab-order-mode-combined')).toHaveAttribute('aria-pressed', 'true');

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => expect(onSaveMultiTooth).toHaveBeenCalledTimes(1));
        expect(onSaveMultiTooth.mock.calls[0][0]).toMatchObject({
            combine_treatment: false,
            cost: 2000,
            lab_choice: 'external_lab',
            lab_order: expect.objectContaining({
                laboratory_id: 1,
                tooth_number: '14, 15, 16',
            }),
        });
    });

    it('switches multi-tooth Crown lab mode to separate and calls onSave once per tooth', async () => {
        const onSave = vi.fn().mockResolvedValue(undefined);
        const onSaveMultiTooth = vi.fn().mockResolvedValue(undefined);

        renderSheet({
            isNativeWritesEnabled: true,
            selectedTeeth: ['14', '15', '16'],
            initialData: {
                patient_id: 10,
                doctor_id: 2,
                procedure: 'Crown Zirconia',
                cost: '2000',
                discount: '0',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 1, name: 'Crown Zirconia', canonical_code: 'PROS_CROWN', category: 'prosthetics', price: 2000, requires_lab: true, suggestedMaterials: [] },
            ],
            onSave,
            onSaveMultiTooth,
        });

        const labSelect = await screen.findByLabelText(/quick_treatment_sheet.lab_select|اختر المعمل/i);
        fireEvent.change(labSelect, { target: { value: '1' } });
        fireEvent.click(await screen.findByTestId('lab-order-mode-separate'));
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => expect(onSave).toHaveBeenCalledTimes(3));
        expect(onSaveMultiTooth).not.toHaveBeenCalled();
    });

    it('switches to separate treatment + separate lab order and calls onSave once per tooth', async () => {
        const onSave = vi.fn().mockResolvedValue(undefined);
        const onSaveMultiTooth = vi.fn().mockResolvedValue(undefined);

        renderSheet({
            isNativeWritesEnabled: true,
            selectedTeeth: ['14', '15', '16'],
            initialData: {
                patient_id: 10,
                doctor_id: 2,
                procedure: 'Bridge',
                cost: '2000',
                discount: '0',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 2, name: 'Bridge', category: 'prosthetics', price: 2000, requires_lab: true, suggestedMaterials: [] },
            ],
            onSave,
            onSaveMultiTooth,
        });

        fireEvent.click(await screen.findByTestId('treatment-mode-separate'));
        const labSelect = await screen.findByLabelText(/quick_treatment_sheet.lab_select|اختر المعمل/i);
        fireEvent.change(labSelect, { target: { value: '1' } });
        fireEvent.click(await screen.findByTestId('lab-order-mode-separate'));
        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));

        await waitFor(() => {
            expect(onSave).toHaveBeenCalledTimes(3);
        });
        expect(onSaveMultiTooth).not.toHaveBeenCalled();
    });

    it('matches shared multi-tooth lab order when editing sibling tooth 15', async () => {
        const sharedOrder = {
            id: 91,
            treatment_id: 41,
            laboratory_id: 1,
            laboratory_name: 'Dental Art Lab',
            work_type: 'Bridge',
            tooth_number: '14, 15, 16',
            cost: 1800,
            paid_amount: 600,
            remaining_amount: 1200,
            payment_status: 'partial',
            status: 'in_progress',
        };
        api.getPatientLabOrders.mockResolvedValue({ data: [sharedOrder] });

        renderSheet({
            isEditing: true,
            initialData: {
                id: 42,
                patient_id: 10,
                doctor_id: 2,
                tooth_number: '15',
                procedure: 'Bridge',
                lab_choice: 'external_lab',
                cost: '2000',
                discount: '0',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 2, name: 'Bridge', category: 'prosthetics', price: 2000, requires_lab: true, suggestedMaterials: [] },
            ],
        });

        expect(await screen.findByText('#91')).toBeInTheDocument();
        expect(screen.getByText(/الأسنان: 14, 15, 16/)).toBeInTheDocument();
        expect(screen.getByText('1800')).toBeInTheDocument();
        expect(screen.getByText('1200')).toBeInTheDocument();
        expect(screen.getByText('جزئي')).toBeInTheDocument();
    });

    it('editing combined treatment shows all tooth chips and preserves tooth_numbers without multiplying cost', async () => {
        const onSave = vi.fn().mockResolvedValue(undefined);
        api.getPatientLabOrders.mockResolvedValue({ data: [] });

        renderSheet({
            isEditing: true,
            isNativeWritesEnabled: true,
            initialData: {
                id: 55,
                patient_id: 10,
                doctor_id: 2,
                tooth_number: '14',
                tooth_numbers: '14, 15, 16',
                procedure: 'Bridge',
                lab_choice: 'in_clinic',
                cost: '6000',
                discount: '0',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 2, name: 'Bridge', category: 'prosthetics', price: 2000, requires_lab: true, suggestedMaterials: [] },
            ],
            onSave,
        });

        expect(await screen.findByTestId('quick-treatment-editing-combined-badge')).toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-tooth-chip-14')).toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-tooth-chip-15')).toBeInTheDocument();
        expect(screen.getByTestId('quick-treatment-tooth-chip-16')).toBeInTheDocument();

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
        expect(onSave.mock.calls[0][0]).toMatchObject({
            tooth_numbers: '14, 15, 16',
            cost: 6000,
        });
    });

    it('defaults midline bridge roles in anatomical arch order, allows role toggles, and previews prescription', async () => {
        const onSaveMultiTooth = vi.fn().mockResolvedValue({ data: { treatments: [] } });
        api.getPatientLabOrders.mockResolvedValue({ data: [] });

        renderSheet({
            isNativeWritesEnabled: true,
            selectedTeeth: ['12', '11', '21', '22'],
            initialData: {
                patient_id: 10,
                doctor_id: 2,
                procedure: 'Fixed Bridge',
                cost: '2000',
                discount: '0',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 2, name: 'Fixed Bridge', canonical_code: 'PROS_BRIDGE', category: 'prosthetics', price: 2000, requires_lab: true, suggestedMaterials: [] },
            ],
            onSaveMultiTooth,
        });

        expect(await screen.findByTestId('bridge-role-picker')).toBeInTheDocument();
        // Anatomical order: 12 (outer) = abutment, 11/21 (inner) = pontic, 22 (outer) = abutment
        expect(screen.getByTestId('bridge-role-12-abutment')).toHaveAttribute('aria-pressed', 'true');
        expect(screen.getByTestId('bridge-role-11-pontic')).toHaveAttribute('aria-pressed', 'true');
        expect(screen.getByTestId('bridge-role-21-pontic')).toHaveAttribute('aria-pressed', 'true');
        expect(screen.getByTestId('bridge-role-22-abutment')).toHaveAttribute('aria-pressed', 'true');

        // Toggle tooth 22 to retainer
        fireEvent.click(screen.getByTestId('bridge-role-22-retainer'));
        expect(screen.getByTestId('bridge-role-22-retainer')).toHaveAttribute('aria-pressed', 'true');

        // Select external lab and verify live prescription preview
        const labSelect = await screen.findByLabelText(/quick_treatment_sheet.lab_select|اختر المعمل/i);
        fireEvent.change(labSelect, { target: { value: '1' } });
        expect(await screen.findByTestId('lab-bridge-prescription-preview'))
            .toHaveTextContent('12 (Abutment), 11 (Pontic), 21 (Pontic), 22 (Retainer)');

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => expect(onSaveMultiTooth).toHaveBeenCalledTimes(1));
        expect(onSaveMultiTooth.mock.calls[0][0]).toMatchObject({
            combine_treatment: true,
            target_roles: {
                '12': 'abutment',
                '11': 'pontic',
                '21': 'pontic',
                '22': 'retainer',
            },
        });
        expect(onSaveMultiTooth.mock.calls[0][0].teeth).toEqual(
            expect.arrayContaining([
                expect.objectContaining({ tooth_number: 12, target_role: 'abutment' }),
                expect.objectContaining({ tooth_number: 11, target_role: 'pontic' }),
                expect.objectContaining({ tooth_number: 21, target_role: 'pontic' }),
                expect.objectContaining({ tooth_number: 22, target_role: 'retainer' }),
            ])
        );
    });

    it('supports post-save combined bridge tooth add/remove and role editing', async () => {
        const onSave = vi.fn().mockResolvedValue(undefined);
        api.getPatientLabOrders.mockResolvedValue({ data: [] });

        renderSheet({
            isEditing: true,
            isNativeWritesEnabled: true,
            initialData: {
                id: 88,
                patient_id: 10,
                doctor_id: 2,
                tooth_number: '14',
                tooth_numbers: '14, 15, 16',
                target_roles: { '14': 'abutment', '15': 'pontic', '16': 'abutment' },
                procedure: 'Fixed Bridge',
                lab_choice: 'in_clinic',
                cost: '6000',
                discount: '0',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 2, name: 'Fixed Bridge', canonical_code: 'PROS_BRIDGE', category: 'prosthetics', price: 2000, requires_lab: true, suggestedMaterials: [] },
            ],
            onSave,
        });

        fireEvent.click(await screen.findByTestId('edit-combined-remove-tooth-16'));
        fireEvent.change(screen.getByTestId('edit-combined-add-tooth-input'), { target: { value: 'UR7' } });
        fireEvent.click(screen.getByTestId('edit-combined-add-tooth-btn'));
        fireEvent.click(screen.getByTestId('bridge-role-17-retainer'));

        fireEvent.click(screen.getByTestId('quick-treatment-save-button'));
        await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
        expect(onSave.mock.calls[0][0]).toMatchObject({
            tooth_numbers: '14, 15, 17',
            target_roles: {
                '14': 'abutment',
                '15': 'pontic',
                '17': 'retainer',
            },
        });
    });

    it('hides bridge role picker for PROS_DENTURE', async () => {
        api.getPatientLabOrders.mockResolvedValue({ data: [] });
        renderSheet({
            isNativeWritesEnabled: true,
            selectedTeeth: ['14', '15', '16'],
            initialData: {
                patient_id: 10,
                doctor_id: 2,
                procedure: 'Removable Denture',
                cost: '1000',
                discount: '0',
                status: 'Done',
                consumedMaterials: [],
            },
            procedures: [
                { id: 3, name: 'Removable Denture', canonical_code: 'PROS_DENTURE', category: 'prosthetics', price: 1000, requires_lab: true, suggestedMaterials: [] },
            ],
        });
        expect(await screen.findByTestId('multi-tooth-treatment-mode-toggle')).toBeInTheDocument();
        expect(screen.queryByTestId('bridge-role-picker')).toBeNull();
    });
});
