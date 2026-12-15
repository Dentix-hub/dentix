import { Plus, Calendar, Receipt, BarChart3 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { Button } from '@/shared/ui';

const DashboardQuickActions = ({ onAddPatient }) => {
    const { t } = useTranslation();
    const navigate = useNavigate();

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
            <Button
                type="button"
                variant="secondary"
                size="sm"
                icon={Receipt}
                onClick={() => navigate('/finance/cash-movements/expenses')}
            >
                {t('dashboard.actions.add_expense')}
            </Button>
            <Button
                type="button"
                variant="secondary"
                size="sm"
                icon={BarChart3}
                onClick={() => navigate('/finance/reports')}
            >
                {t('dashboard.actions.view_analytics')}
            </Button>
        </div>
    );
};

export default DashboardQuickActions;
