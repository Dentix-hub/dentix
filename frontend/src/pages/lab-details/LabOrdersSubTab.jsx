import { Check } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import LabOrderStatusActions from '@/features/lab/LabOrderStatusActions';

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
    onStatusTransition,
    t,
}) => {
    const { i18n } = useTranslation();
    const dateLocale = i18n.language?.startsWith('ar') ? 'ar-EG' : 'en-US';

    return (
        <div className="space-y-4">
            {/* Dual Filters */}
            <div className="mb-4 flex flex-wrap gap-2">
                <select
                    aria-label={t('labs.details.orders.filter_all', 'كل الحالات')}
                    className="rounded-control border border-border bg-surface px-3 py-2 text-sm text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                    value={orderStatus}
                    onChange={(e) => setOrderStatus(e.target.value)}
                >
                    <option value="">{t('labs.details.orders.filter_all', 'كل الحالات')}</option>
                    <option value="pending">{t('labs.details.orders.filter_pending', 'معلق')}</option>
                    <option value="in_progress">{t('labs.details.orders.filter_in_progress', 'جاري التنفيذ')}</option>
                    <option value="try_in">{t('labs.details.orders.filter_try_in', 'تجربة')}</option>
                    <option value="completed">{t('labs.details.orders.filter_completed', 'مكتمل')}</option>
                    <option value="delivered">{t('labs.details.orders.filter_delivered', 'تم التسليم')}</option>
                    <option value="cancelled">{t('labs.details.orders.filter_cancelled', 'ملغي')}</option>
                </select>

                <select
                    aria-label={t('labs.details.orders.filter_payment_all', 'كل حالات السداد')}
                    className="rounded-control border border-border bg-surface px-3 py-2 text-sm text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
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
            <div className="block space-y-3 md:hidden" data-testid="orders-cards-mobile">
                {filteredOrders.map((order) => {
                    const paid = Number(order.paid_amount || 0);
                    const cost = Number(order.cost || 0);
                    const remaining = getOrderRemaining(order);
                    const isCancelled = order.status === 'cancelled';

                    return (
                        <div
                            key={order.id}
                            data-testid={`order-card-${order.id}`}
                            className="space-y-3 rounded-card border border-border bg-surface p-4"
                        >
                            <div className="flex items-start justify-between gap-2">
                                <div>
                                    <div className="text-base font-bold text-text-primary">{order.patient_name}</div>
                                    <div className="mt-0.5 text-xs text-text-secondary">
                                        <span className="font-medium text-text-primary">{order.work_type}</span>
                                        {order.material && <span> • {order.material}</span>}
                                        {order.shade && <span> ({order.shade})</span>}
                                        {(order.tooth_prescription || order.tooth_number) && (
                                            <span className="tabular-nums"> • #{order.tooth_prescription || order.tooth_number}</span>
                                        )}
                                    </div>
                                </div>
                                <div className="flex shrink-0 flex-wrap justify-end gap-1">
                                    {renderOrderStatusChip(order)}
                                    {renderPaymentStatusChip(order)}
                                </div>
                            </div>

                            <div className="grid grid-cols-3 gap-2 rounded-control border border-border bg-surface-subtle/60 p-2.5 text-center text-xs">
                                <div>
                                    <div className="mb-0.5 font-medium text-text-secondary">{t('labs.details.orders.table.cost', 'التكلفة')}</div>
                                    <div className="font-mono text-sm font-bold tabular-nums text-text-primary">{cost}</div>
                                </div>
                                <div>
                                    <div className="mb-0.5 font-medium text-text-secondary">{t('labs.details.orders.table.paid', 'المدفوع')}</div>
                                    <div className="font-mono text-sm font-bold tabular-nums text-emerald-600 dark:text-emerald-400">{paid}</div>
                                </div>
                                <div>
                                    <div className="mb-0.5 font-medium text-text-secondary">{t('labs.details.orders.table.remaining', 'المتبقي')}</div>
                                    <div className="font-mono text-sm font-bold tabular-nums text-amber-600 dark:text-amber-400">{remaining}</div>
                                </div>
                            </div>

                            <div className="text-xs tabular-nums text-text-muted">
                                {t('labs.details.orders.table.date', 'التاريخ')}: {new Date(order.order_date).toLocaleDateString(dateLocale)}
                            </div>

                            {onStatusTransition && Array.isArray(order.allowed_next_states) && (
                                <LabOrderStatusActions
                                    order={order}
                                    mode="immediate"
                                    compact
                                    showSectionLabel
                                    onTransition={(payload) => onStatusTransition(order, payload)}
                                    t={t}
                                />
                            )}

                            {!isCancelled && remaining > 0 && (
                                <div className="grid grid-cols-2 gap-2 pt-1">
                                    <button
                                        type="button"
                                        onClick={() => handleOpenSettleSheet(order)}
                                        className="flex w-full items-center justify-center gap-1.5 rounded-control bg-primary-700 px-3 py-2 text-xs font-bold text-white transition-colors hover:bg-primary-800"
                                    >
                                        <Check size={14} aria-hidden="true" />
                                        {t('labs.details.orders.settle_remaining', 'سدّدت المتبقي')}
                                    </button>
                                    <button
                                        type="button"
                                        onClick={() => handleOpenPartialPayment(order)}
                                        className="flex w-full items-center justify-center gap-1.5 rounded-control border border-border bg-surface-subtle px-3 py-2 text-xs font-bold text-text-primary transition-colors hover:bg-surface-hover"
                                    >
                                        {t('labs.details.orders.partial_payment', 'دفعة جزئية')}
                                    </button>
                                </div>
                            )}
                        </div>
                    );
                })}
                {filteredOrders.length === 0 && (
                    <div className="rounded-card border border-border bg-surface p-8 text-center text-text-secondary">
                        {t('labs.details.orders.table.empty', 'لا توجد طلبات')}
                    </div>
                )}
            </div>

            {/* Desktop Table (md+) */}
            <div className="hidden overflow-x-auto rounded-card border border-border bg-surface md:block">
                <table className="w-full text-start text-sm">
                    <thead className="border-b border-border bg-surface-subtle text-text-secondary">
                        <tr>
                            <th className="p-3 font-medium">{t('labs.details.orders.table.patient', 'المريض')}</th>
                            <th className="p-3 font-medium">{t('labs.details.orders.table.work', 'العمل')}</th>
                            <th className="p-3 font-medium">{t('labs.details.orders.table.status', 'الحالة')}</th>
                            <th className="p-3 font-medium">{t('labs.details.orders.table.cost', 'التكلفة')}</th>
                            <th className="p-3 font-medium">{t('labs.details.orders.table.paid', 'المدفوع')}</th>
                            <th className="p-3 font-medium">{t('labs.details.orders.table.remaining', 'المتبقي')}</th>
                            <th className="p-3 font-medium">{t('labs.details.orders.table.date', 'التاريخ')}</th>
                            <th className="p-3 text-center font-medium">{t('labs.details.orders.table.actions', 'إجراءات')}</th>
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-border">
                        {filteredOrders.map((order) => {
                            const paid = Number(order.paid_amount || 0);
                            const cost = Number(order.cost || 0);
                            const remaining = getOrderRemaining(order);
                            const isCancelled = order.status === 'cancelled';

                            return (
                                <tr key={order.id} className="hover:bg-surface-hover/50">
                                    <td className="p-3 font-bold text-text-primary">{order.patient_name}</td>
                                    <td className="p-3">
                                        <div className="font-medium text-text-primary">{order.work_type}</div>
                                        <div className="text-xs text-text-secondary">
                                            {order.material} {order.shade && `(${order.shade})`}
                                            {(order.tooth_prescription || order.tooth_number) && (
                                                <span className="ms-1 tabular-nums">• #{order.tooth_prescription || order.tooth_number}</span>
                                            )}
                                        </div>
                                    </td>
                                    <td className="p-3 align-top">
                                        <div className="flex flex-col items-start gap-1.5">
                                            <div className="flex flex-wrap items-center gap-1.5">
                                                {renderOrderStatusChip(order)}
                                                {renderPaymentStatusChip(order)}
                                            </div>
                                            {onStatusTransition && Array.isArray(order.allowed_next_states) && (
                                                <LabOrderStatusActions
                                                    order={order}
                                                    mode="immediate"
                                                    compact
                                                    collapsible
                                                    onTransition={(payload) => onStatusTransition(order, payload)}
                                                    t={t}
                                                />
                                            )}
                                        </div>
                                    </td>
                                    <td className="p-3 font-mono tabular-nums text-text-primary">{cost}</td>
                                    <td className="p-3 font-mono font-medium tabular-nums text-emerald-600 dark:text-emerald-400">{paid}</td>
                                    <td className="p-3 font-mono font-bold tabular-nums text-amber-600 dark:text-amber-400">{remaining}</td>
                                    <td className="p-3 tabular-nums text-text-secondary">{new Date(order.order_date).toLocaleDateString(dateLocale)}</td>
                                    <td className="p-3 text-center">
                                        {!isCancelled && remaining > 0 && (
                                            <div className="flex items-center justify-center gap-1.5">
                                                <button
                                                    type="button"
                                                    onClick={() => handleOpenSettleSheet(order)}
                                                    className="rounded-control bg-primary-700 px-2.5 py-1 text-xs font-bold text-white transition-colors hover:bg-primary-800"
                                                >
                                                    {t('labs.details.orders.settle_remaining', 'سدّدت المتبقي')}
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => handleOpenPartialPayment(order)}
                                                    className="rounded-control border border-border bg-surface-subtle px-2.5 py-1 text-xs font-bold text-text-primary transition-colors hover:bg-surface-hover"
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
                                <td colSpan="8" className="p-8 text-center text-text-secondary">{t('labs.details.orders.table.empty', 'لا توجد طلبات')}</td>
                            </tr>
                        )}
                    </tbody>
                </table>
            </div>
        </div>
    );
};

export default LabOrdersSubTab;
