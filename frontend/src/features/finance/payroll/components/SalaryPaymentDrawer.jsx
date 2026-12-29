import { useState, useEffect } from 'react';
import { useTranslation } from 'react-i18next';
import {
    CheckCircle2,
    Loader2,
    Calendar,
    FileText,
} from 'lucide-react';
import DentixDrawer from '@/shared/ui/DentixDrawer';
import FencedOperationNotice from '@/shared/ui/FencedOperationNotice';
import { useFencedOperations } from '@/pwa/useFencedOperations';
import Money from '../../components/Money';
import { getPayrollRoleLabel } from '../../utils/financeLabels';
import { formatApiError } from '@/utils/formatApiError';

/**
 * Slide-over drawer for recording full or partial salary payments (§16 MASTER_SPEC, `FIN-PRL-004`).
 */
export default function SalaryPaymentDrawer({
    employee,
    month,
    isOpen,
    onClose,
    onSave,
    isSaving = false,
}) {
    const { t } = useTranslation();

    const [amount, setAmount] = useState('');
    const [allowances, setAllowances] = useState('');
    const [bonuses, setBonuses] = useState('');
    const [overtime, setOvertime] = useState('');
    const [deductions, setDeductions] = useState('');
    const [isPartial, setIsPartial] = useState(false);
    const [daysWorked, setDaysWorked] = useState('');
    const [notes, setNotes] = useState('');
    const [formError, setFormError] = useState('');
    const [fencedConfirmed, setFencedConfirmed] = useState(false);

    const fencedOps = useFencedOperations({
        operation: 'salary.create',
        targetId: employee ? `${employee.id}:${month}` : '__none__',
    });

    const payable = Number(employee?.payable_amount !== undefined ? employee.payable_amount : (employee?.prorated_salary || 0));
    const alreadyPaid = Number(employee?.paid_amount !== undefined ? employee.paid_amount : (employee?.payment?.amount || 0));
    const remaining = Number(employee?.remaining_amount !== undefined ? employee.remaining_amount : Math.max(0, payable - alreadyPaid));

    const parsedBase = Number(amount) || 0;
    const parsedAllowances = Number(allowances) || 0;
    const parsedBonuses = Number(bonuses) || 0;
    const parsedOvertime = Number(overtime) || 0;
    const parsedDeductions = Number(deductions) || 0;
    const hasAdjustments = parsedAllowances > 0 || parsedBonuses > 0 || parsedOvertime > 0 || parsedDeductions > 0;
    const computedNetAmount = Number((parsedBase + parsedAllowances + parsedBonuses + parsedOvertime - parsedDeductions).toFixed(2));

    useEffect(() => {
        if (employee) {
            const initialAmount = remaining > 0 ? remaining : payable;
            setAmount(String(initialAmount));
            setAllowances('');
            setBonuses('');
            setOvertime('');
            setDeductions('');
            setIsPartial(false);
            setDaysWorked(String(employee.days_worked || employee.days_in_month || 30));
            setNotes('');
            setFormError('');
            setFencedConfirmed(false);
        }
    }, [employee, remaining, payable]);

    const handlePayRemaining = () => {
        setAmount(String(remaining));
        setIsPartial(false);
    };

    const handleSubmit = async (event) => {
        event.preventDefault();
        setFormError('');

        const numericAmount = parseFloat(amount);
        if (Number.isNaN(numericAmount) || numericAmount <= 0) {
            setFormError(t('finance.payroll.invalid_amount', 'يرجى إدخال مبلغ صحيح أكبر من صفر'));
            return;
        }
        const adjAllowances = allowances === '' ? 0 : parseFloat(allowances);
        const adjBonuses = bonuses === '' ? 0 : parseFloat(bonuses);
        const adjOvertime = overtime === '' ? 0 : parseFloat(overtime);
        const adjDeductions = deductions === '' ? 0 : parseFloat(deductions);
        if (
            [adjAllowances, adjBonuses, adjOvertime, adjDeductions].some(
                (val) => Number.isNaN(val) || val < 0,
            )
        ) {
            setFormError(t('finance.payroll.invalid_adjustments', 'يجب أن تكون البدلات والمكافآت والخصومات بقيم غير سالبة'));
            return;
        }
        const netTotal = Number((numericAmount + adjAllowances + adjBonuses + adjOvertime - adjDeductions).toFixed(2));
        if (netTotal < 0) {
            setFormError(t('finance.payroll.negative_net_amount', 'صافي الصرف لا يمكن أن يكون سالباً'));
            return;
        }

        if (fencedOps.length > 0 && !fencedConfirmed) {
            return;
        }
        const days = parseInt(daysWorked, 10);

        try {
            const payload = {
                userId: employee.id,
                amount: numericAmount,
                isPartial,
                daysWorked: !Number.isNaN(days) ? days : undefined,
                notes: notes.trim() || undefined,
            };
            if (adjAllowances > 0 || adjBonuses > 0 || adjOvertime > 0 || adjDeductions > 0) {
                payload.allowances = adjAllowances;
                payload.bonuses = adjBonuses;
                payload.overtime = adjOvertime;
                payload.deductions = adjDeductions;
            }
            if (fencedOps.length > 0 && fencedConfirmed) {
                payload.confirmNewAfterFenced = true;
            }
            await onSave(payload);
            setFencedConfirmed(false);
            onClose();
        } catch (err) {
            setFormError(
                formatApiError(err, err.message || t('common.error_occurred', 'حدث خطأ أثناء تسجيل الدفع'))
            );
        }
    };

    return (
        <DentixDrawer
            open={Boolean(isOpen && employee)}
            onOpenChange={(open) => {
                if (!open) onClose?.();
            }}
            title={t('finance.payroll.record_payment_title', 'صرف راتب الموظف')}
            size="md"
            closeLabel={t('common.close', 'إغلاق')}
            closeOnOutside={!isSaving}
        >
            {employee && (
                <div className="space-y-4">
                    <div className="border-b border-border pb-3">
                        <p className="min-w-0 break-words text-sm font-semibold text-text-primary" dir="auto">
                            {employee.username}
                            {employee.role ? (
                                <span className="ms-1.5 text-xs font-normal text-text-secondary">
                                    · {getPayrollRoleLabel(employee.role, t)}
                                </span>
                            ) : null}
                            {' '}· <bdi className="font-mono tabular-nums text-xs text-text-secondary">{month}</bdi>
                        </p>
                    </div>

                    <form id="salary-payment-form" onSubmit={handleSubmit} className="space-y-4">
                        {formError && (
                            <div className="rounded-control border border-destructive/20 bg-destructive/10 p-3 text-xs font-semibold text-destructive" role="alert">
                                {formError}
                            </div>
                        )}

                        <FencedOperationNotice
                            fencedOperations={fencedOps}
                            confirmed={fencedConfirmed}
                            onConfirmChange={setFencedConfirmed}
                            disabled={isSaving}
                        />

                        <div className="space-y-2.5 rounded-card border border-border bg-surface-subtle/40 p-4">
                            {employee.base_salary != null && (employee.is_new_this_month || Number(employee.base_salary) !== payable) && (
                                <div className="flex items-center justify-between gap-3 text-xs">
                                    <span className="text-text-secondary">{t('finance.payroll.base_salary', 'الراتب الأساسي')}:</span>
                                    <Money amount={employee.base_salary} size="sm" />
                                </div>
                            )}
                            <div className="flex items-center justify-between gap-3 text-xs">
                                <span className="text-text-secondary">{t('finance.payroll.payable', 'الراتب المستحق')}:</span>
                                <Money amount={payable} size="sm" />
                            </div>
                            {employee.is_new_this_month && employee.days_worked && employee.days_in_month && (
                                <p
                                    data-testid="salary-drawer-proration-breakdown"
                                    className="rounded-control bg-primary/5 px-2.5 py-1.5 text-[11px] font-medium text-primary"
                                >
                                    {t('finance.payroll.prorated_explanation', 'محتسب بالتناسب منذ تاريخ التعيين')}{' '}
                                    (<bdi dir="ltr" className="tabular-nums">{employee.hire_date || month}</bdi>):{' '}
                                    <bdi dir="ltr" className="font-mono tabular-nums">
                                        {Number(employee.base_salary || 0).toLocaleString('en-US')} × {employee.days_worked} / {employee.days_in_month}
                                    </bdi>
                                </p>
                            )}
                            {alreadyPaid > 0 && (
                                <div className="flex items-center justify-between gap-3 text-xs">
                                    <span className="text-text-secondary">{t('finance.payroll.already_paid', 'المسدد سابقاً')}:</span>
                                    <Money amount={alreadyPaid} size="sm" />
                                </div>
                            )}
                            <div className="flex items-center justify-between gap-3 border-t border-border/50 pt-2 text-xs font-bold">
                                <span className="text-text-primary">{t('finance.payroll.remaining', 'المتبقي للصرف')}:</span>
                                <Money amount={remaining} size="md" tone={remaining > 0 ? 'warning' : 'neutral'} />
                            </div>
                        </div>

                        <div className="space-y-1.5">
                            <div className="flex items-center justify-between gap-3">
                                <label htmlFor="salary-payment-amount" className="text-xs font-bold text-text-primary">
                                    {t('finance.payroll.payment_amount', 'مبلغ الصرف')} *
                                </label>
                                {remaining > 0 && remaining !== Number(amount) && (
                                    <button
                                        type="button"
                                        onClick={handlePayRemaining}
                                        className="text-[11px] font-bold text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                                    >
                                        {t('finance.payroll.pay_remaining_quick', 'صرف كامل المتبقي')}
                                    </button>
                                )}
                            </div>
                            <input
                                id="salary-payment-amount"
                                type="number"
                                required
                                min="1"
                                step="0.5"
                                inputMode="decimal"
                                dir="ltr"
                                value={amount}
                                onChange={(e) => setAmount(e.target.value)}
                                placeholder="0.00"
                                className="w-full rounded-control border border-border bg-background px-3 py-2 text-sm font-mono tabular-nums text-text-primary transition-colors focus:outline-none focus:ring-2 focus:ring-primary/20"
                            />
                        </div>

                        <div className="space-y-2 rounded-card border border-border bg-surface-subtle/30 p-3">
                            <p className="text-xs font-bold text-text-primary">
                                {t('finance.payroll.adjustments_section', 'البدلات والمكافآت والخصومات (اختياري)')}
                            </p>
                            <div className="grid grid-cols-2 gap-2.5">
                                <div className="space-y-1">
                                    <label htmlFor="salary-allowances" className="block text-xs text-text-secondary">
                                        {t('finance.payroll.allowances', 'بدلات')}
                                    </label>
                                    <input
                                        id="salary-allowances"
                                        type="number"
                                        min="0"
                                        step="0.5"
                                        inputMode="decimal"
                                        dir="ltr"
                                        value={allowances}
                                        onChange={(e) => setAllowances(e.target.value)}
                                        placeholder="0"
                                        className="w-full rounded-control border border-border bg-background px-2.5 py-1.5 text-xs font-mono tabular-nums text-text-primary focus:outline-none focus:ring-2 focus:ring-primary/20"
                                    />
                                </div>
                                <div className="space-y-1">
                                    <label htmlFor="salary-bonuses" className="block text-xs text-text-secondary">
                                        {t('finance.payroll.bonuses', 'مكافآت')}
                                    </label>
                                    <input
                                        id="salary-bonuses"
                                        type="number"
                                        min="0"
                                        step="0.5"
                                        inputMode="decimal"
                                        dir="ltr"
                                        value={bonuses}
                                        onChange={(e) => setBonuses(e.target.value)}
                                        placeholder="0"
                                        className="w-full rounded-control border border-border bg-background px-2.5 py-1.5 text-xs font-mono tabular-nums text-text-primary focus:outline-none focus:ring-2 focus:ring-primary/20"
                                    />
                                </div>
                                <div className="space-y-1">
                                    <label htmlFor="salary-overtime" className="block text-xs text-text-secondary">
                                        {t('finance.payroll.overtime', 'إضافي')}
                                    </label>
                                    <input
                                        id="salary-overtime"
                                        type="number"
                                        min="0"
                                        step="0.5"
                                        inputMode="decimal"
                                        dir="ltr"
                                        value={overtime}
                                        onChange={(e) => setOvertime(e.target.value)}
                                        placeholder="0"
                                        className="w-full rounded-control border border-border bg-background px-2.5 py-1.5 text-xs font-mono tabular-nums text-text-primary focus:outline-none focus:ring-2 focus:ring-primary/20"
                                    />
                                </div>
                                <div className="space-y-1">
                                    <label htmlFor="salary-deductions" className="block text-xs text-text-secondary">
                                        {t('finance.payroll.deductions', 'خصومات')}
                                    </label>
                                    <input
                                        id="salary-deductions"
                                        type="number"
                                        min="0"
                                        step="0.5"
                                        inputMode="decimal"
                                        dir="ltr"
                                        value={deductions}
                                        onChange={(e) => setDeductions(e.target.value)}
                                        placeholder="0"
                                        className="w-full rounded-control border border-border bg-background px-2.5 py-1.5 text-xs font-mono tabular-nums text-text-primary focus:outline-none focus:ring-2 focus:ring-primary/20"
                                    />
                                </div>
                            </div>
                            {hasAdjustments && (
                                <div
                                    data-testid="salary-drawer-net-preview"
                                    className="flex items-center justify-between border-t border-border/60 pt-2 text-xs font-bold"
                                >
                                    <span className="text-text-primary">{t('finance.payroll.net_amount', 'صافي الصرف')}:</span>
                                    <Money
                                        amount={computedNetAmount}
                                        size="sm"
                                        tone={computedNetAmount < 0 ? 'negative' : 'positive'}
                                    />
                                </div>
                            )}
                        </div>

                        <label className="flex cursor-pointer select-none items-center gap-2.5">
                            <input
                                type="checkbox"
                                checked={isPartial}
                                onChange={(e) => setIsPartial(e.target.checked)}
                                className="h-4 w-4 rounded border-border text-primary focus:ring-primary/20"
                            />
                            <span className="text-xs">
                                <span className="block font-bold text-text-primary">
                                    {t('finance.payroll.is_partial_label', 'دفعة جزئية (سلفة / جزء من الراتب)')}
                                </span>
                                <span className="text-[11px] text-text-secondary">
                                    {t('finance.payroll.is_partial_hint', 'حدد هذا الخيار إذا كان المبلغ لا يغلق مستحقات الشهر بالكامل')}
                                </span>
                            </span>
                        </label>

                        <div className="space-y-1.5">
                            <label htmlFor="salary-days-worked" className="flex items-center gap-1.5 text-xs font-bold text-text-primary">
                                <Calendar className="h-3.5 w-3.5 text-text-secondary" aria-hidden="true" />
                                <span>{t('finance.payroll.days_worked', 'عدد الأيام المحتسبة')}</span>
                            </label>
                            <input
                                id="salary-days-worked"
                                type="number"
                                min="1"
                                max="31"
                                inputMode="numeric"
                                dir="ltr"
                                value={daysWorked}
                                onChange={(e) => setDaysWorked(e.target.value)}
                                className="w-full rounded-control border border-border bg-background px-3 py-2 text-xs font-mono tabular-nums text-text-primary transition-colors focus:outline-none focus:ring-2 focus:ring-primary/20"
                            />
                            <p className="text-[11px] text-text-secondary">
                                {t(
                                    'finance.payroll.days_worked_hint',
                                    'الراتب المستحق يُحسب تلقائياً حسب تاريخ التعيين؛ هذا الحقل لتوثيق أيام العمل في إيصال الصرف.'
                                )}
                            </p>
                        </div>

                        <div className="space-y-1.5">
                            <label htmlFor="salary-payment-notes" className="flex items-center gap-1.5 text-xs font-bold text-text-primary">
                                <FileText className="h-3.5 w-3.5 text-text-secondary" aria-hidden="true" />
                                <span>{t('common.notes', 'ملاحظات الصرف')}</span>
                            </label>
                            <textarea
                                id="salary-payment-notes"
                                rows={2}
                                value={notes}
                                onChange={(e) => setNotes(e.target.value)}
                                placeholder={t('finance.payroll.notes_placeholder', 'سلفة، مكافأة، خصم غياب...')}
                                className="w-full resize-none rounded-control border border-border bg-background px-3 py-2 text-xs text-text-primary transition-colors focus:outline-none focus:ring-2 focus:ring-primary/20"
                            />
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
                            form="salary-payment-form"
                            disabled={isSaving || (fencedOps.length > 0 && !fencedConfirmed)}
                            className="flex flex-1 items-center justify-center gap-2 rounded-control bg-primary px-4 py-2.5 text-xs font-bold text-white transition-colors hover:bg-primary/90 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2"
                        >
                            {isSaving ? (
                                <>
                                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                                    <span>{t('common.saving', 'جاري التسجيل...')}</span>
                                </>
                            ) : (
                                <>
                                    <CheckCircle2 className="h-4 w-4" aria-hidden="true" />
                                    <span>{t('finance.payroll.confirm_payment', 'تأكيد تسجيل الصرف')}</span>
                                </>
                            )}
                        </button>
                    </div>
                </div>
            )}
        </DentixDrawer>
    );
}
