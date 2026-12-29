import { useEffect, useRef } from 'react';
import { Plus } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Button } from '@/shared/ui';
import FencedOperationNotice from '@/shared/ui/FencedOperationNotice';

function translatePaymentMethod(method, t) {
    switch (method) {
        case 'Cash':
            return t('labs.details.payments.methods.cash', 'نقدي');
        case 'Bank Transfer':
            return t('labs.details.payments.methods.bank_transfer', 'تحويل بنكي');
        case 'Cheque':
            return t('labs.details.payments.methods.cheque', 'شيك');
        case 'Vodafone Cash':
            return t('labs.details.payments.methods.vodafone_cash', 'فودافون كاش');
        default:
            return method || t('labs.details.payments.methods.cash', 'نقدي');
    }
}

/** Payments tab for a laboratory with new-payment form, allocation actions, mobile cards, and table. */
const LabPaymentsSubTab = ({
    showPaymentForm,
    setShowPaymentForm,
    handleAddPayment,
    paymentData,
    setPaymentData,
    selectedOrderForPayment,
    setSelectedOrderForPayment,
    handleOrderSelectChange,
    orders,
    payments,
    getOrderRemaining,
    handleOpenAllocateModal,
    handleDeallocate,
    fencedOperations = [],
    fencedConfirmed = false,
    onFencedConfirmChange,
    t,
}) => {
    const { i18n } = useTranslation();
    const dateLocale = i18n.language?.startsWith('ar') ? 'ar-EG' : 'en-US';

    // Auto-preselect the only unpaid order once per opened form; the user can
    // still switch back to "On Account" afterwards.
    const autoPreselectDoneRef = useRef(false);
    useEffect(() => {
        if (!showPaymentForm) {
            autoPreselectDoneRef.current = false;
            return;
        }
        if (autoPreselectDoneRef.current) return;
        const unpaidOrders = (orders || []).filter((o) => o.status !== 'cancelled' && getOrderRemaining(o) > 0);
        if (unpaidOrders.length === 1 && !paymentData.lab_order_id) {
            const onlyOrder = unpaidOrders[0];
            const remaining = getOrderRemaining(onlyOrder);
            setPaymentData((prev) => ({
                ...prev,
                lab_order_id: onlyOrder.id,
                amount: prev.amount || (remaining > 0 ? String(remaining) : ''),
            }));
            setSelectedOrderForPayment(onlyOrder);
        }
        autoPreselectDoneRef.current = true;
    }, [showPaymentForm, orders, paymentData.lab_order_id, getOrderRemaining, setPaymentData, setSelectedOrderForPayment]);

    return (
        <div className="space-y-4">
            <div className="mb-4 flex items-center justify-between gap-2">
                <h3 className="font-bold text-text-primary">{t('labs.details.payments.title')}</h3>
                <Button
                    type="button"
                    variant={showPaymentForm ? 'secondary' : 'primary'}
                    size="sm"
                    icon={showPaymentForm ? undefined : Plus}
                    onClick={() => setShowPaymentForm(!showPaymentForm)}
                >
                    {showPaymentForm ? t('labs.details.payments.cancel_button') : t('labs.details.payments.add_button')}
                </Button>
            </div>

            {/* Payment Form */}
            {showPaymentForm && (
                <form onSubmit={handleAddPayment} className="mb-4 space-y-3 rounded-card border border-primary/20 bg-primary/5 p-4">
                    {paymentData.lab_order_id && (
                        <div className="flex items-center justify-between gap-2 rounded-control border border-primary/25 bg-surface p-2.5 text-xs">
                            <span className="font-bold text-text-primary tabular-nums">
                                {t('labs.details.payments.allocated_to_order', 'دفعة مخصصة للطلب')}: #{paymentData.lab_order_id}
                                {selectedOrderForPayment ? ` — ${selectedOrderForPayment.work_type} (${selectedOrderForPayment.patient_name})` : ''}
                            </span>
                            <button
                                type="button"
                                onClick={() => {
                                    setPaymentData((prev) => ({ ...prev, lab_order_id: null }));
                                    setSelectedOrderForPayment(null);
                                }}
                                className="shrink-0 text-xs font-bold text-primary hover:underline"
                            >
                                {t('labs.details.payments.clear_allocation', 'إلغاء التخصيص (على الحساب)')}
                            </button>
                        </div>
                    )}

                    <div>
                        <label htmlFor="lab-payment-order-select" className="mb-1 block text-xs font-bold text-text-secondary">
                            {t('labs.details.payments.form.order_label', 'الطلب')}
                        </label>
                        <select
                            id="lab-payment-order-select"
                            value={paymentData.lab_order_id || ''}
                            onChange={handleOrderSelectChange}
                            className="w-full rounded-control border border-border bg-surface p-2 text-xs text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                        >
                            <option value="">{t('labs.details.payments.form.unallocated_option', 'على الحساب (غير مخصص)')}</option>
                            {orders
                                .filter(o => o.status !== 'cancelled' && getOrderRemaining(o) > 0)
                                .map(o => {
                                    const rem = getOrderRemaining(o);
                                    return (
                                        <option key={o.id} value={o.id}>
                                            {o.work_type} — {o.patient_name} — {t('labs.details.orders.table.remaining', 'متبقي')} {rem}
                                        </option>
                                    );
                                })}
                        </select>
                    </div>

                    <FencedOperationNotice
                        fencedOperations={fencedOperations}
                        confirmed={fencedConfirmed}
                        onConfirmChange={onFencedConfirmChange}
                    />
                    <div className="mb-3 grid grid-cols-1 gap-3 md:grid-cols-3">
                        <div>
                            <label htmlFor="lab-payment-amount" className="mb-1 block text-xs font-bold text-text-secondary">{t('labs.details.payments.form.amount')}</label>
                            <input
                                id="lab-payment-amount"
                                type="number"
                                step="0.01"
                                min="0.01"
                                value={paymentData.amount}
                                onChange={(e) => setPaymentData({ ...paymentData, amount: e.target.value })}
                                className="w-full rounded-control border border-border bg-surface p-2 text-xs tabular-nums text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                required
                            />
                        </div>
                        <div>
                            <label htmlFor="lab-payment-method" className="mb-1 block text-xs font-bold text-text-secondary">{t('labs.details.payments.form.method')}</label>
                            <select
                                id="lab-payment-method"
                                value={paymentData.method}
                                onChange={(e) => setPaymentData({ ...paymentData, method: e.target.value })}
                                className="w-full rounded-control border border-border bg-surface p-2 text-xs text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            >
                                <option value="Cash">{t('labs.details.payments.methods.cash', 'نقدي')}</option>
                                <option value="Bank Transfer">{t('labs.details.payments.methods.bank_transfer', 'تحويل بنكي')}</option>
                                <option value="Cheque">{t('labs.details.payments.methods.cheque', 'شيك')}</option>
                                <option value="Vodafone Cash">{t('labs.details.payments.methods.vodafone_cash', 'فودافون كاش')}</option>
                            </select>
                        </div>
                        <div>
                            <label htmlFor="lab-payment-notes" className="mb-1 block text-xs font-bold text-text-secondary">{t('labs.details.payments.form.notes')}</label>
                            <input
                                id="lab-payment-notes"
                                type="text"
                                value={paymentData.notes}
                                onChange={(e) => setPaymentData({ ...paymentData, notes: e.target.value })}
                                className="w-full rounded-control border border-border bg-surface p-2 text-xs text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            />
                        </div>
                    </div>
                    <Button
                        type="submit"
                        variant="primary"
                        size="sm"
                        disabled={fencedOperations.length > 0 && !fencedConfirmed}
                        className="w-full"
                    >
                        {t('labs.details.payments.form.submit')}
                    </Button>
                </form>
            )}

            {/* Mobile Cards (below md) */}
            <div className="block space-y-3 md:hidden" data-testid="payments-cards-mobile">
                {payments.map((payment) => {
                    const linkedOrder = payment.lab_order_id
                        ? orders.find(o => o.id === payment.lab_order_id)
                        : null;
                    const pDate = payment.date || payment.created_at;
                    const pMethod = payment.method || payment.payment_method || 'Cash';

                    return (
                        <div
                            key={payment.id}
                            data-testid={`payment-card-${payment.id}`}
                            className="space-y-2.5 rounded-card border border-border bg-surface p-4"
                        >
                            <div className="flex items-center justify-between">
                                <span className="font-mono text-lg font-bold tabular-nums text-emerald-600 dark:text-emerald-400">
                                    {payment.amount}
                                </span>
                                <span className="text-xs tabular-nums text-text-secondary">
                                    {pDate ? new Date(pDate).toLocaleDateString(dateLocale) : '-'}
                                </span>
                            </div>

                            <div className="flex items-center justify-between text-xs text-text-secondary">
                                <span className="rounded-control bg-surface-subtle px-2 py-0.5 font-medium text-text-primary">
                                    {translatePaymentMethod(pMethod, t)}
                                </span>
                                {payment.notes && <span className="max-w-[200px] truncate text-text-muted">{payment.notes}</span>}
                            </div>

                            <div className="flex items-center justify-between gap-2 border-t border-border pt-2">
                                <div className="text-xs">
                                    {linkedOrder ? (
                                        <div className="flex items-center gap-1 font-medium text-text-primary">
                                            <span className="font-bold text-primary">{linkedOrder.work_type}</span>
                                            <span>({linkedOrder.patient_name})</span>
                                        </div>
                                    ) : payment.lab_order_id ? (
                                        <span className="font-mono tabular-nums text-text-muted">#{payment.lab_order_id}</span>
                                    ) : (
                                        <span className="rounded-full bg-amber-50 px-2 py-0.5 text-xs font-semibold text-amber-800 dark:bg-amber-950/50 dark:text-amber-300">
                                            {t('labs.details.payments.on_account', 'على الحساب')}
                                        </span>
                                    )}
                                </div>

                                {payment.lab_order_id ? (
                                    <button
                                        type="button"
                                        onClick={() => handleDeallocate(payment)}
                                        className="shrink-0 rounded-control border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-bold text-rose-700 transition-colors hover:bg-rose-100 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-300 dark:hover:bg-rose-950/60"
                                    >
                                        {t('labs.details.payments.deallocate_button', 'إلغاء الربط')}
                                    </button>
                                ) : (
                                    <button
                                        type="button"
                                        onClick={() => handleOpenAllocateModal(payment)}
                                        className="shrink-0 rounded-control border border-primary/30 bg-primary/10 px-2.5 py-1 text-xs font-bold text-primary transition-colors hover:bg-primary/15"
                                    >
                                        {t('labs.details.payments.allocate_button', 'ربط بطلب')}
                                    </button>
                                )}
                            </div>
                        </div>
                    );
                })}
                {payments.length === 0 && (
                    <div className="rounded-card border border-border bg-surface p-8 text-center text-text-secondary">
                        {t('labs.details.payments.table.empty', 'لا توجد مدفوعات مسجلة')}
                    </div>
                )}
            </div>

            {/* Desktop Table (md+) */}
            <div className="hidden overflow-x-auto rounded-card border border-border bg-surface md:block">
                <table className="w-full text-start text-sm">
                    <thead className="border-b border-border bg-surface-subtle text-text-secondary">
                        <tr>
                            <th className="p-3 font-medium">{t('labs.details.payments.table.date')}</th>
                            <th className="p-3 font-medium">{t('labs.details.payments.table.amount')}</th>
                            <th className="p-3 font-medium">{t('labs.details.payments.table.method')}</th>
                            <th className="p-3 font-medium">{t('labs.details.payments.table.linked_order', 'الطلب المرتبط')}</th>
                            <th className="p-3 font-medium">{t('labs.details.payments.table.notes')}</th>
                            <th className="p-3 text-center font-medium">{t('labs.details.orders.table.actions', 'إجراءات')}</th>
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                        {payments.map(payment => {
                            const linkedOrder = payment.lab_order_id
                                ? orders.find(o => o.id === payment.lab_order_id)
                                : null;
                            const pDate = payment.date || payment.created_at;
                            const pMethod = payment.method || payment.payment_method || 'Cash';

                            return (
                                <tr key={payment.id} className="hover:bg-surface-hover/50">
                                    <td className="p-3 tabular-nums text-text-secondary">{pDate ? new Date(pDate).toLocaleDateString(dateLocale) : '-'}</td>
                                    <td className="p-3 font-mono font-bold tabular-nums text-emerald-600 dark:text-emerald-400">{payment.amount}</td>
                                    <td className="p-3 text-text-secondary">{translatePaymentMethod(pMethod, t)}</td>
                                    <td className="p-3 text-xs">
                                        {linkedOrder ? (
                                            <span className="font-medium text-text-primary">
                                                {linkedOrder.work_type} ({linkedOrder.patient_name})
                                            </span>
                                        ) : payment.lab_order_id ? (
                                            <span className="font-mono tabular-nums text-text-muted">#{payment.lab_order_id}</span>
                                        ) : (
                                            <span className="rounded-full bg-amber-50 px-2 py-0.5 text-xs font-semibold text-amber-800 dark:bg-amber-950/50 dark:text-amber-300">
                                                {t('labs.details.payments.on_account', 'على الحساب')}
                                            </span>
                                        )}
                                    </td>
                                    <td className="p-3 text-xs text-text-secondary">{payment.notes || '-'}</td>
                                    <td className="p-3 text-center">
                                        {payment.lab_order_id ? (
                                            <button
                                                type="button"
                                                onClick={() => handleDeallocate(payment)}
                                                className="rounded-control border border-rose-200 bg-rose-50 px-2.5 py-1 text-xs font-bold text-rose-700 transition-colors hover:bg-rose-100 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-300 dark:hover:bg-rose-950/60"
                                            >
                                                {t('labs.details.payments.deallocate_button', 'إلغاء الربط')}
                                            </button>
                                        ) : (
                                            <button
                                                type="button"
                                                onClick={() => handleOpenAllocateModal(payment)}
                                                className="rounded-control border border-primary/30 bg-primary/10 px-2.5 py-1 text-xs font-bold text-primary transition-colors hover:bg-primary/15"
                                            >
                                                {t('labs.details.payments.allocate_button', 'ربط بطلب')}
                                            </button>
                                        )}
                                    </td>
                                </tr>
                            );
                        })}
                        {payments.length === 0 && (
                            <tr>
                                <td colSpan="6" className="p-8 text-center text-text-secondary">{t('labs.details.payments.table.empty')}</td>
                            </tr>
                        )}
                    </tbody>
                </table>
            </div>
        </div>
    );
};

export default LabPaymentsSubTab;
