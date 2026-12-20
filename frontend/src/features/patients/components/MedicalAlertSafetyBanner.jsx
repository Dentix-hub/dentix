import { memo } from 'react';
import PropTypes from 'prop-types';
import { useTranslation } from 'react-i18next';
import { AlertTriangle } from 'lucide-react';

/**
 * Inline warning banner for non-blocking Phase 1B medical alerts (severity === 'BANNER').
 * Always shows the limitation disclaimer stating absence of an alert is not clinical clearance.
 */
const MedicalAlertSafetyBanner = memo(function MedicalAlertSafetyBanner({ alerts = [], className = '' }) {
    const { t } = useTranslation();
    const bannerAlerts = Array.isArray(alerts)
        ? alerts.filter((a) => a && a.severity === 'BANNER')
        : [];

    if (bannerAlerts.length === 0) {
        return null;
    }

    return (
        <div
            role="alert"
            data-testid="medical-alert-safety-banner"
            className={`space-y-2 rounded-card border border-amber-300 bg-amber-50 p-3 text-amber-950 dark:border-amber-800/70 dark:bg-amber-950/40 dark:text-amber-100 ${className}`}
        >
            {bannerAlerts.map((alert, index) => (
                <div
                    key={`${alert.alert_key}-${alert.procedure_ref}-${index}`}
                    className="flex items-start gap-2.5"
                >
                    <AlertTriangle
                        size={16}
                        className="mt-0.5 shrink-0 text-amber-700 dark:text-amber-300"
                        aria-hidden="true"
                    />
                    <div className="min-w-0 space-y-0.5">
                        <p className="text-xs font-bold">
                            {t(alert.title_key, alert.alert_key)}
                        </p>
                        <p className="text-xs text-amber-900 dark:text-amber-200">
                            {t(alert.message_key, alert.alert_key)}
                        </p>
                    </div>
                </div>
            ))}
            <p
                data-testid="medical-alert-banner-disclaimer"
                className="border-t border-amber-200 pt-2 text-xs text-amber-800 dark:border-amber-900/60 dark:text-amber-200"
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
