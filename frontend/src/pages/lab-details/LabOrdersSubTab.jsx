import { Check } from 'lucide-react';

/** Orders tab for a laboratory showing status/payment filters, mobile cards, and desktop table. */
const LabOrdersSubTab = ({
    filteredOrders,
    orderStatus,
    setOrderStatus,
    paymentStatusFilter,
    setPaymentStatusFilter,
    getOrderRemaining,
    renderOrderStatusChip,
    renderPaymentStatusChip,
    handleOpenSettleSheet,
    handleOpenPartialPayment,
    t,
}) => (
    <div className="space-y-4 animate-in slide-in-from-bottom-2 fade-in duration-300">
        {/* Dual Filters */}
        <div className="flex flex-wrap gap-2 mb-4">
            <select
                aria-label={t('labs.details.orders.filter_all', 'كل الحالات')}
                className="p-2 border border-slate-200 dark:border-slate-700 rounded-lg text-sm bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 focus:ring-2 focus:ring-teal-500 outline-none"
                value={orderStatus}
                onChange={(e) => setOrderStatus(e.target.value)}
            >
                <option value="">{t('labs.details.orders.filter_all', 'كل الحالات')}</option>
                <option value="pending">{t('labs.details.orders.filter_pending', 'معلق (Pending)')}</option>
                <option value="in_progress">{t('labs.details.orders.filter_in_progress', 'جاري التنفيذ (In Progress)')}</option>
                <option value="completed">{t('labs.details.orders.filter_completed', 'مكتمل (Completed)')}</option>
            </select>

            <select
                aria-label={t('labs.details.orders.filter_payment_all', 'كل حالات السداد')}
                className="p-2 border border-slate-200 dark:border-slate-700 rounded-lg text-sm bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 focus:ring-2 focus:ring-teal-500 outline-none"
                value={paymentStatusFilter}
                onChange={(e) => setPaymentStatusFilter(e.target.value)}
            >
                <option value="all">{t('labs.details.orders.filter_payment_all', 'كل حالات السداد')}</option>
                <option value="unpaid">{t('labs.details.orders.filter_payment_unpaid', 'غير مدفوع')}</option>
                <option value="partial">{t('labs.details.orders.filter_payment_partial', 'جزئي')}</option>
                <option value="paid">{t('labs.details.orders.filter_payment_paid', 'مدفوع')}</option>
            </select>
        </div>

        {/* Mobile Cards (below md) */}
        <div className="block md:hidden space-y-3" data-testid="orders-cards-mobile">
            {filteredOrders.map((order) => {
                const paid = Number(order.paid_amount || 0);
                const cost = Number(order.cost || 0);
                const remaining = getOrderRemaining(order);
                const isCancelled = order.status === 'cancelled';

                return (
                    <div
                        key={order.id}
                        data-testid={`order-card-${order.id}`}
                        className="bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 p-4 shadow-sm space-y-3"
                    >
                        <div className="flex justify-between items-start gap-2">
                            <div>
                                <div className="font-bold text-slate-800 dark:text-slate-100 text-base">{order.patient_name}</div>
                                <div className="text-xs text-slate-500 dark:text-slate-400 mt-0.5">
                                    <span className="font-medium text-slate-700 dark:text-slate-300">{order.work_type}</span>
                                    {order.material && <span> • {order.material}</span>}
                                    {order.shade && <span> ({order.shade})</span>}
                                    {order.tooth_number && <span> • #{order.tooth_number}</span>}
                                </div>
                            </div>
                            <div className="flex flex-wrap gap-1 justify-end shrink-0">
                                {renderOrderStatusChip(order)}
                                {renderPaymentStatusChip(order)}
                            </div>
                        </div>

                        <div className="grid grid-cols-3 gap-2 bg-slate-50 dark:bg-slate-800/80 rounded-lg p-2.5 text-center text-xs border border-slate-100 dark:border-slate-700">
                            <div>
                                <div className="text-slate-500 dark:text-slate-400 font-medium mb-0.5">{t('labs.details.orders.table.cost', 'التكلفة')}</div>
                                <div className="font-bold text-slate-800 dark:text-slate-100 font-mono text-sm">{cost}</div>
                            </div>
                            <div>
                                <div className="text-slate-500 dark:text-slate-400 font-medium mb-0.5">{t('labs.details.orders.table.paid', 'المدفوع')}</div>
                                <div className="font-bold text-emerald-600 dark:text-emerald-400 font-mono text-sm">{paid}</div>
                            </div>
                            <div>
                                <div className="text-slate-500 dark:text-slate-400 font-medium mb-0.5">{t('labs.details.orders.table.remaining', 'المتبقي')}</div>
                                <div className="font-bold text-amber-600 dark:text-amber-400 font-mono text-sm">{remaining}</div>
                            </div>
                        </div>

                        <div className="text-[11px] text-slate-400 dark:text-slate-500">
                            {t('labs.details.orders.table.date', 'التاريخ')}: {new Date(order.order_date).toLocaleDateString('ar-EG')}
                        </div>

                        {!isCancelled && remaining > 0 && (
                            <div className="grid grid-cols-2 gap-2 pt-1">
                                <button
                                    type="button"
                                    onClick={() => handleOpenSettleSheet(order)}
                                    className="w-full py-2 px-3 bg-teal-600 hover:bg-teal-700 text-white rounded-lg text-xs font-bold transition-colors shadow-sm flex items-center justify-center gap-1.5"
                                >
                                    <Check size={14} />
                                    {t('labs.details.orders.settle_remaining', 'سدّدت المتبقي')}
                                </button>
                                <button
                                    type="button"
                                    onClick={() => handleOpenPartialPayment(order)}
                                    className="w-full py-2 px-3 bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 rounded-lg text-xs font-bold transition-colors flex items-center justify-center gap-1.5 border border-slate-200 dark:border-slate-700"
                                >
                                    {t('labs.details.orders.partial_payment', 'دفعة جزئية')}
                                </button>
                            </div>
                        )}
                    </div>
                );
            })}
            {filteredOrders.length === 0 && (
                <div className="p-8 text-center text-slate-500 dark:text-slate-400 bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800">
                    {t('labs.details.orders.table.empty', 'لا توجد طلبات')}
                </div>
            )}
        </div>

        {/* Desktop Table (md+) */}
        <div className="hidden md:block bg-white dark:bg-slate-900 rounded-xl border border-slate-200 dark:border-slate-800 shadow-sm overflow-x-auto">
            <table className="w-full text-sm text-right">
                <thead className="bg-slate-50 dark:bg-slate-800/80 border-b border-border text-slate-600 dark:text-slate-300">
                    <tr>
                        <th className="p-3 font-medium">{t('labs.details.orders.table.patient', 'المريض')}</th>
                        <th className="p-3 font-medium">{t('labs.details.orders.table.work', 'العمل')}</th>
                        <th className="p-3 font-medium">{t('labs.details.orders.table.status', 'الحالة')}</th>
                        <th className="p-3 font-medium">{t('labs.details.orders.table.cost', 'التكلفة')}</th>
                        <th className="p-3 font-medium">{t('labs.details.orders.table.paid', 'المدفوع')}</th>
                        <th className="p-3 font-medium">{t('labs.details.orders.table.remaining', 'المتبقي')}</th>
                        <th className="p-3 font-medium">{t('labs.details.orders.table.date', 'التاريخ')}</th>
                        <th className="p-3 font-medium text-center">{t('labs.details.orders.table.actions', 'إجراءات')}</th>
                    </tr>
                </thead>
                <tbody className="divide-y divide-border">
                    {filteredOrders.map((order) => {
                        const paid = Number(order.paid_amount || 0);
                        const cost = Number(order.cost || 0);
                        const remaining = getOrderRemaining(order);
                        const isCancelled = order.status === 'cancelled';

                        return (
                            <tr key={order.id} className="hover:bg-slate-50/50 dark:hover:bg-slate-800/50">
                                <td className="p-3 font-bold text-slate-700 dark:text-slate-200">{order.patient_name}</td>
                                <td className="p-3">
                                    <div className="font-medium text-slate-800 dark:text-slate-100">{order.work_type}</div>
                                    <div className="text-xs text-slate-500 dark:text-slate-400">{order.material} {order.shade && `(${order.shade})`}</div>
                                </td>
                                <td className="p-3">
                                    <div className="flex flex-col gap-1 items-start">
                                        {renderOrderStatusChip(order)}
                                        {renderPaymentStatusChip(order)}
                                    </div>
                                </td>
                                <td className="p-3 font-mono">{cost}</td>
                                <td className="p-3 font-mono text-emerald-600 dark:text-emerald-400 font-medium">{paid}</td>
                                <td className="p-3 font-mono text-amber-600 dark:text-amber-400 font-bold">{remaining}</td>
                                <td className="p-3 text-slate-500 dark:text-slate-400">{new Date(order.order_date).toLocaleDateString('ar-EG')}</td>
                                <td className="p-3 text-center">
                                    {!isCancelled && remaining > 0 && (
                                        <div className="flex items-center justify-center gap-1.5">
                                            <button
                                                type="button"
                                                onClick={() => handleOpenSettleSheet(order)}
                                                className="px-2.5 py-1 text-xs font-bold bg-teal-600 text-white hover:bg-teal-700 rounded-lg transition-colors shadow-sm"
                                            >
                                                {t('labs.details.orders.settle_remaining', 'سدّدت المتبقي')}
                                            </button>
                                            <button
                                                type="button"
                                                onClick={() => handleOpenPartialPayment(order)}
                                                className="px-2.5 py-1 text-xs font-bold bg-slate-100 text-slate-700 hover:bg-slate-200 dark:bg-slate-800 dark:text-slate-200 dark:hover:bg-slate-700 rounded-lg transition-colors border border-slate-200 dark:border-slate-700"
                                            >
                                                {t('labs.details.orders.partial_payment', 'دفعة جزئية')}
                                            </button>
                                        </div>
                                    )}
                                </td>
                            </tr>
                        );
                    })}
                    {filteredOrders.length === 0 && (
                        <tr>
                            <td colSpan="8" className="p-8 text-center text-slate-500 dark:text-slate-400">{t('labs.details.orders.table.empty', 'لا توجد طلبات')}</td>
                        </tr>
                    )}
                </tbody>
            </table>
        </div>
    </div>
);

export default LabOrdersSubTab;
