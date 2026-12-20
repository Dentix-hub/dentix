import PropTypes from 'prop-types';
import { useTranslation } from 'react-i18next';
import { ShieldAlert } from 'lucide-react';
import Modal from '@/shared/ui/Modal';
import Button from '@/shared/ui/Button';

/**
 * Confirmation modal for Phase 1B CONFIRM-severity medical alerts.
 * Requires explicit clinician acknowledgement before continuing.
 * Stores structured IDs/keys only when confirmed.
 */
export default function MedicalAlertConfirmModal({
    isOpen,
    alerts = [],
    isSubmitting = false,
    onCancel,
    onConfirm,
}) {
    const { t } = useTranslation();
    const confirmAlerts = Array.isArray(alerts)
        ? alerts.filter((a) => a && a.severity === 'CONFIRM')
        : [];

    if (!isOpen || confirmAlerts.length === 0) {
        return null;
    }

    return (
        <Modal
            isOpen={isOpen}
            onClose={onCancel}
            title={t('medical_alerts.modal_title', 'تأكيد تنبيه طبي قبل المتابعة')}
            size="md"
        >
            <div className="space-y-4" data-testid="medical-alert-confirm-modal">
                <div className="space-y-3">
                    {confirmAlerts.map((alert, index) => (
                        <div
                            key={`${alert.alert_key}-${alert.procedure_ref}-${index}`}
                            data-testid={`medical-alert-confirm-item-${alert.alert_key}`}
                            className="flex items-start gap-3 rounded-card border border-rose-200 bg-rose-50 p-3 text-rose-950 dark:border-rose-800/70 dark:bg-rose-950/40 dark:text-rose-100"
                        >
                            <ShieldAlert
                                size={18}
                                className="mt-0.5 shrink-0 text-rose-700 dark:text-rose-300"
                                aria-hidden="true"
                            />
                            <div className="min-w-0 space-y-1">
                                <p className="text-sm font-bold">
                                    {t(alert.title_key, alert.alert_key)}
                                </p>
                                <p className="text-xs leading-relaxed text-rose-900 dark:text-rose-200">
                                    {t(alert.message_key, alert.alert_key)}
                                </p>
                                {Array.isArray(alert.matched_drug_classes) && alert.matched_drug_classes.length > 0 && (
                                    <div className="flex flex-wrap gap-1.5 pt-1">
                                        {alert.matched_drug_classes.map((cls) => (
                                            <span
                                                key={cls}
                                                className="inline-flex rounded-md border border-rose-300 bg-white px-2 py-0.5 text-xs font-semibold text-rose-800 dark:border-rose-800 dark:bg-rose-950 dark:text-rose-200"
                                            >
                                                {t(`medical_alerts.drug_classes.${cls}`, cls)}
                                            </span>
                                        ))}
                                    </div>
                                )}
                            </div>
                        </div>
                    ))}
                </div>

                <p
                    data-testid="medical-alert-modal-disclaimer"
                    className="rounded-control border border-border bg-surface-subtle p-3 text-xs leading-relaxed text-text-secondary"
                >
                    {t(
                        'medical_alerts.disclaimer',
                        'تعتمد التنبيهات على التاريخ المرضي المُدخل في ملف المريض فقط؛ عدم ظهور تنبيه لا يعني خلو المريض من موانع العلاج.'
                    )}
                </p>

                <div className="flex flex-wrap items-center justify-end gap-3 border-t border-border pt-4">
                    <Button
                        type="button"
                        variant="secondary"
                        onClick={onCancel}
                        disabled={isSubmitting}
                    >
                        {t('medical_alerts.cancel', 'إلغاء ومراجعة الحالة')}
                    </Button>
                    <Button
                        type="button"
                        variant="danger"
                        onClick={() => onConfirm?.(confirmAlerts)}
                        disabled={isSubmitting}
                        data-testid="medical-alert-confirm-btn"
                    >
                        {isSubmitting
                            ? t('medical_alerts.confirming', 'جاري التسجيل...')
                            : t('medical_alerts.confirm_continue', 'تأكيد والمتابعة')}
                    </Button>
                </div>
            </div>
        </Modal>
    );
}

MedicalAlertConfirmModal.propTypes = {
    isOpen: PropTypes.bool.isRequired,
    alerts: PropTypes.arrayOf(PropTypes.object),
    isSubmitting: PropTypes.bool,
    onCancel: PropTypes.func.isRequired,
    onConfirm: PropTypes.func.isRequired,
};
