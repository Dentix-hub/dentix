import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import { useQuery } from '@tanstack/react-query';
import {
    User,
    DollarSign,
    FileText,
    AlertCircle,
    Check,
} from 'lucide-react';
import { getPatients } from '@/api/patients';
import DentixDialog from '@/shared/ui/DentixDialog';
import { formatApiError } from '@/utils/formatApiError';

/**
 * Record Payment Modal.
 * Allows receptionists/admins with FINANCIAL_WRITE to record patient cash collections.
 */
export default function RecordPaymentModal({
    isOpen,
    initialPatientId = '',
    onClose,
    onSubmit,
    isSubmitting = false,
}) {
    const { t } = useTranslation();

    const [patientId, setPatientId] = useState('');
    const [amount, setAmount] = useState('');
    const [notes, setNotes] = useState('');
    const [error, setError] = useState(null);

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

    useEffect(() => {
        if (isOpen) {
            setPatientId(initialPatientId ? String(initialPatientId) : '');
            setAmount('');
            setNotes('');
            setError(null);
        }
    }, [initialPatientId, isOpen]);

    const handleSubmit = async (event) => {
        event.preventDefault();
        setError(null);

        const numAmount = parseFloat(amount);
        if (!patientId) {
            setError(t('finance.payments.error_select_patient', 'يرجى اختيار المريض'));
            return;
        }
        if (Number.isNaN(numAmount) || numAmount <= 0) {
            setError(t('finance.payments.error_invalid_amount', 'يرجى إدخال مبلغ صحيح أكبر من الصفر'));
            return;
        }

        try {
            await onSubmit({
                patient_id: parseInt(patientId, 10),
                amount: numAmount,
                notes: notes.trim() || undefined,
            });
            onClose();
        } catch (err) {
            setError(formatApiError(err, err.message || t('common.error_occurred', 'حدث خطأ أثناء حفظ الدفعة')));
        }
    };

    return (
        <DentixDialog
            open={Boolean(isOpen)}
            onOpenChange={(open) => {
                if (!open) onClose?.();
            }}
            title={t('finance.payments.record_title', 'تسجيل دفعة مريض')}
            size="lg"
            closeLabel={t('common.close', 'إغلاق')}
            closeOnOutside={!isSubmitting}
        >
            <div className="space-y-4">
                {error && (
                    <div
                        className="flex items-center gap-2 rounded-control border border-rose-200 bg-rose-50 p-3 text-xs font-semibold text-rose-600 dark:border-rose-900/50 dark:bg-rose-950/20 dark:text-rose-400"
                        role="alert"
                    >
                        <AlertCircle className="h-4 w-4 shrink-0" aria-hidden="true" />
                        <span>{error}</span>
                    </div>
                )}

                <form onSubmit={handleSubmit} className="space-y-4">
                    <div className="space-y-1.5">
                        <label htmlFor="finance-payment-patient" className="flex items-center gap-1 text-xs font-semibold text-text-secondary">
                            <User className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                            <span>{t('finance.payments.select_patient', 'المريض')} *</span>
                        </label>
                        <select
                            id="finance-payment-patient"
                            value={patientId}
                            onChange={(e) => setPatientId(e.target.value)}
                            disabled={isLoadingPatients || isSubmitting}
                            className="w-full rounded-control border border-border bg-input px-3.5 py-2.5 text-xs text-text-primary transition-colors focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/20 sm:text-sm"
                            required
                        >
                            <option value="">
                                {isLoadingPatients
                                    ? t('common.loading', 'جاري تحميل قائمة المرضى...')
                                    : t('finance.payments.choose_patient', 'اختر المريض من القائمة...')}
                            </option>
                            {patients.map((patient) => (
                                <option key={patient.id} value={patient.id}>
                                    {patient.name} {patient.file_number ? `(#${patient.file_number})` : `(#${patient.id})`}
                                </option>
                            ))}
                        </select>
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
                            onChange={(e) => setAmount(e.target.value)}
                            placeholder="0.00"
                            disabled={isSubmitting}
                            className="w-full rounded-control border border-border bg-input px-3.5 py-2.5 font-mono tabular-nums text-xs text-text-primary transition-colors focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/20 sm:text-sm"
                            required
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
                            onChange={(e) => setNotes(e.target.value)}
                            placeholder={t('finance.payments.notes_placeholder', 'مثال: دفعة تحت حساب تقويم الأسنان / جلسة حشو...')}
                            disabled={isSubmitting}
                            className="w-full resize-none rounded-control border border-border bg-input px-3.5 py-2 text-xs text-text-primary transition-colors focus:border-primary focus:outline-none focus:ring-2 focus:ring-primary/20 sm:text-sm"
                        />
                    </div>

                    <div className="flex items-center justify-end gap-2.5 border-t border-border pt-3">
                        <button
                            type="button"
                            onClick={onClose}
                            disabled={isSubmitting}
                            className="rounded-control bg-surface-subtle px-4 py-2 text-xs font-bold text-text-secondary transition-colors hover:text-text-primary disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                        >
                            {t('common.cancel', 'إلغاء')}
                        </button>
                        <button
                            type="submit"
                            disabled={isSubmitting}
                            className="inline-flex items-center gap-1.5 rounded-control bg-primary px-5 py-2 text-xs font-bold text-white transition-colors hover:bg-primary/90 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2"
                        >
                            <Check className="h-4 w-4" aria-hidden="true" />
                            <span>{isSubmitting ? t('common.saving', 'جاري الحفظ...') : t('finance.payments.save_payment', 'تسجيل السند')}</span>
                        </button>
                    </div>
                </form>
            </div>
        </DentixDialog>
    );
}
