import { useState } from 'react';
import PropTypes from 'prop-types';
import { useTranslation } from 'react-i18next';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { CalendarClock, Plus, Ban, Banknote } from 'lucide-react';
import {
    cancelInstallmentPlan,
    collectInstallmentPayment,
    createInstallmentPlan,
    getPatientInstallments,
} from '@/api/installments';
import { PAYMENT_METHODS } from '@/features/finance/utils/paymentMethods';
import { Button, ConfirmDialog, Input, Modal, toast } from '@/shared/ui';
import { queryKeys } from '@/lib/queryClient';
import { financeKeys } from '@/features/finance/queryKeys';
import { formatApiError } from '@/utils/formatApiError';

const STATUS_STYLES = {
    paid: 'border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300',
    partial: 'border-blue-200 bg-blue-50 text-blue-800 dark:border-blue-800 dark:bg-blue-950/40 dark:text-blue-300',
    overdue: 'border-rose-200 bg-rose-50 text-rose-800 dark:border-rose-800 dark:bg-rose-950/40 dark:text-rose-300',
    pending: 'border-amber-200 bg-amber-50 text-amber-800 dark:border-amber-800 dark:bg-amber-950/40 dark:text-amber-300',
    cancelled: 'border-border bg-surface-subtle text-text-secondary',
};

const defaultFirstDueDate = () => {
    const d = new Date();
    d.setMonth(d.getMonth() + 1);
    return d.toISOString().split('T')[0];
};

