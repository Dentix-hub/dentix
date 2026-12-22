import { useState, useCallback, useContext } from 'react';
import { useQuery, QueryClientContext } from '@tanstack/react-query';
import logger from '@/utils/logger';
import { FlaskConical, CheckCircle, Clock, AlertCircle, Plus, Edit2, Trash2, Banknote } from 'lucide-react';
import { getPatientLabOrders, getLaboratories, createLabOrder, updateLabOrder, deleteLabOrder, createLabPayment, getPatientTreatments } from '@/api';
import { useTranslation } from 'react-i18next';
import { Button, ConfirmDialog, Modal, toast } from '@/shared/ui';
import { formatApiError } from '@/utils/formatApiError';
import { queryKeys } from '@/lib/queryClient';
import { financeKeys } from '@/features/finance/queryKeys';
import { invalidatePatientClinicalQueries } from '@/features/patients/utils/invalidatePatientClinicalQueries';
import LabOrderStatusActions from './LabOrderStatusActions';

const STANDARD_WORK_TYPES = [
    'Crown',
    'Bridge',
    'Veneer',
    'Inlay',
    'Onlay',
    'Denture',
    'Partial Denture',
    'Implant Crown',
    'Other',
];

const INITIAL_LAB_ORDER = {
    laboratory_id: '',
    treatment_id: '',
    work_type: '',
    tooth_number: '',
    shade: '',
    material: '',
    cost: '',
    paid_now: '',
    price_to_patient: '',
    delivery_date: '',
    status: 'pending',
    status_reason: '',
    is_revision: false,
    notes: '',
};

const roundMoney = (val) => Math.round((Number(val) || 0) * 100) / 100;

const getOrderRemaining = (order) => {
    if (!order || order.status === 'cancelled') return 0;
    if (order.remaining_amount != null) {
        return Math.max(0, roundMoney(order.remaining_amount));
    }
    return Math.max(0, roundMoney((Number(order.cost) || 0) - (Number(order.paid_amount) || 0)));
};

const INITIAL_PAYMENT_FORM = {
    amount: '',
    method: 'Cash',
    notes: '',
};

