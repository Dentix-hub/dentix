import { useState, useEffect, useRef } from 'react';
import { useTranslation } from 'react-i18next';
import {
    Percent,
    DollarSign,
    CalendarDays,
    Loader2,
    Save,
    ShieldAlert,
} from 'lucide-react';
import DentixDrawer from '@/shared/ui/DentixDrawer';
import { useFinancePermissions } from '../../useFinancePermissions';
import { formatApiError } from '@/utils/formatApiError';

/**
 * Slide-over drawer for configuring a doctor's compensation rules.
 * Strictly gated by SYSTEM_CONFIG permission (§23 MASTER_SPEC).
 */
export default function DoctorSettingsDrawer({
    doctor,
    isOpen,
    onClose,
    onSave,
    isSaving = false,
}) {
    const { t } = useTranslation();
    const { canConfigFinance } = useFinancePermissions();

    const [commissionPercent, setCommissionPercent] = useState('');
    const [fixedSalary, setFixedSalary] = useState('');
    const [hireDate, setHireDate] = useState('');
    const [formError, setFormError] = useState('');
    const initialHireDateRef = useRef('');

    useEffect(() => {
        if (doctor) {
            const nextHireDate = doctor.hire_date ? String(doctor.hire_date).slice(0, 10) : '';
            setCommissionPercent(String(doctor.commission_percent || 0));
            setFixedSalary(String(doctor.fixed_salary || 0));
            setHireDate(nextHireDate);
            initialHireDateRef.current = nextHireDate;
            setFormError('');
        }
    }, [doctor]);

    const handleSubmit = async (event) => {
        event.preventDefault();
        setFormError('');

        const commission = parseFloat(commissionPercent);
        if (Number.isNaN(commission) || commission < 0 || commission > 100) {
            setFormError(t('finance.compensation.commission_invalid', 'نسبة العمولة يجب أن تكون بين 0% و 100%'));
            return;
        }

        const salary = parseFloat(fixedSalary);
        if (Number.isNaN(salary) || salary < 0) {
            setFormError(t('finance.compensation.salary_invalid', 'قيمة الراتب الثابت يجب أن تكون أكبر من أو تساوي صفر'));
            return;
        }

        const payload = {
            commission_percent: commission,
            fixed_salary: salary,
        };
        // Only send hire_date when the user set it or changed it from the
        // loaded value; otherwise keep the payload a minimal partial update.
        if (hireDate || hireDate !== initialHireDateRef.current) {
            payload.hire_date = hireDate || null;
        }

        try {
            await onSave(payload);
            onClose();
        } catch (err) {
            setFormError(formatApiError(err, err.message || t('common.error_occurred', 'حدث خطأ أثناء حفظ الإعدادات')));
        }
    };

    const open = Boolean(isOpen && doctor);

    if (!canConfigFinance) {
        return (
            <DentixDrawer
                open={open}
                onOpenChange={(nextOpen) => {
                    if (!nextOpen) onClose?.();
                }}
                title={t('common.access_denied', 'غير مصرح بالوصول')}
                size="sm"
                closeLabel={t('common.close', 'إغلاق')}
            >
                <div className="space-y-4 text-center">
                    <ShieldAlert className="mx-auto h-10 w-10 text-destructive" aria-hidden="true" />
                    <p className="text-xs text-text-secondary">
                        {t('finance.compensation.config_permission_required', 'تعديل قواعد أتعاب الأطباء يتطلب صلاحيات إدارة النظام.')}
                    </p>
                    <button
                        type="button"
                        onClick={onClose}
                        className="rounded-xl bg-muted px-4 py-2 text-xs font-bold focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                    >
                        {t('common.close', 'إغلاق')}
                    </button>
                </div>
            </DentixDrawer>
        );
    }

    return (
        <DentixDrawer
            open={open}
            onOpenChange={(nextOpen) => {
                if (!nextOpen) onClose?.();
            }}
            title={t('finance.compensation.settings_title', 'إعدادات أتعاب الطبيب')}
            size="md"
            closeLabel={t('common.close', 'إغلاق')}
            closeOnOutside={!isSaving}
        >
            {doctor && (
                <div className="space-y-4">
                    <div className="border-b border-border pb-3">
                        <p className="min-w-0 break-words text-sm font-semibold text-text-primary" dir="auto">
                            {doctor.doctor_name || doctor.username}
                        </p>
                    </div>

                    <form id="doctor-settings-form" onSubmit={handleSubmit} className="space-y-4">
                        {formError && (
                            <div className="rounded-control border border-destructive/20 bg-destructive/10 p-3 text-xs font-semibold text-destructive" role="alert">
                                {formError}
                            </div>
                        )}

                        <div className="space-y-1.5">
                            <label htmlFor="doctor-commission-percent" className="flex items-center gap-1.5 text-xs font-bold text-text-primary">
                                <Percent className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                                <span>{t('finance.compensation.commission_rate', 'نسبة العمولة من الصافي (%)')} *</span>
                            </label>
                            <input
                                id="doctor-commission-percent"
                                type="number"
                                required
                                min="0"
                                max="100"
                                step="0.1"
                                inputMode="decimal"
                                dir="ltr"
                                value={commissionPercent}
                                onChange={(e) => setCommissionPercent(e.target.value)}
                                placeholder="0.0"
                                className="w-full rounded-control border border-border bg-background px-3 py-2 text-xs font-mono tabular-nums text-text-primary transition-colors focus:outline-none focus:ring-2 focus:ring-primary/20 sm:text-sm"
                            />
                            <p className="text-[11px] text-text-secondary">
                                {t('finance.compensation.commission_desc', 'تحتسب من إجمالي المحصل منسوباً للطبيب بعد خصم تكاليف المعمل')}
                            </p>
                        </div>

                        <div className="space-y-1.5">
                            <label htmlFor="doctor-fixed-salary" className="flex items-center gap-1.5 text-xs font-bold text-text-primary">
                                <DollarSign className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                                <span>{t('finance.compensation.fixed_salary', 'الراتب الأساسي الثابت (جنيه)')} *</span>
                            </label>
                            <input
                                id="doctor-fixed-salary"
                                type="number"
                                required
                                min="0"
                                step="1"
                                inputMode="decimal"
                                dir="ltr"
                                value={fixedSalary}
                                onChange={(e) => setFixedSalary(e.target.value)}
                                placeholder="0.00"
                                className="w-full rounded-control border border-border bg-background px-3 py-2 text-xs font-mono tabular-nums text-text-primary transition-colors focus:outline-none focus:ring-2 focus:ring-primary/20 sm:text-sm"
                            />
                            <p className="text-[11px] text-text-secondary">
                                {t('finance.compensation.salary_desc', 'مبلغ ثابت يضاف لمستحقات الطبيب شهرياً')}
                            </p>
                        </div>

                        <div className="space-y-1.5">
                            <label htmlFor="doctor-hire-date" className="flex items-center gap-1.5 text-xs font-bold text-text-primary">
                                <CalendarDays className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                                <span>{t('finance.compensation.hire_date', 'تاريخ التعيين')}</span>
                            </label>
                            <input
                                id="doctor-hire-date"
                                type="date"
                                dir="ltr"
                                value={hireDate}
                                onChange={(e) => setHireDate(e.target.value)}
                                className="w-full rounded-control border border-border bg-background px-3 py-2 text-xs font-mono tabular-nums text-text-primary transition-colors focus:outline-none focus:ring-2 focus:ring-primary/20 sm:text-sm"
                            />
                            <div className="space-y-1 rounded-control border border-primary/15 bg-primary/5 px-3 py-2">
                                <p className="text-xs font-semibold text-text-primary">
                                    {t('finance.compensation.proration_hint', 'عند التعيين خلال الشهر يُحتسب الراتب الثابت بالتناسب:')}
                                </p>
                                <p className="font-mono text-xs tabular-nums text-primary-700 dark:text-primary-400" dir="ltr">
                                    {t('finance.compensation.proration_formula', 'Salary × Period Days ÷ Month Days')}
                                </p>
                                <p className="text-xs text-text-secondary">
                                    {t('finance.compensation.hire_date_hint', 'تُستبعد الأيام السابقة لتاريخ التعيين من استحقاق الراتب.')}
                                </p>
                            </div>
                        </div>
                    </form>

                    <div className="flex items-center gap-3 border-t border-border pt-4">
                        <button
                            type="button"
                            onClick={onClose}
                            disabled={isSaving}
                            className="flex-1 rounded-control border border-border bg-card px-4 py-2.5 text-xs font-bold text-text-secondary transition-colors hover:bg-muted/60 hover:text-text-primary disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                        >
                            {t('common.cancel', 'إلغاء')}
                        </button>
                        <button
                            type="submit"
                            form="doctor-settings-form"
                            disabled={isSaving}
                            className="flex flex-1 items-center justify-center gap-2 rounded-control bg-primary px-4 py-2.5 text-xs font-bold text-white transition-colors hover:bg-primary/90 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2"
                        >
                            {isSaving ? (
                                <>
                                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                                    <span>{t('common.saving', 'جاري الحفظ...')}</span>
                                </>
                            ) : (
                                <>
                                    <Save className="h-4 w-4" aria-hidden="true" />
                                    <span>{t('common.save', 'حفظ التعديلات')}</span>
                                </>
                            )}
                        </button>
                    </div>
                </div>
            )}
        </DentixDrawer>
    );
}
