import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import Button from '../Button';
import Input from '../Input';
import Modal from '../Modal';
import DateTimePicker from '../DateTimePicker';
import { PAYMENT_METHODS } from '@/features/finance/utils/paymentMethods';
import FencedOperationNotice from '@/shared/ui/FencedOperationNotice';
import { useFencedOperations } from '@/pwa/useFencedOperations';
import { useUnresolvedOperations } from '@/pwa/useUnresolvedOperations';
import { formatApiError } from '@/utils/formatApiError';
import {
    capturePaymentCommitScope,
    getPostCommitRefreshStatus,
    matchesPaymentCommitScope,
} from '@/features/finance/utils/paymentPostCommitRefresh';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';

const createInitialPayment = () => ({
    amount: '',
    notes: '',
    date: new Date().toISOString().split('T')[0],
    payment_method: 'cash',
});

export default function PaymentModal({
    isOpen,
    onClose,
    onAdd,
    remainingBalance = null,
    patientId = null,
    balanceUnavailable = false,
}) {
    const { t } = useTranslation();
    const [payment, setPayment] = useState(createInitialPayment);
    const [error, setError] = useState('');
    const [errorKind, setErrorKind] = useState('error');
    const [overpaymentConfirmed, setOverpaymentConfirmed] = useState(false);
    const [fencedConfirmed, setFencedConfirmed] = useState(false);
    const [isSaving, setIsSaving] = useState(false);
    const [confirmedRefreshState, setConfirmedRefreshState] = useState(null);
    const [lockedUncertainSubmission, setLockedUncertainSubmission] = useState(null);
    const submittingRef = useRef(false);

    const activeUserId = useAuthStore((s) => s.user?.id ?? null);
    const activeTenantId = useTenantStore((s) => s.tenant?.id ?? s.tenant?.tenant_id ?? null);
    const activeRestoreEpoch = useTenantStore((s) => s.restoreEpoch ?? null);

    const resolvedTargetId = patientId !== null && patientId !== undefined && patientId !== '' ? patientId : '__none__';

    const fencedOps = useFencedOperations({
        operation: 'payment.create',
        targetId: resolvedTargetId,
    });

    const uncertainOps = useUnresolvedOperations({
        operation: 'payment.create',
        targetId: resolvedTargetId,
        uncertainOnly: true,
    });

    useEffect(() => {
        if (!isOpen) {
            setError('');
            setErrorKind('error');
            setConfirmedRefreshState(null);
            setFencedConfirmed(false);
        }
    }, [isOpen]);

    useEffect(() => {
        setFencedConfirmed(false);
        setConfirmedRefreshState(null);
        setLockedUncertainSubmission(null);
    }, [patientId, activeUserId, activeTenantId, activeRestoreEpoch]);

    useEffect(() => {
        if (fencedOps.length > 0 && lockedUncertainSubmission) {
            setLockedUncertainSubmission(null);
            return;
        }
        if (!lockedUncertainSubmission?.idempotencyKey) return;
        const stillUncertain = uncertainOps.some(
            (op) => op.idempotencyKey === lockedUncertainSubmission.idempotencyKey,
        );
        if (!stillUncertain) {
            setLockedUncertainSubmission(null);
            setErrorKind((prev) => (prev === 'uncertain' ? 'error' : prev));
            setError((prev) => (errorKind === 'uncertain' ? '' : prev));
        }
    }, [fencedOps.length, uncertainOps, lockedUncertainSubmission, errorKind]);

    const isBalanceUnavailable = Boolean(balanceUnavailable);
    const isUncertainLocked = Boolean(lockedUncertainSubmission) && fencedOps.length === 0;
    const inputsDisabled = isSaving || isUncertainLocked;

    const numericAmount = Number(payment.amount);
    const balance = remainingBalance === null || remainingBalance === undefined || remainingBalance === ''
        ? null
        : Number(remainingBalance);
    const hasRemainingBalance = !isBalanceUnavailable && balance !== null && Number.isFinite(balance);
    const excessAmount = hasRemainingBalance && balance >= 0 && Number.isFinite(numericAmount)
        ? Number((numericAmount - balance).toFixed(2))
        : 0;
    const isOverpayment = excessAmount > 0;
    const isSubmitBlocked = isOverpayment && !overpaymentConfirmed;

    const resetForm = () => {
        setPayment(createInitialPayment());
        setError('');
        setErrorKind('error');
        setOverpaymentConfirmed(false);
        setFencedConfirmed(false);
        setConfirmedRefreshState(null);
        setLockedUncertainSubmission(null);
    };

    const handleClose = () => {
        if (submittingRef.current || isSaving || confirmedRefreshState?.isReloading) {
            return;
        }
        if (confirmedRefreshState) {
            resetForm();
        }
        onClose?.();
    };

    const handleReloadFigures = async () => {
        if (!confirmedRefreshState?.retryRefresh || confirmedRefreshState.isReloading) {
            return;
        }
        setConfirmedRefreshState((prev) => (prev ? { ...prev, isReloading: true, reloadError: '' } : prev));
        try {
            const refreshed = await confirmedRefreshState.retryRefresh();
            if (refreshed?.ok !== false) {
                resetForm();
                onClose?.();
                return;
            }
            setConfirmedRefreshState((prev) => (
                prev
                    ? {
                        ...prev,
                        isReloading: false,
                        reloadError: t(
                            'finance.payments.reload_figures_failed',
                            'تعذّر إعادة تحميل الأرقام — حاول مرة أخرى دون إعادة التحصيل.',
                        ),
                    }
                    : prev
            ));
        } catch {
            setConfirmedRefreshState((prev) => (
                prev
                    ? {
                        ...prev,
                        isReloading: false,
                        reloadError: t(
                            'finance.payments.reload_figures_failed',
                            'تعذّر إعادة تحميل الأرقام — حاول مرة أخرى دون إعادة التحصيل.',
                        ),
                    }
                    : prev
            ));
        }
    };

    const handleSave = async () => {
        if (submittingRef.current || isSaving || confirmedRefreshState || isBalanceUnavailable) {
            return;
        }
        if (payment.amount === '' || !Number.isFinite(numericAmount) || numericAmount <= 0) {
            setErrorKind('error');
            setError('يرجى إدخال مبلغ أكبر من صفر');
            return;
        }
        if (isSubmitBlocked || (fencedOps.length > 0 && !fencedConfirmed)) {
            return;
        }
        setError('');
        setErrorKind('error');
        // Preserve the existing backend contract: date-only UI becomes local midnight.
        const submissionData = {
            amount: payment.amount,
            notes: payment.notes,
            date: payment.date ? `${payment.date}T00:00:00` : new Date().toISOString(),
            ...(payment.payment_method && payment.payment_method !== 'cash'
                ? { payment_method: payment.payment_method }
                : {}),
        };
        const opOptions = fencedOps.length > 0 && fencedConfirmed
            ? { confirmNewAfterFenced: true }
            : undefined;
        const originatingScope = capturePaymentCommitScope();
        submittingRef.current = true;
        setIsSaving(true);
        try {
            const result = opOptions ? onAdd(submissionData, opOptions) : onAdd(submissionData);
            const resolved = result && typeof result.then === 'function' ? await result : result;
            const refreshStatus = getPostCommitRefreshStatus(resolved);
            if (!matchesPaymentCommitScope(originatingScope) || refreshStatus?.staleScope) {
                return;
            }
            setLockedUncertainSubmission(null);
            if (refreshStatus && refreshStatus.ok === false) {
                setConfirmedRefreshState({
                    receipt: refreshStatus.receipt ?? null,
                    retryRefresh: refreshStatus.retryRefresh,
                    isReloading: false,
                    reloadError: '',
                });
                return;
            }
            resetForm();
        } catch (err) {
            if (!matchesPaymentCommitScope(originatingScope)) {
                return;
            }
            // Preserve form inputs so the user can fix or retry safely.
            if (err?.isOfflineWriteBlock === true || err?.code === 'OFFLINE_WRITE_BLOCKED') {
                setErrorKind('error');
                setError(
                    t(
                        'finance.payments.offline_not_sent',
                        'لا يوجد اتصال بالإنترنت — لم تُرسل الدفعة. تم الاحتفاظ بالبيانات ويمكنك إعادة الإرسال يدويًا بعد عودة الاتصال.',
                    ),
                );
            } else if (err?.outcomeUncertain === true) {
                setLockedUncertainSubmission({
                    idempotencyKey: err?.unresolvedOperation?.idempotencyKey ?? null,
                });
                setErrorKind('uncertain');
                setError(
                    t(
                        'finance.payments.outcome_uncertain_desc',
                        'قد تكون الدفعة سُجّلت على الخادم رغم انقطاع الرد. تحقق من سجل الإيصالات أو أعد المحاولة بنفس البيانات دون إنشاء دفعة مكررة.',
                    ),
                );
            } else {
                setErrorKind('error');
                setError(
                    formatApiError(
                        err,
                        t('finance.payments.error_save_failed', 'حدث خطأ أثناء حفظ الدفعة'),
                    ),
                );
            }
        } finally {
            submittingRef.current = false;
            setIsSaving(false);
        }
    };

    const showUncertainBanner = !confirmedRefreshState
        && fencedOps.length === 0
        && (errorKind === 'uncertain' || uncertainOps.length > 0);
    const receiptNumber = confirmedRefreshState?.receipt?.receipt_number ?? confirmedRefreshState?.receipt?.id ?? null;

    return (
        <Modal
            isOpen={isOpen}
            onClose={handleClose}
            closeOnOutside={!isSaving && !confirmedRefreshState?.isReloading}
            title="إضافة دفعة مالية"
            maxWidth="max-w-md"
        >
            {confirmedRefreshState ? (
                <div className="space-y-4" data-testid="payment-refresh-recovery">
                    <div
                        role="alert"
                        className="space-y-1.5 rounded-control border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950 dark:border-amber-800/70 dark:bg-amber-950/30 dark:text-amber-100"
                    >
                        <p className="font-bold">
                            {t('finance.payments.confirmed_refresh_failed_title', 'تم تأكيد الدفعة وتعذّر تحديث العرض')}
                        </p>
                        <p className="text-xs leading-5">
                            {receiptNumber !== null
                                ? t('finance.payments.confirmed_refresh_failed_desc_with_receipt', {
                                    receipt: receiptNumber,
                                    defaultValue: `تم تأكيد الدفعة بنجاح (إيصال #${receiptNumber})، لكن تعذّر تحديث الأرقام المعروضة. أعد تحميل الأرقام دون إعادة التحصيل.`,
                                })
                                : t(
                                    'finance.payments.confirmed_refresh_failed_desc',
                                    'تم تسجيل الدفعة على الخادم بنجاح، لكن تعذّر تحديث الأرقام المعروضة. أعد تحميل الأرقام دون إعادة التحصيل.',
                                )}
                        </p>
                    </div>
                    {confirmedRefreshState.reloadError && (
                        <p role="alert" className="text-xs font-semibold text-red-600 dark:text-red-400">
                            {confirmedRefreshState.reloadError}
                        </p>
                    )}
                    <div className="flex justify-end gap-3 pt-1">
                        <Button
                            variant="ghost"
                            onClick={handleClose}
                            disabled={confirmedRefreshState.isReloading}
                        >
                            {t('common.close', 'إغلاق')}
                        </Button>
                        <Button
                            onClick={handleReloadFigures}
                            disabled={confirmedRefreshState.isReloading}
                        >
                            {confirmedRefreshState.isReloading
                                ? t('finance.payments.reloading_figures', 'جارٍ إعادة تحميل الأرقام...')
                                : t('finance.payments.reload_figures', 'إعادة تحميل الأرقام')}
                        </Button>
                    </div>
                </div>
            ) : (
                <div className="space-y-4">
                    <FencedOperationNotice
                        fencedOperations={fencedOps}
                        confirmed={fencedConfirmed}
                        onConfirmChange={setFencedConfirmed}
                        disabled={isSaving}
                    />
                    {isBalanceUnavailable && (
                        <div
                            role="alert"
                            data-testid="payment-balance-unavailable-notice"
                            className="space-y-1 rounded-control border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950 dark:border-amber-800/70 dark:bg-amber-950/30 dark:text-amber-100"
                        >
                            <p className="font-bold">
                                {t('finance.payments.balance_unavailable_title', 'تعذّر التحقق من رصيد المريض')}
                            </p>
                            <p className="text-xs leading-5">
                                {t(
                                    'finance.payments.balance_unavailable_desc',
                                    'تم إيقاف تسجيل الدفعة مؤقتًا حتى يتم تحميل الرصيد المتبقي بشكل موثوق.',
                                )}
                            </p>
                        </div>
                    )}
                    {showUncertainBanner && (
                        <div
                            role="alert"
                            data-testid="payment-uncertain-notice"
                            className="space-y-1 rounded-control border border-amber-300 bg-amber-50 p-3 text-sm text-amber-950 dark:border-amber-800/70 dark:bg-amber-950/30 dark:text-amber-100"
                        >
                            <p className="font-bold">
                                {t('finance.payments.outcome_uncertain_title', 'نتيجة التحصيل غير مؤكدة')}
                            </p>
                            <p className="text-xs leading-5">
                                {error || t(
                                    'finance.payments.outcome_uncertain_desc',
                                    'قد تكون الدفعة سُجّلت على الخادم رغم انقطاع الرد. تحقق من سجل الإيصالات أو أعد المحاولة بنفس البيانات دون إنشاء دفعة مكررة.',
                                )}
                            </p>
                        </div>
                    )}
                    <Input
                        label="المبلغ المدفوع"
                        value={payment.amount}
                        onChange={(event) => {
                            if (isUncertainLocked) return;
                            setPayment({ ...payment, amount: event.target.value });
                            setOverpaymentConfirmed(false);
                            if (error && errorKind !== 'uncertain') setError('');
                        }}
                        placeholder="المبلغ المدفوع"
                        type="number"
                        inputMode="decimal"
                        min="0.01"
                        step="0.01"
                        disabled={inputsDisabled}
                        className="text-lg font-bold text-emerald-600"
                    />
                    {hasRemainingBalance && (
                        <div className="flex items-center justify-between rounded-control border border-border bg-surface-subtle/40 px-3 py-2 text-sm">
                            <span className="text-text-secondary">المتبقي على المريض</span>
                            <span className="font-bold tabular-nums text-text-primary" dir="ltr">
                                {balance.toLocaleString('en-US')}
                            </span>
                        </div>
                    )}
                    {isOverpayment && (
                        <div
                            role="alert"
                            className="space-y-2 rounded-control border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-200"
                        >
                            <p className="font-bold">المبلغ المدخل أكبر من المتبقي على المريض</p>
                            <p className="text-xs leading-5">
                                المتبقي: <span className="font-bold tabular-nums" dir="ltr">{balance.toLocaleString('en-US')}</span>
                                {' · '}
                                الزيادة: <span className="font-bold tabular-nums" dir="ltr">{excessAmount.toLocaleString('en-US')}</span>
                                {' '}ستُسجل كرصيد دائن للمريض (credit_balance).
                            </p>
                            <label className="flex items-start gap-2 text-xs font-semibold">
                                <input
                                    type="checkbox"
                                    checked={overpaymentConfirmed}
                                    onChange={(event) => {
                                        if (isUncertainLocked) return;
                                        setOverpaymentConfirmed(event.target.checked);
                                    }}
                                    disabled={inputsDisabled}
                                    className="mt-0.5 h-4 w-4"
                                />
                                <span>أؤكد تسجيل المبلغ الزائد كرصيد دائن للمريض</span>
                            </label>
                        </div>
                    )}
                    {error && errorKind !== 'uncertain' && (
                        <p role="alert" className="text-sm font-semibold text-red-600 dark:text-red-400">
                            {error}
                        </p>
                    )}

                    <div className="space-y-1.5">
                        <label htmlFor="payment-method-select" className="block text-type-label text-text-secondary">
                            طريقة الدفع
                        </label>
                        <select
                            id="payment-method-select"
                            aria-label="طريقة الدفع"
                            value={payment.payment_method}
                            onChange={(event) => {
                                if (isUncertainLocked) return;
                                setPayment({ ...payment, payment_method: event.target.value });
                            }}
                            disabled={inputsDisabled}
                            className="w-full rounded-control border border-border bg-input px-3 py-2 text-sm text-text-primary outline-none transition-colors duration-fast focus:border-focus focus:ring-1 focus:ring-focus disabled:opacity-50"
                        >
                            {PAYMENT_METHODS.map((method) => (
                                <option key={method.value} value={method.value}>
                                    {method.fallbackAr}
                                </option>
                            ))}
                        </select>
                    </div>

                    <DateTimePicker
                        value={payment.date}
                        onChange={(event) => {
                            if (isUncertainLocked) return;
                            setPayment({ ...payment, date: event.target.value });
                        }}
                        mode="date"
                        disabled={inputsDisabled}
                    />

                    <div className="space-y-1.5">
                        <label htmlFor="payment-notes" className="block text-type-label text-text-secondary">
                            ملاحظات
                        </label>
                        <textarea
                            id="payment-notes"
                            value={payment.notes}
                            onChange={(event) => {
                                if (isUncertainLocked) return;
                                setPayment({ ...payment, notes: event.target.value });
                            }}
                            placeholder="ملاحظات"
                            disabled={inputsDisabled}
                            className="min-h-24 w-full rounded-control border border-border bg-input px-3 py-2.5 text-text-primary outline-none transition-colors duration-fast placeholder:text-text-muted focus:border-focus focus:ring-1 focus:ring-focus disabled:opacity-50"
                        />
                    </div>

                    {isSaving && (
                        <p
                            role="status"
                            aria-live="polite"
                            className="rounded-control border border-primary/20 bg-primary/5 px-3 py-2 text-xs font-semibold text-primary"
                        >
                            {t('finance.payments.recording_payment', 'جارٍ تسجيل الدفعة')}
                        </p>
                    )}

                    <div className="flex justify-end gap-3 pt-1">
                        <Button variant="ghost" onClick={handleClose} disabled={isSaving}>إلغاء</Button>
                        <Button
                            onClick={handleSave}
                            disabled={isBalanceUnavailable || isSubmitBlocked || isSaving || (fencedOps.length > 0 && !fencedConfirmed)}
                        >
                            {isSaving ? t('finance.payments.recording_payment', 'جارٍ تسجيل الدفعة') : 'إضافة'}
                        </Button>
                    </div>
                </div>
            )}
        </Modal>
    );
}
