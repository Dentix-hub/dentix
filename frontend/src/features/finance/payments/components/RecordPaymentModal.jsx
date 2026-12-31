import { useState, useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import {
    DollarSign,
    FileText,
    AlertCircle,
    AlertTriangle,
    Calendar,
    Check,
    RefreshCw,
} from 'lucide-react';
import { getPatients } from '@/api/patients';
import DentixDialog from '@/shared/ui/DentixDialog';
import PatientSelect from '@/shared/ui/PatientSelect';
import FencedOperationNotice from '@/shared/ui/FencedOperationNotice';
import { useFencedOperations } from '@/pwa/useFencedOperations';
import { useUnresolvedOperations } from '@/pwa/useUnresolvedOperations';
import { attachFinancialOpOptions } from '@/api/billing';
import { resolveExpectedClinicFileNumber } from '@/utils/patientIdentity';
import { formatApiError } from '@/utils/formatApiError';
import {
    capturePaymentCommitScope,
    getPostCommitRefreshStatus,
    matchesPaymentCommitScope,
} from '../../utils/paymentPostCommitRefresh';
import { PAYMENT_METHODS } from '../../utils/paymentMethods';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';

/**
 * Record Payment Modal.
 * Allows receptionists/admins with FINANCIAL_WRITE to record patient cash collections.
 */
export default function RecordPaymentModal({
    isOpen,
    initialPatientId = '',
    initialPatient = null,
    onClose,
    onSubmit,
    isSubmitting = false,
    remainingBalance = null,
}) {
    const { t } = useTranslation();

    const [patientId, setPatientId] = useState('');
    const [selectedPatient, setSelectedPatient] = useState(null);
    const [isPickerResolving, setIsPickerResolving] = useState(false);
    const [amount, setAmount] = useState('');
    const [paymentDate, setPaymentDate] = useState('');
    const [paymentMethod, setPaymentMethod] = useState('cash');
    const [notes, setNotes] = useState('');
    const [error, setError] = useState(null);
    const [errorKind, setErrorKind] = useState('error');
    const [overpaymentConfirmed, setOverpaymentConfirmed] = useState(false);
    const [fencedConfirmed, setFencedConfirmed] = useState(false);
    const [localSubmitting, setLocalSubmitting] = useState(false);
    const [confirmedRefreshState, setConfirmedRefreshState] = useState(null);
    const [lockedUncertainSubmission, setLockedUncertainSubmission] = useState(null);
    const submittingRef = useRef(false);

    const activeUserId = useAuthStore((s) => s.user?.id ?? null);
    const activeTenantId = useTenantStore((s) => s.tenant?.id ?? s.tenant?.tenant_id ?? null);
    const activeRestoreEpoch = useTenantStore((s) => s.restoreEpoch ?? null);

    const busy = Boolean(isSubmitting || localSubmitting);

    const fencedOps = useFencedOperations({
        operation: 'payment.create',
        targetId: patientId || '__none__',
    });

    const uncertainOps = useUnresolvedOperations({
        operation: 'payment.create',
        targetId: patientId || '__none__',
        uncertainOnly: true,
    });

    const isUncertainLocked = Boolean(lockedUncertainSubmission) && fencedOps.length === 0;
    const fieldsDisabled = busy || isUncertainLocked;

    const numericAmount = Number(amount);
    const balance = remainingBalance === null || remainingBalance === undefined || remainingBalance === ''
        ? null
        : Number(remainingBalance);
    const hasRemainingBalance = balance !== null && Number.isFinite(balance);
    const excessAmount = hasRemainingBalance && balance >= 0 && amount !== '' && Number.isFinite(numericAmount)
        ? Number((numericAmount - balance).toFixed(2))
        : 0;
    const isOverpayment = excessAmount > 0;
    const isSubmitBlocked = isOverpayment && !overpaymentConfirmed;

    const { data: patients = [], isLoading: isLoadingPatients } = useQuery({
        queryKey: ['patients', 'options'],
        queryFn: async () => {
            const res = await getPatients();
            const list = Array.isArray(res.data?.data) ? res.data.data : Array.isArray(res.data) ? res.data : [];
            return list;
        },
        enabled: isOpen,
        staleTime: 5 * 60 * 1000,
    });

    const initialPatientRef = useRef(initialPatient);
    initialPatientRef.current = initialPatient;

    useEffect(() => {
        if (isOpen) {
            setPatientId(initialPatientId ? String(initialPatientId) : '');
            setSelectedPatient(initialPatientRef.current || null);
            setIsPickerResolving(false);
            setAmount('');
            setPaymentDate('');
            setPaymentMethod('cash');
            setNotes('');
            setError(null);
            setErrorKind('error');
            setOverpaymentConfirmed(false);
            setFencedConfirmed(false);
            setConfirmedRefreshState(null);
            setLockedUncertainSubmission(null);
        }
    }, [initialPatientId, isOpen]);

    useEffect(() => {
        setFencedConfirmed(false);
        setLockedUncertainSubmission(null);
        setConfirmedRefreshState(null);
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
            setError((prev) => (errorKind === 'uncertain' ? null : prev));
        }
    }, [fencedOps.length, uncertainOps, lockedUncertainSubmission, errorKind]);

    useEffect(() => {
        setOverpaymentConfirmed(false);
    }, [amount]);

    const handleClose = () => {
        if (submittingRef.current || busy || confirmedRefreshState?.isReloading) {
            return;
        }
        setConfirmedRefreshState(null);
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
                setConfirmedRefreshState(null);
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

    const handleSubmit = async (event) => {
        event.preventDefault();
        if (submittingRef.current || busy || confirmedRefreshState) {
            return;
        }
        setError(null);
        setErrorKind('error');

        const numAmount = parseFloat(amount);
        if (!patientId || isPickerResolving) {
            setError(t('finance.payments.error_select_patient', 'يرجى اختيار المريض'));
            return;
        }
        if (Number.isNaN(numAmount) || numAmount <= 0) {
            setError(t('finance.payments.error_invalid_amount', 'يرجى إدخال مبلغ صحيح أكبر من الصفر'));
            return;
        }
        if (isSubmitBlocked) {
            return;
        }

        const hasSelectedCanonical = (
            selectedPatient
            && typeof selectedPatient === 'object'
            && Object.prototype.hasOwnProperty.call(selectedPatient, 'clinic_file_number')
        );
        const matchedPatient = hasSelectedCanonical
            ? selectedPatient
            : (patients.find((p) => Number(p.id) === Number(patientId)) || selectedPatient || null);
        const expectedClinicFileNumber = resolveExpectedClinicFileNumber(matchedPatient);
        if (expectedClinicFileNumber === undefined) {
            setError(t('finance.payments.error_patient_identity_unloaded', 'تعذّر التحقق من رقم ملف المريض — يرجى إعادة اختيار المريض'));
            return;
        }
        if (fencedOps.length > 0 && !fencedConfirmed) {
            return;
        }

        const payload = {
            patient_id: parseInt(patientId, 10),
            expected_clinic_file_number: expectedClinicFileNumber,
            amount: numAmount,
            notes: notes.trim() || undefined,
            ...(paymentDate ? { date: `${paymentDate}T00:00:00` } : {}),
            ...(paymentMethod && paymentMethod !== 'cash' ? { payment_method: paymentMethod } : {}),
        };
        if (fencedOps.length > 0 && fencedConfirmed) {
            attachFinancialOpOptions(payload, { confirmNewAfterFenced: true });
        }

        const originatingScope = capturePaymentCommitScope();
        submittingRef.current = true;
        setLocalSubmitting(true);
        try {
            const resolved = await onSubmit(payload);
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
            onClose();
        } catch (err) {
            if (!matchesPaymentCommitScope(originatingScope)) {
                return;
            }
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
                setError(formatApiError(err, err?.message || t('common.error_occurred', 'حدث خطأ أثناء حفظ الدفعة')));
            }
        } finally {
            submittingRef.current = false;
            setLocalSubmitting(false);
        }
    };

    const showUncertainBanner = !confirmedRefreshState
        && fencedOps.length === 0
        && (errorKind === 'uncertain' || uncertainOps.length > 0);
    const receiptNumber = confirmedRefreshState?.receipt?.receipt_number ?? confirmedRefreshState?.receipt?.id ?? null;

    return (
        <DentixDialog
            open={Boolean(isOpen)}
            onOpenChange={(open) => {
                if (!open) handleClose();
            }}
            title={t('finance.payments.record_title', 'تسجيل دفعة مريض')}
            size="lg"
            closeLabel={t('common.close', 'إغلاق')}
            closeOnOutside={!busy && !confirmedRefreshState?.isReloading}
        >
            {confirmedRefreshState ? (
                <div className="space-y-4" data-testid="payment-refresh-recovery">
                    <div
                        className="space-y-1.5 rounded-control border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950 dark:border-amber-800/70 dark:bg-amber-950/30 dark:text-amber-100"
                        role="alert"
                    >
                        <p className="flex items-center gap-1.5 font-bold">
                            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-700 dark:text-amber-300" aria-hidden="true" />
                            <span>{t('finance.payments.confirmed_refresh_failed_title', 'تم تأكيد الدفعة وتعذّر تحديث العرض')}</span>
                        </p>
                        <p className="leading-5">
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
                        <p role="alert" className="text-xs font-semibold text-rose-600 dark:text-rose-400">
                            {confirmedRefreshState.reloadError}
                        </p>
                    )}
                    <div className="flex items-center justify-end gap-2.5 border-t border-border pt-3">
                        <button
                            type="button"
                            onClick={handleClose}
                            disabled={confirmedRefreshState.isReloading}
                            className="rounded-control bg-surface-subtle px-4 py-2 text-xs font-bold text-text-secondary transition-colors hover:text-text-primary disabled:opacity-50"
                        >
                            {t('common.close', 'إغلاق')}
                        </button>
                        <button
                            type="button"
                            onClick={handleReloadFigures}
                            disabled={confirmedRefreshState.isReloading}
                            className="inline-flex items-center gap-1.5 rounded-control bg-primary-700 px-5 py-2 text-xs font-bold text-white transition-colors hover:bg-primary-800 disabled:opacity-50"
                        >
                            <RefreshCw
                                className={`h-4 w-4 ${confirmedRefreshState.isReloading ? 'animate-spin' : ''}`}
                                aria-hidden="true"
                            />
                            <span>
                                {confirmedRefreshState.isReloading
                                    ? t('finance.payments.reloading_figures', 'جارٍ إعادة تحميل الأرقام...')
                                    : t('finance.payments.reload_figures', 'إعادة تحميل الأرقام')}
                            </span>
                        </button>
                    </div>
                </div>
            ) : (
                <div className="space-y-4">
                    {showUncertainBanner && (
                        <div
                            className="space-y-1 rounded-control border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950 dark:border-amber-800/70 dark:bg-amber-950/30 dark:text-amber-100"
                            role="alert"
                            data-testid="payment-uncertain-notice"
                        >
                            <p className="flex items-center gap-1.5 font-bold">
                                <AlertTriangle className="h-4 w-4 shrink-0 text-amber-700 dark:text-amber-300" aria-hidden="true" />
                                <span>{t('finance.payments.outcome_uncertain_title', 'نتيجة التحصيل غير مؤكدة')}</span>
                            </p>
                            <p className="leading-5">
                                {error || t(
                                    'finance.payments.outcome_uncertain_desc',
                                    'قد تكون الدفعة سُجّلت على الخادم رغم انقطاع الرد. تحقق من سجل الإيصالات أو أعد المحاولة بنفس البيانات دون إنشاء دفعة مكررة.',
                                )}
                            </p>
                        </div>
                    )}

                    {error && errorKind !== 'uncertain' && (
                        <div
                            className="flex items-center gap-2 rounded-control border border-rose-200 bg-rose-50 p-3 text-xs font-semibold text-rose-600 dark:border-rose-900/50 dark:bg-rose-950/20 dark:text-rose-400"
                            role="alert"
                        >
                            <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
                            <span>{error}</span>
                        </div>
                    )}

                    <form onSubmit={handleSubmit} className="space-y-4">
                        <FencedOperationNotice
                            fencedOperations={fencedOps}
                            confirmed={fencedConfirmed}
                            onConfirmChange={setFencedConfirmed}
                            disabled={busy}
                        />
                        <div className="space-y-1.5">
                            <PatientSelect
                                mode="finance"
                                patients={selectedPatient ? [selectedPatient, ...patients.filter((p) => Number(p.id) !== Number(selectedPatient.id))] : patients}
                                value={patientId}
                                onChange={(e) => {
                                    if (isUncertainLocked) return;
                                    setPatientId(e?.target?.value ? String(e.target.value) : '');
                                    setSelectedPatient(e?.target?.patient || null);
                                }}
                                onLoadingChange={setIsPickerResolving}
                                label={t('finance.payments.select_patient', 'المريض')}
                                placeholder={isLoadingPatients
                                    ? t('common.loading', 'جاري تحميل قائمة المرضى...')
                                    : t('finance.payments.choose_patient', 'ابحث بالاسم أو رقم الملف...')}
                                disabled={fieldsDisabled}
                                required
                            />
                        </div>

                        <div className="space-y-1.5">
                            <label htmlFor="finance-payment-amount" className="flex items-center gap-1 text-xs font-semibold text-text-secondary">
                                <DollarSign className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                                <span>{t('finance.payments.amount', 'المبلغ (جنيه مصري)')} *</span>
                            </label>
                            <input
                                id="finance-payment-amount"
                                type="number"
                                min="1"
                                step="any"
                                inputMode="decimal"
                                dir="ltr"
                                value={amount}
                                onChange={(e) => {
                                    if (isUncertainLocked) return;
                                    setAmount(e.target.value);
                                }}
                                placeholder="0.00"
                                disabled={fieldsDisabled}
                                className="w-full rounded-control border border-border bg-input px-3.5 py-2.5 font-mono tabular-nums text-xs text-text-primary transition-colors focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/20 disabled:opacity-50 sm:text-sm"
                                required
                            />
                            {hasRemainingBalance && (
                                <p className="flex items-center justify-between text-xs text-text-secondary">
                                    <span>{t('finance.payments.remaining_balance', 'المتبقي على المريض')}</span>
                                    <span className="font-mono font-bold tabular-nums text-text-primary" dir="ltr">
                                        {balance.toLocaleString('en-US')}
                                    </span>
                                </p>
                            )}
                        </div>

                        {isOverpayment && (
                            <div
                                role="alert"
                                className="space-y-2 rounded-control border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-200"
                            >
                                <p className="flex items-center gap-1.5 font-bold">
                                    <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
                                    <span>{t('finance.payments.overpayment_title', 'المبلغ أكبر من المتبقي على المريض')}</span>
                                </p>
                                <p className="leading-5">
                                    {t('finance.payments.overpayment_explainer', {
                                        balance: balance.toLocaleString('en-US'),
                                        excess: excessAmount.toLocaleString('en-US'),
                                        defaultValue: 'المتبقي: {{balance}} · الزيادة: {{excess}} ستُسجل كرصيد دائن للمريض (credit_balance).',
                                    })}
                                </p>
                                <label className="flex items-start gap-2 font-semibold">
                                    <input
                                        type="checkbox"
                                        checked={overpaymentConfirmed}
                                        onChange={(e) => {
                                            if (isUncertainLocked) return;
                                            setOverpaymentConfirmed(e.target.checked);
                                        }}
                                        disabled={fieldsDisabled}
                                        className="mt-0.5 h-4 w-4"
                                    />
                                    <span>{t('finance.payments.overpayment_confirm', 'أؤكد تسجيل المبلغ الزائد كرصيد دائن للمريض')}</span>
                                </label>
                            </div>
                        )}

                        <div className="space-y-1.5">
                            <span className="block text-xs font-semibold text-text-secondary">
                                {t('finance.payments.payment_method', 'طريقة الدفع')}
                            </span>
                            <div
                                role="radiogroup"
                                aria-label={t('finance.payments.payment_method', 'طريقة الدفع')}
                                className="flex flex-wrap gap-1.5"
                            >
                                {PAYMENT_METHODS.map((method) => {
                                    const selected = paymentMethod === method.value;
                                    return (
                                        <button
                                            key={method.value}
                                            type="button"
                                            role="radio"
                                            aria-checked={selected}
                                            disabled={fieldsDisabled}
                                            onClick={() => {
                                                if (isUncertainLocked) return;
                                                setPaymentMethod(method.value);
                                            }}
                                            className={`rounded-control border px-2.5 py-1.5 text-xs font-semibold transition-colors disabled:opacity-50 ${
                                                selected
                                                    ? 'border-primary-700 bg-primary-700 text-white'
                                                    : 'border-border bg-surface text-text-secondary hover:bg-surface-hover hover:text-text-primary'
                                            }`}
                                        >
                                            {t(method.labelKey, method.fallbackAr)}
                                        </button>
                                    );
                                })}
                            </div>
                        </div>

                        <div className="space-y-1.5">
                            <label htmlFor="finance-payment-date" className="flex items-center gap-1 text-xs font-semibold text-text-secondary">
                                <Calendar className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                                <span>{t('finance.payments.date', 'تاريخ التحصيل')}</span>
                            </label>
                            <input
                                id="finance-payment-date"
                                type="date"
                                dir="ltr"
                                value={paymentDate}
                                onChange={(e) => {
                                    if (isUncertainLocked) return;
                                    setPaymentDate(e.target.value);
                                }}
                                disabled={fieldsDisabled}
                                className="w-full rounded-control border border-border bg-input px-3.5 py-2 font-mono tabular-nums text-xs text-text-primary transition-colors focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/20 disabled:opacity-50 sm:text-sm"
                            />
                        </div>

                        <div className="space-y-1.5">
                            <label htmlFor="finance-payment-notes" className="flex items-center gap-1 text-xs font-semibold text-text-secondary">
                                <FileText className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                                <span>{t('finance.payments.notes_label', 'ملاحظات وسند التحصيل (اختياري)')}</span>
                            </label>
                            <textarea
                                id="finance-payment-notes"
                                rows={3}
                                value={notes}
                                onChange={(e) => {
                                    if (isUncertainLocked) return;
                                    setNotes(e.target.value);
                                }}
                                placeholder={t('finance.payments.notes_placeholder', 'مثال: دفعة تحت حساب تقويم الأسنان / جلسة حشو...')}
                                disabled={fieldsDisabled}
                                className="w-full resize-none rounded-control border border-border bg-input px-3.5 py-2 text-xs text-text-primary transition-colors focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/20 disabled:opacity-50 sm:text-sm"
                            />
                        </div>

                        {busy && (
                            <p
                                role="status"
                                aria-live="polite"
                                className="rounded-control border border-primary/20 bg-primary/5 px-3 py-2 text-xs font-semibold text-primary"
                            >
                                {t('finance.payments.recording_payment', 'جارٍ تسجيل الدفعة')}
                            </p>
                        )}

                        <div className="flex items-center justify-end gap-2.5 border-t border-border pt-3">
                            <button
                                type="button"
                                onClick={handleClose}
                                disabled={busy}
                                className="rounded-control bg-surface-subtle px-4 py-2 text-xs font-bold text-text-secondary transition-colors hover:text-text-primary disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                            >
                                {t('common.cancel', 'إلغاء')}
                            </button>
                            <button
                                type="submit"
                                disabled={busy || isSubmitBlocked || !patientId || isPickerResolving || (fencedOps.length > 0 && !fencedConfirmed)}
                                className="inline-flex items-center gap-1.5 rounded-control bg-primary-700 px-5 py-2 text-xs font-bold text-white transition-colors hover:bg-primary-800 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2"
                            >
                                <Check className="h-4 w-4" aria-hidden="true" />
                                <span>{busy ? t('finance.payments.recording_payment', 'جارٍ تسجيل الدفعة') : t('finance.payments.save_payment', 'تسجيل السند')}</span>
                            </button>
                        </div>
                    </form>
                </div>
            )}
        </DentixDialog>
    );
}
