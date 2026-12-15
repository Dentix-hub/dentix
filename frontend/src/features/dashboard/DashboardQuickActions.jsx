import { Plus, Calendar, Receipt, BarChart3 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { Button } from '@/shared/ui';
import { usePermissions } from '@/auth/usePermissions';

const DashboardQuickActions = ({ onAddPatient }) => {
    const { t } = useTranslation();
    const navigate = useNavigate();
    const { canEditModule, canViewModule } = usePermissions();
    const canAddExpense = canEditModule('finance');
    const canViewAnalytics = canViewModule('reports');

    return (
        <div className="flex flex-wrap items-center gap-2">
            <Button
                type="button"
                variant="primary"
                size="sm"
                icon={Plus}
                onClick={onAddPatient}
            >
                {t('dashboard.actions.add_patient')}
            </Button>
            <Button
                type="button"
                variant="secondary"
                size="sm"
                icon={Calendar}
                onClick={() => navigate('/appointments')}
            >
                {t('dashboard.actions.new_appointment')}
            </Button>
            {canAddExpense && (
                <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    icon={Receipt}
                    onClick={() => navigate('/finance/cash-movements/expenses')}
                >
                    {t('dashboard.actions.add_expense')}
                </Button>
            )}
            {canViewAnalytics && (
                <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    icon={BarChart3}
                    onClick={() => navigate('/finance/reports')}
                >
                    {t('dashboard.actions.view_analytics')}
                </Button>
            )}
        </div>
    );
};

export default DashboardQuickActions;
