import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import {
    User,
    Calendar,
    CreditCard,
    FileText,
    Ban,
    Trash2,
    ExternalLink,
    AlertTriangle,
} from 'lucide-react';
import DentixDrawer from '@/shared/ui/DentixDrawer';
import { toast } from '@/shared/ui';
import { formatApiError } from '@/utils/formatApiError';
import Money from '../../components/Money';
import { useFinancePermissions } from '../../useFinancePermissions';
import { getPaymentMethodLabel } from '../../utils/paymentMethods';

/**
 * Payment Detail Drawer / Slide-over sheet.
 * Displays comprehensive details for a specific payment and provides authorized audited void.
 */
export default function PaymentDetailDrawer({
    payment,
    isOpen,
    onClose,
    onVoid,
    isVoiding = false,
    onDelete,
    isDeleting = false,
}) {
    const { t, i18n } = useTranslation();
    const isArabic = (i18n.resolvedLanguage || i18n.language || 'ar').startsWith('ar');
    const { canWriteFinance, canVoidPayment } = useFinancePermissions();
    const canVoid = canVoidPayment !== undefined ? canVoidPayment : canWriteFinance;
    const isLegacyDeleteOnly = !onVoid && Boolean(onDelete);
    const isSubmitting = isVoiding || isDeleting;
    const [showConfirmDelete, setShowConfirmDelete] = useState(false);
    const [voidReason, setVoidReason] = useState('');

    useEffect(() => {
        setShowConfirmDelete(false);
        setVoidReason('');
    }, [payment?.id, isOpen]);

    const formatTimestamp = (value) => (value
        ? new Date(value).toLocaleString(isArabic ? 'ar-EG' : 'en-US', {
              year: 'numeric',
              month: 'long',
              day: 'numeric',
              hour: '2-digit',
              minute: '2-digit',
          })
        : '—');

    const formattedDate = formatTimestamp(payment?.date);
    const formattedVoidedAt = payment?.voided_at ? formatTimestamp(payment.voided_at) : null;

    const handleConfirmAction = async () => {
        if (!payment) return;
        if (onVoid) {
            try {
                await onVoid({
                    id: payment.id,
                    reason: voidReason.trim() || null,
                });
                toast.success(t('finance.payments.void_success', 'تم إلغاء سند التحصيل بنجاح'));
                setShowConfirmDelete(false);
                setVoidReason('');
                onClose?.();
            } catch (error) {
                toast.error(formatApiError(error, t('finance.payments.void_fail', 'فشل إلغاء سند التحصيل')));
            }
            return;
        }
        if (onDelete) {
            await onDelete(payment.id);
            setShowConfirmDelete(false);
            onClose?.();
        }
    };

    return (
        <DentixDrawer
            open={Boolean(isOpen && payment)}
            onOpenChange={(open) => {
                if (!open) {
                    setShowConfirmDelete(false);
                    onClose?.();
                }
            }}
            title={t('finance.payments.detail_title', 'تفاصيل سند التحصيل')}
            size="md"
            closeLabel={t('common.close', 'إغلاق')}
            closeOnOutside={!isSubmitting}
        >
            {payment && (
                <div className="space-y-6">
                    <div className="space-y-2 border-b border-border pb-4">
                        <div className="flex items-center justify-between gap-2">
                            <span className="block text-xs font-mono tabular-nums font-bold text-text-secondary" dir="ltr">
                                #{payment.receipt_number ?? payment.id}
                            </span>
                            {payment.is_voided && (
                                <span
                                    data-testid="drawer-payment-voided-badge"
                                    className="rounded-control border border-rose-200 bg-rose-50 px-2 py-0.5 text-xs font-bold text-rose-700 dark:border-rose-900/50 dark:bg-rose-950/30 dark:text-rose-300"
                                >
                                    {t('finance.payments.voided_badge', 'ملغي')}
                                </span>
                            )}
                        </div>
                        <div className={payment.is_voided ? 'line-through opacity-60' : ''}>
                            <Money amount={payment.amount} size="2xl" tone={payment.is_voided ? 'neutral' : 'positive'} />
                        </div>
                    </div>

                    {payment.is_voided && (
                        <div
                            data-testid="drawer-voided-status-banner"
                            className="space-y-1.5 rounded-card border border-rose-200 bg-rose-50 p-3.5 text-xs dark:border-rose-900/50 dark:bg-rose-950/20"
                        >
                            <p className="font-bold text-rose-700 dark:text-rose-300">
                                {t('finance.payments.voided_badge', 'ملغي')}
                            </p>
                            {formattedVoidedAt && (
                                <p className="text-text-secondary">
                                    {t('finance.payments.voided_at_label', 'تاريخ الإلغاء')}:{' '}
                                    <span className="font-mono tabular-nums">{formattedVoidedAt}</span>
                                </p>
                            )}
                            {payment.void_reason && (
                                <p className="text-text-primary" dir="auto">
                                    {t('finance.payments.void_reason_label', 'سبب الإلغاء (اختياري)')}: {payment.void_reason}
                                </p>
                            )}
                        </div>
                    )}

                    <dl className="divide-y divide-border rounded-card border border-border bg-surface-subtle/40">
                        <div className="p-3.5 space-y-1.5">
                            <dt id={`payment-patient-${payment.id}`} className="flex items-center gap-1.5 text-xs font-semibold text-text-secondary">
                                <User className="w-3.5 h-3.5 text-text-muted" aria-hidden="true" />
                                <span>{t('finance.payments.patient', 'المريض')}</span>
                            </dt>
                            <dd className="flex items-center justify-between gap-3">
                                <div className="min-w-0 space-y-0.5">
                                    <p className="break-words text-sm font-bold text-text-primary" dir="auto">
                                        {payment.patient_name || payment.patient?.name || `${t('finance.payments.filter_patient_prefix', 'مريض')} #${payment.patient_id}`}
                                    </p>
                                    <p className="text-xs font-mono tabular-nums text-text-secondary">
                                        {t('patients.file_number', 'رقم الملف')}: <bdi>{(() => {
                                            const rawFile = Object.prototype.hasOwnProperty.call(payment, 'patient_clinic_file_number')
                                                ? payment.patient_clinic_file_number
                                                : payment.patient_file_number;
                                            return rawFile !== null && rawFile !== undefined && rawFile !== ''
                                                ? rawFile
                                                : t('patients.unassigned_file', 'غير مخصص');
                                        })()}</bdi>
                                    </p>
                                </div>
                                {payment.patient_id && (
                                    <Link
                                        to={`/patients/${payment.patient_id}`}
                                        className="rounded-control p-2 text-primary transition-colors hover:bg-primary/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                                        aria-label={t('patients.view_profile', 'عرض ملف المريض')}
                                    >
                                        <ExternalLink className="w-4 h-4" aria-hidden="true" />
                                    </Link>
                                )}
                            </dd>
                        </div>

                        <div className="p-3.5 space-y-1">
                            <dt id={`payment-method-${payment.id}`} className="flex items-center gap-1.5 text-xs font-semibold text-text-secondary">
                                <CreditCard className="w-3.5 h-3.5 text-text-muted" aria-hidden="true" />
                                <span>{t('finance.payments.payment_method', 'طريقة الدفع')}</span>
                            </dt>
                            <dd className="text-xs font-semibold text-text-primary">
                                {getPaymentMethodLabel(payment.payment_method, t)}
                            </dd>
                        </div>

                        <div className="p-3.5 space-y-1">
                            <dt id={`payment-date-${payment.id}`} className="flex items-center gap-1.5 text-xs font-semibold text-text-secondary">
                                <Calendar className="w-3.5 h-3.5 text-text-muted" aria-hidden="true" />
                                <span>{t('finance.payments.date_time', 'تاريخ ووقت التحصيل')}</span>
                            </dt>
                            <dd className="text-xs font-mono tabular-nums text-text-primary" dir="auto">
                                {formattedDate}
                            </dd>
                        </div>

                        {payment.doctor_name && (
                            <div className="p-3.5 space-y-1">
                                <dt id={`payment-doctor-${payment.id}`} className="flex items-center gap-1.5 text-xs font-semibold text-text-secondary">
                                    <User className="w-3.5 h-3.5 text-text-muted" aria-hidden="true" />
                                    <span>{t('finance.payments.doctor', 'الطبيب المعالج')}</span>
                                </dt>
                                <dd className="text-xs font-bold text-text-primary" dir="auto">
                                    {isArabic ? `د. ${payment.doctor_name}` : `Dr. ${payment.doctor_name}`}
                                </dd>
                            </div>
                        )}

                        <div className="p-3.5 space-y-1">
                            <dt id={`payment-notes-${payment.id}`} className="flex items-center gap-1.5 text-xs font-semibold text-text-secondary">
                                <FileText className="w-3.5 h-3.5 text-text-muted" aria-hidden="true" />
                                <span>{t('finance.payments.notes', 'ملاحظات وسند التحصيل')}</span>
                            </dt>
                            <dd className="whitespace-pre-wrap text-xs text-text-primary" dir="auto">
                                {payment.notes || t('finance.payments.no_notes', 'لا توجد ملاحظات إضافية')}
                            </dd>
                        </div>
                    </dl>

                    {!payment.is_voided && canVoid && (
                        <div className="border-t border-border pt-4">
                            {showConfirmDelete ? (
                                <div className="space-y-3 rounded-card border border-rose-200 bg-rose-50 p-4 dark:border-rose-900/50 dark:bg-rose-950/20" role="alert">
                                    <div className="flex items-center gap-2 text-xs font-bold text-rose-600 dark:text-rose-400">
                                        <AlertTriangle className="w-4 h-4 flex-shrink-0" aria-hidden="true" />
                                        <span>
                                            {isLegacyDeleteOnly
                                                ? t('finance.payments.confirm_delete_title', 'تأكيد حذف سند التحصيل؟')
                                                : t('finance.payments.confirm_void_title', 'تأكيد إلغاء سند التحصيل؟')}
                                        </span>
                                    </div>
                                    <p className="text-[11px] text-text-secondary">
                                        {isLegacyDeleteOnly
                                            ? t('finance.payments.confirm_delete_desc', 'سيتم إرجاع المبلغ لذمة المريض التراكمية فوراً.')
                                            : t('finance.payments.confirm_void_desc', 'سيتم إلغاء السند مع الاحتفاظ برقمه للسجل التدقيقي وإرجاع المبلغ لذمة المريض والأقساط المرتبطة فوراً.')}
                                    </p>
                                    {!isLegacyDeleteOnly && (
                                        <input
                                            type="text"
                                            value={voidReason}
                                            onChange={(e) => setVoidReason(e.target.value)}
                                            aria-label={t('finance.payments.void_reason_label', 'سبب الإلغاء (اختياري)')}
                                            placeholder={t('finance.payments.void_reason_placeholder', 'أدخل سبب الإلغاء...')}
                                            disabled={isSubmitting}
                                            className="w-full rounded-control border border-border bg-card px-3 py-2 text-xs text-text-primary placeholder:text-text-muted focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/20"
                                        />
                                    )}
                                    <div className="flex items-center gap-2 pt-1">
                                        <button
                                            type="button"
                                            onClick={handleConfirmAction}
                                            disabled={isSubmitting}
                                            className="flex-1 rounded-control bg-rose-600 px-3 py-2 text-xs font-bold text-white transition-colors hover:bg-rose-700 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-600"
                                        >
                                            {isLegacyDeleteOnly
                                                ? (isSubmitting ? t('common.deleting', 'جاري الحذف...') : t('common.delete', 'حذف'))
                                                : (isSubmitting ? t('finance.payments.voiding', 'جاري الإلغاء...') : t('finance.payments.confirm_void_btn', 'تأكيد الإلغاء'))}
                                        </button>
                                        <button
                                            type="button"
                                            onClick={() => {
                                                setShowConfirmDelete(false);
                                                setVoidReason('');
                                            }}
                                            disabled={isSubmitting}
                                            className="rounded-control bg-muted px-3 py-2 text-xs font-bold text-text-primary transition-colors hover:bg-muted/80 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                                        >
                                            {t('common.cancel', 'إلغاء')}
                                        </button>
                                    </div>
                                </div>
                            ) : (
                                <button
                                    type="button"
                                    onClick={() => setShowConfirmDelete(true)}
                                    className="flex w-full items-center justify-center gap-2 rounded-control bg-rose-500/10 px-4 py-2.5 text-xs font-bold text-rose-600 transition-colors hover:bg-rose-500/20 dark:text-rose-400 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-rose-600"
                                >
                                    {isLegacyDeleteOnly ? (
                                        <>
                                            <Trash2 className="w-4 h-4" aria-hidden="true" />
                                            <span>{t('finance.payments.delete_payment', 'حذف سند التحصيل')}</span>
                                        </>
                                    ) : (
                                        <>
                                            <Ban className="w-4 h-4" aria-hidden="true" />
                                            <span>{t('finance.payments.void_payment', 'إلغاء سند التحصيل')}</span>
                                        </>
                                    )}
                                </button>
                            )}
                        </div>
                    )}
                </div>
            )}
        </DentixDrawer>
    );
}
