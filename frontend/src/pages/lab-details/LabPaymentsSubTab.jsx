import { Plus } from 'lucide-react';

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
    t,
}) => (
    <div className="space-y-4 animate-in slide-in-from-bottom-2 fade-in duration-300">
        <div className="flex justify-between items-center mb-4">
            <h3 className="font-bold text-slate-800 dark:text-slate-100">{t('labs.details.payments.title')}</h3>
            <button
                type="button"
                onClick={() => setShowPaymentForm(!showPaymentForm)}
                className="flex items-center gap-2 px-3 py-2 bg-indigo-600 text-white rounded-lg hover:bg-indigo-700 text-sm font-bold"
            >
                <Plus size={16} />
                {showPaymentForm ? t('labs.details.payments.cancel_button') : t('labs.details.payments.add_button')}
            </button>
        </div>

        {/* Payment Form */}
        {showPaymentForm && (
            <form onSubmit={handleAddPayment} className="bg-indigo-50 dark:bg-indigo-950/30 p-4 rounded-xl mb-4 border border-indigo-100 dark:border-indigo-900 animate-in fade-in slide-in-from-top-2 space-y-3">
                {paymentData.lab_order_id && (
                    <div className="flex items-center justify-between bg-white/80 dark:bg-slate-900/80 p-2.5 rounded-lg border border-indigo-200 dark:border-indigo-800 text-xs">
                        <span className="font-bold text-indigo-900 dark:text-indigo-200">
                            {t('labs.details.payments.allocated_to_order', 'دفعة مخصصة للطلب')}: #{paymentData.lab_order_id}
                            {selectedOrderForPayment ? ` — ${selectedOrderForPayment.work_type} (${selectedOrderForPayment.patient_name})` : ''}
                        </span>
                        <button
                            type="button"
                            onClick={() => {
                                setPaymentData((prev) => ({ ...prev, lab_order_id: null }));
                                setSelectedOrderForPayment(null);
                            }}
                            className="text-indigo-600 dark:text-indigo-400 hover:underline font-bold text-[11px]"
                        >
                            {t('labs.details.payments.clear_allocation', 'إلغاء التخصيص (على الحساب)')}
                        </button>
                    </div>
                )}

                <div>
                    <label htmlFor="lab-payment-order-select" className="block text-xs font-bold text-indigo-800 dark:text-indigo-300 mb-1">
                        {t('labs.details.payments.form.order_label', 'الطلب')}
                    </label>
                    <select
                        id="lab-payment-order-select"
                        value={paymentData.lab_order_id || ''}
                        onChange={handleOrderSelectChange}
                        className="w-full p-2 rounded border border-slate-200 dark:border-slate-700 focus:ring-2 focus:ring-indigo-500 outline-none text-xs bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100"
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

                <div className="grid grid-cols-1 md:grid-cols-3 gap-3 mb-3">
                    <div>
                        <label htmlFor="lab-payment-amount" className="block text-xs font-bold text-indigo-800 dark:text-indigo-300 mb-1">{t('labs.details.payments.form.amount')}</label>
                        <input
                            id="lab-payment-amount"
                            type="number"
                            step="0.01"
                            min="0.01"
                            value={paymentData.amount}
                            onChange={(e) => setPaymentData({ ...paymentData, amount: e.target.value })}
                            className="w-full p-2 rounded border border-slate-200 dark:border-slate-700 focus:ring-2 focus:ring-indigo-500 outline-none bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 text-xs"
                            required
                        />
                    </div>
                    <div>
                        <label className="block text-xs font-bold text-indigo-800 dark:text-indigo-300 mb-1">{t('labs.details.payments.form.method')}</label>
                        <select
                            value={paymentData.method}
                            onChange={(e) => setPaymentData({ ...paymentData, method: e.target.value })}
                            className="w-full p-2 rounded border border-slate-200 dark:border-slate-700 focus:ring-2 focus:ring-indigo-500 outline-none bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 text-xs"
                        >
                            <option>Cash</option>
                            <option>Bank Transfer</option>
                            <option>Cheque</option>
                            <option>Vodafone Cash</option>
                        </select>
                    </div>
                    <div>
                        <label className="block text-xs font-bold text-indigo-800 dark:text-indigo-300 mb-1">{t('labs.details.payments.form.notes')}</label>
                        <input
                            type="text"
                            value={paymentData.notes}
                            onChange={(e) => setPaymentData({ ...paymentData, notes: e.target.value })}
                            className="w-full p-2 rounded border border-slate-200 dark:border-slate-700 focus:ring-2 focus:ring-indigo-500 outline-none bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 text-xs"
                        />
                    </div>
                </div>
                <button type="submit" className="w-full py-2 bg-indigo-600 text-white font-bold rounded-lg hover:bg-indigo-700 text-xs">
                    {t('labs.details.payments.form.submit')}
                </button>
            </form>
        )}

        {/* Mobile Cards (below md) */}
        <div className="block md:hidden space-y-3" data-testid="payments-cards-mobile">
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
                        className="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 p-4 shadow-sm space-y-2.5"
                    >
                        <div className="flex justify-between items-center">
                            <span className="text-lg font-bold text-emerald-600 dark:text-emerald-400 font-mono">
                                {payment.amount}
                            </span>
                            <span className="text-xs text-slate-500 dark:text-slate-400">
                                {pDate ? new Date(pDate).toLocaleDateString('ar-EG') : '-'}
                            </span>
                        </div>

                        <div className="flex items-center justify-between text-xs text-slate-600 dark:text-slate-300">
                            <span className="bg-slate-100 dark:bg-slate-800 px-2 py-0.5 rounded text-slate-700 dark:text-slate-200 font-medium">{pMethod}</span>
                            {payment.notes && <span className="text-slate-500 dark:text-slate-400 italic max-w-[200px] truncate">{payment.notes}</span>}
                        </div>

                        <div className="pt-2 border-t border-slate-100 dark:border-slate-800 flex items-center justify-between gap-2">
                            <div className="text-xs">
                                {linkedOrder ? (
                                    <div className="flex items-center gap-1 font-medium text-slate-700 dark:text-slate-200">
                                        <span className="text-teal-600 dark:text-teal-400 font-bold">{linkedOrder.work_type}</span>
                                        <span>({linkedOrder.patient_name})</span>
                                    </div>
                                ) : payment.lab_order_id ? (
                                    <span className="font-mono text-slate-500 dark:text-slate-400">#{payment.lab_order_id}</span>
                                ) : (
                                    <span className="text-amber-700 dark:text-amber-300 bg-amber-50 dark:bg-amber-950/50 px-2 py-0.5 rounded-full text-xs font-semibold">
                                        {t('labs.details.payments.on_account', 'على الحساب')}
                                    </span>
                                )}
                            </div>

                            {payment.lab_order_id ? (
                                <button
                                    type="button"
                                    onClick={() => handleDeallocate(payment)}
                                    className="px-2.5 py-1 text-xs font-bold text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-950/40 hover:bg-rose-100 rounded-lg transition-colors border border-rose-200 dark:border-rose-800 shrink-0"
                                >
                                    {t('labs.details.payments.deallocate_button', 'إلغاء الربط')}
                                </button>
                            ) : (
                                <button
                                    type="button"
                                    onClick={() => handleOpenAllocateModal(payment)}
                                    className="px-2.5 py-1 text-xs font-bold text-teal-700 dark:text-teal-300 bg-teal-50 dark:bg-teal-950/40 hover:bg-teal-100 rounded-lg transition-colors border border-teal-200 dark:border-teal-800 shrink-0"
                                >
                                    {t('labs.details.payments.allocate_button', 'ربط بطلب')}
                                </button>
                            )}
                        </div>
                    </div>
                );
            })}
            {payments.length === 0 && (
                <div className="p-8 text-center text-slate-500 dark:text-slate-400 bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800">
                    {t('labs.details.payments.table.empty', 'لا توجد مدفوعات مسجلة')}
                </div>
            )}
        </div>

        {/* Desktop Table (md+) */}
        <div className="hidden md:block bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 shadow-sm overflow-x-auto">
            <table className="w-full text-sm text-right">
                <thead className="bg-slate-50 dark:bg-slate-800/80 border-b border-border text-slate-600 dark:text-slate-300">
                    <tr>
                        <th className="p-3 font-medium">{t('labs.details.payments.table.date')}</th>
                        <th className="p-3 font-medium">{t('labs.details.payments.table.amount')}</th>
                        <th className="p-3 font-medium">{t('labs.details.payments.table.method')}</th>
                        <th className="p-3 font-medium">{t('labs.details.payments.table.linked_order', 'الطلب المرتبط')}</th>
                        <th className="p-3 font-medium">{t('labs.details.payments.table.notes')}</th>
                        <th className="p-3 font-medium text-center">{t('labs.details.orders.table.actions', 'إجراءات')}</th>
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
                            <tr key={payment.id} className="hover:bg-slate-50/50 dark:hover:bg-slate-800/50">
                                <td className="p-3 text-slate-600 dark:text-slate-300">{pDate ? new Date(pDate).toLocaleDateString('ar-EG') : '-'}</td>
                                <td className="p-3 font-bold text-emerald-600 dark:text-emerald-400">{payment.amount}</td>
                                <td className="p-3 text-slate-500 dark:text-slate-400">{pMethod}</td>
                                <td className="p-3 text-xs">
                                    {linkedOrder ? (
                                        <span className="font-medium text-slate-700 dark:text-slate-200">
                                            {linkedOrder.work_type} ({linkedOrder.patient_name})
                                        </span>
                                    ) : payment.lab_order_id ? (
                                        <span className="font-mono text-slate-500 dark:text-slate-400">#{payment.lab_order_id}</span>
                                    ) : (
                                        <span className="text-amber-700 dark:text-amber-300 bg-amber-50 dark:bg-amber-950/50 px-2 py-0.5 rounded-full text-xs font-semibold">
                                            {t('labs.details.payments.on_account', 'على الحساب')}
                                        </span>
                                    )}
                                </td>
                                <td className="p-3 text-slate-500 dark:text-slate-400 text-xs">{payment.notes || '-'}</td>
                                <td className="p-3 text-center">
                                    {payment.lab_order_id ? (
                                        <button
                                            type="button"
                                            onClick={() => handleDeallocate(payment)}
                                            className="px-2.5 py-1 text-xs font-bold text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-950/40 hover:bg-rose-100 rounded-lg transition-colors border border-rose-200 dark:border-rose-800"
                                        >
                                            {t('labs.details.payments.deallocate_button', 'إلغاء الربط')}
                                        </button>
                                    ) : (
                                        <button
                                            type="button"
                                            onClick={() => handleOpenAllocateModal(payment)}
                                            className="px-2.5 py-1 text-xs font-bold text-teal-700 dark:text-teal-300 bg-teal-50 dark:bg-teal-950/40 hover:bg-teal-100 rounded-lg transition-colors border border-teal-200 dark:border-teal-800"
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
                            <td colSpan="6" className="p-8 text-center text-slate-500 dark:text-slate-400">{t('labs.details.payments.table.empty')}</td>
                        </tr>
                    )}
                </tbody>
            </table>
        </div>
    </div>
);

export default LabPaymentsSubTab;
