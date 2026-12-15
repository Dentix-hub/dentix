import { memo } from 'react';
import { useTranslation } from 'react-i18next';
import { Home, Plus, Users } from 'lucide-react';
import { Button, PageHeader } from '@/shared/ui';

export default memo(function PatientQuickActions({ onAddClick, patientCount = null }) {
    const { t } = useTranslation();

    return (
        <PageHeader
            title={t('patients.title')}
            subtitle={typeof patientCount === 'number'
                ? <span className="tabular-nums">{t('patients.stats_total')}: {patientCount}</span>
                : undefined}
            icon={Users}
            breadcrumbs={[
                { label: t('nav.home', 'Home'), icon: Home, path: '/' },
                { label: t('patients.title') },
            ]}
            actions={
                <Button onClick={onAddClick} icon={Plus}>
                    {t('patients.add_new')}
                </Button>
            }
        />
    );
});
