import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useSearchParams } from 'react-router-dom';
import {
    getSalariesStatus,
    recordSalaryPayment,
    reverseSalaryPayment,
    patchStaffCompensation,
} from '@/api/financials';
import { financeKeys } from '../../queryKeys';
import { queryKeys } from '@/lib/queryClient';

/**
 * Helper to get current month in YYYY-MM format.
 */
export function getCurrentMonthStr() {
    const now = new Date();
    const year = now.getFullYear();
    const month = String(now.getMonth() + 1).padStart(2, '0');
    return `${year}-${month}`;
}

/**
 * Hook for managing Payroll V2 state, monthly records, payments, and staff compensation rules.
 */
export function usePayroll() {
    const queryClient = useQueryClient();
    const [searchParams, setSearchParams] = useSearchParams();

    const currentMonth = getCurrentMonthStr();
    const month = searchParams.get('month') || currentMonth;
    const search = searchParams.get('q') || '';

    const payrollQuery = useQuery({
        queryKey: financeKeys.payroll(month),
        queryFn: async () => {
            const res = await getSalariesStatus(month);
            const data = res.data?.data || res.data || {};
            return data.employees || [];
        },
        enabled: Boolean(month),
        staleTime: 30 * 1000,
    });

    const employees = payrollQuery.data || [];
    const filteredEmployees = employees.filter((emp) => {
        if (!search.trim()) return true;
        return (emp.username || '').toLowerCase().includes(search.trim().toLowerCase());
    });

    const totalPayable = employees.reduce(
        (sum, emp) => sum + (Number(emp.payable_amount !== undefined ? emp.payable_amount : emp.prorated_salary) || 0),
        0
    );
    const totalPaid = employees.reduce(
        (sum, emp) => sum + (Number(emp.paid_amount !== undefined ? emp.paid_amount : (emp.payment?.amount || 0)) || 0),
        0
    );
    const totalRemaining = employees.reduce(
        (sum, emp) => sum + (Number(emp.remaining_amount ?? 0) || 0),
        0
    );
    const employeeCount = employees.length;

    const setMonth = (newMonth) => {
        const params = new URLSearchParams(searchParams);
        if (newMonth && newMonth !== currentMonth) {
            params.set('month', newMonth);
        } else {
            params.delete('month');
        }
        setSearchParams(params);
    };

    const updateSearch = (newSearch) => {
        const params = new URLSearchParams(searchParams);
        if (newSearch) params.set('q', newSearch);
        else params.delete('q');
        setSearchParams(params);
    };

    const invalidateFinancialTruth = async () => {
        await Promise.all([
            queryClient.invalidateQueries({ queryKey: financeKeys.summaryRoot() }),
            queryClient.invalidateQueries({ queryKey: financeKeys.compensationRoot() }),
            queryClient.invalidateQueries({ queryKey: financeKeys.activityRoot() }),
            queryClient.invalidateQueries({ queryKey: financeKeys.reportsRoot() }),
            queryClient.invalidateQueries({ queryKey: financeKeys.overviewTrends() }),
            queryClient.invalidateQueries({ queryKey: financeKeys.receivablesRoot() }),
            queryClient.invalidateQueries({ queryKey: queryKeys.dashboardStats }),
            queryClient.invalidateQueries({ queryKey: queryKeys.todayPayments }),
            queryClient.invalidateQueries({ queryKey: queryKeys.todayDebtors }),
        ]);
    };

    const recordPaymentMutation = useMutation({
        networkMode: 'always',
        mutationFn: ({ userId, amount, isPartial, daysWorked, notes, allowances, bonuses, deductions, overtime, confirmNewAfterFenced }) => {
            const hasAdjustments = allowances !== undefined || bonuses !== undefined || deductions !== undefined || overtime !== undefined;
            const opOptions = confirmNewAfterFenced ? { confirmNewAfterFenced: true } : undefined;
            if (opOptions) {
                return recordSalaryPayment(
                    userId,
                    month,
                    amount,
                    isPartial,
                    daysWorked,
                    notes,
                    hasAdjustments ? { allowances, bonuses, deductions, overtime } : null,
                    opOptions,
                );
            }
            return recordSalaryPayment(
                userId,
                month,
                amount,
                isPartial,
                daysWorked,
                notes,
                hasAdjustments ? { allowances, bonuses, deductions, overtime } : null,
            );
        },
        onSuccess: invalidateFinancialTruth,
    });

    const reversePaymentMutation = useMutation({
        networkMode: 'always',
        mutationFn: ({ paymentId, reason, confirmNewAfterFenced }) => (
            confirmNewAfterFenced
                ? reverseSalaryPayment(paymentId, reason, { confirmNewAfterFenced: true })
                : reverseSalaryPayment(paymentId, reason)
        ),
        onSuccess: invalidateFinancialTruth,
    });

    const updateStaffRulesMutation = useMutation({
        networkMode: 'always',
        mutationFn: ({ userId, salary, hireDate }) => {
            const updates = {};
            if (salary !== undefined) updates.fixed_salary = salary;
            if (hireDate !== undefined) updates.hire_date = hireDate;
            return patchStaffCompensation(userId, updates);
        },
        onSuccess: invalidateFinancialTruth,
    });

    return {
        month,
        employees: filteredEmployees,
        rawEmployees: employees,
        totalPayable,
        totalPaid,
        totalRemaining,
        employeeCount,
        search,
        isLoading: payrollQuery.isLoading,
        isError: payrollQuery.isError,
        refetch: payrollQuery.refetch,
        setMonth,
        updateSearch,
        recordPayment: recordPaymentMutation.mutateAsync,
        isRecording: recordPaymentMutation.isPending,
        reversePayment: reversePaymentMutation.mutateAsync,
        isReversing: reversePaymentMutation.isPending,
        updateStaffRules: updateStaffRulesMutation.mutateAsync,
        isUpdatingRules: updateStaffRulesMutation.isPending,
    };
}
