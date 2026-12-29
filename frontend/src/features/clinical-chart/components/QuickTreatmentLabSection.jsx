import { FlaskConical } from 'lucide-react';
import LabOrderStatusActions from '@/features/lab/LabOrderStatusActions';
import FencedOperationNotice from '@/shared/ui/FencedOperationNotice';

const LAB_STATUS_CONFIG = {
    pending: {
        labelKey: 'quick_treatment_sheet.order_status_pending',
        fallback: 'معلق',
        className: 'bg-amber-100 text-amber-800 dark:bg-amber-900/60 dark:text-amber-200',
    },
    in_progress: {
        labelKey: 'quick_treatment_sheet.order_status_in_progress',
        fallback: 'قيد التنفيذ',
        className: 'bg-blue-100 text-blue-800 dark:bg-blue-900/60 dark:text-blue-200',
    },
    try_in: {
        labelKey: 'quick_treatment_sheet.order_status_try_in',
        fallback: 'تجربة',
        className: 'bg-indigo-100 text-indigo-800 dark:bg-indigo-900/60 dark:text-indigo-200',
    },
    completed: {
        labelKey: 'quick_treatment_sheet.order_status_completed',
        fallback: 'مكتمل',
        className: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/60 dark:text-emerald-200',
    },
    delivered: {
        labelKey: 'quick_treatment_sheet.order_status_delivered',
        fallback: 'تم التسليم',
        className: 'bg-teal-100 text-teal-800 dark:bg-teal-900/60 dark:text-teal-200',
    },
    cancelled: {
        labelKey: 'quick_treatment_sheet.order_status_cancelled',
        fallback: 'ملغي',
        className: 'bg-red-100 text-red-800 dark:bg-red-900/60 dark:text-red-200',
    },
};

const resolveLabStatus = (status) => {
    const key = String(status || 'pending').trim().toLowerCase().replace(/[\s-]+/g, '_');
    return LAB_STATUS_CONFIG[key] || {
        labelKey: `quick_treatment_sheet.order_status_${key}`,
        fallback: status || '',
        className: 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300',
    };
};

