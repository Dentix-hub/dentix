import { useState } from 'react';
import { List, Banknote, Shield, GitBranch } from 'lucide-react';
import { TabGroup } from '@/shared/ui';
import ProceduresSettings from './ProceduresSettings';
import PriceLists from '@/pages/admin/PriceLists';
import InsuranceProviders from '@/pages/admin/InsuranceProviders';
import WorkflowTemplateList from '@/features/templates/WorkflowTemplateList';
import { useTranslation } from 'react-i18next';
export default function ServicesSettings({ setMessage }) {
    const { t } = useTranslation();
    const [activeSubTab, setActiveSubTab] = useState('procedures');
    const subTabs = [
        { id: 'procedures', label: t('settings.services.tabs.procedures'), icon: List, testId: 'settings-subtab-procedures' },
        { id: 'templates', label: t('settings.services.tabs.templates', 'Workflow Templates'), icon: GitBranch, testId: 'settings-subtab-templates' },
        { id: 'price-lists', label: t('settings.services.tabs.price_lists'), icon: Banknote, testId: 'settings-subtab-price-lists' },
        { id: 'insurance', label: t('settings.services.tabs.insurance'), icon: Shield, testId: 'settings-subtab-insurance' },
    ];
    return (
        <div className="space-y-6">
            {/* Sub-Tab Navigation */}
            <TabGroup
                variant="pill"
                activeTab={activeSubTab}
                onChange={setActiveSubTab}
                tabs={subTabs}
                className="w-fit max-w-full"
            />
            {/* Content Area */}
            <div>
                {activeSubTab === 'procedures' && (
                    <ProceduresSettings setMessage={setMessage} />
                )}
                {activeSubTab === 'templates' && (
                    <WorkflowTemplateList />
                )}
                {activeSubTab === 'price-lists' && (
                    <PriceLists />
                )}
                {activeSubTab === 'insurance' && (
                    <InsuranceProviders />
                )}
            </div>
        </div>
    );
}

