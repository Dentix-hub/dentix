import { memo } from 'react';
import { useTranslation } from 'react-i18next';
import { Home, Plus, Users } from 'lucide-react';
import { Button, PageHeader } from '@/shared/ui';

export default memo(function PatientQuickActions({ onAddClick, patientCount = null, shownCount = null }) {
    const { t } = useTranslation();
    const hasTotal = typeof patientCount === 'number';
    const isFiltered = hasTotal && typeof shownCount === 'number' && shownCount !== patientCount;

    return (
        <PageHeader
            title={t('patients.title')}
            subtitle={hasTotal
                ? (
                    <span className="tabular-nums" dir="auto">
                        {isFiltered
                            ? t('patients.stats_showing', 'المعروض: {{shown}} من {{total}}', { shown: shownCount, total: patientCount })
                            : `${t('patients.stats_total')}: ${patientCount}`}
                    </span>
                )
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
