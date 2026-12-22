import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import LabOrdersTab from './LabOrdersTab';
import * as api from '@/api';
import { toast } from '@/shared/ui';

vi.mock('@/api', () => ({
    getPatientLabOrders: vi.fn(),
    getLaboratories: vi.fn(),
    getPatientTreatments: vi.fn(),
    createLabOrder: vi.fn(),
    updateLabOrder: vi.fn(),
    deleteLabOrder: vi.fn(),
    createLabPayment: vi.fn(),
}));

vi.mock('@/shared/ui', async (importOriginal) => {
    const actual = await importOriginal();
    return {
        ...actual,
        toast: {
            error: vi.fn(),
            success: vi.fn(),
            info: vi.fn(),
        },
    };
});

vi.mock('react-i18next', () => ({
    useTranslation: () => ({
        t: (key, fallback, options) => {
            const template = typeof fallback === 'string' ? fallback : key;
            if (!options || typeof options !== 'object') return template;
            return template.replace(/\{\{(\w+)\}\}/g, (_, k) => (options[k] != null ? String(options[k]) : `{{${k}}}`));
        },
    }),
}));

const mockLabs = [
    { id: 1, name: 'Dental Art Lab' },
    { id: 2, name: 'Apex Ceramics' },
];

const mockTreatments = [
    { id: 42, procedure: 'Crown PFM', tooth_number: 16 },
    { id: 43, procedure: 'Composite Filling', tooth_number: 14 },
];

const renderWithQuery = (ui) => {
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false } },
    });
    return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
};