/** Prosthodontic lab order linkage, financials, payment recording, and creation fields in QuickTreatmentSheet. */
const QuickTreatmentLabSection = ({
    linkedLabOrder,
    laboratories,
    labData,
    setLabData,
    setValidationError,
    isNativeWritesEnabled,
    isRecordingPayment,
    setIsRecordingPayment,
    paymentAmount,
    setPaymentAmount,
    paymentNotes,
    setPaymentNotes,
    isSubmittingPayment,
    paymentError,
    setPaymentError,
    handleRecordLabPayment,
    fencedOperations = [],
    fencedConfirmed = false,
    onFencedConfirmChange,
    isMultiTooth = false,
    isCombinedTreatment = false,
    selectedTeethFdi = [],
    bridgePrescriptionPreview = '',
    labOrderMode = 'combined',
    setLabOrderMode = null,
    t,
}) => {
    const teethCount = selectedTeethFdi.length;
    const isCombinedMulti = (isCombinedTreatment || (isMultiTooth && labOrderMode === 'combined')) && labData.laboratory_id && labData.laboratory_id !== 'in_clinic';
    const isSeparateMulti = isMultiTooth && !isCombinedTreatment && labOrderMode === 'separate' && labData.laboratory_id && labData.laboratory_id !== 'in_clinic';
    const unitLabCost = parseFloat(labData.cost) || 0;

    return (
    <div className="space-y-3 rounded-2xl border border-teal-200 bg-teal-50/50 p-4 dark:border-teal-900/50 dark:bg-teal-950/30">
        <div className="flex items-center justify-between">
            <h4 className="flex items-center gap-2 text-xs font-bold uppercase tracking-wider text-teal-800 dark:text-teal-300">
                <FlaskConical size={16} />
                <span>{t('quick_treatment_sheet.lab_section_title', 'بيانات المعمل')}</span>
            </h4>
            {linkedLabOrder && (
                <div className="flex items-center gap-1.5 flex-wrap">
                    <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-bold ${resolveLabStatus(linkedLabOrder.status).className}`}>
                        {(() => {
                            const statusInfo = resolveLabStatus(linkedLabOrder.status);
                            return t(statusInfo.labelKey, statusInfo.fallback);
                        })()}
                    </span>
                    <span className={`inline-flex items-center rounded-full px-2 py-0.5 text-xs font-bold ${
                        linkedLabOrder.status === 'cancelled'
                            ? 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300'
                            : linkedLabOrder.payment_status === 'paid' || (linkedLabOrder.remaining_amount != null && Number(linkedLabOrder.remaining_amount) <= 0)
                                ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-900/60 dark:text-emerald-200'
                                : linkedLabOrder.payment_status === 'partial' || Number(linkedLabOrder.paid_amount) > 0
                                    ? 'bg-amber-100 text-amber-800 dark:bg-amber-900/60 dark:text-amber-200'
                                    : 'bg-rose-100 text-rose-800 dark:bg-rose-900/60 dark:text-rose-200'
                    }`}>
                        {linkedLabOrder.status === 'cancelled'
                            ? t('labs.details.orders.status_cancelled', 'ملغي')
                            : linkedLabOrder.payment_status === 'paid' || (linkedLabOrder.remaining_amount != null && Number(linkedLabOrder.remaining_amount) <= 0)
                                ? t('labs.details.orders.status_paid', 'مدفوع')
                                : linkedLabOrder.payment_status === 'partial' || Number(linkedLabOrder.paid_amount) > 0
                                    ? t('labs.details.orders.status_partial', 'جزئي')
                                    : t('labs.details.orders.status_unpaid', 'غير مدفوع')}
                    </span>
                </div>
            )}
        </div>

        {linkedLabOrder ? (
            <div className="space-y-3 rounded-xl bg-white p-3 border border-teal-100 text-xs dark:bg-slate-900 dark:border-teal-900/40">
                <div className="flex items-center justify-between">
                    <span className="font-bold text-slate-700 dark:text-slate-200">
                        {linkedLabOrder.laboratory_name || laboratories.find((l) => l.id === linkedLabOrder.laboratory_id)?.name || t('quick_treatment_sheet.lab_order_linked', 'طلب معمل مرتبط')}
                    </span>
                    <span className="font-mono text-slate-500">#{linkedLabOrder.id}</span>
                </div>
                <div className="flex flex-wrap gap-2 text-xs text-slate-600 dark:text-slate-400">
                    {linkedLabOrder.work_type && <span className="rounded bg-slate-100 px-2 py-0.5 dark:bg-slate-800">{linkedLabOrder.work_type}</span>}
                    {(linkedLabOrder.tooth_prescription || linkedLabOrder.tooth_number) && (
                        <span className="rounded bg-slate-100 px-2 py-0.5 tabular-nums dark:bg-slate-800">
                            {t('quick_treatment_sheet.lab_teeth_chip', 'الأسنان: {{teeth}}', { teeth: linkedLabOrder.tooth_prescription || linkedLabOrder.tooth_number })}
                        </span>
                    )}
                    {linkedLabOrder.material && <span className="rounded bg-slate-100 px-2 py-0.5 dark:bg-slate-800">{linkedLabOrder.material}</span>}
                    {linkedLabOrder.shade && <span className="rounded bg-slate-100 px-2 py-0.5 dark:bg-slate-800">Shade: {linkedLabOrder.shade}</span>}
                    {linkedLabOrder.delivery_date && <span className="rounded bg-slate-100 px-2 py-0.5 dark:bg-slate-800">Delivery: {linkedLabOrder.delivery_date}</span>}
                </div>
                {linkedLabOrder.notes && (
                    <p className="text-xs text-slate-500 dark:text-slate-400 italic">{linkedLabOrder.notes}</p>
                )}

                <div className="grid grid-cols-3 gap-2 pt-2 border-t border-slate-100 dark:border-slate-800 text-center">
                    <div className="rounded-lg bg-slate-50 p-2 dark:bg-slate-800/50">
                        <div className="text-xs text-slate-500">{t('quick_treatment_sheet.lab_cost_label', 'تكلفة المعمل')}</div>
                        <div className="font-mono font-bold text-slate-800 dark:text-slate-200">{Number(linkedLabOrder.cost || 0)}</div>
                    </div>
                    <div className="rounded-lg bg-emerald-50/50 p-2 dark:bg-emerald-950/30">
                        <div className="text-xs text-emerald-700 dark:text-emerald-400">{t('quick_treatment_sheet.lab_paid_amount', 'المسدد')}</div>
                        <div className="font-mono font-bold text-emerald-600 dark:text-emerald-300">{Number(linkedLabOrder.paid_amount || 0)}</div>
                    </div>
                    <div className="rounded-lg bg-amber-50/50 p-2 dark:bg-amber-950/30">
                        <div className="text-xs text-amber-700 dark:text-amber-400">{t('quick_treatment_sheet.lab_remaining_amount', 'المتبقي')}</div>
                        <div className="font-mono font-bold text-amber-600 dark:text-amber-300">
                            {linkedLabOrder.remaining_amount != null
                                ? Number(linkedLabOrder.remaining_amount)
                                : Math.max(0, (Number(linkedLabOrder.cost) || 0) - (Number(linkedLabOrder.paid_amount) || 0))}
                        </div>
                    </div>
                </div>

                <div className="grid grid-cols-1 gap-2 border-t border-slate-100 pt-2 dark:border-slate-800 sm:grid-cols-3">
                    <div>
                        <label htmlFor="quick-linked-lab-cost" className="mb-1 block text-xs font-bold text-slate-700 dark:text-slate-300">
                            {t('quick_treatment_sheet.lab_cost_label', 'تكلفة المعمل')}
                        </label>
                        <input
                            id="quick-linked-lab-cost"
                            type="number"
                            min="0"
                            step="any"
                            value={labData.cost ?? ''}
                            onChange={(e) => {
                                setValidationError(null);
                                setLabData((prev) => ({ ...prev, cost: e.target.value }));
                            }}
                            className="w-full rounded-lg border border-slate-200 bg-white p-2 text-xs text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                        />
                    </div>
                    <div>
                        <label htmlFor="quick-linked-lab-delivery-date" className="mb-1 block text-xs font-bold text-slate-700 dark:text-slate-300">
                            {t('quick_treatment_sheet.delivery_date_label', 'موعد الاستلام المتوقع')}
                        </label>
                        <input
                            id="quick-linked-lab-delivery-date"
                            type="date"
                            value={labData.delivery_date || ''}
                            onChange={(e) => setLabData((prev) => ({ ...prev, delivery_date: e.target.value }))}
                            className="w-full rounded-lg border border-slate-200 bg-white p-2 text-xs text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                        />
                    </div>
                    <div>
                        <label htmlFor="quick-linked-lab-status" className="mb-1 block text-xs font-bold text-slate-700 dark:text-slate-300">
                            {t('patientDetails.lab_orders.table.status', 'الحالة')}
                        </label>
                        <LabOrderStatusActions
                            order={linkedLabOrder}
                            mode="form"
                            selectId="quick-linked-lab-status"
                            value={labData.status || 'pending'}
                            reasonValue={labData.status_reason || ''}
                            isRevisionValue={Boolean(labData.is_revision)}
                            onSelectChange={({ status, status_reason, is_revision }) => setLabData((prev) => ({
                                ...prev,
                                status,
                                status_reason,
                                is_revision,
                            }))}
                            selectClassName="w-full rounded-lg border border-slate-200 bg-white p-2 text-xs text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                            t={t}
                        />
                    </div>
                </div>

                {linkedLabOrder.status !== 'cancelled' && (
                    linkedLabOrder.remaining_amount == null || Number(linkedLabOrder.remaining_amount) > 0 || (Number(linkedLabOrder.cost || 0) > Number(linkedLabOrder.paid_amount || 0))
                ) && (
                    <div className="pt-2 border-t border-slate-100 dark:border-slate-800">
                        {!isRecordingPayment ? (
                            <button
                                type="button"
                                onClick={() => {
                                    const rem = linkedLabOrder.remaining_amount != null
                                        ? Number(linkedLabOrder.remaining_amount)
                                        : Math.max(0, (Number(linkedLabOrder.cost) || 0) - (Number(linkedLabOrder.paid_amount) || 0));
                                    setPaymentAmount(rem > 0 ? String(rem) : '');
                                    setPaymentNotes('');
                                    setPaymentError('');
                                    setIsRecordingPayment(true);
                                }}
                                className="w-full rounded-xl bg-teal-600 px-3 py-2 text-xs font-bold text-white transition-colors hover:bg-teal-700 shadow-sm"
                            >
                                {t('quick_treatment_sheet.record_payment', 'تسجيل دفعة')}
                            </button>
                        ) : (
                            <div className="space-y-2 rounded-xl bg-teal-50/80 p-3 border border-teal-200 dark:bg-teal-950/40 dark:border-teal-900/60">
                                <div className="flex items-center justify-between">
                                    <span className="font-bold text-teal-800 dark:text-teal-300 text-xs">
                                        {t('quick_treatment_sheet.record_payment', 'تسجيل دفعة')}
                                    </span>
                                    <button
                                        type="button"
                                        onClick={() => setIsRecordingPayment(false)}
                                        className="text-text-muted hover:text-slate-600 text-xs font-bold"
                                    >
                                        {t('common.cancel', 'إلغاء')}
                                    </button>
                                </div>
                                {paymentError && (
                                    <div className="text-xs text-red-600 dark:text-red-400 font-semibold">{paymentError}</div>
                                )}
                                <FencedOperationNotice
                                    fencedOperations={fencedOperations}
                                    confirmed={fencedConfirmed}
                                    onConfirmChange={onFencedConfirmChange}
                                    disabled={isSubmittingPayment}
                                />
                                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                                    <div>
                                        <label htmlFor="quick-sheet-payment-amount" className="block text-xs font-bold text-slate-700 dark:text-slate-300 mb-1">
                                            {t('labs.details.payments.form.amount', 'المبلغ')}
                                        </label>
                                        <input
                                            id="quick-sheet-payment-amount"
                                            type="number"
                                            step="0.01"
                                            min="0.01"
                                            value={paymentAmount}
                                            onChange={(e) => setPaymentAmount(e.target.value)}
                                            placeholder="0.00"
                                            className="w-full rounded-lg border border-slate-200 bg-white p-2 text-xs text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                                        />
                                    </div>
                                    <div>
                                        <label htmlFor="quick-sheet-payment-notes" className="block text-xs font-bold text-slate-700 dark:text-slate-300 mb-1">
                                            {t('labs.details.payments.form.notes', 'ملاحظات')}
                                        </label>
                                        <input
                                            id="quick-sheet-payment-notes"
                                            type="text"
                                            value={paymentNotes}
                                            onChange={(e) => setPaymentNotes(e.target.value)}
                                            placeholder="ملاحظات الدفعة..."
                                            className="w-full rounded-lg border border-slate-200 bg-white p-2 text-xs text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                                        />
                                    </div>
                                </div>
                                <button
                                    type="button"
                                    disabled={isSubmittingPayment || (fencedOperations.length > 0 && !fencedConfirmed)}
                                    onClick={handleRecordLabPayment}
                                    className="w-full rounded-lg bg-teal-600 px-3 py-1.5 text-xs font-bold text-white transition-colors hover:bg-teal-700 disabled:opacity-50"
                                >
                                    {isSubmittingPayment ? t('common.saving', 'جاري الحفظ...') : t('quick_treatment_sheet.record_payment', 'تسجيل الدفعة')}
                                </button>
                            </div>
                        )}
                    </div>
                )}
            </div>
        ) : (
            <div className="space-y-3">
                <div>
                    <label htmlFor="quick-treatment-lab-select" className="mb-1 block text-xs font-bold text-slate-700 dark:text-slate-300">
                        {t('quick_treatment_sheet.lab_select', 'اختر المعمل')}
                        {isNativeWritesEnabled && !linkedLabOrder && (
                            <span className="ms-1 text-red-500" aria-hidden="true">*</span>
                        )}
                    </label>
                    <select
                        id="quick-treatment-lab-select"
                        aria-label={t('quick_treatment_sheet.lab_select', 'اختر المعمل')}
                        value={labData.laboratory_id}
                        onChange={(e) => {
                            setValidationError(null);
                            setLabData((prev) => ({ ...prev, laboratory_id: e.target.value }));
                        }}
                        className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs font-bold text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                    >
                        <option value="">{t('quick_treatment_sheet.lab_select', 'اختر المعمل...')}</option>
                        {isNativeWritesEnabled && <option value="in_clinic">{t('quick_treatment_sheet.in_clinic', 'بدون معمل (داخل العيادة)')}</option>}
                        {laboratories.map((lab) => (
                            <option key={lab.id} value={lab.id}>{lab.name}</option>
                        ))}
                    </select>
                </div>

                {labData.laboratory_id !== 'in_clinic' && (<>
                {isCombinedTreatment && labData.laboratory_id ? (
                    <div
                        data-testid="lab-order-combined-auto-note"
                        className="space-y-1 rounded-xl border border-teal-200/80 bg-white/80 p-2.5 text-xs font-medium text-teal-800 dark:border-teal-900/50 dark:bg-slate-900/60 dark:text-teal-200"
                    >
                        <div>
                            {t('quick_treatment_sheet.combined_lab_auto_note', 'طلب معمل واحد مجمع للأسنان: {{teeth}}', { teeth: selectedTeethFdi.join(', ') })}
                        </div>
                        {bridgePrescriptionPreview && (
                            <div
                                data-testid="lab-bridge-prescription-preview"
                                className="font-mono text-xs font-bold text-teal-900 dark:text-teal-100"
                            >
                                {t('quick_treatment_sheet.bridge_prescription_preview', 'وصفة الجسر: {{prescription}}', { prescription: bridgePrescriptionPreview })}
                            </div>
                        )}
                    </div>
                ) : isMultiTooth && labData.laboratory_id && typeof setLabOrderMode === 'function' && (
                    <div className="space-y-2 rounded-xl border border-teal-200/80 bg-white/80 p-2.5 dark:border-teal-900/50 dark:bg-slate-900/60">
                        <div
                            data-testid="lab-order-mode-toggle"
                            className="grid grid-cols-2 gap-1 rounded-lg border border-border bg-surface-subtle p-1"
                        >
                            <button
                                type="button"
                                data-testid="lab-order-mode-combined"
                                aria-pressed={labOrderMode === 'combined'}
                                onClick={() => setLabOrderMode('combined')}
                                className={`rounded-md px-2.5 py-1.5 text-xs font-bold transition-colors ${
                                    labOrderMode === 'combined'
                                        ? 'bg-teal-600 text-white shadow-xs'
                                        : 'text-text-secondary hover:text-text-primary'
                                }`}
                            >
                                {t('quick_treatment_sheet.lab_mode_combined', 'طلب واحد مجمع')}
                            </button>
                            <button
                                type="button"
                                data-testid="lab-order-mode-separate"
                                aria-pressed={labOrderMode === 'separate'}
                                onClick={() => setLabOrderMode('separate')}
                                className={`rounded-md px-2.5 py-1.5 text-xs font-bold transition-colors ${
                                    labOrderMode === 'separate'
                                        ? 'bg-teal-600 text-white shadow-xs'
                                        : 'text-text-secondary hover:text-text-primary'
                                }`}
                            >
                                {t('quick_treatment_sheet.lab_mode_separate', 'طلب منفصل لكل سن')}
                            </button>
                        </div>
                        <p className="text-xs text-teal-800 dark:text-teal-200">
                            {labOrderMode === 'combined'
                                ? t('quick_treatment_sheet.lab_mode_combined_hint', 'سيُرسل طلب معمل واحد شامل للأسنان: {{teeth}}', { teeth: selectedTeethFdi.join(', ') })
                                : t('quick_treatment_sheet.lab_mode_separate_hint', 'سيُنشأ {{count}} طلبات معمل منفصلة (طلب لكل سن)', { count: teethCount })}
                        </p>
                    </div>
                )}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                        <label htmlFor="quick-treatment-lab-cost" className="mb-1 block text-xs font-bold text-slate-700 dark:text-slate-300">
                            {isCombinedMulti
                                ? t('quick_treatment_sheet.lab_cost_combined_label', 'إجمالي تكلفة المعمل للتركيبة ({{count}} وحدات)', { count: teethCount })
                                : isSeparateMulti
                                    ? t('quick_treatment_sheet.lab_cost_unit_label', 'تكلفة المعمل للسن الواحد')
                                    : t('quick_treatment_sheet.lab_cost_label', 'تكلفة المعمل')}
                        </label>
                        <input
                            id="quick-treatment-lab-cost"
                            type="number"
                            min="0"
                            step="any"
                            value={labData.cost}
                            onChange={(e) => {
                                setValidationError(null);
                                setLabData((prev) => ({ ...prev, cost: e.target.value }));
                            }}
                            placeholder="0.00"
                            className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                        />
                        {isSeparateMulti && unitLabCost > 0 && (
                            <p className="mt-1 text-xs font-semibold text-teal-700 tabular-nums dark:text-teal-300">
                                {teethCount} × {unitLabCost} = {Math.round(teethCount * unitLabCost * 100) / 100}
                            </p>
                        )}
                    </div>
                    {parseFloat(labData.cost) > 0 && (
                        <div>
                            <label htmlFor="quick-treatment-lab-paid-now" className="mb-1 block text-xs font-bold text-slate-700 dark:text-slate-300">
                                {t('quick_treatment_sheet.paid_now_label', 'دفعت الآن')}
                            </label>
                            <input
                                id="quick-treatment-lab-paid-now"
                                type="number"
                                min="0"
                                step="any"
                                value={labData.paid_now}
                                onChange={(e) => {
                                    setValidationError(null);
                                    setLabData((prev) => ({ ...prev, paid_now: e.target.value }));
                                }}
                                placeholder="0.00"
                                className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                            />
                        </div>
                    )}
                </div>

                {parseFloat(labData.cost) > 0 && parseFloat(labData.paid_now) > parseFloat(labData.cost) && (
                    <p className="text-xs text-red-600 dark:text-red-400 font-semibold">
                        {t('quick_treatment_sheet.paid_now_exceeds_cost', 'المبلغ المدفوع الآن لا يمكن أن يتجاوز تكلفة الطلب')}
                    </p>
                )}

                <p className="text-xs text-teal-700 dark:text-teal-300 font-medium">
                    {t('quick_treatment_sheet.lab_accounting_hint', 'التكلفة بتتسجل مديونية على المعمل، والمبلغ المدفوع بيتسجل كمصروف')}
                </p>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                        <label htmlFor="quick-treatment-lab-shade" className="mb-1 block text-xs font-bold text-slate-700 dark:text-slate-300">
                            {t('quick_treatment_sheet.shade_label', 'درجة اللون (Shade)')}
                        </label>
                        <input
                            id="quick-treatment-lab-shade"
                            type="text"
                            value={labData.shade}
                            onChange={(e) => setLabData((prev) => ({ ...prev, shade: e.target.value }))}
                            placeholder="e.g. A2, 3M"
                            className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                        />
                    </div>
                    <div>
                        <label htmlFor="quick-treatment-lab-material" className="mb-1 block text-xs font-bold text-slate-700 dark:text-slate-300">
                            {t('quick_treatment_sheet.material_label', 'المادة (Material)')}
                        </label>
                        <select
                            id="quick-treatment-lab-material"
                            value={labData.material}
                            onChange={(e) => setLabData((prev) => ({ ...prev, material: e.target.value }))}
                            className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                        >
                            <option value="">اختر المادة...</option>
                            <option value="Zirconia">Zirconia</option>
                            <option value="E-max">E-max</option>
                            <option value="PFM">PFM</option>
                            <option value="Full Metal">Full Metal</option>
                            <option value="Acrylic">Acrylic</option>
                            <option value="Composite">Composite</option>
                            <option value="Other">Other</option>
                        </select>
                    </div>
                </div>

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                    <div>
                        <label htmlFor="quick-treatment-lab-delivery-date" className="mb-1 block text-xs font-bold text-slate-700 dark:text-slate-300">
                            {t('quick_treatment_sheet.delivery_date_label', 'موعد الاستلام المتوقع')}
                        </label>
                        <input
                            id="quick-treatment-lab-delivery-date"
                            type="date"
                            value={labData.delivery_date}
                            onChange={(e) => setLabData((prev) => ({ ...prev, delivery_date: e.target.value }))}
                            className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                        />
                    </div>
                    <div>
                        <label htmlFor="quick-treatment-lab-notes" className="mb-1 block text-xs font-bold text-slate-700 dark:text-slate-300">
                            {t('quick_treatment_sheet.lab_notes_label', 'ملاحظات المعمل')}
                        </label>
                        <input
                            id="quick-treatment-lab-notes"
                            type="text"
                            value={labData.notes}
                            onChange={(e) => setLabData((prev) => ({ ...prev, notes: e.target.value }))}
                            placeholder="تعليمات خاصة للمعمل..."
                            className="w-full rounded-xl border border-slate-200 bg-white p-2.5 text-xs text-slate-900 outline-none focus:border-teal-500 dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                        />
                    </div>
                </div>
                </>)}
            </div>
        )}
    </div>
    );
};

export default QuickTreatmentLabSection;
