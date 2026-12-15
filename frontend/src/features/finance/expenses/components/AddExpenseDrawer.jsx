import { useId, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
    Plus,
    Receipt,
    Calendar,
    Tag,
    FileText,
    DollarSign,
    Loader2,
} from 'lucide-react';
import DentixDrawer from '@/shared/ui/DentixDrawer';
import { useFinancePermissions } from '../../useFinancePermissions';
import { formatApiError } from '@/utils/formatApiError';

export default function AddExpenseDrawer({
    isOpen,
    onClose,
    onSubmit,
    isSubmitting = false,
}) {
    const { t } = useTranslation();

    const expenseCategories = [
        { value: 'Supplies', label: t('finance.expenses.categories.supplies', 'مستلزمات طبية') },
        { value: 'Utilities', label: t('finance.expenses.categories.utilities', 'فواتير وخدمات') },
        { value: 'Rent', label: t('finance.expenses.categories.rent', 'إيجار') },
        { value: 'Maintenance', label: t('finance.expenses.categories.maintenance', 'صيانة') },
        { value: 'Salaries', label: t('finance.expenses.categories.salaries', 'رواتب وأجور') },
        { value: 'Other', label: t('finance.expenses.categories.other', 'أخرى') },
    ];
    const { canWriteFinance } = useFinancePermissions();
    const itemNameId = useId();
    const costId = useId();
    const categoryId = useId();
    const dateId = useId();
    const notesId = useId();

    const [itemName, setItemName] = useState('');
    const [cost, setCost] = useState('');
    const [category, setCategory] = useState('Supplies');
    const [date, setDate] = useState(() => new Date().toISOString().split('T')[0]);
    const [notes, setNotes] = useState('');
    const [formError, setFormError] = useState('');

    const handleSubmit = async (event) => {
        event.preventDefault();
        setFormError('');

        if (!itemName.trim()) {
            setFormError(t('finance.expenses.item_name_required', 'يرجى إدخال اسم أو بيان المصروف'));
            return;
        }

        const numCost = parseFloat(cost);
        if (Number.isNaN(numCost) || numCost <= 0) {
            setFormError(t('finance.expenses.cost_invalid', 'يرجى إدخال قيمة صحيحة للمصروف أكبر من صفر'));
            return;
        }

        try {
            await onSubmit({
                item_name: itemName.trim(),
                cost: numCost,
                category,
                date,
                notes: notes.trim() || undefined,
            });

            setItemName('');
            setCost('');
            setCategory('Supplies');
            setDate(new Date().toISOString().split('T')[0]);
            setNotes('');
            onClose();
        } catch (err) {
            setFormError(formatApiError(err, err.message || t('common.error_occurred', 'حدث خطأ أثناء الحفظ')));
        }
    };

    return (
        <DentixDrawer
            open={Boolean(isOpen)}
            onOpenChange={(open) => {
                if (!open) onClose?.();
            }}
            title={t('finance.expenses.add_drawer_title', 'تسجيل مصروف جديد')}
            size="md"
            closeLabel={t('common.close', 'إغلاق')}
        >
            <div className="space-y-4">
                <form id="add-expense-form" onSubmit={handleSubmit} noValidate className="space-y-4">
                    {formError && (
                        <div
                            className="rounded-control border border-red-500/20 bg-red-500/10 p-3 text-xs font-semibold text-red-600 dark:text-red-400"
                            role="alert"
                        >
                            {formError}
                        </div>
                    )}

                    <div className="space-y-1.5">
                        <label htmlFor={itemNameId} className="flex items-center gap-1.5 text-xs font-bold text-text-primary">
                            <Receipt className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                            <span>{t('finance.expenses.item_name', 'بيان المصروف')} *</span>
                        </label>
                        <input
                            id={itemNameId}
                            type="text"
                            required
                            aria-invalid={Boolean(formError) && !itemName.trim()}
                            value={itemName}
                            onChange={(e) => {
                                setItemName(e.target.value);
                                if (formError) setFormError('');
                            }}
                            placeholder={t('finance.expenses.item_placeholder', 'مثال: شراء مواد تخدير، صيانة كرسي...')}
                            className="w-full rounded-control border border-border bg-input px-3 py-2 text-xs text-text-primary transition-colors placeholder:text-text-secondary/60 focus:outline-none focus:ring-2 focus:ring-primary/20 sm:text-sm"
                        />
                    </div>

                    <div className="space-y-1.5">
                        <label htmlFor={costId} className="flex items-center gap-1.5 text-xs font-bold text-text-primary">
                            <DollarSign className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                            <span>{t('finance.expenses.cost', 'المبلغ (جنيه)')} *</span>
                        </label>
                        <input
                            id={costId}
                            type="number"
                            required
                            min="0.01"
                            step="0.01"
                            inputMode="decimal"
                            dir="ltr"
                            aria-invalid={Boolean(formError) && !(parseFloat(cost) > 0)}
                            value={cost}
                            onChange={(e) => {
                                setCost(e.target.value);
                                if (formError) setFormError('');
                            }}
                            placeholder="0.00"
                            className="w-full rounded-control border border-border bg-input px-3 py-2 font-mono tabular-nums text-xs text-text-primary transition-colors focus:outline-none focus:ring-2 focus:ring-primary/20 sm:text-sm"
                        />
                    </div>

                    <div className="space-y-1.5">
                        <label htmlFor={categoryId} className="flex items-center gap-1.5 text-xs font-bold text-text-primary">
                            <Tag className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                            <span>{t('finance.expenses.category', 'التصنيف')} *</span>
                        </label>
                        <select
                            id={categoryId}
                            value={category}
                            onChange={(e) => setCategory(e.target.value)}
                            className="w-full rounded-control border border-border bg-input px-3 py-2 text-xs text-text-primary transition-colors focus:outline-none focus:ring-2 focus:ring-primary/20 sm:text-sm"
                        >
                            {expenseCategories.map((cat) => (
                                <option key={cat.value} value={cat.value}>
                                    {cat.label}
                                </option>
                            ))}
                        </select>
                        <p className="text-[11px] text-text-secondary mt-1">
                            {t('finance.expenses.lab_hint', 'مدفوعات المعامل تتسجل من صفحة المعامل.')}{' '}
                            <Link to="/labs" className="text-primary hover:underline font-medium">
                                {t('finance.expenses.go_to_labs', 'صفحة المعامل')}
                            </Link>
                        </p>
                    </div>

                    <div className="space-y-1.5">
                        <label htmlFor={dateId} className="flex items-center gap-1.5 text-xs font-bold text-text-primary">
                            <Calendar className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                            <span>{t('finance.expenses.date', 'التاريخ')} *</span>
                        </label>
                        <input
                            id={dateId}
                            type="date"
                            required
                            dir="ltr"
                            value={date}
                            onChange={(e) => setDate(e.target.value)}
                            className="w-full rounded-control border border-border bg-input px-3 py-2 font-mono tabular-nums text-xs text-text-primary transition-colors focus:outline-none focus:ring-2 focus:ring-primary/20 sm:text-sm"
                        />
                    </div>

                    <div className="space-y-1.5">
                        <label htmlFor={notesId} className="flex items-center gap-1.5 text-xs font-bold text-text-primary">
                            <FileText className="h-3.5 w-3.5 text-primary" aria-hidden="true" />
                            <span>{t('finance.expenses.notes', 'ملاحظات إضافية')}</span>
                        </label>
                        <textarea
                            id={notesId}
                            rows={3}
                            value={notes}
                            onChange={(e) => setNotes(e.target.value)}
                            placeholder={t('finance.expenses.notes_placeholder', 'أي تفاصيل عن المورد أو الفاتورة...')}
                            className="w-full rounded-control border border-border bg-input px-3 py-2 text-xs text-text-primary transition-colors placeholder:text-text-secondary/60 focus:outline-none focus:ring-2 focus:ring-primary/20 sm:text-sm"
                        />
                    </div>
                </form>

                <div className="flex items-center gap-3 border-t border-border pt-4">
                    <button
                        type="button"
                        onClick={onClose}
                        className="flex-1 rounded-control border border-border bg-surface-elevated px-4 py-2.5 text-xs font-bold text-text-secondary transition-colors hover:bg-surface-hover hover:text-text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                    >
                        {t('common.cancel', 'إلغاء')}
                    </button>
                    {canWriteFinance && (
                        <button
                            type="submit"
                            form="add-expense-form"
                            disabled={isSubmitting}
                            className="flex flex-1 items-center justify-center gap-2 rounded-control bg-primary px-4 py-2.5 text-xs font-bold text-white transition-colors hover:bg-primary/90 disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2"
                        >
                            {isSubmitting ? (
                                <>
                                    <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
                                    <span>{t('common.saving', 'جاري الحفظ...')}</span>
                                </>
                            ) : (
                                <>
                                    <Plus className="h-4 w-4" aria-hidden="true" />
                                    <span>{t('finance.expenses.save_btn', 'حفظ المصروف')}</span>
                                </>
                            )}
                        </button>
                    )}
                </div>
            </div>
        </DentixDrawer>
    );
}
