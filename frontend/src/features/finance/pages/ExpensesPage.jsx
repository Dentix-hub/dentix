import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Link } from 'react-router-dom';
import {
    Receipt,
    Plus,
    Trash2,
    FlaskConical,
    BarChart3,
    Tag,
    Info,
} from 'lucide-react';
import { exportExpensesReport } from '@/api/financials';
import { useExpenses } from '../expenses/hooks/useExpenses';
import { useFinancePermissions } from '../useFinancePermissions';
import { getExpenseCategoryLabel } from '../utils/financeLabels';
import MetricCard from '../components/MetricCard';
import FilterBar from '../components/FilterBar';
import DateRangePicker from '../components/DateRangePicker';
import DataTable from '../components/DataTable';
import Money from '../components/Money';
import ExportCsvButton from '../components/ExportCsvButton';
import AddExpenseDrawer from '../expenses/components/AddExpenseDrawer';
import DeleteExpenseModal from '../expenses/components/DeleteExpenseModal';

/**
 * Expenses V2 Management Page (§13 MASTER_SPEC).
 * Displays manual operating expenses, distinguishes lab provenance, server search/filtering, and targeted mutations.
 */
export default function ExpensesPage() {
    const { t, i18n } = useTranslation();
    const isArabic = (i18n.resolvedLanguage || i18n.language || 'ar').startsWith('ar');
    const dateLocale = isArabic ? 'ar-EG' : 'en-US';
    const { canWriteFinance, canExportReports } = useFinancePermissions();

    const {
        items,
        totalItems,
        manualExpensesTotal,
        labExpensesTotal,
        totalDeductions,
        search,
        category,
        from,
        to,
        currentPage,
        pageSize,
        isLoading,
        isError,
        refetch,
        updateSearch,
        updateCategory,
        setPage,
        createExpense,
        isCreating,
        deleteExpense,
        isDeleting,
    } = useExpenses(25);

    const [isAddDrawerOpen, setIsAddDrawerOpen] = useState(false);
    const [expenseToDelete, setExpenseToDelete] = useState(null);

    const exportExpenses = () => {
        const params = { locale: i18n.language?.startsWith('ar') ? 'ar' : 'en' };
        if (search?.trim()) params.search = search.trim();
        if (category?.trim()) params.category = category.trim();
        if (from) params.start_date = from;
        if (to) params.end_date = to;
        return exportExpensesReport(params);
    };

    const filterOptions = [
        {
            id: 'category',
            label: t('finance.expenses.category', 'التصنيف'),
            icon: Tag,
            value: category,
            onChange: updateCategory,
            options: [
                { value: '', label: t('common.all', 'الكل') },
                { value: 'Supplies', label: t('finance.expenses.categories.supplies', 'مستلزمات طبية') },
                { value: 'Utilities', label: t('finance.expenses.categories.utilities', 'فواتير وخدمات') },
                { value: 'Rent', label: t('finance.expenses.categories.rent', 'إيجار') },
                { value: 'Maintenance', label: t('finance.expenses.categories.maintenance', 'صيانة') },
                { value: 'Laboratory', label: t('finance.expenses.categories.laboratory', 'معامل (Laboratory)') },
                { value: 'Salaries', label: t('finance.expenses.categories.salaries', 'رواتب وأجور') },
                { value: 'Other', label: t('finance.expenses.categories.other', 'أخرى') },
            ],
        },
    ];

    const columns = [
        {
            id: 'item_name',
            header: t('finance.expenses.item_name', 'بيان المصروف'),
            sortable: false,
            cell: (row) => (
                <div className="space-y-0.5">
                    <span className="font-bold text-text-primary block">
                        {row.item_name}
                    </span>
                    {row.notes && (
                        <span className="text-[11px] text-text-secondary truncate max-w-xs block">
                            {row.notes}
                        </span>
                    )}
                </div>
            ),
        },
        {
            id: 'source',
            header: t('finance.expenses.source', 'المصدر'),
            sortable: false,
            width: '100px',
            cell: () => (
                <span className="text-xs font-medium text-text-secondary">
                    {t('finance.expenses.source_manual', 'يدوي')}
                </span>
            ),
        },
        {
            id: 'category',
            header: t('finance.expenses.category', 'التصنيف'),
            sortable: false,
            width: '130px',
            cell: (row) => (
                <span className="text-xs font-semibold text-text-primary">
                    {getExpenseCategoryLabel(row.category, t)}
                </span>
            ),
        },
        {
            id: 'date',
            header: t('finance.expenses.date', 'التاريخ'),
            sortable: false,
            width: '120px',
            cell: (row) => (
                <span className="font-mono tabular-nums text-xs text-text-secondary">
                    {row.date ? new Date(row.date).toLocaleDateString(dateLocale) : '—'}
                </span>
            ),
        },
        {
            id: 'cost',
            header: t('finance.expenses.cost', 'المبلغ'),
            align: 'end',
            sortable: false,
            width: '130px',
            cell: (row) => <Money amount={row.cost} size="sm" />,
        },
        {
            id: 'actions',
            header: t('common.actions', 'إجراءات'),
            align: 'end',
            sortable: false,
            width: '80px',
            cell: (row) => (
                <div className="flex items-center justify-end">
                    {canWriteFinance && (
                        <button
                            type="button"
                            onClick={() => setExpenseToDelete(row)}
                            className="p-1.5 rounded-control text-text-secondary hover:text-destructive hover:bg-destructive/10 transition-colors"
                            title={t('common.delete', 'حذف')}
                            aria-label={t('common.delete', 'حذف')}
                        >
                            <Trash2 className="w-4 h-4" aria-hidden="true" />
                        </button>
                    )}
                </div>
            ),
        },
    ];

    const renderMobileCard = (row) => (
        <div key={row.id} className="p-4 rounded-card border border-border bg-card space-y-2.5">
            <div className="flex items-start justify-between gap-2">
                <div className="min-w-0 space-y-1">
                    <p className="break-words text-sm font-bold text-text-primary">{row.item_name}</p>
                    <div className="flex flex-wrap items-center gap-2 text-xs text-text-secondary">
                        <span className="font-semibold text-text-primary">
                            {getExpenseCategoryLabel(row.category, t)}
                        </span>
                        <span>•</span>
                        <span className="font-mono tabular-nums">
                            {row.date ? new Date(row.date).toLocaleDateString(dateLocale) : '—'}
                        </span>
                    </div>
                </div>
                <div className="shrink-0 text-end space-y-1">
                    <Money amount={row.cost} size="sm" />
                    {canWriteFinance && (
                        <button
                            type="button"
                            onClick={() => setExpenseToDelete(row)}
                            className="p-1 text-text-secondary hover:text-destructive transition-colors block ms-auto"
                            aria-label={t('common.delete', 'حذف')}
                        >
                            <Trash2 className="w-4 h-4" aria-hidden="true" />
                        </button>
                    )}
                </div>
            </div>
            {row.notes && (
                <p className="break-words text-xs text-text-secondary pt-1 border-t border-border/40">
                    {row.notes}
                </p>
            )}
        </div>
    );

    return (
        <div className="space-y-4 sm:space-y-6">
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 sm:gap-4 xl:grid-cols-4">
                <div className="xl:col-span-2">
                    <MetricCard
                        title={t('finance.expenses.manual_total', 'المصروفات التشغيلية المباشرة')}
                        amount={manualExpensesTotal}
                        scope="period"
                        emphasis="hero"
                        subtitle={t('finance.expenses.manual_total_sub', 'المصروفات اليومية والمستلزمات المسجلة')}
                        icon={Receipt}
                        isLoading={isLoading}
                        className="h-full"
                    />
                </div>
                <MetricCard
                    title={t('finance.expenses.lab_total', 'مدفوعات المعامل')}
                    amount={labExpensesTotal}
                    subtitle={t('finance.expenses.lab_total_sub', 'إجمالي المدفوعات المسجلة للمعامل للفترة')}
                    icon={FlaskConical}
                    isLoading={isLoading}
                />
                <MetricCard
                    title={t('finance.metrics.deductions', 'إجمالي الخصومات والالتزامات')}
                    amount={totalDeductions}
                    subtitle={t('finance.expenses.deductions_sub', 'تشمل المصروفات + المعامل + أتعاب الأطباء والرواتب')}
                    icon={BarChart3}
                    isLoading={isLoading}
                />
            </div>

            <div className="flex items-center gap-2 rounded-card bg-surface-subtle p-3 text-xs text-text-secondary border border-border">
                <Info size={16} className="shrink-0 text-primary-700 dark:text-primary-400" aria-hidden="true" />
                <span>
                    {t('finance.expenses.lab_payments_note', 'مدفوعات المعامل تظهر في سجل المعاملات')}
                </span>
                <Link to="/finance/cash-movements/activity" className="font-semibold text-primary-700 dark:text-primary-400 hover:underline ms-1">
                    {t('finance.expenses.view_activity', 'عرض سجل المعاملات')}
                </Link>
            </div>

            <div className="space-y-3">
                <div className="flex flex-col items-stretch justify-between gap-3 sm:flex-row sm:items-center">
                    <DateRangePicker className="w-full sm:w-auto" />

                    <div className="flex flex-col gap-2 sm:flex-row">
                        {canExportReports && (
                            <ExportCsvButton
                                onExport={exportExpenses}
                                filename="finance-expenses.csv"
                                disabled={isLoading || isError || totalItems === 0}
                                label={t('finance.reports.export_filtered_csv', 'تصدير النتائج المفلترة')}
                            />
                        )}
                        {canWriteFinance && (
                            <button
                                type="button"
                                onClick={() => setIsAddDrawerOpen(true)}
                                className="flex min-h-10 w-full items-center justify-center gap-2 rounded-control bg-primary-700 px-4 py-2 text-xs font-bold text-white transition-colors hover:bg-primary-800 sm:w-auto"
                            >
                                <Plus className="w-4 h-4" aria-hidden="true" />
                                <span>{t('finance.expenses.add_btn', 'تسجيل مصروف')}</span>
                            </button>
                        )}
                    </div>
                </div>

                <FilterBar
                    searchValue={search}
                    onSearchChange={updateSearch}
                    searchPlaceholder={t('finance.expenses.search_placeholder', 'البحث في بيان المصروفات والملاحظات...')}
                    filters={filterOptions}
                    onReset={() => {
                        updateSearch('');
                        updateCategory('');
                    }}
                />
            </div>

            <DataTable
                columns={columns}
                data={items}
                keyField="id"
                isLoading={isLoading}
                isError={isError}
                onRetry={refetch}
                renderMobileCard={renderMobileCard}
                emptyMessage={t('finance.expenses.no_expenses', 'لا توجد مصروفات مسجلة تطابق معايير البحث')}
                page={currentPage}
                pageSize={pageSize}
                totalItems={totalItems}
                onPageChange={setPage}
            />

            <AddExpenseDrawer
                isOpen={isAddDrawerOpen}
                onClose={() => setIsAddDrawerOpen(false)}
                onSubmit={createExpense}
                isSubmitting={isCreating}
            />

            <DeleteExpenseModal
                expense={expenseToDelete}
                isOpen={Boolean(expenseToDelete)}
                onClose={() => setExpenseToDelete(null)}
                onConfirm={async (id) => {
                    await deleteExpense(id);
                    setExpenseToDelete(null);
                }}
                isDeleting={isDeleting}
            />
        </div>
    );
}