export default function PatientInstallmentsSection({ patientId, defaultTotal = 0, disableCreatePlan = false }) {
    const { t } = useTranslation();
    const queryClient = useQueryClient();

    const [isSplitOpen, setIsSplitOpen] = useState(false);
    const [totalAmount, setTotalAmount] = useState(() => (defaultTotal > 0 ? String(defaultTotal) : ''));
    const [downPayment, setDownPayment] = useState('0');
    const [numInstallments, setNumInstallments] = useState('3');
    const [firstDueDate, setFirstDueDate] = useState(defaultFirstDueDate);
    const [planTitle, setPlanTitle] = useState('');

    const [collectTarget, setCollectTarget] = useState(null);
    const [collectAmount, setCollectAmount] = useState('');
    const [collectMethod, setCollectMethod] = useState('cash');
    const [collectNotes, setCollectNotes] = useState('');
    const [cancelTargetPlan, setCancelTargetPlan] = useState(null);
    const [showCancelled, setShowCancelled] = useState(false);

    const { data: resp } = useQuery({
        queryKey: ['patient-installments', String(patientId)],
        queryFn: () => getPatientInstallments(patientId),
        enabled: Boolean(patientId),
    });

    const payload = resp?.data || resp;
    const isEnabled = Boolean(payload?.enabled);
    const plans = Array.isArray(payload?.plans) ? payload.plans : [];

    const patchInstallmentsCache = (transformPlans) => {
        const key = ['patient-installments', String(patientId)];
        queryClient.setQueryData(key, (prev) => {
            if (!prev || typeof prev !== 'object') return prev;
            if (prev.data && typeof prev.data === 'object' && Array.isArray(prev.data.plans)) {
                return {
                    ...prev,
                    data: {
                        ...prev.data,
                        plans: transformPlans(prev.data.plans),
                    },
                };
            }
            if (Array.isArray(prev.plans)) {
                return {
                    ...prev,
                    plans: transformPlans(prev.plans),
                };
            }
            return prev;
        });
    };

    const invalidateAll = () => {
        const strId = String(patientId);
        const numId = Number(patientId);
        const normalizedIds = !Number.isNaN(numId) && numId !== strId ? [strId, numId] : [strId];
        for (const keyId of normalizedIds) {
            queryClient.invalidateQueries({ queryKey: ['patient', keyId, 'adjustments'] });
            queryClient.invalidateQueries({ queryKey: ['patient', keyId, 'payments'] });
            queryClient.invalidateQueries({ queryKey: ['patient', keyId] });
        }
        queryClient.invalidateQueries({ queryKey: ['patient-installments', strId] });
        queryClient.invalidateQueries({ queryKey: ['installments-due'] });
        queryClient.invalidateQueries({ queryKey: financeKeys.all });
        queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats });
    };

    const createMutation = useMutation({
        networkMode: 'always',
        mutationFn: createInstallmentPlan,
        onSuccess: (res) => {
            const createdPlan = res?.data ?? res;
            if (createdPlan?.id) {
                patchInstallmentsCache((list) => [
                    createdPlan,
                    ...list.filter((plan) => plan?.id !== createdPlan.id),
                ]);
            }
            toast.success(t('installments.created_success', 'تم إنشاء جدول الأقساط بنجاح'));
            setIsSplitOpen(false);
            invalidateAll();
        },
        onError: (err) => toast.error(formatApiError(err, t('installments.action_error', 'تعذّر تنفيذ العملية'))),
    });

    const collectMutation = useMutation({
        networkMode: 'always',
        mutationFn: ({ planId, body }) => collectInstallmentPayment(planId, body),
        onSuccess: (res) => {
            const resPayload = res?.data ?? res;
            const updatedPlan = resPayload?.plan;
            if (updatedPlan?.id) {
                patchInstallmentsCache((list) =>
                    list.map((plan) => (plan?.id === updatedPlan.id ? updatedPlan : plan))
                );
            }
            toast.success(t('installments.collected_success', 'تم تحصيل القسط وتسجيل الدفعة بنجاح'));
            setCollectTarget(null);
            setCollectAmount('');
            setCollectNotes('');
            invalidateAll();
        },
        onError: (err) => toast.error(formatApiError(err, t('installments.action_error', 'تعذّر تنفيذ العملية'))),
    });

    const cancelMutation = useMutation({
        networkMode: 'always',
        mutationFn: cancelInstallmentPlan,
        onSuccess: (res, planId) => {
            const updatedPlan = res?.data ?? res;
            patchInstallmentsCache((list) =>
                list.map((plan) => {
                    if (plan?.id !== (updatedPlan?.id ?? planId)) return plan;
                    if (updatedPlan?.id && Array.isArray(updatedPlan.items)) {
                        return updatedPlan;
                    }
                    return {
                        ...plan,
                        status: 'cancelled',
                        items: Array.isArray(plan.items)
                            ? plan.items.map((item) => ({
                                ...item,
                                status: item.status === 'paid' ? 'paid' : 'cancelled',
                            }))
                            : [],
                    };
                })
            );
            toast.success(t('installments.cancelled_success', 'تم إلغاء جدول الأقساط مع الاحتفاظ بالدفعات السابقة'));
            setShowCancelled(true);
            invalidateAll();
        },
        onError: (err) => toast.error(formatApiError(err, t('installments.action_error', 'تعذّر تنفيذ العملية'))),
    });

    if (!isEnabled) {
        return null;
    }

    const handleCreatePlan = (e) => {
        e.preventDefault();
        createMutation.mutate({
            patient_id: Number(patientId),
            title: planTitle.trim(),
            total_amount: String(totalAmount || defaultTotal),
            down_payment: String(downPayment || '0'),
            num_installments: Number(numInstallments || 1),
            first_due_date: firstDueDate,
        });
    };

    const handleCollect = (e) => {
        e.preventDefault();
        if (!collectTarget) return;
        collectMutation.mutate({
            planId: collectTarget.plan.id,
            body: {
                amount: String(collectAmount),
                payment_method: collectMethod,
                notes: collectNotes.trim() || undefined,
                allocations: [
                    {
                        installment_item_id: collectTarget.item.id,
                        amount: String(collectAmount),
                    },
                ],
            },
        });
    };

    return (
        <section
            data-testid="patient-installments-section"
            className="space-y-4 rounded-card border border-border bg-surface p-4"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                    <CalendarClock size={18} className="text-primary-700 dark:text-primary-300" aria-hidden="true" />
                    <h3 className="font-semibold text-text-primary">
                        {t('installments.title', 'جدول الأقساط')}
                    </h3>
                </div>
                <Button
                    type="button"
                    size="sm"
                    variant="secondary"
                    icon={Plus}
                    disabled={disableCreatePlan}
                    data-testid="btn-split-installments"
                    onClick={() => {
                        setTotalAmount(defaultTotal > 0 ? String(defaultTotal) : totalAmount);
                        setIsSplitOpen(true);
                    }}
                >
                    {t('installments.split_btn', 'تقسيط المبلغ')}
                </Button>
            </div>

            <p className="text-xs text-text-secondary" data-testid="installments-refund-notice">
                {t(
                    'installments.refund_notice',
                    'ملاحظة: المرتجعات والتسويات الحسابية لا تغيّر حالة القسط تلقائياً في الإصدار الحالي؛ حذف الدفعة يعيد حساب حالة القسط فوراً.'
                )}
            </p>

            {plans.length === 0 ? (
                <p className="py-4 text-center text-sm text-text-secondary">
                    {t('installments.empty', 'لا توجد خطط أقساط مسجلة لهذا المريض.')}
                </p>
            ) : (() => {
                const activePlans = plans.filter((p) => p.status !== 'cancelled');
                const cancelledPlans = plans.filter((p) => p.status === 'cancelled');
                const renderPlanCard = (plan) => (
                        <div
                            key={plan.id}
                            data-testid={`installment-plan-${plan.id}`}
                            className="space-y-3 rounded-card border border-border bg-surface-subtle p-3"
                        >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="space-y-0.5">
                                    <p className="font-semibold text-text-primary">
                                        {plan.title || t('installments.default_plan_title', 'خطة تقسيط')}
                                    </p>
                                    <p className="text-xs text-text-secondary tabular-nums">
                                        {t('installments.plan_summary', 'الإجمالي: {{total}} · المدفوع: {{paid}} · المتبقي: {{remaining}}', {
                                            total: plan.total_amount,
                                            paid: plan.paid_amount,
                                            remaining: plan.remaining_amount,
                                        })}
                                    </p>
                                </div>
                                <div className="flex items-center gap-2">
                                    <span className="inline-flex rounded-control border border-border bg-surface px-2 py-0.5 text-xs font-semibold text-text-primary">
                                        {t(`installments.plan_status.${plan.status}`, plan.status)}
                                    </span>
                                    {plan.status === 'active' && (
                                        <Button
                                            type="button"
                                            size="sm"
                                            variant="ghost"
                                            icon={Ban}
                                            disabled={cancelMutation.isPending}
                                            onClick={() => setCancelTargetPlan(plan)}
                                        >
                                            {t('installments.cancel_plan', 'إلغاء الخطة')}
                                        </Button>
                                    )}
                                </div>
                            </div>

                            <div className="overflow-x-auto">
                                <table className="w-full text-start text-sm">
                                    <thead className="text-xs font-semibold text-text-secondary">
                                        <tr>
                                            <th className="p-2 text-start">#</th>
                                            <th className="p-2 text-start">{t('installments.col_due_date', 'تاريخ الاستحقاق')}</th>
                                            <th className="p-2 text-start">{t('installments.col_amount', 'المبلغ')}</th>
                                            <th className="p-2 text-start">{t('installments.col_paid', 'المدفوع')}</th>
                                            <th className="p-2 text-start">{t('installments.col_status', 'الحالة')}</th>
                                            <th className="p-2 text-start">{t('installments.col_action', 'إجراء')}</th>
                                        </tr>
                                    </thead>
                                    <tbody className="divide-y divide-border">
                                        {plan.items.map((item) => (
                                            <tr key={item.id} data-testid={`installment-item-${item.id}`}>
                                                <td className="p-2 tabular-nums">{item.sequence_no}</td>
                                                <td className="p-2 tabular-nums" dir="ltr">{item.due_date}</td>
                                                <td className="p-2 font-semibold tabular-nums" dir="ltr">{item.amount}</td>
                                                <td className="p-2 tabular-nums" dir="ltr">{item.paid_amount}</td>
                                                <td className="p-2">
                                                    <span
                                                        className={`inline-flex rounded-control border px-2 py-0.5 text-xs font-semibold ${STATUS_STYLES[item.status] || STATUS_STYLES.pending}`}
                                                    >
                                                        {t(`installments.item_status.${item.status}`, item.status)}
                                                    </span>
                                                </td>
                                                <td className="p-2">
                                                    {plan.status === 'active' && item.status !== 'paid' && (
                                                        <Button
                                                            type="button"
                                                            size="sm"
                                                            variant="primary"
                                                            icon={Banknote}
                                                            data-testid={`btn-collect-item-${item.id}`}
                                                            onClick={() => {
                                                                setCollectTarget({ plan, item });
                                                                setCollectAmount(item.remaining_amount);
                                                            }}
                                                        >
                                                            {t('installments.collect_btn', 'تحصيل')}
                                                        </Button>
                                                    )}
                                                </td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        </div>
                );
                return (
                    <div className="space-y-4">
                        {activePlans.length === 0 && cancelledPlans.length > 0 && (
                            <p className="py-2 text-xs text-text-secondary">
                                {t('installments.no_active_plans', 'لا توجد خطط أقساط نشطة حالياً.')}
                            </p>
                        )}
                        {activePlans.map(renderPlanCard)}
                        {cancelledPlans.length > 0 && (
                            <div className="space-y-3 border-t border-border pt-3">
                                <Button
                                    type="button"
                                    size="sm"
                                    variant="ghost"
                                    data-testid="toggle-cancelled-installments"
                                    aria-expanded={showCancelled}
                                    onClick={() => setShowCancelled((prev) => !prev)}
                                >
                                    {showCancelled
                                        ? t('installments.hide_cancelled', 'إخفاء الخطط الملغاة ({{count}})', { count: cancelledPlans.length })
                                        : t('installments.show_cancelled', 'عرض الخطط الملغاة ({{count}})', { count: cancelledPlans.length })}
                                </Button>
                                {showCancelled && (
                                    <div className="space-y-3">
                                        {cancelledPlans.map(renderPlanCard)}
                                    </div>
                                )}
                            </div>
                        )}
                    </div>
                );
            })()}

            <Modal
                isOpen={isSplitOpen}
                onClose={() => setIsSplitOpen(false)}
                title={t('installments.split_modal_title', 'تقسيط المبلغ')}
                size="md"
            >
                <form onSubmit={handleCreatePlan} className="space-y-4">
                    <Input
                        label={t('installments.plan_title_label', 'اسم الخطة (اختياري)')}
                        value={planTitle}
                        onChange={(e) => setPlanTitle(e.target.value)}
                    />
                    <Input
                        label={t('installments.total_label', 'إجمالي المبلغ')}
                        type="number"
                        step="0.01"
                        min="0.01"
                        required
                        value={totalAmount}
                        onChange={(e) => setTotalAmount(e.target.value)}
                    />
                    <Input
                        label={t('installments.down_payment_label', 'المقدم')}
                        type="number"
                        step="0.01"
                        min="0"
                        value={downPayment}
                        onChange={(e) => setDownPayment(e.target.value)}
                    />
                    <Input
                        label={t('installments.count_label', 'عدد الأقساط')}
                        type="number"
                        min="1"
                        max="60"
                        required
                        value={numInstallments}
                        onChange={(e) => setNumInstallments(e.target.value)}
                    />
                    <Input
                        label={t('installments.first_due_label', 'تاريخ أول قسط')}
                        type="date"
                        required
                        value={firstDueDate}
                        onChange={(e) => setFirstDueDate(e.target.value)}
                    />
                    <div className="flex justify-end gap-2 border-t border-border pt-3">
                        <Button type="button" variant="secondary" onClick={() => setIsSplitOpen(false)}>
                            {t('common.cancel', 'إلغاء')}
                        </Button>
                        <Button type="submit" variant="primary" disabled={createMutation.isPending}>
                            {t('installments.create_submit', 'حفظ الجدول')}
                        </Button>
                    </div>
                </form>
            </Modal>

            <Modal
                isOpen={Boolean(collectTarget)}
                onClose={() => setCollectTarget(null)}
                title={t('installments.collect_modal_title', 'تحصيل قسط')}
                size="sm"
            >
                <form onSubmit={handleCollect} className="space-y-4">
                    <Input
                        label={t('installments.collect_amount_label', 'المبلغ المحصل')}
                        type="number"
                        step="0.01"
                        min="0.01"
                        required
                        value={collectAmount}
                        onChange={(e) => setCollectAmount(e.target.value)}
                    />
                    <div className="space-y-1.5">
                        <label htmlFor="inst-pay-method" className="block text-type-label text-text-secondary">
                            {t('installments.payment_method_label', 'طريقة الدفع')}
                        </label>
                        <select
                            id="inst-pay-method"
                            value={collectMethod}
                            onChange={(e) => setCollectMethod(e.target.value)}
                            className="w-full rounded-control border border-border bg-input px-3 py-2 text-sm text-text-primary"
                        >
                            {PAYMENT_METHODS.map((m) => (
                                <option key={m.value} value={m.value}>{m.fallbackAr}</option>
                            ))}
                        </select>
                    </div>
                    <Input
                        label={t('installments.notes_label', 'ملاحظات')}
                        value={collectNotes}
                        onChange={(e) => setCollectNotes(e.target.value)}
                    />
                    <div className="flex justify-end gap-2 border-t border-border pt-3">
                        <Button type="button" variant="secondary" onClick={() => setCollectTarget(null)}>
                            {t('common.cancel', 'إلغاء')}
                        </Button>
                        <Button type="submit" variant="primary" disabled={collectMutation.isPending}>
                            {t('installments.collect_submit', 'تأكيد التحصيل')}
                        </Button>
                    </div>
                </form>
            </Modal>

            <ConfirmDialog
                isOpen={Boolean(cancelTargetPlan)}
                onClose={() => setCancelTargetPlan(null)}
                onConfirm={() => {
                    if (cancelTargetPlan?.id) {
                        cancelMutation.mutate(cancelTargetPlan.id);
                    }
                    setCancelTargetPlan(null);
                }}
                title={t('installments.cancel_confirm_title', 'تأكيد إلغاء خطة الأقساط')}
                message={t('installments.cancel_confirm_desc', 'هل أنت متأكد من إلغاء خطة الأقساط؟ سيتم الاحتفاظ بالدفعات السابقة وإلغاء الأقساط غير المدفوعة.')}
                confirmText={t('installments.cancel_plan', 'إلغاء الخطة')}
                cancelText={t('common.cancel', 'إلغاء')}
                variant="danger"
            />
        </section>
    );
}

PatientInstallmentsSection.propTypes = {
    patientId: PropTypes.oneOfType([PropTypes.string, PropTypes.number]),
    defaultTotal: PropTypes.number,
    disableCreatePlan: PropTypes.bool,
};