const LabOrdersTab = ({ patientId, treatments = null, readOnly = false, canPayLab = undefined }) => {
    const { t } = useTranslation();
    const queryClient = useContext(QueryClientContext);
    const allowLabPayment = canPayLab !== undefined ? Boolean(canPayLab) : !readOnly;

    const labOrdersQuery = useQuery({
        queryKey: ['patient', patientId, 'lab-orders'],
        queryFn: async () => {
            const res = await getPatientLabOrders(patientId);
            return Array.isArray(res?.data) ? res.data : [];
        },
        enabled: Boolean(patientId),
    });
    const laboratoriesQuery = useQuery({
        queryKey: ['laboratories'],
        queryFn: async () => {
            const res = await getLaboratories();
            return Array.isArray(res?.data) ? res.data : [];
        },
        enabled: Boolean(patientId),
    });
    const treatmentsQuery = useQuery({
        queryKey: ['patient', patientId, 'treatments'],
        queryFn: async () => {
            const res = await getPatientTreatments(patientId);
            return Array.isArray(res?.data) ? res.data : [];
        },
        enabled: Boolean(patientId) && !Array.isArray(treatments),
    });

    const labOrders = labOrdersQuery.data ?? [];
    const laboratories = laboratoriesQuery.data ?? [];
    const patientTreatments = Array.isArray(treatments) ? treatments : (treatmentsQuery.data ?? []);
    const loading = labOrdersQuery.isLoading;
    const loadError = labOrdersQuery.isError;
    const reload = labOrdersQuery.refetch;

    const [isSaving, setIsSaving] = useState(false);
    const [modalError, setModalError] = useState('');
    // Modal State
    const [isLabOrderModalOpen, setIsLabOrderModalOpen] = useState(false);
    const [editingLabOrder, setEditingLabOrder] = useState(null);
    const [newLabOrder, setNewLabOrder] = useState(INITIAL_LAB_ORDER);
    const [deleteOrderId, setDeleteOrderId] = useState(null);
    const [payingOrder, setPayingOrder] = useState(null);
    const [paymentForm, setPaymentForm] = useState(INITIAL_PAYMENT_FORM);
    const [paymentModalError, setPaymentModalError] = useState('');
    const [isSubmittingPayment, setIsSubmittingPayment] = useState(false);

    const patchLabOrdersCache = useCallback((updater) => {
        if (!queryClient || !patientId) return false;
        const pid = String(patientId);
        const pidNum = Number(patientId);
        queryClient.setQueryData(['patient', patientId, 'lab-orders'], updater);
        if (pid !== patientId) {
            queryClient.setQueryData(['patient', pid, 'lab-orders'], updater);
        }
        if (!Number.isNaN(pidNum) && pidNum !== patientId) {
            queryClient.setQueryData(['patient', pidNum, 'lab-orders'], updater);
        }
        return true;
    }, [queryClient, patientId]);

    const invalidateLabQueries = useCallback(() => {
        if (!queryClient || !patientId) return;
        const pid = String(patientId);
        const pidNum = Number(patientId);
        queryClient.invalidateQueries({ queryKey: ['patient', pid, 'lab-orders'] });
        if (!Number.isNaN(pidNum) && pidNum !== pid) {
            queryClient.invalidateQueries({ queryKey: ['patient', pidNum, 'lab-orders'] });
        }
        queryClient.invalidateQueries({ queryKey: queryKeys.upcomingLabAlerts });
        queryClient.invalidateQueries({ queryKey: queryKeys.labs });
        queryClient.invalidateQueries({ queryKey: financeKeys.all });
        queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats });
        invalidatePatientClinicalQueries(queryClient, patientId);
    }, [queryClient, patientId]);

    const handleOpenPaymentModal = (order) => {
        const remaining = getOrderRemaining(order);
        setPayingOrder(order);
        setPaymentForm({
            amount: remaining > 0 ? String(remaining) : '',
            method: 'Cash',
            notes: '',
        });
        setPaymentModalError('');
    };

    const handleSubmitLabPayment = async (e) => {
        e?.preventDefault?.();
        if (!payingOrder || isSubmittingPayment) return;
        const remaining = getOrderRemaining(payingOrder);
        const rawAmount = parseFloat(paymentForm.amount);
        const amt = roundMoney(rawAmount);
        if (!Number.isFinite(rawAmount) || amt <= 0) {
            const msg = t('patientDetails.lab_orders.payment_modal.invalid_amount', 'يرجى إدخال مبلغ صحيح أكبر من الصفر');
            setPaymentModalError(msg);
            toast.error(msg);
            return;
        }
        if (amt > remaining) {
            const msg = t('patientDetails.lab_orders.payment_modal.overpay', 'المبلغ المدفوع يتجاوز المتبقي للطلب');
            setPaymentModalError(msg);
            toast.error(msg);
            return;
        }
        setIsSubmittingPayment(true);
        setPaymentModalError('');
        try {
            await createLabPayment(payingOrder.laboratory_id, {
                lab_order_id: payingOrder.id,
                amount: amt,
                method: paymentForm.method,
                notes: paymentForm.notes.trim() || undefined,
            });
            const targetId = payingOrder.id;
            const costVal = roundMoney(payingOrder.cost);
            const nextPaid = roundMoney((Number(payingOrder.paid_amount) || 0) + amt);
            const nextRemaining = Math.max(0, roundMoney(costVal - nextPaid));
            const nextPaymentStatus = nextRemaining <= 0 && costVal > 0 ? 'paid' : nextPaid > 0 ? 'partial' : 'unpaid';
            const patched = patchLabOrdersCache((old) => {
                const list = Array.isArray(old) ? old : [];
                return list.map((item) => (
                    item?.id === targetId
                        ? {
                            ...item,
                            paid_amount: nextPaid,
                            remaining_amount: nextRemaining,
                            payment_status: nextPaymentStatus,
                        }
                        : item
                ));
            });
            setPayingOrder(null);
            setPaymentForm(INITIAL_PAYMENT_FORM);
            toast.success(t('patientDetails.lab_orders.payment_modal.success', 'تم تسجيل دفعة المعمل بنجاح'));
            invalidateLabQueries();
            if (!patched) {
                await reload();
            }
        } catch (err) {
            const msg = formatApiError(err, t('patientDetails.lab_orders.payment_modal.error', 'فشل تسجيل دفعة المعمل'));
            setPaymentModalError(msg);
            toast.error(msg);
            logger.error(err);
        } finally {
            setIsSubmittingPayment(false);
        }
    };
    const handleDeleteLabOrder = (orderId) => {
        setDeleteOrderId(orderId);
    };
    const confirmDeleteLabOrder = async () => {
        if (!deleteOrderId) return;
        const targetId = deleteOrderId;
        try {
            await deleteLabOrder(targetId);
            const patched = patchLabOrdersCache((old) => {
                const list = Array.isArray(old) ? old : [];
                return list.filter((item) => item?.id !== targetId);
            });
            setDeleteOrderId(null);
            invalidateLabQueries();
            if (!patched) {
                await reload();
            }
        } catch (err) {
            toast.error(formatApiError(err, t('patientDetails.lab_orders.delete_failed')));
        }
    };
    const handleSaveLabOrder = async () => {
        if (isSaving) return;
        if (!newLabOrder.laboratory_id || !newLabOrder.work_type) {
            const msg = t('patientDetails.lab_orders.validation_error');
            setModalError(msg);
            toast.error(msg);
            return;
        }
        const numCost = parseFloat(newLabOrder.cost) || 0;
        const numPaidNow = parseFloat(newLabOrder.paid_now) || 0;
        if (!editingLabOrder && numCost > 0 && numPaidNow > numCost) {
            const msg = t('patientDetails.lab_orders.paid_now_exceeds_cost', 'المبلغ المدفوع الآن لا يمكن أن يتجاوز تكلفة الطلب');
            setModalError(msg);
            toast.error(msg);
            return;
        }
        setIsSaving(true);
        setModalError('');
        try {
            const orderData = {
                patient_id: parseInt(patientId),
                laboratory_id: parseInt(newLabOrder.laboratory_id) || null,
                work_type: newLabOrder.work_type,
                tooth_number: newLabOrder.tooth_number,
                shade: newLabOrder.shade,
                material: newLabOrder.material,
                cost: numCost,
                price_to_patient: parseFloat(newLabOrder.price_to_patient) || 0,
                delivery_date: newLabOrder.delivery_date ? `${newLabOrder.delivery_date}T00:00:00` : null,
                notes: newLabOrder.notes
            };
            if (!editingLabOrder) {
                orderData.paid_now = numPaidNow;
            }
            if (newLabOrder.treatment_id) {
                orderData.treatment_id = parseInt(newLabOrder.treatment_id, 10);
            }
            let patchedOptimistically = false;
            if (editingLabOrder) {
                const nextStatus = newLabOrder.status || 'pending';
                const isStatusChanging = nextStatus !== editingLabOrder.status;
                const needsReason = Array.isArray(editingLabOrder.allowed_next_states)
                    && isStatusChanging
                    && nextStatus === 'in_progress'
                    && (editingLabOrder.status === 'completed' || (editingLabOrder.status === 'try_in' && newLabOrder.is_revision));
                if (needsReason && !String(newLabOrder.status_reason || '').trim()) {
                    const msg = t('labs.fsm.reason_required_hint', 'السبب مطلوب لهذا الانتقال.');
                    setModalError(msg);
                    toast.error(msg);
                    setIsSaving(false);
                    return;
                }
                orderData.status = nextStatus;
                if (isStatusChanging && newLabOrder.is_revision) {
                    orderData.is_revision = true;
                }
                if (isStatusChanging && String(newLabOrder.status_reason || '').trim()) {
                    orderData.status_reason = String(newLabOrder.status_reason).trim();
                }
                const res = await updateLabOrder(editingLabOrder.id, orderData);
                const updatedOrder = res?.data?.data ?? res?.data;
                if (updatedOrder?.id) {
                    patchedOptimistically = patchLabOrdersCache((old) => {
                        const list = Array.isArray(old) ? old : [];
                        return list.map((item) => (
                            item?.id === updatedOrder.id ? { ...item, ...updatedOrder } : item
                        ));
                    });
                }
            } else {
                const res = await createLabOrder(orderData);
                const createdOrder = res?.data?.data ?? res?.data;
                if (createdOrder?.id) {
                    patchedOptimistically = patchLabOrdersCache((old) => {
                        const list = Array.isArray(old) ? old : [];
                        return [createdOrder, ...list.filter((item) => item?.id !== createdOrder.id)];
                    });
                }
            }
            setIsLabOrderModalOpen(false);
            setNewLabOrder(INITIAL_LAB_ORDER);
            setEditingLabOrder(null);
            setModalError('');
            invalidateLabQueries();
            if (!patchedOptimistically) {
                await reload();
            }
        } catch (err) {
            const msg = formatApiError(err, t('patientDetails.lab_orders.save_error'));
            setModalError(msg);
            toast.error(msg);
            logger.error(err);
        } finally {
            setIsSaving(false);
        }
    };
    const handleQuickStatusTransition = async (order, payload) => {
        try {
            const res = await updateLabOrder(order.id, payload);
            const updatedOrder = res?.data?.data ?? res?.data;
            let patched = false;
            if (updatedOrder?.id) {
                patched = patchLabOrdersCache((old) => {
                    const list = Array.isArray(old) ? old : [];
                    return list.map((item) => (
                        item?.id === updatedOrder.id ? { ...item, ...updatedOrder } : item
                    ));
                });
            }
            invalidateLabQueries();
            if (!patched) {
                await reload();
            }
        } catch (err) {
            toast.error(formatApiError(err, t('patientDetails.lab_orders.save_error')));
            logger.error(err);
        }
    };
    const renderPaymentStatusChip = (order) => {
        if (order.status === 'cancelled') {
            return <span className="px-2 py-0.5 rounded-full text-xs font-semibold bg-slate-100 text-slate-700">{t('patientDetails.lab_orders.status_cancelled', 'ملغي')}</span>;
        }
        const cost = Number(order.cost || 0);
        const paid = Number(order.paid_amount || 0);
        const status = order.payment_status || (paid >= cost && cost > 0 ? 'paid' : paid > 0 ? 'partial' : 'unpaid');
        if (status === 'paid') {
            return <span className="px-2 py-0.5 rounded-full text-xs font-semibold bg-emerald-100 text-emerald-700">{t('patientDetails.lab_orders.status_paid', 'مدفوع')}</span>;
        }
        if (status === 'partial') {
            return <span className="px-2 py-0.5 rounded-full text-xs font-semibold bg-amber-100 text-amber-700">{t('patientDetails.lab_orders.status_partial', 'جزئي')}</span>;
        }
        return <span className="px-2 py-0.5 rounded-full text-xs font-semibold bg-rose-100 text-rose-700">{t('patientDetails.lab_orders.status_unpaid', 'غير مدفوع')}</span>;
    };

    const activeLabOrders = labOrders.filter((order) => order.status !== 'cancelled');
    const totalProstheticsCost = roundMoney(
        activeLabOrders.reduce((acc, curr) => acc + (Number(curr.cost) || 0), 0)
    );
    const totalProstheticsPaid = roundMoney(
        activeLabOrders.reduce((acc, curr) => acc + (Number(curr.paid_amount) || 0), 0)
    );
    const totalProstheticsRemaining = roundMoney(
        activeLabOrders.reduce((acc, curr) => acc + getOrderRemaining(curr), 0)
    );
    const linkableTreatments = patientTreatments.filter((tr) => tr?.lab_choice !== 'in_clinic');

    if (loading && labOrders.length === 0) {
        return <div className="p-10 text-center text-slate-500">{t('common.loading')}</div>;
    }
    if (loadError && labOrders.length === 0) {
        return (
            <div className="bg-white dark:bg-slate-900 rounded-2xl border border-rose-200 dark:border-rose-900/40 p-8 text-center space-y-3">
                <AlertCircle size={36} className="mx-auto text-rose-500" />
                <p className="font-bold text-slate-700 dark:text-slate-200">
                    {t('patientDetails.lab_orders.load_error')}
                </p>
                <button
                    type="button"
                    onClick={() => reload()}
                    className="px-4 py-2 bg-teal-600 hover:bg-teal-700 text-white rounded-xl text-sm font-bold transition-colors"
                >
                    {t('common.retry')}
                </button>
            </div>
        );
    }
    return (
        <div className="space-y-5">
            {/* Lab Stats Strip */}
            <div className="grid grid-cols-1 sm:grid-cols-3 divide-y sm:divide-y-0 sm:divide-x rtl:sm:divide-x-reverse divide-border rounded-card border border-border bg-surface">
                <div className="p-4">
                    <p className="text-xs font-medium text-text-secondary mb-1">{t('patientDetails.lab_orders.stats.total_orders')}</p>
                    <p className="text-2xl font-bold text-text-primary tabular-nums">{labOrders.length}</p>
                </div>
                <div className="p-4">
                    <p className="text-xs font-medium text-text-secondary mb-1">{t('patientDetails.lab_orders.stats.prosthetics_cost')}</p>
                    <p className="text-2xl font-bold text-text-primary tabular-nums" data-testid="lab-orders-prosthetics-cost">
                        {totalProstheticsCost}
                    </p>
                    <p className="mt-1 text-xs text-text-secondary tabular-nums" data-testid="lab-orders-paid-remaining-summary">
                        {t('patientDetails.lab_orders.stats.paid_remaining', 'المدفوع: {{paid}} · المتبقي: {{remaining}}', {
                            paid: totalProstheticsPaid,
                            remaining: totalProstheticsRemaining,
                        })}
                    </p>
                </div>
                <div className="p-4">
                    <p className="text-xs font-medium text-text-secondary mb-1">{t('patientDetails.lab_orders.stats.pending')}</p>
                    <p className="text-2xl font-bold text-amber-700 dark:text-amber-400 tabular-nums">
                        {labOrders.filter(o => o.status === 'pending' || o.status === 'in_progress').length}
                    </p>
                </div>
            </div>
            {/* Lab Orders List */}
            <div className="bg-surface rounded-card border border-border overflow-hidden">
                <div className="p-4 border-b border-border flex justify-between items-center bg-surface-subtle/60">
                    <h3 className="font-semibold text-text-primary flex items-center gap-2">
                        <FlaskConical size={18} className="text-primary" aria-hidden="true" />
                        {t('patientDetails.lab_orders.title')}
                    </h3>
                    {!readOnly && (
                        <Button
                            type="button"
                            variant="secondary"
                            size="sm"
                            icon={Plus}
                            onClick={() => {
                                setEditingLabOrder(null);
                                setNewLabOrder(INITIAL_LAB_ORDER);
                                setModalError('');
                                setIsLabOrderModalOpen(true);
                            }}
                        >
                            {t('patientDetails.lab_orders.add_order')}
                        </Button>
                    )}
                </div>
                <div className="overflow-x-auto">
                    <table className="w-full text-start">
                        <thead className="bg-surface-subtle text-text-secondary text-xs font-semibold">
                            <tr>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.order_id', 'رقم الطلب')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.date')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.delivery_date', 'موعد الاستلام')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.lab')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.work_type')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.tooth')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.shade')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.status')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.payment_status', 'حالة السداد')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.cost', 'تكلفة المعمل')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.paid', 'المدفوع')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.price')}</th>
                                <th className="p-3.5 text-start">{t('patientDetails.lab_orders.table.actions')}</th>
                            </tr>
                        </thead>
                        <tbody className="divide-y divide-border">
                            {labOrders.map(order => (
                                <tr key={order.id} className="hover:bg-surface-hover/50 transition-colors">
                                    <td className="p-3.5 whitespace-nowrap text-xs font-semibold text-text-muted tabular-nums">#{order.id}</td>
                                    <td className="p-3.5 whitespace-nowrap text-sm text-text-secondary tabular-nums">{new Date(order.order_date).toLocaleDateString()}</td>
                                    <td className="p-3.5 whitespace-nowrap text-sm text-text-secondary tabular-nums">{order.delivery_date ? new Date(order.delivery_date).toLocaleDateString() : '-'}</td>
                                    <td className="p-3.5 font-semibold text-text-primary whitespace-nowrap">{order.laboratory_name}</td>
                                    <td className="p-3.5 whitespace-nowrap text-sm">
                                        <span className="font-medium text-text-primary">{order.work_type}</span>
                                        {order.material && <span className="text-text-muted text-xs ms-1">({order.material})</span>}
                                    </td>
                                    <td className="p-3.5 font-medium text-text-secondary whitespace-nowrap tabular-nums">{order.tooth_prescription || order.tooth_number || '-'}</td>
                                    <td className="p-3.5 whitespace-nowrap text-sm text-text-secondary">{order.shade || '-'}</td>
                                    <td className="p-3.5 whitespace-nowrap">
                                        <div className="space-y-1.5">
                                            <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-control text-xs font-medium ${order.status === 'completed' ? 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300' :
                                                order.status === 'delivered' ? 'bg-teal-50 text-teal-700 dark:bg-teal-950/40 dark:text-teal-300' :
                                                order.status === 'in_progress' ? 'bg-blue-50 text-blue-700 dark:bg-blue-950/40 dark:text-blue-300' :
                                                    order.status === 'try_in' ? 'bg-indigo-50 text-indigo-700 dark:bg-indigo-950/40 dark:text-indigo-300' :
                                                        order.status === 'cancelled' ? 'bg-rose-50 text-rose-700 dark:bg-rose-950/40 dark:text-rose-300' :
                                                            'bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300'
                                                }`}>
                                                {order.status === 'completed' && <><CheckCircle size={12} /> {t('patientDetails.lab_orders.status.completed')}</>}
                                                {order.status === 'delivered' && <><CheckCircle size={12} /> {t('patientDetails.lab_orders.status.delivered', 'تم التسليم')}</>}
                                                {order.status === 'in_progress' && <><Clock size={12} /> {t('patientDetails.lab_orders.status.in_progress')}</>}
                                                {order.status === 'try_in' && <><Clock size={12} /> {t('patientDetails.lab_orders.status.try_in')}</>}
                                                {order.status === 'pending' && <><Clock size={12} /> {t('patientDetails.lab_orders.status.pending')}</>}
                                                {order.status === 'cancelled' && <><AlertCircle size={12} /> {t('patientDetails.lab_orders.status.cancelled')}</>}
                                            </span>
                                            {!readOnly && Array.isArray(order.allowed_next_states) && (
                                                <LabOrderStatusActions
                                                    order={order}
                                                    mode="immediate"
                                                    compact
                                                    onTransition={(payload) => handleQuickStatusTransition(order, payload)}
                                                    t={t}
                                                />
                                            )}
                                        </div>
                                    </td>
                                    <td className="p-3.5 whitespace-nowrap">{renderPaymentStatusChip(order)}</td>
                                    <td className="p-3.5 font-semibold text-text-primary whitespace-nowrap tabular-nums">{order.cost ?? 0}</td>
                                    <td className="p-3.5 font-semibold text-text-secondary whitespace-nowrap tabular-nums">{order.paid_amount ?? 0}</td>
                                    <td className="p-3.5 font-semibold text-text-primary whitespace-nowrap tabular-nums">{order.price_to_patient}</td>
                                    <td className="p-3.5 flex items-center gap-1.5 whitespace-nowrap">
                                        {allowLabPayment && order.status !== 'cancelled' && Boolean(order.laboratory_id) && getOrderRemaining(order) > 0 && (
                                            <button
                                                type="button"
                                                data-testid={`lab-order-pay-btn-${order.id}`}
                                                onClick={() => handleOpenPaymentModal(order)}
                                                className="inline-flex items-center gap-1 rounded-control border border-primary/30 bg-primary/10 px-2.5 py-1.5 text-xs font-bold text-primary hover:bg-primary/15 transition-colors"
                                            >
                                                <Banknote size={14} aria-hidden="true" />
                                                <span>{t('patientDetails.lab_orders.pay_lab_button', 'دفع للمعمل')}</span>
                                            </button>
                                        )}
                                        {!readOnly && (
                                            <>
                                                <button
                                                    type="button"
                                                    aria-label={t('patientDetails.lab_orders.edit_order_aria', 'تعديل طلب المعمل #{{id}}', { id: order.id })}
                                                    onClick={() => {
                                                        setEditingLabOrder(order);
                                                        setNewLabOrder({
                                                            laboratory_id: order.laboratory_id,
                                                            treatment_id: order.treatment_id || '',
                                                            work_type: order.work_type,
                                                            tooth_number: order.tooth_number || '',
                                                            shade: order.shade || '',
                                                            material: order.material || '',
                                                            cost: order.cost,
                                                            price_to_patient: order.price_to_patient,
                                                            delivery_date: order.delivery_date ? String(order.delivery_date).slice(0, 10) : '',
                                                            notes: order.notes || '',
                                                            status: order.status,
                                                            status_reason: '',
                                                            is_revision: false,
                                                        });
                                                        setModalError('');
                                                        setIsLabOrderModalOpen(true);
                                                    }}
                                                    className="p-2 text-text-muted hover:text-primary hover:bg-surface-hover rounded-control transition-colors"
                                                >
                                                    <Edit2 size={15} />
                                                </button>
                                                <button
                                                    type="button"
                                                    aria-label={t('patientDetails.lab_orders.delete_order_aria', 'حذف طلب المعمل #{{id}}', { id: order.id })}
                                                    onClick={() => handleDeleteLabOrder(order.id)}
                                                    className="p-2 text-text-muted hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-950/40 rounded-control transition-colors"
                                                >
                                                    <Trash2 size={15} />
                                                </button>
                                            </>
                                        )}
                                    </td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
                {labOrders.length === 0 && (
                    <div className="p-10 text-center text-text-secondary">
                        <FlaskConical size={36} className="mx-auto mb-3 text-text-muted opacity-40" />
                        <p className="text-sm">{t('patientDetails.lab_orders.empty')}</p>
                        {!readOnly && (
                            <button
                                type="button"
                                onClick={() => {
                                    setEditingLabOrder(null);
                                    setNewLabOrder(INITIAL_LAB_ORDER);
                                    setModalError('');
                                    setIsLabOrderModalOpen(true);
                                }}
                                className="mt-3 text-sm text-primary font-semibold hover:underline"
                            >
                                {t('patientDetails.lab_orders.add_empty')}
                            </button>
                        )}
                    </div>
                )}
            </div>
            {/* Lab Order Modal */}
            <Modal
                isOpen={isLabOrderModalOpen}
                onClose={() => {
                    setIsLabOrderModalOpen(false);
                    setModalError('');
                }}
                title={editingLabOrder ? t('patientDetails.lab_orders.modal.title_edit') : t('patientDetails.lab_orders.modal.title_add')}
                size="md"
            >
                <div className="space-y-4">
                    {modalError && (
                        <div
                            role="alert"
                            data-testid="lab-order-modal-error"
                            className="flex items-center gap-2 rounded-control border border-rose-200 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/40 p-3 text-xs font-semibold text-rose-700 dark:text-rose-300"
                        >
                            <AlertCircle size={16} className="shrink-0" />
                            <span>{modalError}</span>
                        </div>
                    )}
                    {!editingLabOrder && linkableTreatments.length > 0 && (
                        <div>
                            <label htmlFor="lab-order-treatment-link" className="block text-sm font-medium text-text-primary mb-1">
                                {t('patientDetails.lab_orders.modal.treatment_link_label', 'ربط بإجراء علاجي من السجل (Treatment)')}
                            </label>
                            <select
                                id="lab-order-treatment-link"
                                value={newLabOrder.treatment_id || ''}
                                onChange={e => {
                                    const val = e.target.value;
                                    setModalError('');
                                    if (!val) {
                                        setNewLabOrder(prev => ({ ...prev, treatment_id: '' }));
                                    } else {
                                        const tr = linkableTreatments.find(item => String(item.id) === String(val));
                                        setNewLabOrder(prev => ({
                                            ...prev,
                                            treatment_id: val,
                                            tooth_number: tr?.tooth_numbers || (tr?.tooth_number ? String(tr.tooth_number) : prev.tooth_number),
                                            work_type: tr?.procedure || prev.work_type,
                                            price_to_patient: 0
                                        }));
                                    }
                                }}
                                className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm"
                            >
                                <option value="">{t('patientDetails.lab_orders.modal.unlinked_option', 'طلب بدون ربط (طلب حر - Free text)')}</option>
                                {linkableTreatments.map(tr => (
                                    <option key={tr.id} value={tr.id}>
                                        #{tr.id} — {tr.procedure || 'Treatment'} {(tr.tooth_numbers || tr.tooth_number) ? `(${tr.tooth_numbers || tr.tooth_number})` : ''}
                                    </option>
                                ))}
                            </select>
                        </div>
                    )}
                    <div>
                        <label className="block text-sm font-medium text-text-primary mb-1">
                            {t('patientDetails.lab_orders.modal.lab_label')} <span className="text-red-500">*</span>
                        </label>
                        <select
                            value={newLabOrder.laboratory_id}
                            onChange={e => {
                                setModalError('');
                                setNewLabOrder({ ...newLabOrder, laboratory_id: e.target.value });
                            }}
                            className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm"
                            required
                        >
                            <option value="">{t('patientDetails.lab_orders.modal.lab_placeholder')}</option>
                            {laboratories.map(lab => (
                                <option key={lab.id} value={lab.id}>{lab.name}</option>
                            ))}
                        </select>
                    </div>
                    <div>
                        <label className="block text-sm font-medium text-text-primary mb-1">
                            {t('patientDetails.lab_orders.modal.work_type')} <span className="text-red-500">*</span>
                        </label>
                        <select
                            value={newLabOrder.work_type}
                            onChange={e => {
                                setModalError('');
                                setNewLabOrder({ ...newLabOrder, work_type: e.target.value });
                            }}
                            className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm"
                            required
                        >
                            <option value="">{t('patientDetails.lab_orders.modal.work_type_placeholder')}</option>
                            {newLabOrder.work_type && !STANDARD_WORK_TYPES.includes(newLabOrder.work_type) && (
                                <option value={newLabOrder.work_type}>{newLabOrder.work_type}</option>
                            )}
                            <option value="Crown">{t('patientDetails.lab_orders.modal.work_types.crown')}</option>
                            <option value="Bridge">{t('patientDetails.lab_orders.modal.work_types.bridge')}</option>
                            <option value="Veneer">{t('patientDetails.lab_orders.modal.work_types.veneer')}</option>
                            <option value="Inlay">{t('patientDetails.lab_orders.modal.work_types.inlay')}</option>
                            <option value="Onlay">{t('patientDetails.lab_orders.modal.work_types.onlay')}</option>
                            <option value="Denture">{t('patientDetails.lab_orders.modal.work_types.denture')}</option>
                            <option value="Partial Denture">{t('patientDetails.lab_orders.modal.work_types.partial_denture')}</option>
                            <option value="Implant Crown">{t('patientDetails.lab_orders.modal.work_types.implant_crown')}</option>
                            <option value="Other">{t('patientDetails.lab_orders.modal.work_types.other')}</option>
                        </select>
                    </div>
                    <div className="grid grid-cols-2 gap-4">
                        <div>
                            <label className="block text-sm font-medium text-text-primary mb-1">{t('patientDetails.lab_orders.modal.tooth_label')}</label>
                            <input
                                type="text"
                                value={newLabOrder.tooth_number}
                                onChange={e => setNewLabOrder({ ...newLabOrder, tooth_number: e.target.value })}
                                className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm tabular-nums"
                                placeholder={t('patientDetails.lab_orders.modal.tooth_placeholder')}
                            />
                        </div>
                        <div>
                            <label className="block text-sm font-medium text-text-primary mb-1">{t('patientDetails.lab_orders.modal.shade_label')}</label>
                            <input
                                type="text"
                                value={newLabOrder.shade}
                                onChange={e => setNewLabOrder({ ...newLabOrder, shade: e.target.value })}
                                className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm"
                                placeholder={t('patientDetails.lab_orders.modal.shade_placeholder')}
                            />
                        </div>
                    </div>
                    <div>
                        <label className="block text-sm font-medium text-text-primary mb-1">{t('patientDetails.lab_orders.modal.material_label')}</label>
                        <select
                            value={newLabOrder.material}
                            onChange={e => setNewLabOrder({ ...newLabOrder, material: e.target.value })}
                            className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm"
                        >
                            <option value="">{t('patientDetails.lab_orders.modal.material_placeholder')}</option>
                            <option value="Zirconia">{t('patientDetails.lab_orders.modal.materials.zirconia')}</option>
                            <option value="E-max">{t('patientDetails.lab_orders.modal.materials.emax')}</option>
                            <option value="PFM">{t('patientDetails.lab_orders.modal.materials.pfm')}</option>
                            <option value="Full Metal">{t('patientDetails.lab_orders.modal.materials.full_metal')}</option>
                            <option value="Acrylic">{t('patientDetails.lab_orders.modal.materials.acrylic')}</option>
                            <option value="Composite">{t('patientDetails.lab_orders.modal.materials.composite')}</option>
                            <option value="Other">{t('patientDetails.lab_orders.modal.materials.other')}</option>
                        </select>
                    </div>
                    <div className="grid grid-cols-2 gap-4">
                        <div>
                            <label className="block text-sm font-medium text-text-primary mb-1">{t('patientDetails.lab_orders.modal.cost_label')}</label>
                            <input
                                type="number"
                                value={newLabOrder.cost}
                                onChange={e => setNewLabOrder({ ...newLabOrder, cost: e.target.value })}
                                className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm tabular-nums"
                                placeholder="0"
                            />
                        </div>
                        <div>
                            <label className="block text-sm font-medium text-text-primary mb-1">{t('patientDetails.lab_orders.modal.price_label')}</label>
                            <input
                                type="number"
                                value={newLabOrder.price_to_patient}
                                onChange={e => setNewLabOrder({ ...newLabOrder, price_to_patient: e.target.value })}
                                className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm tabular-nums"
                                placeholder="0"
                            />
                        </div>
                    </div>
                    {!editingLabOrder && parseFloat(newLabOrder.cost) > 0 && (
                        <div>
                            <label htmlFor="lab-order-paid-now" className="block text-sm font-medium text-text-primary mb-1">
                                {t('patientDetails.lab_orders.modal.paid_now_label', 'دفعت الآن للمعمل')}
                            </label>
                            <input
                                id="lab-order-paid-now"
                                type="number"
                                min="0"
                                max={newLabOrder.cost}
                                step="any"
                                value={newLabOrder.paid_now}
                                onChange={e => setNewLabOrder({ ...newLabOrder, paid_now: e.target.value })}
                                className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm tabular-nums"
                                placeholder="0"
                            />
                            {parseFloat(newLabOrder.paid_now) > parseFloat(newLabOrder.cost) && (
                                <p className="text-xs text-rose-600 dark:text-rose-400 font-medium mt-1">
                                    {t('patientDetails.lab_orders.paid_now_exceeds_cost', 'المبلغ المدفوع الآن لا يمكن أن يتجاوز تكلفة الطلب')}
                                </p>
                            )}
                            <p className="text-xs text-text-muted mt-1">
                                {t('patientDetails.lab_orders.modal.accounting_hint', 'التكلفة بتتسجل مديونية على المعمل، والمبلغ المدفوع بيتسجل كمصروف')}
                            </p>
                        </div>
                    )}
                    {editingLabOrder && (
                        <div>
                            <label className="block text-sm font-medium text-text-primary mb-1">{t('patientDetails.lab_orders.modal.status_label')}</label>
                            <LabOrderStatusActions
                                order={editingLabOrder}
                                mode="form"
                                value={newLabOrder.status}
                                reasonValue={newLabOrder.status_reason || ''}
                                isRevisionValue={Boolean(newLabOrder.is_revision)}
                                onSelectChange={({ status, status_reason, is_revision }) => {
                                    setModalError('');
                                    setNewLabOrder((prev) => ({
                                        ...prev,
                                        status,
                                        status_reason,
                                        is_revision,
                                    }));
                                }}
                                t={t}
                            />
                        </div>
                    )}
                    <div>
                        <label htmlFor="lab-order-delivery-date" className="block text-sm font-medium text-text-primary mb-1">{t('patientDetails.lab_orders.modal.delivery_date_label', 'موعد الاستلام المتوقع')}</label>
                        <input
                            id="lab-order-delivery-date"
                            type="date"
                            value={newLabOrder.delivery_date || ''}
                            onChange={e => setNewLabOrder({ ...newLabOrder, delivery_date: e.target.value })}
                            className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm tabular-nums"
                        />
                    </div>
                    <div>
                        <label className="block text-sm font-medium text-text-primary mb-1">{t('patientDetails.lab_orders.modal.notes_label')}</label>
                        <textarea
                            value={newLabOrder.notes}
                            onChange={e => setNewLabOrder({ ...newLabOrder, notes: e.target.value })}
                            className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary h-20 resize-none text-sm"
                            placeholder={t('patientDetails.lab_orders.modal.notes_placeholder')}
                        />
                    </div>
                    <div className="flex gap-2.5 pt-2">
                        <Button
                            type="button"
                            variant="secondary"
                            disabled={isSaving}
                            onClick={() => {
                                setIsLabOrderModalOpen(false);
                                setModalError('');
                            }}
                            className="flex-1"
                        >
                            {t('patientDetails.lab_orders.modal.cancel')}
                        </Button>
                        <Button
                            type="button"
                            variant="primary"
                            isLoading={isSaving}
                            onClick={handleSaveLabOrder}
                            className="flex-1"
                        >
                            {isSaving
                                ? t('common.saving', 'جاري الحفظ...')
                                : (editingLabOrder ? t('patientDetails.lab_orders.modal.save_edit') : t('patientDetails.lab_orders.modal.save_add'))}
                        </Button>
                    </div>
                </div>
            </Modal>

            <Modal
                isOpen={payingOrder !== null}
                onClose={() => {
                    if (isSubmittingPayment) return;
                    setPayingOrder(null);
                    setPaymentModalError('');
                }}
                title={t('patientDetails.lab_orders.payment_modal.title', 'سداد حساب المعمل')}
                size="sm"
            >
                {payingOrder && (() => {
                    const payingCost = roundMoney(payingOrder.cost);
                    const payingPaid = roundMoney(payingOrder.paid_amount);
                    const payingRemaining = getOrderRemaining(payingOrder);
                    return (
                        <form onSubmit={handleSubmitLabPayment} data-testid="lab-order-payment-modal" className="space-y-4">
                            <div className="rounded-control border border-border bg-surface-subtle/60 p-3 text-xs space-y-1">
                                <div className="flex items-center justify-between gap-2">
                                    <span className="font-bold text-text-primary">{payingOrder.laboratory_name}</span>
                                    <span className="font-mono font-semibold text-text-muted tabular-nums">#{payingOrder.id}</span>
                                </div>
                                <div className="text-text-secondary">
                                    <span>{payingOrder.work_type}</span>
                                    {(payingOrder.tooth_prescription || payingOrder.tooth_number) && (
                                        <span className="ms-1.5 tabular-nums">({payingOrder.tooth_prescription || payingOrder.tooth_number})</span>
                                    )}
                                </div>
                            </div>

                            <div className="grid grid-cols-3 gap-2 text-center text-xs">
                                <div className="rounded-control border border-border bg-surface-subtle/40 p-2">
                                    <div className="text-text-secondary">{t('patientDetails.lab_orders.table.cost', 'تكلفة المعمل')}</div>
                                    <div className="mt-0.5 font-bold text-text-primary tabular-nums">{payingCost}</div>
                                </div>
                                <div className="rounded-control border border-emerald-200 dark:border-emerald-900/50 bg-emerald-50/50 dark:bg-emerald-950/30 p-2">
                                    <div className="text-emerald-700 dark:text-emerald-400">{t('patientDetails.lab_orders.table.paid', 'المدفوع')}</div>
                                    <div className="mt-0.5 font-bold text-emerald-700 dark:text-emerald-300 tabular-nums">{payingPaid}</div>
                                </div>
                                <div className="rounded-control border border-amber-200 dark:border-amber-900/50 bg-amber-50/50 dark:bg-amber-950/30 p-2">
                                    <div className="text-amber-700 dark:text-amber-400">{t('patientDetails.lab_orders.payment_modal.remaining', 'المتبقي')}</div>
                                    <div className="mt-0.5 font-bold text-amber-700 dark:text-amber-300 tabular-nums">{payingRemaining}</div>
                                </div>
                            </div>

                            {paymentModalError && (
                                <div
                                    role="alert"
                                    data-testid="lab-payment-modal-error"
                                    className="flex items-center gap-2 rounded-control border border-rose-200 dark:border-rose-800 bg-rose-50 dark:bg-rose-950/40 p-3 text-xs font-semibold text-rose-700 dark:text-rose-300"
                                >
                                    <AlertCircle size={16} className="shrink-0" />
                                    <span>{paymentModalError}</span>
                                </div>
                            )}

                            <div>
                                <label htmlFor="patient-lab-payment-amount" className="block text-sm font-medium text-text-primary mb-1">
                                    {t('patientDetails.lab_orders.payment_modal.amount_label', 'المبلغ المدفوع')}
                                </label>
                                <input
                                    id="patient-lab-payment-amount"
                                    type="number"
                                    step="0.01"
                                    min="0.01"
                                    max={payingRemaining}
                                    value={paymentForm.amount}
                                    onChange={(e) => {
                                        setPaymentModalError('');
                                        setPaymentForm((prev) => ({ ...prev, amount: e.target.value }));
                                    }}
                                    className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm tabular-nums"
                                    required
                                />
                            </div>

                            <div>
                                <label htmlFor="patient-lab-payment-method" className="block text-sm font-medium text-text-primary mb-1">
                                    {t('patientDetails.lab_orders.payment_modal.method_label', 'طريقة الدفع')}
                                </label>
                                <select
                                    id="patient-lab-payment-method"
                                    value={paymentForm.method}
                                    onChange={(e) => setPaymentForm((prev) => ({ ...prev, method: e.target.value }))}
                                    className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm"
                                >
                                    <option value="Cash">{t('labs.details.payments.methods.cash', 'نقدي')}</option>
                                    <option value="Bank Transfer">{t('labs.details.payments.methods.bank_transfer', 'تحويل بنكي')}</option>
                                    <option value="Vodafone Cash">{t('labs.details.payments.methods.vodafone_cash', 'فودافون كاش')}</option>
                                    <option value="Cheque">{t('labs.details.payments.methods.cheque', 'شيك')}</option>
                                </select>
                            </div>

                            <div>
                                <label htmlFor="patient-lab-payment-notes" className="block text-sm font-medium text-text-primary mb-1">
                                    {t('patientDetails.lab_orders.payment_modal.notes_label', 'ملاحظات (اختياري)')}
                                </label>
                                <input
                                    id="patient-lab-payment-notes"
                                    type="text"
                                    value={paymentForm.notes}
                                    onChange={(e) => setPaymentForm((prev) => ({ ...prev, notes: e.target.value }))}
                                    placeholder={t('patientDetails.lab_orders.payment_modal.notes_placeholder', 'مثال: دفعة جزئية أو تسوية الطلب')}
                                    className="w-full p-2.5 bg-input text-text-primary border-border rounded-control outline-none focus:ring-2 focus:ring-primary/20 border focus:border-primary text-sm"
                                />
                            </div>

                            <div className="flex gap-2.5 pt-2">
                                <Button
                                    type="button"
                                    variant="secondary"
                                    disabled={isSubmittingPayment}
                                    onClick={() => {
                                        setPayingOrder(null);
                                        setPaymentModalError('');
                                    }}
                                    className="flex-1"
                                >
                                    {t('common.cancel', 'إلغاء')}
                                </Button>
                                <Button
                                    type="submit"
                                    variant="primary"
                                    isLoading={isSubmittingPayment}
                                    className="flex-1"
                                >
                                    {isSubmittingPayment
                                        ? t('common.saving', 'جاري الحفظ...')
                                        : t('patientDetails.lab_orders.payment_modal.submit', 'تأكيد الدفع')}
                                </Button>
                            </div>
                        </form>
                    );
                })()}
            </Modal>

            <ConfirmDialog
                isOpen={deleteOrderId !== null}
                onClose={() => setDeleteOrderId(null)}
                onConfirm={confirmDeleteLabOrder}
                title={t('common.confirm', 'تأكيد')}
                message={t('patientDetails.lab_orders.confirm_delete')}
                confirmText={t('common.delete', 'حذف')}
                cancelText={t('common.cancel', 'إلغاء')}
                variant="danger"
            />
        </div>
    );
};
export default LabOrdersTab;
