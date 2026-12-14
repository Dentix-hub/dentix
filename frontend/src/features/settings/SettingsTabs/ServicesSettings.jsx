import { useState } from 'react';
import { List, Banknote, Shield, GitBranch } from 'lucide-react';
import ProceduresSettings from './ProceduresSettings';
import PriceLists from '@/pages/admin/PriceLists';
import InsuranceProviders from '@/pages/admin/InsuranceProviders';
import WorkflowTemplateList from '@/features/templates/WorkflowTemplateList';
import { useTranslation } from 'react-i18next';
export default function ServicesSettings({ setMessage }) {
    const { t } = useTranslation();
    const [activeSubTab, setActiveSubTab] = useState('procedures');
    const subTabs = [
        { id: 'procedures', label: t('settings.services.tabs.procedures'), icon: List },
        { id: 'templates', label: t('settings.services.tabs.templates', 'Workflow Templates'), icon: GitBranch },
        { id: 'price-lists', label: t('settings.services.tabs.price_lists'), icon: Banknote },
        { id: 'insurance', label: t('settings.services.tabs.insurance'), icon: Shield },
    ];
    return (
        <div className="space-y-6">
            {/* Sub-Tab Navigation */}
            <div className="flex w-fit flex-wrap items-center gap-1.5 rounded-control border border-border bg-surface-subtle p-1">
                {subTabs.map(tab => {
                    const Icon = tab.icon;
                    const isActive = activeSubTab === tab.id;
                    return (
                        <button
                            key={tab.id}
                            type="button"
                            data-testid={`settings-subtab-${tab.id}`}
                            onClick={() => setActiveSubTab(tab.id)}
                            className={`flex items-center gap-2 rounded-control px-3.5 py-2 text-sm font-bold transition-colors ${isActive
                                ? 'border border-border bg-surface text-primary'
                                : 'text-text-secondary hover:bg-surface-hover hover:text-text-primary'
                                }`}
                        >
                            <Icon size={16} aria-hidden="true" />
                            {tab.label}
                        </button>
                    );
                })}
            </div>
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

