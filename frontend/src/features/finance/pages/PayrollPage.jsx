import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
    Users,
    UserPlus,
    DollarSign,
    CheckCircle2,
    Clock,
    AlertCircle,
    RotateCcw,
    Settings,
    Trash2,
} from 'lucide-react';
import { usePayroll } from '../payroll/hooks/usePayroll';
import { useFinancePermissions } from '../useFinancePermissions';
import { getPayrollRoleLabel } from '../utils/financeLabels';
import MetricCard from '../components/MetricCard';
import FilterBar from '../components/FilterBar';
import MonthPicker from '../payroll/components/MonthPicker';
import DataTable from '../components/DataTable';
import Money from '../components/Money';
import SalaryPaymentDrawer from '../payroll/components/SalaryPaymentDrawer';
import StaffSettingsDrawer from '../payroll/components/StaffSettingsDrawer';
import { Button, ConfirmDialog, Input, Modal, toast } from '@/shared/ui';
import { formatApiError } from '@/utils/formatApiError';

/**
 * Payroll V2 Workspace (§16 MASTER_SPEC).
 * Manages monthly employee salaries, prorating, partial/full payments, and staff compensation rules.
 */
export default function PayrollPage() {
    const { t } = useTranslation();
    const { canWriteFinance, canConfigFinance } = useFinancePermissions();

    const {
        month,
        employees,
        totalPayable,
        totalPaid,
        totalRemaining,
        employeeCount,
        search,
        isLoading,
        isError,
        refetch,
        setMonth,
        updateSearch,
        recordPayment,
        isRecording,
        reversePayment,
        isReversing,
        deletePayment,
        updateStaffRules,
        isUpdatingRules,
    } = usePayroll();

    const [selectedEmployeeForPayment, setSelectedEmployeeForPayment] = useState(null);
    const [selectedEmployeeForRules, setSelectedEmployeeForRules] = useState(null);
    const [pendingDeletePaymentId, setPendingDeletePaymentId] = useState(null);
    const [pendingReversePayment, setPendingReversePayment] = useState(null);
    const [reversalReason, setReversalReason] = useState('');
    const [sortBy, setSortBy] = useState(null);
    const [sortDirection, setSortDirection] = useState('desc');

    const handleSort = (colId, direction) => {
        setSortBy(colId);
        setSortDirection(direction);
    };

    const sortedEmployees = useMemo(() => {
        if (!sortBy || !Array.isArray(employees) || employees.length === 0) return employees;
        const dir = sortDirection === 'asc' ? 1 : -1;
        return [...employees].sort((a, b) => {
            const getMetric = (row) => {
                if (sortBy === 'base_salary') return Number(row.base_salary ?? 0);
                if (sortBy === 'payable') {
                    return Number(row.payable_amount !== undefined ? row.payable_amount : (row.prorated_salary ?? 0));
                }
                if (sortBy === 'remaining') {
                    return Number(
                        row.remaining_amount !== undefined
                            ? row.remaining_amount
                            : Math.max(0, (row.payable_amount || row.prorated_salary || 0) - (row.paid_amount || 0)),
                    );
                }
                return 0;
            };
            return dir * (getMetric(a) - getMetric(b));
        });
    }, [employees, sortBy, sortDirection]);

    // Status Helper
    const getStatusInfo = (emp) => {
        const status = emp.status || (emp.is_paid ? 'paid' : (emp.payment?.is_partial ? 'partial' : 'unpaid'));
        if (status === 'unpaid') {
            return {
                label: t('finance.payroll.status_unpaid', 'غير مسدد'),
                colorClass: 'bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800/60',
                icon: Clock,
            };
        }
        if (status === 'partial') {
            return {
                label: t('finance.payroll.status_partial', 'مسدد جزئياً'),
                colorClass: 'bg-blue-50 text-blue-800 border-blue-200 dark:bg-blue-950/40 dark:text-blue-300 dark:border-blue-800/60',
                icon: AlertCircle,
            };
        }
        return {
            label: t('finance.payroll.status_paid', 'مسدد بالكامل'),
            colorClass: 'bg-emerald-50 text-emerald-800 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800/60',
            icon: CheckCircle2,
        };
    };

    // Individual salary disbursements: every recorded payment is cancellable,
    // not just the latest one attached to the employee row.
    const renderPaymentHistory = (row) => {
        const payments = Array.isArray(row.payments) ? row.payments : [];
        if (payments.length === 0) return null;
        return (
            <ul data-testid={`payroll-payment-history-${row.id}`} className="mt-1.5 space-y-1">
                {payments.map((payment) => {
                    const displayAmount = payment.net_amount !== undefined && payment.net_amount !== null
                        ? payment.net_amount
                        : payment.amount;
                    const hasAdj = Number(payment.allowances || 0) > 0
                        || Number(payment.bonuses || 0) > 0
                        || Number(payment.overtime || 0) > 0
                        || Number(payment.deductions || 0) > 0;
                    const isReversed = Boolean(payment.is_reversed);
                    return (
                        <li
                            key={payment.id}
                            className={`flex flex-wrap items-center gap-1.5 text-xs ${isReversed ? 'text-text-muted line-through' : 'text-text-secondary'}`}
                        >
                            <Money amount={displayAmount} size="xs" tone={isReversed ? 'neutral' : 'positive'} />
                            {hasAdj && (
                                <span className="rounded-control bg-surface-subtle px-1.5 py-0.5 text-xs text-text-secondary">
                                    {t('finance.payroll.net_badge', 'صافي')}
                                </span>
                            )}
                            {payment.payment_date && (
                                <bdi dir="ltr" className="font-mono tabular-nums">
                                    {String(payment.payment_date).slice(0, 10)}
                                </bdi>
                            )}
                            {payment.is_partial && (
                                <span className="rounded-full border border-border bg-muted/50 px-1.5 py-0.5 text-xs font-semibold">
                                    {t('finance.payroll.payment_partial_badge', 'جزئية')}
                                </span>
                            )}
                            {isReversed && (
                                <span
                                    data-testid={`payroll-reversed-badge-${payment.id}`}
                                    className="no-underline inline-flex items-center gap-1 rounded-full border border-amber-300 bg-amber-50 px-2 py-0.5 text-xs font-semibold text-amber-800 dark:border-amber-800/60 dark:bg-amber-950/40 dark:text-amber-300"
                                >
                                    {t('finance.payroll.reversed_badge', 'معكوس')}
                                    {payment.reversal_reason ? ` — ${payment.reversal_reason}` : ''}
                                </span>
                            )}
                            {canWriteFinance && payment.id != null && !isReversed && (
                                <>
                                    <button
                                        type="button"
                                        data-testid={`reverse-salary-payment-${payment.id}`}
                                        onClick={() => {
                                            setPendingReversePayment(payment);
                                            setReversalReason('');
                                        }}
                                        className="inline-flex h-7 w-7 items-center justify-center rounded-control text-amber-700 transition-colors hover:bg-amber-100 dark:text-amber-400 dark:hover:bg-amber-950/40"
                                        title={t('finance.payroll.reverse_payment', 'عكس الصرف')}
                                        aria-label={`${t('finance.payroll.reverse_payment', 'عكس الصرف')} ${displayAmount}`}
                                    >
                                        <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                                    </button>
                                    <button
                                        type="button"
                                        onClick={() => setPendingDeletePaymentId(payment.id)}
                                        className="inline-flex h-7 w-7 items-center justify-center rounded-control text-destructive transition-colors hover:bg-destructive/10"
                                        title={t('finance.payroll.cancel_this_payment', 'إلغاء هذه الدفعة')}
                                        aria-label={`${t('finance.payroll.cancel_this_payment', 'إلغاء هذه الدفعة')} ${payment.amount}`}
                                    >
                                        <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                                    </button>
                                </>
                            )}
                        </li>
                    );
                })}
            </ul>
        );
    };

    // Future hires already exist in the roster but are not due yet. Surface the
    // entitlement accrued to date next to the month-end entitlement.
    const renderFutureHire = (row, { mobile = false } = {}) => {
        if (!row.starts_in_future) return null;
        return (
            <div
                data-testid={mobile ? 'mobile-payroll-future-hire' : 'payroll-future-hire'}
                className="mt-1 space-y-1 rounded-control border border-amber-200 bg-amber-50/70 px-2 py-1.5 text-xs text-amber-900 dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-300"
            >
                <span className="flex flex-wrap items-center gap-1 font-bold">
                    <Clock className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>{t('finance.payroll.starts_in_future', 'يبدأ لاحقاً')}</span>
                    {row.hire_date && (
                        <span className="font-normal">
                            · {t('finance.payroll.hired_on', 'تعيين:')}{' '}
                            <bdi dir="ltr" className="font-mono tabular-nums">{row.hire_date}</bdi>
                        </span>
                    )}
                </span>
                <div className="flex flex-wrap gap-x-3 gap-y-0.5">
                    <span>
                        {t('finance.payroll.accrued_to_date', 'المستحق حتى اليوم')}:{' '}
                        <Money amount={row.accrued_to_date} size="xs" />
                    </span>
                    <span>
                        {t('finance.payroll.month_end_entitlement', 'استحقاق نهاية الشهر')}:{' '}
                        <Money amount={row.month_end_entitlement} size="xs" />
                    </span>
                </div>
            </div>
        );
    };

    // Columns Definition for DataTable
    const columns = [
        {
            id: 'employee',
            header: t('finance.payroll.employee_name', 'الموظف'),
            sortable: false,
            cell: (row) => (
                <div className="space-y-0.5">
                    <span className="font-bold text-text-primary block">{row.username}</span>
                    {row.role && (
                        <span className="text-xs text-text-secondary block">
                            {getPayrollRoleLabel(row.role, t)}
                        </span>
                    )}
                    {renderPaymentHistory(row)}
                </div>
            ),
        },
        {
            id: 'base_salary',
            header: t('finance.payroll.base_salary', 'الراتب الأساسي'),
            align: 'end',
            sortable: true,
            cell: (row) => (
                <Money amount={row.base_salary} size="sm" />
            ),
        },
        {
            id: 'prorating',
            header: t('finance.payroll.days_count', 'الأيام المحتسبة'),
            sortable: false,
            width: '150px',
            cell: (row) => (
                <div className="text-xs text-text-secondary tabular-nums">
                    {renderFutureHire(row)}
                    {row.is_new_this_month ? (
                        <div className="space-y-0.5">
                            <span className="text-primary-700 dark:text-primary-400 font-semibold block">
                                {row.days_worked} / {row.days_in_month} {t('common.days', 'يوم')}
                            </span>
                            {row.hire_date && (
                                <span className="text-xs text-text-muted block">
                                    {t('finance.payroll.hired_on', 'تعيين:')} <bdi dir="ltr">{row.hire_date}</bdi>
                                </span>
                            )}
                        </div>
                    ) : (
                        <span>{row.days_in_month} {t('common.days', 'يوم')}</span>
                    )}
                </div>
            ),
        },
        {
            id: 'payable',
            header: t('finance.payroll.payable', 'المستحق'),
            align: 'end',
            sortable: true,
            cell: (row) => {
                const payableAmount = row.payable_amount !== undefined ? row.payable_amount : row.prorated_salary;
                const isProrated = Boolean(
                    row.is_new_this_month &&
                    Number(row.base_salary) > 0 &&
                    row.days_worked != null &&
                    row.days_in_month != null &&
                    row.days_worked < row.days_in_month
                );
                return (
                    <div className="space-y-0.5 text-end">
                        <Money amount={payableAmount} size="sm" />
                        {isProrated && (
                            <span
                                data-testid="payroll-proration-formula"
                                className="block text-xs text-text-muted"
                            >
                                {t('finance.payroll.prorated_formula', 'الحسبة:')}{' '}
                                <bdi dir="ltr" className="font-mono tabular-nums">
                                    {Number(row.base_salary).toLocaleString('en-US')} × {row.days_worked} / {row.days_in_month}
                                </bdi>
                            </span>
                        )}
                    </div>
                );
            },
        },
        {
            id: 'paid',
            header: t('finance.payroll.paid', 'المسدد'),
            align: 'end',
            sortable: false,
            cell: (row) => {
                const paidAmount = row.paid_amount !== undefined ? row.paid_amount : (row.payment ? row.payment.amount : 0);
                return <Money amount={paidAmount} size="sm" />;
            },
        },
        {
            id: 'remaining',
            header: t('finance.payroll.remaining', 'المتبقي'),
            align: 'end',
            sortable: true,
            cell: (row) => {
                const rem = row.remaining_amount !== undefined ? row.remaining_amount : Math.max(0, (row.payable_amount || row.prorated_salary || 0) - (row.paid_amount || 0));
                return <Money amount={rem} size="sm" tone={rem > 0 ? 'warning' : 'neutral'} />;
            },
        },
        {
            id: 'status',
            header: t('common.status', 'الحالة'),
            align: 'center',
            sortable: false,
            width: '130px',
            cell: (row) => {
                const status = getStatusInfo(row);
                const StatusIcon = status.icon;
                return (
                    <span className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-semibold border ${status.colorClass}`}>
                        <StatusIcon className="w-3.5 h-3.5" aria-hidden="true" />
                        <span>{status.label}</span>
                    </span>
                );
            },
        },
        {
            id: 'actions',
            header: t('common.actions', 'إجراءات'),
            align: 'end',
            sortable: false,
            width: '130px',
            cell: (row) => (
                <div className="flex items-center justify-end gap-2">
                    {canWriteFinance && (!row.payment || row.payment.is_partial) && (
                        <button
                            type="button"
                            onClick={() => setSelectedEmployeeForPayment(row)}
                            className="inline-flex h-10 w-10 items-center justify-center rounded-control text-primary-700 dark:text-primary-400 hover:bg-primary-50 dark:hover:bg-primary-950/40 transition-colors"
                            title={t('finance.payroll.pay_salary', 'صرف الراتب')}
                            aria-label={t('finance.payroll.pay_salary', 'صرف الراتب')}
                        >
                            <DollarSign className="w-4 h-4" aria-hidden="true" />
                        </button>
                    )}
                    {canWriteFinance && row.payment && (
                        <button
                            type="button"
                            onClick={() => setPendingDeletePaymentId(row.payment.id)}
                            className="inline-flex h-10 w-10 items-center justify-center rounded-control text-destructive hover:bg-destructive/10 transition-colors"
                            title={t('finance.payroll.cancel_payment', 'إلغاء الصرف')}
                            aria-label={t('finance.payroll.cancel_payment', 'إلغاء الصرف')}
                        >
                            <Trash2 className="w-4 h-4" aria-hidden="true" />
                        </button>
                    )}
                    {canConfigFinance && (
                        <button
                            type="button"
                            onClick={() => setSelectedEmployeeForRules(row)}
                            className="inline-flex h-10 w-10 items-center justify-center rounded-control text-text-secondary hover:text-primary-700 dark:hover:text-primary-400 hover:bg-primary-50 dark:hover:bg-primary-950/40 transition-colors"
                            title={t('finance.payroll.edit_salary_rules', 'تعديل قاعدة الراتب')}
                            aria-label={t('finance.payroll.edit_salary_rules', 'تعديل قاعدة الراتب')}
                        >
                            <Settings className="w-4 h-4" aria-hidden="true" />
                        </button>
                    )}
                </div>
            ),
        },
    ];

    // Mobile Card Render
    const renderMobileCard = (row) => {
        const status = getStatusInfo(row);
        const StatusIcon = status.icon;
        const payableAmount = row.payable_amount !== undefined ? row.payable_amount : (row.prorated_salary || 0);
        const paidAmount = row.paid_amount !== undefined
            ? row.paid_amount
            : (row.payment ? row.payment.amount : 0);
        const rem = row.remaining_amount !== undefined
            ? row.remaining_amount
            : Math.max(0, payableAmount - paidAmount);

        return (
            <div
                key={row.id}
                className="p-4 rounded-card border border-border bg-card space-y-3"
            >
                <div className="flex items-start justify-between">
                    <div className="space-y-0.5">
                        <span className="text-sm font-bold text-text-primary block">{row.username}</span>
                        {row.role && (
                            <span className="text-xs text-text-secondary">{getPayrollRoleLabel(row.role, t)}</span>
                        )}
                    </div>
                    <span className={`inline-flex items-center gap-1 px-2.5 py-0.5 rounded-full text-xs font-semibold border ${status.colorClass}`}>
                        <StatusIcon className="w-3 h-3" aria-hidden="true" />
                        <span>{status.label}</span>
                    </span>
                </div>

                {row.is_new_this_month && Number(row.base_salary) > 0 && row.days_worked != null && row.days_in_month != null && (
                    <div
                        data-testid="mobile-payroll-proration-info"
                        className="flex flex-wrap items-center justify-between gap-2 rounded-control bg-primary-50/70 dark:bg-primary-950/30 px-2.5 py-1.5 text-xs text-text-secondary"
                    >
                        <span className="tabular-nums">
                            {t('finance.payroll.base_salary', 'الراتب الأساسي')}:{' '}
                            <strong className="text-text-primary">{Number(row.base_salary).toLocaleString('en-US')}</strong>
                            {row.hire_date && (
                                <> · {t('finance.payroll.hired_on', 'تعيين:')} <bdi dir="ltr">{row.hire_date}</bdi></>
                            )}
                        </span>
                        <span className="font-mono tabular-nums font-semibold text-primary-700 dark:text-primary-400" dir="ltr">
                            {row.days_worked} / {row.days_in_month} ({Number(row.base_salary).toLocaleString('en-US')} × {row.days_worked} / {row.days_in_month})
                        </span>
                    </div>
                )}

                <div className="grid grid-cols-3 gap-2 pt-2 border-t border-border/40 text-xs">
                    <div>
                        <span className="text-text-secondary block">{t('finance.payroll.payable', 'المستحق')}</span>
                        <Money amount={payableAmount} size="xs" />
                    </div>
                    <div>
                        <span className="text-text-secondary block">{t('finance.payroll.paid', 'المسدد')}</span>
                        <Money amount={paidAmount} size="xs" />
                    </div>
                    <div className="text-end">
                        <span className="text-text-secondary block">{t('finance.payroll.remaining', 'المتبقي')}</span>
                        <Money amount={rem} tone={rem > 0 ? 'warning' : 'neutral'} size="xs" />
                    </div>
                </div>

                <div className="pt-2 border-t border-border/40 flex items-center justify-between">
                    {canConfigFinance ? (
                        <button
                            type="button"
                            onClick={() => setSelectedEmployeeForRules(row)}
                            className="min-h-10 text-xs font-semibold text-text-secondary hover:text-primary-700 dark:hover:text-primary-400 flex items-center gap-1"
                        >
                            <Settings className="w-3.5 h-3.5" aria-hidden="true" />
                            <span>{t('finance.payroll.edit_rules', 'تعديل الراتب')}</span>
                        </button>
                    ) : <span />}

                    <div className="flex items-center gap-2">
                        {canWriteFinance && (!row.payment || row.payment.is_partial) && (
                            <button
                                type="button"
                                onClick={() => setSelectedEmployeeForPayment(row)}
                                className="min-h-10 px-3 py-1.5 bg-primary-700 text-white rounded-control text-xs font-bold hover:bg-primary-800 flex items-center gap-1"
                            >
                                <DollarSign className="w-3.5 h-3.5" aria-hidden="true" />
                                <span>{t('finance.payroll.pay_action', 'صرف')}</span>
                            </button>
                        )}
                        {canWriteFinance && row.payment && (
                            <button
                                type="button"
                                onClick={() => setPendingDeletePaymentId(row.payment.id)}
                                className="inline-flex h-10 w-10 items-center justify-center text-destructive hover:bg-destructive/10 rounded-control text-xs"
                                title={t('finance.payroll.cancel_payment', 'إلغاء')}
                                aria-label={t('finance.payroll.cancel_payment', 'إلغاء')}
                            >
                                <Trash2 className="w-4 h-4" aria-hidden="true" />
                            </button>
                        )}
                    </div>
                </div>
            </div>
        );
    };

    return (
        <div className="space-y-6">
            {/* Top Month Controls & Month Summary */}
            <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-4">
                <MonthPicker
                    month={month}
                    onChange={setMonth}
                />
            </div>

            {/* Headline Metrics Cards */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4">
                <MetricCard
                    title={t('finance.payroll.total_payable', 'إجمالي الرواتب المستحقة')}
                    amount={totalPayable}
                    subtitle={`${employeeCount} ${t('finance.payroll.employees_count', 'موظف مسجل')}`}
                    icon={Users}
                    isLoading={isLoading}
                />

                <MetricCard
                    title={t('finance.payroll.total_paid', 'إجمالي الرواتب المسددة')}
                    amount={totalPaid}
                    subtitle={t('finance.payroll.paid_sub', 'مجموع المسدد فعلياً خلال هذا الشهر')}
                    icon={CheckCircle2}
                    isLoading={isLoading}
                />

                <div className="sm:col-span-2 lg:col-span-2">
                    <MetricCard
                        title={t('finance.payroll.total_remaining', 'المتبقي للصرف')}
                        amount={totalRemaining}
                        emphasis="hero"
                        tone={Number(totalRemaining) > 0 ? 'warning' : 'neutral'}
                        subtitle={t('finance.payroll.remaining_sub', 'مستحقات معلقة لم تصرف بعد')}
                        icon={Clock}
                        isLoading={isLoading}
                        className="h-full"
                    />
                </div>
            </div>

            {/* Filter Bar */}
            <FilterBar
                searchValue={search}
                onSearchChange={updateSearch}
                searchPlaceholder={t('finance.payroll.search_placeholder', 'البحث باسم الموظف...')}
                filters={[]}
                onReset={() => updateSearch('')}
            />

            {/* Data Table */}
            <DataTable
                columns={columns}
                data={sortedEmployees}
                keyField="id"
                sortBy={sortBy}
                sortDirection={sortDirection}
                onSort={handleSort}
                isLoading={isLoading}
                isError={isError}
                onRetry={refetch}
                renderMobileCard={renderMobileCard}
                emptyMessage={t('finance.payroll.no_employees', 'لا يوجد موظفون مسجلون في كشف المرتبات')}
                emptyAction={canConfigFinance && !search ? (
                    <Link
                        to="/users"
                        className="inline-flex min-h-10 items-center gap-2 rounded-control bg-primary-700 px-4 py-2 text-xs font-bold text-white transition-colors hover:bg-primary-800 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700 focus-visible:ring-offset-2"
                    >
                        <UserPlus className="h-4 w-4" aria-hidden="true" />
                        <span>{t('finance.payroll.add_staff_cta', 'Add Staff Member')}</span>
                    </Link>
                ) : null}
            />

            {/* Salary Payment Drawer */}
            <SalaryPaymentDrawer
                employee={selectedEmployeeForPayment}
                month={month}
                isOpen={Boolean(selectedEmployeeForPayment)}
                onClose={() => setSelectedEmployeeForPayment(null)}
                onSave={async (paymentData) => {
                    await recordPayment(paymentData);
                    setSelectedEmployeeForPayment(null);
                }}
                isSaving={isRecording}
            />

            {/* Staff Rules Drawer */}
            <StaffSettingsDrawer
                employee={selectedEmployeeForRules}
                isOpen={Boolean(selectedEmployeeForRules)}
                onClose={() => setSelectedEmployeeForRules(null)}
                onSave={async (ruleData) => {
                    await updateStaffRules(ruleData);
                    setSelectedEmployeeForRules(null);
                }}
                isSaving={isUpdatingRules}
            />

            <ConfirmDialog
                isOpen={pendingDeletePaymentId !== null}
                onClose={() => setPendingDeletePaymentId(null)}
                onConfirm={async () => {
                    if (!pendingDeletePaymentId) return;
                    await deletePayment(pendingDeletePaymentId);
                }}
                title={t('finance.payroll.cancel_payment', 'إلغاء الصرف')}
                message={t('finance.payroll.confirm_delete_payment', 'هل أنت متأكد من حذف وإلغاء تسجيل هذا الصرف؟')}
                confirmText={t('common.delete', 'حذف')}
                cancelText={t('common.cancel', 'إلغاء')}
                variant="danger"
            />

            <Modal
                isOpen={Boolean(pendingReversePayment)}
                onClose={() => {
                    setPendingReversePayment(null);
                    setReversalReason('');
                }}
                title={t('finance.payroll.reverse_modal_title', 'عكس صرف الراتب')}
                maxWidth="max-w-md"
            >
                <div className="space-y-4">
                    <p className="text-sm text-text-secondary">
                        {t(
                            'finance.payroll.reverse_modal_desc',
                            'سيتم تسجيل قيد عكسي مع الاحتفاظ بسجل الصرف للتدقيق واستبعاده من إجمالي الرواتب المنصرفة.',
                        )}
                    </p>
                    <Input
                        label={t('finance.payroll.reverse_reason_label', 'سبب العكس (اختياري)')}
                        value={reversalReason}
                        onChange={(e) => setReversalReason(e.target.value)}
                        placeholder={t('finance.payroll.reverse_reason_placeholder', 'مثال: خطأ في المبلغ المصروف')}
                    />
                    <div className="flex justify-end gap-2">
                        <Button
                            type="button"
                            variant="ghost"
                            disabled={isReversing}
                            onClick={() => {
                                setPendingReversePayment(null);
                                setReversalReason('');
                            }}
                        >
                            {t('common.cancel', 'إلغاء')}
                        </Button>
                        <Button
                            type="button"
                            variant="danger"
                            disabled={isReversing}
                            onClick={async () => {
                                if (!pendingReversePayment) return;
                                try {
                                    await reversePayment({
                                        paymentId: pendingReversePayment.id,
                                        reason: reversalReason.trim() || undefined,
                                    });
                                    setPendingReversePayment(null);
                                    setReversalReason('');
                                } catch (err) {
                                    toast.error(formatApiError(err, t('common.error_occurred', 'حدث خطأ أثناء عكس الصرف')));
                                }
                            }}
                        >
                            {isReversing
                                ? t('common.saving', 'جاري الحفظ...')
                                : t('finance.payroll.confirm_reverse', 'تأكيد عكس الصرف')}
                        </Button>
                    </div>
                </div>
            </Modal>
        </div>
    );
}