describe('LabOrdersTab (D2, D3, Step 6)', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        api.getPatientLabOrders.mockResolvedValue({ data: [] });
        api.getLaboratories.mockResolvedValue({ data: mockLabs });
        api.getPatientTreatments.mockResolvedValue({ data: mockTreatments });
        api.createLabOrder.mockResolvedValue({ data: { id: 101 } });
    });

    it('displays treatment link dropdown in new lab order modal and auto-fills tooth and work_type', async () => {
        renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} />);

        // Click Add Lab Order
        const addBtn = await screen.findByRole('button', { name: /add_empty|إضافة/i });
        fireEvent.click(addBtn);

        // Check treatment link select exists
        const treatmentSelect = await screen.findByLabelText(/ربط بإجراء علاجي/i);
        expect(treatmentSelect).toBeInTheDocument();
        expect(screen.getByText(/#42 — Crown PFM/i)).toBeInTheDocument();

        // Select Treatment #42
        fireEvent.change(treatmentSelect, { target: { value: '42' } });

        // Tooth number should be auto-filled to "16"
        const toothInput = screen.getByPlaceholderText(/tooth_placeholder/i);
        expect(toothInput.value).toBe('16');

        // Select laboratory
        const labSelect = screen.getAllByRole('combobox').find(select => select.required && select.value === '');
        fireEvent.change(labSelect, { target: { value: '1' } });

        // Save lab order
        const saveBtn = screen.getByRole('button', { name: /save_add/i });
        fireEvent.click(saveBtn);

        await waitFor(() => {
            expect(api.createLabOrder).toHaveBeenCalledTimes(1);
        });

        expect(api.createLabOrder).toHaveBeenCalledWith(expect.objectContaining({
            patient_id: 12,
            treatment_id: 42,
            laboratory_id: 1,
            tooth_number: '16',
            work_type: 'Crown PFM',
            price_to_patient: 0,
        }));
    });

    it('allows unlinked lab orders when treatment link is left empty', async () => {
        renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} />);

        const addBtn = await screen.findByRole('button', { name: /add_empty|إضافة/i });
        fireEvent.click(addBtn);

        // Select laboratory and manual work type
        const labSelects = screen.getAllByRole('combobox');
        const labSelect = labSelects[1]; // second combobox is laboratory_id
        fireEvent.change(labSelect, { target: { value: '2' } });

        const workTypeSelect = labSelects[2]; // third combobox is work_type
        fireEvent.change(workTypeSelect, { target: { value: 'Crown' } });

        const toothInput = screen.getByPlaceholderText(/tooth_placeholder/i);
        fireEvent.change(toothInput, { target: { value: '21' } });

        const saveBtn = screen.getByRole('button', { name: /save_add/i });
        fireEvent.click(saveBtn);

        await waitFor(() => {
            expect(api.createLabOrder).toHaveBeenCalledTimes(1);
        });

        expect(api.createLabOrder).toHaveBeenCalledWith(expect.objectContaining({
            patient_id: 12,
            laboratory_id: 2,
            tooth_number: '21',
            work_type: 'Crown',
        }));
        expect(api.createLabOrder.mock.calls[0][0].treatment_id).toBeUndefined();
    });

    it('shows paid_now input only when cost > 0, validates paid_now <= cost, and sends paid_now in payload', async () => {
        const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});
        renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} />);

        const addBtn = await screen.findByRole('button', { name: /add_empty|إضافة/i });
        fireEvent.click(addBtn);

        // Initially with cost 0, paid_now input is not visible
        expect(screen.queryByLabelText(/دفعت الآن للمعمل/i)).toBeNull();

        // Select lab & work type
        const labSelects = screen.getAllByRole('combobox');
        fireEvent.change(labSelects[1], { target: { value: '1' } });
        fireEvent.change(labSelects[2], { target: { value: 'Crown' } });

        // Enter cost 500
        const costInputs = screen.getAllByPlaceholderText('0');
        const costInput = costInputs[0];
        fireEvent.change(costInput, { target: { value: '500' } });

        // Now paid_now input is rendered
        const paidNowInput = screen.getByLabelText(/دفعت الآن للمعمل/i);
        expect(paidNowInput).toBeInTheDocument();

        // Enter paid_now > cost (600) -> inline warning + toast + modal error without blocking alert
        fireEvent.change(paidNowInput, { target: { value: '600' } });
        expect(screen.getAllByText(/المبلغ المدفوع الآن لا يمكن أن يتجاوز تكلفة الطلب/i).length).toBeGreaterThanOrEqual(1);

        // Try submitting -> blocked via non-blocking toast + inline error, never window.alert
        const saveBtn = screen.getByRole('button', { name: /save_add/i });
        fireEvent.click(saveBtn);
        expect(alertSpy).not.toHaveBeenCalled();
        expect(toast.error).toHaveBeenCalledWith(
            expect.stringContaining('المبلغ المدفوع الآن لا يمكن أن يتجاوز')
        );
        expect(screen.getByTestId('lab-order-modal-error')).toHaveTextContent(
            /المبلغ المدفوع الآن لا يمكن أن يتجاوز/i
        );
        expect(api.createLabOrder).not.toHaveBeenCalled();

        // Fix paid_now to 200 and submit
        fireEvent.change(paidNowInput, { target: { value: '200' } });
        fireEvent.click(saveBtn);

        await waitFor(() => {
            expect(api.createLabOrder).toHaveBeenCalledTimes(1);
        });
        expect(api.createLabOrder).toHaveBeenCalledWith(expect.objectContaining({
            cost: 500,
            paid_now: 200,
        }));
        alertSpy.mockRestore();
    });

    it('renders linked bilingual treatment procedure in work_type select and handles 422 without blocking alert', async () => {
        const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});
        const arabicTreatments = [
            { id: 88, procedure: 'تاج زيركون – Zirconia Crown', tooth_number: 16 },
            { id: 89, procedure: 'جسر ثابت', tooth_number: 24, lab_choice: 'in_clinic' },
        ];
        api.createLabOrder.mockRejectedValueOnce({
            response: {
                status: 422,
                data: { detail: 'إجراء طلب المعمل لا يطابق العلاج' },
            },
        });

        renderWithQuery(<LabOrdersTab patientId={12} treatments={arabicTreatments} />);

        const addBtn = await screen.findByRole('button', { name: /add_empty|إضافة/i });
        fireEvent.click(addBtn);

        // in_clinic treatment should not appear in treatment link options
        expect(screen.queryByText(/#89 — جسر ثابت/)).toBeNull();

        const treatmentSelect = await screen.findByLabelText(/ربط بإجراء علاجي/i);
        fireEvent.change(treatmentSelect, { target: { value: '88' } });

        const workTypeSelect = screen.getAllByRole('combobox')[2];
        expect(workTypeSelect.value).toBe('تاج زيركون – Zirconia Crown');

        fireEvent.change(screen.getAllByRole('combobox')[1], { target: { value: '1' } });
        const saveBtn = screen.getByRole('button', { name: /save_add/i });
        fireEvent.click(saveBtn);

        await waitFor(() => {
            expect(api.createLabOrder).toHaveBeenCalledTimes(1);
        });
        expect(alertSpy).not.toHaveBeenCalled();
        expect(await screen.findByTestId('lab-order-modal-error')).toHaveTextContent(
            'إجراء طلب المعمل لا يطابق العلاج'
        );
        expect(toast.error).toHaveBeenCalledWith('إجراء طلب المعمل لا يطابق العلاج');

        // Retry succeeds cleanly without hanging
        fireEvent.click(saveBtn);
        await waitFor(() => {
            expect(api.createLabOrder).toHaveBeenCalledTimes(2);
        });
        alertSpy.mockRestore();
    });

    it('renders payment status chips and sums lab cost (not price_to_patient) excluding cancelled orders', async () => {
        const mockOrders = [
            {
                id: 101,
                order_date: '2026-10-01',
                laboratory_name: 'Dental Art Lab',
                work_type: 'Crown',
                tooth_number: '16',
                shade: 'A2',
                status: 'in_progress',
                payment_status: 'unpaid',
                cost: 600,
                paid_amount: 0,
                price_to_patient: 1200,
            },
            {
                id: 102,
                order_date: '2026-10-02',
                laboratory_name: 'Apex Ceramics',
                work_type: 'Bridge',
                tooth_number: '21',
                shade: 'A1',
                status: 'completed',
                payment_status: 'partial',
                cost: 800,
                paid_amount: 300,
                price_to_patient: 1800,
            },
            {
                id: 103,
                order_date: '2026-10-03',
                laboratory_name: 'Dental Art Lab',
                work_type: 'Inlay',
                tooth_number: '14',
                shade: 'B1',
                status: 'completed',
                payment_status: 'paid',
                cost: 400,
                paid_amount: 400,
                price_to_patient: 900,
            },
            {
                id: 104,
                order_date: '2026-10-04',
                laboratory_name: 'Apex Ceramics',
                work_type: 'Veneer',
                tooth_number: '11',
                shade: 'BL1',
                status: 'cancelled',
                cost: 500,
                paid_amount: 0,
                price_to_patient: 1500,
            },
        ];

        api.getPatientLabOrders.mockResolvedValueOnce({ data: mockOrders });
        renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} />);

        expect(await screen.findByText('غير مدفوع')).toBeInTheDocument();
        expect(screen.getByText('جزئي')).toBeInTheDocument();
        expect(screen.getByText('مدفوع')).toBeInTheDocument();
        expect(screen.getAllByText('ملغي').length).toBeGreaterThan(0);

        // Bug 5: prosthetics_cost stat card must show lab cost sum (600 + 800 + 400 = 1800), not price_to_patient
        expect(screen.getByTestId('lab-orders-prosthetics-cost')).toHaveTextContent('1800');

        // Check cost and paid values rendered
        expect(screen.getByText('600')).toBeInTheDocument();
        expect(screen.getByText('800')).toBeInTheDocument();
        expect(screen.getByText('300')).toBeInTheDocument();
        expect(screen.getAllByText('400').length).toBeGreaterThanOrEqual(1);
    });

    it('renders delivery date column and delivered status via React Query', async () => {
        const deliveredOrder = {
            id: 201,
            order_date: '2026-11-01',
            delivery_date: '2026-11-10',
            laboratory_name: 'Dental Art Lab',
            work_type: 'Crown',
            tooth_number: '16',
            status: 'delivered',
            payment_status: 'paid',
            cost: 500,
            paid_amount: 500,
            price_to_patient: 0,
        };
        api.getPatientLabOrders.mockResolvedValueOnce({ data: [deliveredOrder] });

        renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} />);

        expect(await screen.findByText('تم التسليم')).toBeInTheDocument();
        expect(api.getPatientLabOrders).toHaveBeenCalledWith(12);
        expect(screen.getByText(new Date('2026-11-10').toLocaleDateString())).toBeInTheDocument();
    });

    it('renders localized error card and retries loading when getPatientLabOrders fails', async () => {
        api.getPatientLabOrders.mockRejectedValueOnce(new Error('Network error'));

        renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} />);

        expect(await screen.findByText('patientDetails.lab_orders.load_error')).toBeInTheDocument();
        const retryBtn = screen.getByRole('button', { name: 'common.retry' });

        api.getPatientLabOrders.mockResolvedValueOnce({ data: [] });
        fireEvent.click(retryBtn);

        expect(await screen.findByText('patientDetails.lab_orders.empty')).toBeInTheDocument();
    });

    it('shows newly created lab order immediately from createLabOrder response before refetch completes', async () => {
        let resolveRefetch;
        api.getPatientLabOrders
            .mockResolvedValueOnce({ data: [] })
            .mockImplementation(() => new Promise((resolve) => {
                resolveRefetch = resolve;
            }));
        api.createLabOrder.mockResolvedValueOnce({
            data: {
                id: 555,
                order_date: '2026-12-21',
                laboratory_name: 'Dental Art Lab',
                work_type: 'Crown',
                tooth_number: '16',
                shade: 'A2',
                status: 'pending',
                payment_status: 'unpaid',
                cost: 500,
                paid_amount: 0,
                price_to_patient: 800,
            },
        });

        renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} />);

        const addBtn = await screen.findByRole('button', { name: /add_empty|إضافة/i });
        fireEvent.click(addBtn);

        const labSelects = screen.getAllByRole('combobox');
        fireEvent.change(labSelects[1], { target: { value: '1' } });
        fireEvent.change(labSelects[2], { target: { value: 'Crown' } });
        fireEvent.change(screen.getByPlaceholderText(/tooth_placeholder/i), { target: { value: '16' } });

        fireEvent.click(screen.getByRole('button', { name: /save_add/i }));

        await waitFor(() => {
            expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
        });
        expect(await screen.findByText('Dental Art Lab')).toBeInTheDocument();
        expect(screen.getByTestId('lab-orders-prosthetics-cost')).toHaveTextContent('500');
        expect(screen.getAllByText('500').length).toBeGreaterThanOrEqual(2);
        resolveRefetch?.({ data: [] });
    });

    it('immediately updates order status from PUT response while background refetch is pending', async () => {
        let resolveRefetch;
        const initialOrder = {
            id: 700,
            order_date: '2026-12-21',
            laboratory_name: 'Dental Art Lab',
            work_type: 'Crown',
            tooth_number: '16',
            status: 'pending',
            allowed_next_states: ['in_progress', 'completed', 'cancelled'],
            payment_status: 'unpaid',
            cost: 500,
            paid_amount: 0,
            price_to_patient: 800,
        };
        api.getPatientLabOrders
            .mockResolvedValueOnce({ data: [initialOrder] })
            .mockImplementation(() => new Promise((resolve) => {
                resolveRefetch = resolve;
            }));
        api.updateLabOrder.mockResolvedValueOnce({
            data: {
                ...initialOrder,
                status: 'in_progress',
                allowed_next_states: ['try_in', 'completed', 'cancelled'],
            },
        });

        renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} />);
        const actions = await screen.findByTestId('lab-fsm-actions-700');
        expect(screen.getByText('#700')).toBeInTheDocument();
        expect(screen.getByTestId('lab-order-current-status-700')).toHaveTextContent('معلق');
        expect(within(actions).queryByRole('button', { name: 'إرسال للمعمل' })).not.toBeInTheDocument();

        const toggleBtn = within(actions).getByTestId('lab-fsm-toggle-700');
        expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
        fireEvent.click(toggleBtn);
        expect(toggleBtn).toHaveAttribute('aria-expanded', 'true');
        fireEvent.click(within(actions).getByRole('button', { name: 'إرسال للمعمل' }));

        await waitFor(() => {
            expect(api.updateLabOrder).toHaveBeenCalledWith(700, {
                status: 'in_progress',
                is_revision: false,
            });
        });
        expect(await screen.findByTestId('lab-order-current-status-700')).toHaveTextContent('جاري');
        await waitFor(() => {
            expect(within(actions).getByTestId('lab-fsm-toggle-700')).toHaveAttribute('aria-expanded', 'false');
        });
        expect(within(actions).queryByRole('button', { name: 'إرسال للمعمل' })).not.toBeInTheDocument();

        fireEvent.click(within(actions).getByTestId('lab-fsm-toggle-700'));
        expect(await within(actions).findByRole('button', { name: 'بروفة' })).toBeInTheDocument();
        expect(within(actions).queryByRole('button', { name: 'إرسال للمعمل' })).not.toBeInTheDocument();
        resolveRefetch?.({
            data: [{
                ...initialOrder,
                status: 'in_progress',
                allowed_next_states: ['try_in', 'completed', 'cancelled'],
            }],
        });
    });

    it('shows Pay Lab button only for unpaid/partial active orders when canPayLab is true and hides otherwise', async () => {
        const mockOrders = [
            {
                id: 801,
                order_date: '2026-12-20',
                laboratory_id: 1,
                laboratory_name: 'Dental Art Lab',
                work_type: 'Bridge',
                tooth_number: '14, 15, 16',
                status: 'in_progress',
                payment_status: 'unpaid',
                cost: 1200,
                paid_amount: 0,
                remaining_amount: 1200,
                price_to_patient: 0,
            },
            {
                id: 802,
                order_date: '2026-12-20',
                laboratory_id: 1,
                laboratory_name: 'Dental Art Lab',
                work_type: 'Crown',
                tooth_number: '21',
                status: 'completed',
                payment_status: 'partial',
                cost: 800,
                paid_amount: 300,
                remaining_amount: 500,
                price_to_patient: 0,
            },
            {
                id: 803,
                order_date: '2026-12-20',
                laboratory_id: 1,
                laboratory_name: 'Dental Art Lab',
                work_type: 'Crown',
                tooth_number: '22',
                status: 'completed',
                payment_status: 'paid',
                cost: 600,
                paid_amount: 600,
                remaining_amount: 0,
                price_to_patient: 0,
            },
            {
                id: 804,
                order_date: '2026-12-20',
                laboratory_id: 1,
                laboratory_name: 'Dental Art Lab',
                work_type: 'Crown',
                tooth_number: '23',
                status: 'cancelled',
                payment_status: 'unpaid',
                cost: 500,
                paid_amount: 0,
                remaining_amount: 0,
                price_to_patient: 0,
            },
        ];

        api.getPatientLabOrders.mockResolvedValue({ data: mockOrders });
        const { unmount } = renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} canPayLab={true} />);

        expect(await screen.findByTestId('lab-order-pay-btn-801')).toBeInTheDocument();
        expect(screen.getByTestId('lab-order-pay-btn-802')).toBeInTheDocument();
        expect(screen.queryByTestId('lab-order-pay-btn-803')).toBeNull();
        expect(screen.queryByTestId('lab-order-pay-btn-804')).toBeNull();
        expect(screen.getByTestId('lab-orders-prosthetics-cost')).toHaveTextContent('2600');
        expect(screen.getByTestId('lab-orders-paid-remaining-summary')).toHaveTextContent('900');
        expect(screen.getByTestId('lab-orders-paid-remaining-summary')).toHaveTextContent('1700');

        unmount();
        renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} canPayLab={false} />);
        expect(await screen.findByText('#801')).toBeInTheDocument();
        expect(screen.queryByTestId('lab-order-pay-btn-801')).toBeNull();
        expect(screen.queryByTestId('lab-order-pay-btn-802')).toBeNull();
    });

    it('opens lab payment modal, blocks overpay without alert, and updates order optimistically', async () => {
        const alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {});
        let resolveRefetch;
        const initialOrder = {
            id: 901,
            order_date: '2026-12-20',
            laboratory_id: 1,
            laboratory_name: 'Dental Art Lab',
            work_type: 'Bridge',
            tooth_number: '14, 15, 16',
            status: 'in_progress',
            payment_status: 'unpaid',
            cost: 1200,
            paid_amount: 0,
            remaining_amount: 1200,
            price_to_patient: 0,
        };
        api.getPatientLabOrders
            .mockResolvedValueOnce({ data: [initialOrder] })
            .mockImplementation(() => new Promise((resolve) => {
                resolveRefetch = resolve;
            }));
        api.createLabPayment.mockResolvedValueOnce({ data: { id: 55 } });

        renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} canPayLab={true} />);
        fireEvent.click(await screen.findByTestId('lab-order-pay-btn-901'));

        const modal = await screen.findByTestId('lab-order-payment-modal');
        const amountInput = within(modal).getByLabelText(/المبلغ المدفوع/i);
        expect(amountInput.value).toBe('1200');

        // Overpay blocked inline without window.alert
        fireEvent.change(amountInput, { target: { value: '1500' } });
        fireEvent.submit(modal);
        expect(alertSpy).not.toHaveBeenCalled();
        expect(await within(modal).findByTestId('lab-payment-modal-error')).toHaveTextContent(
            /المبلغ المدفوع يتجاوز المتبقي للطلب/i
        );
        expect(api.createLabPayment).not.toHaveBeenCalled();

        // Partial payment succeeds and updates cache optimistically before refetch resolves
        fireEvent.change(amountInput, { target: { value: '500' } });
        fireEvent.change(within(modal).getByLabelText(/طريقة الدفع/i), { target: { value: 'Vodafone Cash' } });
        fireEvent.change(within(modal).getByLabelText(/ملاحظات/i), { target: { value: 'دفعة أولى للجسر' } });
        fireEvent.submit(modal);

        await waitFor(() => {
            expect(api.createLabPayment).toHaveBeenCalledWith(1, {
                lab_order_id: 901,
                amount: 500,
                method: 'Vodafone Cash',
                notes: 'دفعة أولى للجسر',
            });
        });
        await waitFor(() => {
            expect(screen.queryByTestId('lab-order-payment-modal')).not.toBeInTheDocument();
        });
        expect(screen.getByText('جزئي')).toBeInTheDocument();
        expect(screen.getByText('500')).toBeInTheDocument();
        expect(screen.getByTestId('lab-orders-paid-remaining-summary')).toHaveTextContent('500');
        expect(screen.getByTestId('lab-orders-paid-remaining-summary')).toHaveTextContent('700');

        resolveRefetch?.({
            data: [{ ...initialOrder, paid_amount: 500, remaining_amount: 700, payment_status: 'partial' }],
        });
        alertSpy.mockRestore();
    });

    it('displays tooth_prescription instead of bare tooth_number when present', async () => {
        api.getPatientLabOrders.mockResolvedValue({
            data: [{
                id: 999,
                order_date: '2026-12-22',
                laboratory_id: 1,
                laboratory_name: 'Dental Art Lab',
                work_type: 'Fixed Bridge',
                tooth_number: '14, 15, 16',
                tooth_prescription: '14 (Abutment), 15 (Pontic), 16 (Abutment)',
                status: 'in_progress',
                payment_status: 'unpaid',
                cost: 1500,
                paid_amount: 0,
                remaining_amount: 1500,
                price_to_patient: 0,
            }],
        });

        renderWithQuery(<LabOrdersTab patientId={12} treatments={mockTreatments} canPayLab={false} />);
        expect(await screen.findByText('14 (Abutment), 15 (Pontic), 16 (Abutment)')).toBeInTheDocument();
    });
});
