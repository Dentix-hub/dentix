import { Navigate, useLocation } from 'react-router-dom';
import { usePermissions } from '@/auth/usePermissions';
import { useFinancePermissions } from './useFinancePermissions';

function sharedPeriodSearch(search) {
    const current = new URLSearchParams(search);
    const next = new URLSearchParams();
    ['from', 'to', 'preset'].forEach((key) => {
        const value = current.get(key);
        if (value) next.set(key, value);
    });
    return next.toString();
}

/** Smart index redirect based on the first Finance destination the user may view. */
export default function FinanceIndexRedirect() {
    const location = useLocation();
    const { canViewModule } = usePermissions();
    const {
        canViewOverview,
        canViewPatientAccounts,
        canViewPayments,
        canViewExpenses,
        canViewActivity,
        canViewPayroll,
        canViewReports,
        isDoctor,
    } = useFinancePermissions();

    const canViewFinance = canViewModule('finance');
    const canViewReportsModule = canViewModule('reports');

    // Keep this list in the same order as the Finance navigation so the index
    // lands on the first destination the user can actually open.
    const destinations = [
        { pathname: '/finance/overview', allowed: canViewReportsModule && canViewOverview },
        { pathname: '/finance/patient-accounts', allowed: canViewPatientAccounts },
        { pathname: '/finance/cash-movements/payments', allowed: canViewFinance && canViewPayments },
        { pathname: '/finance/cash-movements/expenses', allowed: canViewFinance && canViewExpenses },
        { pathname: '/finance/cash-movements/activity', allowed: canViewFinance && canViewActivity },
        { pathname: '/finance/team/doctors', allowed: isDoctor || canViewPayroll },
        { pathname: '/finance/reports', allowed: canViewReportsModule && canViewReports },
    ];

    const pathname = destinations.find((destination) => destination.allowed)?.pathname
        || '/finance/patient-accounts';

    const periodSearch = sharedPeriodSearch(location.search);
    return (
        <Navigate
            replace
            to={{
                pathname,
                search: periodSearch ? `?${periodSearch}` : '',
            }}
        />
    );
}
