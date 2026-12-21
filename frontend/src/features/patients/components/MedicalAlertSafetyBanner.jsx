import { memo } from 'react';
import PropTypes from 'prop-types';
import { useTranslation } from 'react-i18next';
import { AlertTriangle } from 'lucide-react';

/**
 * Inline warning banner for Phase 1B medical alerts (both BANNER and CONFIRM severities).
 * CONFIRM alerts display a pre-save confirmation badge; MedicalAlertConfirmModal enforces confirmation on save.
 * Always shows the limitation disclaimer stating absence of an alert is not clinical clearance.
 */
const MedicalAlertSafetyBanner = memo(function MedicalAlertSafetyBanner({ alerts = [], className = '' }) {
    const { t } = useTranslation();
    const visibleAlerts = Array.isArray(alerts)
        ? alerts.filter((a) => a && (a.severity === 'BANNER' || a.severity === 'CONFIRM'))
        : [];

    if (visibleAlerts.length === 0) {
        return null;
    }

    const hasConfirmAlert = visibleAlerts.some((a) => a.severity === 'CONFIRM');

    return (
        <div
            role="alert"
            data-testid="medical-alert-safety-banner"
            className={`space-y-2 rounded-card border p-3 ${
                hasConfirmAlert
                    ? 'border-rose-300 bg-rose-50 text-rose-950 dark:border-rose-800/70 dark:bg-rose-950/40 dark:text-rose-100'
                    : 'border-amber-300 bg-amber-50 text-amber-950 dark:border-amber-800/70 dark:bg-amber-950/40 dark:text-amber-100'
            } ${className}`}
        >
            {visibleAlerts.map((alert, index) => {
                const isConfirm = alert.severity === 'CONFIRM';
                return (
                    <div
                        key={`${alert.alert_key}-${alert.procedure_ref}-${index}`}
                        className="flex items-start gap-2.5"
                    >
                        <AlertTriangle
                            size={16}
                            className={`mt-0.5 shrink-0 ${
                                isConfirm
                                    ? 'text-rose-700 dark:text-rose-300'
                                    : 'text-amber-700 dark:text-amber-300'
                            }`}
                            aria-hidden="true"
                        />
                        <div className="min-w-0 space-y-0.5">
                            <div className="flex flex-wrap items-center gap-2">
                                <p className="text-xs font-bold">
                                    {t(alert.title_key, alert.alert_key)}
                                </p>
                                {isConfirm && (
                                    <span className="inline-flex items-center rounded-control border border-rose-300 bg-rose-100 px-1.5 py-0.5 text-[11px] font-semibold text-rose-800 dark:border-rose-700 dark:bg-rose-900/60 dark:text-rose-200">
                                        {t('medical_alerts.confirm_required_badge', 'يتطلب تأكيداً قبل الحفظ')}
                                    </span>
                                )}
                            </div>
                            <p
                                className={`text-xs ${
                                    isConfirm
                                        ? 'text-rose-900 dark:text-rose-200'
                                        : 'text-amber-900 dark:text-amber-200'
                                }`}
                            >
                                {t(alert.message_key, alert.alert_key)}
                            </p>
                        </div>
                    </div>
                );
            })}
            <p
                data-testid="medical-alert-banner-disclaimer"
                className={`border-t pt-2 text-xs ${
                    hasConfirmAlert
                        ? 'border-rose-200 text-rose-800 dark:border-rose-900/60 dark:text-rose-200'
                        : 'border-amber-200 text-amber-800 dark:border-amber-900/60 dark:text-amber-200'
                }`}
            >
                {t(
                    'medical_alerts.disclaimer',
                    'تعتمد التنبيهات على التاريخ المرضي المُدخل في ملف المريض فقط؛ عدم ظهور تنبيه لا يعني خلو المريض من موانع العلاج.'
                )}
            </p>
        </div>
    );
});

MedicalAlertSafetyBanner.propTypes = {
    alerts: PropTypes.arrayOf(PropTypes.object),
    className: PropTypes.string,
};

export default MedicalAlertSafetyBanner;
