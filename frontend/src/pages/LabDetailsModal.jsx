import { useState, useEffect, useCallback, useContext } from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import { queryKeys } from '@/lib/queryClient';
import { financeKeys } from '@/features/finance/queryKeys';
import logger from '@/utils/logger';
import { useTranslation } from 'react-i18next';
import { FlaskConical } from 'lucide-react';
import { Button, ConfirmDialog, Modal, toast } from '@/shared/ui';
import FencedOperationNotice from '@/shared/ui/FencedOperationNotice';
import { useFencedOperations } from '@/pwa/useFencedOperations';
import { formatApiError } from '@/utils/formatApiError';
import LabOverviewTab from './lab-details/LabOverviewTab';
import LabOrdersSubTab from './lab-details/LabOrdersSubTab';
import LabPaymentsSubTab from './lab-details/LabPaymentsSubTab';
import LabOrderStatusBadge from '@/features/lab/LabOrderStatusBadge';
import { normalizeLabOrderStatus } from '@/features/lab/labOrderStatusUtils';
import {
    getLabStats,
    getLabOrders,
    getLabPayments,
    createLabPayment,
    allocateLabPayment,
    deallocateLabPayment,
    updateLabOrder,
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
    const [manualFencedConfirmed, setManualFencedConfirmed] = useState(false);

    // Settle Remaining Sheet (One-Tap Settle)
    const [settleSheetOrder, setSettleSheetOrder] = useState(null);
    const [settleSheetData, setSettleSheetData] = useState({ method: 'Cash', notes: '' });
    const [isSubmittingSettle, setIsSubmittingSettle] = useState(false);
    const [settleFencedConfirmed, setSettleFencedConfirmed] = useState(false);

    const labId = lab?.id;
    const manualPaymentTargetId = labId
        ? (paymentData.lab_order_id ? `${labId}:${paymentData.lab_order_id}` : String(labId))
        : '__none__';
    const settlePaymentTargetId = labId && settleSheetOrder
        ? `${labId}:${settleSheetOrder.id}`
        : '__none__';
    const manualFencedOps = useFencedOperations({
        operation: 'lab_payment.create',
        targetId: manualPaymentTargetId,
    });
    const settleFencedOps = useFencedOperations({
        operation: 'lab_payment.create',
        targetId: settlePaymentTargetId,
    });

    useEffect(() => {
        setManualFencedConfirmed(false);
    }, [manualPaymentTargetId, showPaymentForm]);

    useEffect(() => {
        setSettleFencedConfirmed(false);
    }, [settlePaymentTargetId]);

    // Allocate Existing Payment Modal
    const [allocateModalPayment, setAllocateModalPayment] = useState(null);
    const [selectedAllocationOrderId, setSelectedAllocationOrderId] = useState('');
    const [isSubmittingAllocate, setIsSubmittingAllocate] = useState(false);
    const [deallocateTarget, setDeallocateTarget] = useState(null);

    const labIdForEffects = lab?.id;
    void labIdForEffects;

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
        if (manualFencedOps.length > 0 && !manualFencedConfirmed) {
            return;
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
            if (manualFencedOps.length > 0 && manualFencedConfirmed) {
                await createLabPayment(lab.id, payload, { confirmNewAfterFenced: true });
            } else {
                await createLabPayment(lab.id, payload);
            }
            setPaymentData({ amount: '', notes: '', method: 'Cash', lab_order_id: null });
            setSelectedOrderForPayment(null);
            setShowPaymentForm(false);
            setManualFencedConfirmed(false);
            invalidateLabCaches();
            await loadData();
            onUpdate?.();
        } catch (error) {
            toast.error(formatApiError(error, t('labs.details.payments.messages.add_fail')));
        }
    };

    const handleQuickStatusTransition = async (order, payload) => {
        try {
            await updateLabOrder(order.id, payload);
            invalidateLabCaches();
            await loadData();
            onUpdate?.();
        } catch (error) {
            toast.error(formatApiError(error, t('patientDetails.lab_orders.save_error', 'فشل تحديث حالة الطلب')));
            logger.error('Failed to update lab order status', error);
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
        if (settleFencedOps.length > 0 && !settleFencedConfirmed) {
            return;
        }
        setIsSubmittingSettle(true);
        try {
            const settlePayload = {
                amount: remaining,
                method: settleSheetData.method,
                notes: settleSheetData.notes || undefined,
                lab_order_id: settleSheetOrder.id,
            };
            if (settleFencedOps.length > 0 && settleFencedConfirmed) {
                await createLabPayment(lab.id, settlePayload, { confirmNewAfterFenced: true });
            } else {
                await createLabPayment(lab.id, settlePayload);
            }
            setSettleSheetOrder(null);
            setSettleFencedConfirmed(false);
            invalidateLabCaches();
            await loadData();
            onUpdate?.();
        } catch (error) {
            toast.error(formatApiError(error, t('labs.details.payments.messages.add_fail')));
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
            toast.error(typeof detail === 'string' ? detail : t('labs.details.payments.messages.allocate_fail', 'فشل ربط الدفعة بالطلب'));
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
            toast.error(typeof detail === 'string' ? detail : t('labs.details.payments.messages.deallocate_fail', 'فشل إلغاء الربط'));
        }
    };

    const translatePaymentMethod = (method) => {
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
    };

    const renderPaymentStatusChip = (order) => {
        const status = getOrderPaymentStatus(order);
        if (status === 'cancelled') {
            return (
                <span className="inline-flex items-center rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-bold text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                    {t('labs.details.orders.status_cancelled', 'ملغي')}
                </span>
            );
        }
        if (status === 'paid') {
            return (
                <span className="inline-flex items-center rounded-full bg-emerald-100 px-2.5 py-0.5 text-xs font-bold text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300">
                    {t('labs.details.orders.status_paid', 'مدفوع')}
                </span>
            );
        }
        if (status === 'partial') {
            return (
                <span className="inline-flex items-center rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-bold text-amber-800 dark:bg-amber-950/60 dark:text-amber-300">
                    {t('labs.details.orders.status_partial', 'جزئي')}
                </span>
            );
        }
        return (
            <span className="inline-flex items-center rounded-full bg-rose-100 px-2.5 py-0.5 text-xs font-bold text-rose-700 dark:bg-rose-950/60 dark:text-rose-300">
                {t('labs.details.orders.status_unpaid', 'غير مدفوع')}
            </span>
        );
    };

    const renderOrderStatusChip = (order) => {
        const status = normalizeLabOrderStatus(order.status);
        const labelMap = {
            completed: t('labs.details.overview.status_completed', 'مكتمل'),
            delivered: t('labs.details.orders.filter_delivered', 'تم التسليم'),
            in_progress: t('labs.details.orders.filter_in_progress', 'جاري التنفيذ'),
            try_in: t('labs.details.orders.filter_try_in', 'تجربة'),
            cancelled: t('labs.details.orders.status_cancelled', 'ملغي'),
            pending: t('labs.details.overview.status_pending', 'معلق'),
        };
        return (
            <LabOrderStatusBadge
                status={status}
                label={labelMap[status] || labelMap.pending}
                t={t}
            />
        );
    };

    const eligibleOrdersForAllocation = allocateModalPayment
        ? orders.filter(o => o.status !== 'cancelled' && getOrderRemaining(o) >= Number(allocateModalPayment.amount))
        : [];

    if (!isOpen || !lab) return null;

    return (
        <>
            <Modal
                isOpen={Boolean(isOpen && lab)}
                onClose={onClose}
                title=""
                size="4xl"
                scrollable={false}
                mobileVariant="dialog"
                className="rounded-2xl dark:bg-slate-900"
            >
                <div className="flex min-h-0 flex-col">
                    {/* Header */}
                    <div className="flex items-center gap-3.5 border-b border-border pb-4">
                        <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-control bg-primary/10 text-primary">
                            <FlaskConical size={22} aria-hidden="true" />
                        </div>
                        <div className="min-w-0">
                            <h2 className="truncate text-lg font-bold text-text-primary dark:text-slate-100 sm:text-xl">{lab.name}</h2>
                            <div className="flex flex-wrap gap-3 text-sm text-text-secondary">
                                {lab.phone && <span dir="ltr" className="tabular-nums">{lab.phone}</span>}
                                {lab.contact_person && <span>• {lab.contact_person}</span>}
                            </div>
                        </div>
                    </div>

                    {/* Tabs */}
                    <div className="mt-2 flex shrink-0 border-b border-border">
                        <button
                            type="button"
                            onClick={() => setActiveTab('overview')}
                            className={`border-b-2 px-4 py-2.5 text-sm font-bold transition-colors ${activeTab === 'overview' ? 'border-primary text-primary' : 'border-transparent text-text-secondary hover:text-text-primary'}`}
                        >
                            {t('labs.details.tabs.overview')}
                        </button>
                        <button
                            type="button"
                            onClick={() => setActiveTab('orders')}
                            className={`border-b-2 px-4 py-2.5 text-sm font-bold tabular-nums transition-colors ${activeTab === 'orders' ? 'border-primary text-primary' : 'border-transparent text-text-secondary hover:text-text-primary'}`}
                        >
                            {t('labs.details.tabs.orders')} ({stats?.total_orders || 0})
                        </button>
                        <button
                            type="button"
                            onClick={() => setActiveTab('payments')}
                            className={`border-b-2 px-4 py-2.5 text-sm font-bold transition-colors ${activeTab === 'payments' ? 'border-primary text-primary' : 'border-transparent text-text-secondary hover:text-text-primary'}`}
                        >
                            {t('labs.details.tabs.payments')}
                        </button>
                    </div>

                    {/* Content */}
                    <div className="pt-4">
                        {loading && !stats ? (
                            <div className="flex justify-center py-12"><div className="h-8 w-8 animate-spin rounded-full border-b-2 border-primary" /></div>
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
                                        onStatusTransition={handleQuickStatusTransition}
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
                                        fencedOperations={manualFencedOps}
                                        fencedConfirmed={manualFencedConfirmed}
                                        onFencedConfirmChange={setManualFencedConfirmed}
                                        t={t}
                                    />
                                )}
                            </>
                        )}
                    </div>
                </div>
            </Modal>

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
                        <p className="-mt-2 text-xs text-text-secondary">
                            {settleSheetOrder.work_type} — {settleSheetOrder.patient_name}
                        </p>

                        <div className="rounded-card border border-primary/20 bg-primary/5 p-3.5 text-center">
                            <div className="mb-1 text-xs font-medium text-primary">
                                {t('labs.details.orders.settle_sheet.amount_label', 'المبلغ المسدد')}
                            </div>
                            <div className="font-mono text-2xl font-bold tabular-nums text-text-primary">
                                {getOrderRemaining(settleSheetOrder)}
                            </div>
                        </div>

                        <form onSubmit={handleConfirmSettle} className="space-y-3">
                            <div>
                                <label htmlFor="settle-sheet-method" className="mb-1 block text-xs font-bold text-text-secondary">
                                    {t('labs.details.orders.settle_sheet.method_label', 'طريقة الدفع')}
                                </label>
                                <select
                                    id="settle-sheet-method"
                                    value={settleSheetData.method}
                                    onChange={(e) => setSettleSheetData(prev => ({ ...prev, method: e.target.value }))}
                                    className="w-full rounded-control border border-border bg-surface p-2.5 text-xs text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                >
                                    <option value="Cash">{t('labs.details.payments.methods.cash', 'نقدي')}</option>
                                    <option value="Bank Transfer">{t('labs.details.payments.methods.bank_transfer', 'تحويل بنكي')}</option>
                                    <option value="Cheque">{t('labs.details.payments.methods.cheque', 'شيك')}</option>
                                    <option value="Vodafone Cash">{t('labs.details.payments.methods.vodafone_cash', 'فودافون كاش')}</option>
                                </select>
                            </div>

                            <div>
                                <label htmlFor="settle-sheet-notes" className="mb-1 block text-xs font-bold text-text-secondary">
                                    {t('labs.details.orders.settle_sheet.notes_label', 'ملاحظات (اختياري)')}
                                </label>
                                <input
                                    id="settle-sheet-notes"
                                    type="text"
                                    value={settleSheetData.notes}
                                    onChange={(e) => setSettleSheetData(prev => ({ ...prev, notes: e.target.value }))}
                                    placeholder={t('labs.details.payments.form.notes', 'ملاحظات')}
                                    className="w-full rounded-control border border-border bg-surface p-2.5 text-xs text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                />
                            </div>

                            <FencedOperationNotice
                                fencedOperations={settleFencedOps}
                                confirmed={settleFencedConfirmed}
                                onConfirmChange={setSettleFencedConfirmed}
                                disabled={isSubmittingSettle}
                            />

                            <div className="flex gap-2 pt-2">
                                <Button
                                    type="submit"
                                    variant="primary"
                                    size="sm"
                                    isLoading={isSubmittingSettle}
                                    disabled={settleFencedOps.length > 0 && !settleFencedConfirmed}
                                    className="flex-1 py-2.5"
                                >
                                    {isSubmittingSettle ? '...' : t('labs.details.orders.settle_sheet.confirm', 'تأكيد السداد')}
                                </Button>
                                <Button
                                    type="button"
                                    variant="secondary"
                                    size="sm"
                                    onClick={() => setSettleSheetOrder(null)}
                                    className="py-2.5"
                                >
                                    {t('labs.details.orders.settle_sheet.cancel', 'إلغاء')}
                                </Button>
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
                        <div className="space-y-1 rounded-card border border-border bg-surface-subtle p-3 text-xs">
                            <div className="text-text-secondary">
                                {t('labs.details.payments.table.amount', 'المبلغ')}:{' '}
                                <span className="font-mono text-sm font-bold tabular-nums text-emerald-600 dark:text-emerald-400">{allocateModalPayment.amount}</span>
                            </div>
                            <div className="text-text-secondary">
                                {t('labs.details.payments.table.method', 'الطريقة')}:{' '}
                                <span className="font-medium text-text-primary">{translatePaymentMethod(allocateModalPayment.method || allocateModalPayment.payment_method)}</span>
                            </div>
                            {allocateModalPayment.notes && (
                                <div className="text-text-secondary">
                                    {t('labs.details.payments.table.notes', 'ملاحظات')}:{' '}
                                    <span className="text-text-primary">{allocateModalPayment.notes}</span>
                                </div>
                            )}
                        </div>

                        <div>
                            <label htmlFor="allocate-order-select" className="mb-1 block text-xs font-bold text-text-secondary">
                                {t('labs.details.payments.allocate_modal.select_order_label', 'اختر الطلب المراد ربط الدفعة به')}
                            </label>
                            {eligibleOrdersForAllocation.length === 0 ? (
                                <p className="rounded-control border border-rose-200 bg-rose-50 p-3 text-xs text-rose-700 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-300">
                                    {t('labs.details.payments.allocate_modal.no_eligible_orders', 'لا توجد طلبات مؤهلة (متبقيها أكبر أو يساوي مبلغ الدفعة)')}
                                </p>
                            ) : (
                                <select
                                    id="allocate-order-select"
                                    value={selectedAllocationOrderId}
                                    onChange={(e) => setSelectedAllocationOrderId(e.target.value)}
                                    className="w-full rounded-control border border-border bg-surface p-2.5 text-xs text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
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
                            <Button
                                type="button"
                                variant="primary"
                                size="sm"
                                onClick={handleConfirmAllocate}
                                disabled={!selectedAllocationOrderId || isSubmittingAllocate}
                                isLoading={isSubmittingAllocate}
                                className="flex-1 py-2.5"
                            >
                                {isSubmittingAllocate ? '...' : t('labs.details.payments.allocate_modal.confirm', 'تأكيد الربط')}
                            </Button>
                            <Button
                                type="button"
                                variant="secondary"
                                size="sm"
                                onClick={() => setAllocateModalPayment(null)}
                                className="py-2.5"
                            >
                                {t('labs.details.payments.allocate_modal.cancel', 'إلغاء')}
                            </Button>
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
        </>
    );
};

export default LabDetailsModal;
