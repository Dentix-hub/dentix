import { BarChart3, CalendarPlus, MoreHorizontal, Receipt, UserPlus } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { Button, DentixMenu, DentixMenuItem } from '@/shared/ui';
import { usePermissions } from '@/auth/usePermissions';

const DashboardQuickActions = ({ onAddPatient }) => {
    const { t } = useTranslation();
    const navigate = useNavigate();
    const { canEditModule, canViewModule } = usePermissions();
    const canAddExpense = canEditModule('finance');
    const canViewAnalytics = canViewModule('reports');

    return (
        <div className="flex w-full min-w-0 items-stretch gap-2 md:w-auto">
            <Button
                variant="primary"
                size="sm"
                className="min-h-11 flex-auto gap-2 max-sm:px-1.5 sm:text-sm"
                onClick={() => navigate('/appointments')}
            >
                <CalendarPlus size={17} className="hidden shrink-0 min-[380px]:block" aria-hidden="true" />
                {t('dashboard.actions.new_appointment')}
            </Button>
            <Button
                variant="secondary"
                size="sm"
                className="min-h-11 flex-auto gap-2 max-sm:px-1.5 sm:text-sm"
                onClick={onAddPatient}
            >
                <UserPlus size={17} className="hidden shrink-0 min-[380px]:block" aria-hidden="true" />
                {t('dashboard.actions.add_patient')}
            </Button>
            {(canAddExpense || canViewAnalytics) && (
                <DentixMenu
                    trigger={
                        <Button
                            variant="secondary"
                            size="sm"
                            className="min-h-11 min-w-11 shrink-0"
                            aria-label={t('common.more_actions')}
                        >
                            <MoreHorizontal size={18} aria-hidden="true" />
                        </Button>
                    }
                >
                    {canAddExpense && (
                        <DentixMenuItem onSelect={() => navigate('/finance/cash-movements/expenses')}>
                            <Receipt size={16} aria-hidden="true" />
                            {t('dashboard.actions.add_expense')}
                        </DentixMenuItem>
                    )}
                    {canViewAnalytics && (
                        <DentixMenuItem onSelect={() => navigate('/finance/reports')}>
                            <BarChart3 size={16} aria-hidden="true" />
                            {t('dashboard.actions.view_analytics')}
                        </DentixMenuItem>
                    )}
                </DentixMenu>
            )}
        </div>
    );
};

export default DashboardQuickActions;
