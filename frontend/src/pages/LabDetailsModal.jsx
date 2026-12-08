import { useState, useEffect, useCallback, useContext } from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import { queryKeys } from '@/lib/queryClient';
import { financeKeys } from '@/features/finance/queryKeys';
import logger from '@/utils/logger';
import { useTranslation } from 'react-i18next';
import { X, FlaskConical } from 'lucide-react';
import { ConfirmDialog, Modal, toast } from '@/shared/ui';
import LabOverviewTab from './lab-details/LabOverviewTab';
import LabOrdersSubTab from './lab-details/LabOrdersSubTab';
import LabPaymentsSubTab from './lab-details/LabPaymentsSubTab';
import {
    getLabStats,
    getLabOrders,
    getLabPayments,
    createLabPayment,
    allocateLabPayment,
    deallocateLabPayment,
} from '../api';

const LabDetailsModal = ({ lab, isOpen, onClose, onUpdate }) => {
    const { t } = useTranslation();
    const queryClient = useContext(QueryClientContext);
    const [activeTab, setActiveTab] = useState('overview'); // overview, orders, payments
    const [stats, setStats] = useState(null);
    const [orders, setOrders] = useState([]);
    const [payments, setPayments] = useState([]);
    const [loading, setLoading] = useState(false);

    // Filters
    const [orderStatus, setOrderStatus] = useState('');
    const [paymentStatusFilter, setPaymentStatusFilter] = useState('all');

    // Payment Form
    const [showPaymentForm, setShowPaymentForm] = useState(false);
    const [paymentData, setPaymentData] = useState({ amount: '', notes: '', method: 'Cash', lab_order_id: null });
    const [selectedOrderForPayment, setSelectedOrderForPayment] = useState(null);

    // Settle Remaining Sheet (One-Tap Settle)
    const [settleSheetOrder, setSettleSheetOrder] = useState(null);
    const [settleSheetData, setSettleSheetData] = useState({ method: 'Cash', notes: '' });
    const [isSubmittingSettle, setIsSubmittingSettle] = useState(false);

    // Allocate Existing Payment Modal
    const [allocateModalPayment, setAllocateModalPayment] = useState(null);
    const [selectedAllocationOrderId, setSelectedAllocationOrderId] = useState('');
    const [isSubmittingAllocate, setIsSubmittingAllocate] = useState(false);
    const [deallocateTarget, setDeallocateTarget] = useState(null);

    const labId = lab?.id;

    const invalidateLabCaches = useCallback(() => {
        if (!queryClient) return;
        queryClient.invalidateQueries({ queryKey: financeKeys.all });
        queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats });
        queryClient.invalidateQueries({
            predicate: (query) => (
                Array.isArray(query.queryKey)
                && query.queryKey[0] === 'patient'
                && (query.queryKey[2] === 'lab-orders' || query.queryKey[2] === 'treatments')
            ),
        });
    }, [queryClient]);

    const loadData = useCallback(async () => {
        if (!labId) return;
        setLoading(true);
        try {
            const [statsRes, ordersRes, paymentsRes] = await Promise.all([
                getLabStats(labId),
                getLabOrders({ laboratory_id: labId }),
                getLabPayments(labId),
            ]);
            setStats(statsRes.data);
            setOrders(ordersRes.data || []);
            setPayments(paymentsRes.data || []);
        } catch (error) {
            logger.error("Failed to load lab details", error);
        } finally {
            setLoading(false);
        }
    }, [labId]);

    const loadOrders = useCallback(async () => {
        if (!labId) return;
        try {
            const res = await getLabOrders({ laboratory_id: labId, status: orderStatus || undefined });
            setOrders(res.data || []);
        } catch (error) {
            logger.error("Failed to filter orders", error);
        }
    }, [labId, orderStatus]);

    useEffect(() => {
        if (isOpen && labId) {
            loadData();
            setActiveTab('overview');
            setOrderStatus('');
            setPaymentStatusFilter('all');
            setShowPaymentForm(false);
            setSettleSheetOrder(null);
            setAllocateModalPayment(null);
        }
    }, [isOpen, labId, loadData]);

    // Reload orders when server-side status filter changes
    useEffect(() => {
        if (activeTab === 'orders' && labId) {
            loadOrders();
        }
    }, [activeTab, labId, loadOrders]);

    const getOrderRemaining = (order) => {
        const cost = Number(order.cost || 0);
        const paid = Number(order.paid_amount || 0);
        return order.remaining_amount != null
            ? Number(order.remaining_amount)
            : Math.max(0, cost - paid);
    };

    const getOrderPaymentStatus = (order) => {
        if (order.status === 'cancelled') return 'cancelled';
        const cost = Number(order.cost || 0);
        const paid = Number(order.paid_amount || 0);
        const remaining = getOrderRemaining(order);
        if (order.payment_status === 'paid' || (cost > 0 && remaining <= 0)) return 'paid';
        if (order.payment_status === 'partial' || paid > 0) return 'partial';
        return 'unpaid';
    };

    const filteredOrders = orders.filter((order) => {
        if (paymentStatusFilter && paymentStatusFilter !== 'all') {
            const status = getOrderPaymentStatus(order);
            if (status !== paymentStatusFilter) return false;
        }
        return true;
    });

    const handleAddPayment = async (e) => {
        e.preventDefault();
        const amt = parseFloat(paymentData.amount);
        if (!amt || amt <= 0) {
            toast.error(t('labs.details.payments.messages.invalid_amount', 'يرجى إدخال مبلغ صحيح أكبر من الصفر'));
            return;
        }
        if (paymentData.lab_order_id) {
            const targetOrder = orders.find(o => o.id === Number(paymentData.lab_order_id));
            if (targetOrder) {
                const remaining = getOrderRemaining(targetOrder);
                if (amt > remaining) {
                    toast.error(t('labs.details.payments.messages.overpay', 'المبلغ المدفوع يتجاوز المتبقي للطلب'));
                    return;
                }
            }
        }
        try {
            const payload = {
                amount: amt,
                method: paymentData.method,
                notes: paymentData.notes || undefined,
            };
            if (paymentData.lab_order_id) {
                payload.lab_order_id = Number(paymentData.lab_order_id);
            }
            await createLabPayment(lab.id, payload);
            setPaymentData({ amount: '', notes: '', method: 'Cash', lab_order_id: null });
            setSelectedOrderForPayment(null);
            setShowPaymentForm(false);
            invalidateLabCaches();
            await loadData();
            onUpdate?.();
        } catch (error) {
            const detail = error.response?.data?.detail;
            toast.error(typeof detail === 'string' ? detail : t('labs.details.payments.messages.add_fail'));
        }
    };

    const handleOpenSettleSheet = (order) => {
        setSettleSheetOrder(order);
        setSettleSheetData({ method: 'Cash', notes: '' });
    };

    const handleConfirmSettle = async (e) => {
        e?.preventDefault();
        if (!settleSheetOrder) return;
        const remaining = getOrderRemaining(settleSheetOrder);
        if (remaining <= 0) return;
        setIsSubmittingSettle(true);
        try {
            await createLabPayment(lab.id, {
                amount: remaining,
                method: settleSheetData.method,
                notes: settleSheetData.notes || undefined,
                lab_order_id: settleSheetOrder.id,
            });
            setSettleSheetOrder(null);
            invalidateLabCaches();
            await loadData();
            onUpdate?.();
        } catch (error) {
            const detail = error.response?.data?.detail;
            toast.error(typeof detail === 'string' ? detail : t('labs.details.payments.messages.add_fail'));
        } finally {
            setIsSubmittingSettle(false);
        }
    };

    const handleOpenPartialPayment = (order) => {
        const remaining = getOrderRemaining(order);
        setPaymentData({
            amount: remaining > 0 ? String(remaining) : '',
            notes: '',
            method: 'Cash',
            lab_order_id: order.id,
        });
        setSelectedOrderForPayment(order);
        setActiveTab('payments');
        setShowPaymentForm(true);
    };

    const handleOrderSelectChange = (e) => {
        const val = e.target.value;
        if (!val) {
            setPaymentData(prev => ({ ...prev, lab_order_id: null }));
            setSelectedOrderForPayment(null);
        } else {
            const orderId = Number(val);
            const found = orders.find(o => o.id === orderId);
            const remaining = found ? getOrderRemaining(found) : '';
            setPaymentData(prev => ({
                ...prev,
                lab_order_id: orderId,
                amount: remaining ? String(remaining) : prev.amount,
            }));
            setSelectedOrderForPayment(found || null);
        }
    };

    const handleOpenAllocateModal = (payment) => {
        setAllocateModalPayment(payment);
        setSelectedAllocationOrderId('');
    };

    const handleConfirmAllocate = async (e) => {
        e?.preventDefault();
        if (!allocateModalPayment || !selectedAllocationOrderId) return;
        setIsSubmittingAllocate(true);
        try {
            await allocateLabPayment(lab.id, allocateModalPayment.id, Number(selectedAllocationOrderId));
            setAllocateModalPayment(null);
            setSelectedAllocationOrderId('');
            invalidateLabCaches();
            await loadData();
            onUpdate?.();
        } catch (error) {
            const detail = error.response?.data?.detail;
            toast.error(typeof detail === 'string' ? detail : 'فشل ربط الدفعة بالطلب');
        } finally {
            setIsSubmittingAllocate(false);
        }
    };

    const handleDeallocate = (payment) => {
        setDeallocateTarget(payment);
    };

    const confirmDeallocate = async () => {
        if (!deallocateTarget) return;
        try {
            await deallocateLabPayment(lab.id, deallocateTarget.id);
            invalidateLabCaches();
            await loadData();
            onUpdate?.();
        } catch (error) {
            const detail = error.response?.data?.detail;
            toast.error(typeof detail === 'string' ? detail : 'فشل إلغاء الربط');
        }
    };

    const renderPaymentStatusChip = (order) => {
        const status = getOrderPaymentStatus(order);
        if (status === 'cancelled') {
            return (
                <span className="px-2.5 py-0.5 rounded-full text-xs font-bold inline-flex items-center bg-slate-100 text-slate-700">
                    {t('labs.details.orders.status_cancelled', 'ملغي')}
                </span>
            );
        }
        if (status === 'paid') {
            return (
                <span className="px-2.5 py-0.5 rounded-full text-xs font-bold inline-flex items-center bg-emerald-100 text-emerald-700">
                    {t('labs.details.orders.status_paid', 'مدفوع')}
                </span>
            );
        }
        if (status === 'partial') {
            return (
                <span className="px-2.5 py-0.5 rounded-full text-xs font-bold inline-flex items-center bg-amber-100 text-amber-700">
                    {t('labs.details.orders.status_partial', 'جزئي')}
                </span>
            );
        }
        return (
            <span className="px-2.5 py-0.5 rounded-full text-xs font-bold inline-flex items-center bg-rose-100 text-rose-700">
                {t('labs.details.orders.status_unpaid', 'غير مدفوع')}
            </span>
        );
    };

    const renderOrderStatusChip = (order) => {
        const status = order.status;
        if (status === 'completed') {
            return (
                <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-emerald-50 text-emerald-700 border border-emerald-200">
                    {t('labs.details.overview.status_completed', 'مكتمل')}
                </span>
            );
        }
        if (status === 'in_progress') {
            return (
                <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-blue-50 text-blue-700 border border-blue-200">
                    {t('labs.details.orders.filter_in_progress', 'جاري التنفيذ')}
                </span>
            );
        }
        if (status === 'cancelled') {
            return (
                <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-slate-100 text-slate-700 border border-slate-200">
                    {t('labs.details.orders.status_cancelled', 'ملغي')}
                </span>
            );
        }
        return (
            <span className="px-2 py-0.5 rounded-full text-xs font-medium bg-amber-50 text-amber-700 border border-amber-200">
                {t('labs.details.overview.status_pending', 'معلق')}
            </span>
        );
    };

    const eligibleOrdersForAllocation = allocateModalPayment
        ? orders.filter(o => o.status !== 'cancelled' && getOrderRemaining(o) >= Number(allocateModalPayment.amount))
        : [];

    if (!isOpen || !lab) return null;

    return (
        <div className="fixed inset-0 bg-black/50 z-50 flex items-center justify-center p-4 backdrop-blur-sm animate-in fade-in duration-200">
            <div className="bg-surface-elevated text-text-primary border border-border dark:bg-slate-900 dark:text-slate-100 w-full max-w-4xl rounded-2xl shadow-2xl max-h-[90vh] overflow-hidden flex flex-col">
                {/* Header */}
                <div className="p-6 bg-slate-50 dark:bg-slate-800/80 border-b border-border flex justify-between items-center">
                    <div className="flex items-center gap-4">
                        <div className="p-3 bg-teal-100 dark:bg-teal-950/70 rounded-xl text-teal-600 dark:text-teal-400">
                            <FlaskConical size={24} />
                        </div>
                        <div>
                            <h2 className="text-xl font-bold text-slate-800 dark:text-slate-100">{lab.name}</h2>
                            <div className="flex gap-3 text-sm text-slate-600 dark:text-slate-300">
                                {lab.phone && <span>{lab.phone}</span>}
                                {lab.contact_person && <span>• {lab.contact_person}</span>}
                            </div>
                        </div>
                    </div>
                    <button type="button" onClick={onClose} className="p-2 text-slate-600 hover:bg-slate-200 dark:text-slate-300 dark:hover:bg-slate-700 rounded-full transition-colors" aria-label="Close">
                        <X size={20} />
                    </button>
                </div>

                {/* Tabs */}
                <div className="flex border-b border-border px-6 bg-white dark:bg-slate-900 shrink-0">
                    <button
                        type="button"
                        onClick={() => setActiveTab('overview')}
                        className={`px-4 py-3 text-sm font-bold border-b-2 transition-colors ${activeTab === 'overview' ? 'border-teal-600 text-teal-600 dark:text-teal-400' : 'border-transparent text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white'}`}
                    >
                        {t('labs.details.tabs.overview')}
                    </button>
                    <button
                        type="button"
                        onClick={() => setActiveTab('orders')}
                        className={`px-4 py-3 text-sm font-bold border-b-2 transition-colors ${activeTab === 'orders' ? 'border-teal-600 text-teal-600 dark:text-teal-400' : 'border-transparent text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white'}`}
                    >
                        {t('labs.details.tabs.orders')} ({stats?.total_orders || 0})
                    </button>
                    <button
                        type="button"
                        onClick={() => setActiveTab('payments')}
                        className={`px-4 py-3 text-sm font-bold border-b-2 transition-colors ${activeTab === 'payments' ? 'border-teal-600 text-teal-600 dark:text-teal-400' : 'border-transparent text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white'}`}
                    >
                        {t('labs.details.tabs.payments')}
                    </button>
                </div>

                {/* Content */}
                <div className="flex-1 overflow-y-auto p-6 bg-slate-50/50 dark:bg-slate-950/40">
                    {loading && !stats ? (
                        <div className="flex justify-center py-12"><div className="animate-spin rounded-full h-8 w-8 border-b-2 border-teal-600"></div></div>
                    ) : (
                        <>
                            {activeTab === 'overview' && (
                                <LabOverviewTab
                                    stats={stats}
                                    onNavigatePayments={() => setActiveTab('payments')}
                                    t={t}
                                />
                            )}

                            {activeTab === 'orders' && (
                                <LabOrdersSubTab
                                    filteredOrders={filteredOrders}
                                    orderStatus={orderStatus}
                                    setOrderStatus={setOrderStatus}
                                    paymentStatusFilter={paymentStatusFilter}
                                    setPaymentStatusFilter={setPaymentStatusFilter}
                                    getOrderRemaining={getOrderRemaining}
                                    renderOrderStatusChip={renderOrderStatusChip}
                                    renderPaymentStatusChip={renderPaymentStatusChip}
                                    handleOpenSettleSheet={handleOpenSettleSheet}
                                    handleOpenPartialPayment={handleOpenPartialPayment}
                                    t={t}
                                />
                            )}

                            {activeTab === 'payments' && (
                                <LabPaymentsSubTab
                                    showPaymentForm={showPaymentForm}
                                    setShowPaymentForm={setShowPaymentForm}
                                    handleAddPayment={handleAddPayment}
                                    paymentData={paymentData}
                                    setPaymentData={setPaymentData}
                                    selectedOrderForPayment={selectedOrderForPayment}
                                    setSelectedOrderForPayment={setSelectedOrderForPayment}
                                    handleOrderSelectChange={handleOrderSelectChange}
                                    orders={orders}
                                    payments={payments}
                                    getOrderRemaining={getOrderRemaining}
                                    handleOpenAllocateModal={handleOpenAllocateModal}
                                    handleDeallocate={handleDeallocate}
                                    t={t}
                                />
                            )}
                        </>
                    )}
                </div>
            </div>

            {/* Settle Remaining Confirm Sheet / Modal */}
            {settleSheetOrder && (
                <Modal
                    isOpen={!!settleSheetOrder}
                    onClose={() => setSettleSheetOrder(null)}
                    title={t('labs.details.orders.settle_sheet.title', 'سداد المتبقي للطلب')}
                    size="sm"
                    mobileVariant="sheet"
                >
                    <div className="space-y-4">
                        <p className="text-xs text-slate-500 dark:text-slate-400 -mt-2">
                            {settleSheetOrder.work_type} — {settleSheetOrder.patient_name}
                        </p>

                        <div className="bg-teal-50 dark:bg-teal-950/40 border border-teal-100 dark:border-teal-800 p-3.5 rounded-xl text-center">
                            <div className="text-xs text-teal-700 dark:text-teal-300 font-medium mb-1">
                                {t('labs.details.orders.settle_sheet.amount_label', 'المبلغ المسدد')}
                            </div>
                            <div className="text-2xl font-bold text-teal-800 dark:text-teal-200 font-mono">
                                {getOrderRemaining(settleSheetOrder)}
                            </div>
                        </div>

                        <form onSubmit={handleConfirmSettle} className="space-y-3">
                            <div>
                                <label htmlFor="settle-sheet-method" className="block text-xs font-bold text-slate-700 dark:text-slate-300 mb-1">
                                    {t('labs.details.orders.settle_sheet.method_label', 'طريقة الدفع')}
                                </label>
                                <select
                                    id="settle-sheet-method"
                                    value={settleSheetData.method}
                                    onChange={(e) => setSettleSheetData(prev => ({ ...prev, method: e.target.value }))}
                                    className="w-full p-2.5 rounded-lg border border-slate-200 dark:border-slate-700 text-xs bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 focus:ring-2 focus:ring-teal-500 outline-none"
                                >
                                    <option>Cash</option>
                                    <option>Bank Transfer</option>
                                    <option>Cheque</option>
                                    <option>Vodafone Cash</option>
                                </select>
                            </div>

                            <div>
                                <label htmlFor="settle-sheet-notes" className="block text-xs font-bold text-slate-700 dark:text-slate-300 mb-1">
                                    {t('labs.details.orders.settle_sheet.notes_label', 'ملاحظات (اختياري)')}
                                </label>
                                <input
                                    id="settle-sheet-notes"
                                    type="text"
                                    value={settleSheetData.notes}
                                    onChange={(e) => setSettleSheetData(prev => ({ ...prev, notes: e.target.value }))}
                                    placeholder={t('labs.details.payments.form.notes', 'ملاحظات')}
                                    className="w-full p-2.5 rounded-lg border border-slate-200 dark:border-slate-700 text-xs bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 focus:ring-2 focus:ring-teal-500 outline-none"
                                />
                            </div>

                            <div className="flex gap-2 pt-2">
                                <button
                                    type="submit"
                                    disabled={isSubmittingSettle}
                                    className="flex-1 py-2.5 px-4 bg-teal-600 hover:bg-teal-700 disabled:opacity-50 text-white rounded-lg text-xs font-bold transition-colors shadow-sm"
                                >
                                    {isSubmittingSettle ? '...' : t('labs.details.orders.settle_sheet.confirm', 'تأكيد السداد')}
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setSettleSheetOrder(null)}
                                    className="py-2.5 px-4 bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 rounded-lg text-xs font-bold transition-colors"
                                >
                                    {t('labs.details.orders.settle_sheet.cancel', 'إلغاء')}
                                </button>
                            </div>
                        </form>
                    </div>
                </Modal>
            )}

            {/* Allocate Payment Modal */}
            {allocateModalPayment && (
                <Modal
                    isOpen={!!allocateModalPayment}
                    onClose={() => setAllocateModalPayment(null)}
                    title={t('labs.details.payments.allocate_modal.title', 'ربط الدفعة بطلب معمل')}
                    size="sm"
                    mobileVariant="sheet"
                >
                    <div className="space-y-4">
                        <div className="bg-slate-50 dark:bg-slate-800/80 p-3 rounded-xl text-xs space-y-1 border border-slate-100 dark:border-slate-700">
                            <div className="text-slate-500 dark:text-slate-400">
                                {t('labs.details.payments.table.amount', 'المبلغ')}:{' '}
                                <span className="font-bold text-emerald-600 dark:text-emerald-400 font-mono text-sm">{allocateModalPayment.amount}</span>
                            </div>
                            <div className="text-slate-500 dark:text-slate-400">
                                {t('labs.details.payments.table.method', 'الطريقة')}:{' '}
                                <span className="font-medium text-slate-700 dark:text-slate-200">{allocateModalPayment.method || allocateModalPayment.payment_method || 'Cash'}</span>
                            </div>
                            {allocateModalPayment.notes && (
                                <div className="text-slate-500 dark:text-slate-400">
                                    {t('labs.details.payments.table.notes', 'ملاحظات')}:{' '}
                                    <span className="text-slate-700 dark:text-slate-200">{allocateModalPayment.notes}</span>
                                </div>
                            )}
                        </div>

                        <div>
                            <label htmlFor="allocate-order-select" className="block text-xs font-bold text-slate-700 dark:text-slate-300 mb-1">
                                {t('labs.details.payments.allocate_modal.select_order_label', 'اختر الطلب المراد ربط الدفعة به')}
                            </label>
                            {eligibleOrdersForAllocation.length === 0 ? (
                                <p className="text-xs text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-950/40 p-3 rounded-lg border border-rose-200 dark:border-rose-800">
                                    {t('labs.details.payments.allocate_modal.no_eligible_orders', 'لا توجد طلبات مؤهلة (متبقيها أكبر أو يساوي مبلغ الدفعة)')}
                                </p>
                            ) : (
                                <select
                                    id="allocate-order-select"
                                    value={selectedAllocationOrderId}
                                    onChange={(e) => setSelectedAllocationOrderId(e.target.value)}
                                    className="w-full p-2.5 rounded-lg border border-slate-200 dark:border-slate-700 text-xs bg-white dark:bg-slate-800 text-slate-900 dark:text-slate-100 focus:ring-2 focus:ring-teal-500 outline-none"
                                >
                                    <option value="">-- {t('labs.details.payments.allocate_modal.select_order_label', 'اختر الطلب')} --</option>
                                    {eligibleOrdersForAllocation.map(o => {
                                        const rem = getOrderRemaining(o);
                                        return (
                                            <option key={o.id} value={o.id}>
                                                {o.work_type} — {o.patient_name} — {t('labs.details.orders.table.remaining', 'متبقي')} {rem}
                                            </option>
                                        );
                                    })}
                                </select>
                            )}
                        </div>

                        <div className="flex gap-2 pt-2">
                            <button
                                type="button"
                                onClick={handleConfirmAllocate}
                                disabled={!selectedAllocationOrderId || isSubmittingAllocate}
                                className="flex-1 py-2.5 px-4 bg-teal-600 hover:bg-teal-700 disabled:opacity-50 text-white rounded-lg text-xs font-bold transition-colors shadow-sm"
                            >
                                {isSubmittingAllocate ? '...' : t('labs.details.payments.allocate_modal.confirm', 'تأكيد الربط')}
                            </button>
                            <button
                                type="button"
                                onClick={() => setAllocateModalPayment(null)}
                                className="py-2.5 px-4 bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-200 rounded-lg text-xs font-bold transition-colors"
                            >
                                {t('labs.details.payments.allocate_modal.cancel', 'إلغاء')}
                            </button>
                        </div>
                    </div>
                </Modal>
            )}

            <ConfirmDialog
                isOpen={Boolean(deallocateTarget)}
                onClose={() => setDeallocateTarget(null)}
                onConfirm={confirmDeallocate}
                title={t('labs.details.payments.deallocate_button', 'إلغاء الربط')}
                message={t('labs.details.payments.confirm_deallocate', 'هل أنت متأكد من إلغاء ربط هذه الدفعة بالطلب؟ ستصبح دفعة على الحساب.')}
                confirmText={t('labs.details.payments.confirm_deallocate_btn', 'تأكيد إلغاء الربط')}
                cancelText={t('labs.details.payments.allocate_modal.cancel', 'إلغاء')}
                variant="danger"
            />
        </div>
    );
};

export default LabDetailsModal;
