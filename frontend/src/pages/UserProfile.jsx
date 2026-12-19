import { useState, useEffect, useCallback, useMemo } from 'react';
import logger from '@/utils/logger';
import { User, Shield, Smartphone } from 'lucide-react';
import { getMe } from '../api';
import { PageHeader, TabGroup, toast } from '@/shared/ui';
import GeneralSettings from '@/features/settings/SettingsTabs/GeneralSettings';
import SecuritySettings from '@/features/settings/Profile/SecuritySettings';
import PwaInstallSection from '@/features/settings/SettingsTabs/PwaInstallSection';
import PwaPushSection from '@/features/settings/SettingsTabs/PwaPushSection';
import PwaDiagnostics from '@/features/settings/SettingsTabs/PwaDiagnostics';
import { useTranslation } from 'react-i18next';
export default function UserProfile() {
    const { t } = useTranslation();
    const [activeTab, setActiveTab] = useState('general');
    const [currentUser, setCurrentUser] = useState(null);

    const handleMessage = useCallback((msg) => {
        if (!msg?.text) return;
        if (msg.type === 'success') {
            toast.success(msg.text);
        } else if (msg.type === 'info') {
            if (typeof toast.info === 'function') toast.info(msg.text);
            else toast(msg.text);
        } else {
            toast.error(msg.text);
        }
    }, []);

    useEffect(() => {
        loadUserInfo();
    }, []);
    const loadUserInfo = async () => {
        try {
            const res = await getMe();
            setCurrentUser(res.data);
        } catch (err) {
            logger.error('Failed to load user info', err);
        }
    };
    const tabs = useMemo(() => [
        { id: 'general', label: t('static.user_profile.tabs.general'), icon: User },
        { id: 'security', label: t('static.user_profile.tabs.security'), icon: Shield },
        { id: 'pwa', label: t('settings.tabs.pwa'), icon: Smartphone },
    ], [t]);
    if (!currentUser) return <div className="p-8 text-center font-bold text-text-secondary">{t('static.user_profile.loading')}</div>;
    return (
        <div className="mx-auto max-w-6xl space-y-6 p-4 sm:p-6">
            <PageHeader
                title={t('static.user_profile.menu_title')}
                icon={User}
            />
            <div className="flex flex-col gap-6 md:flex-row">
                {/* Sidebar Navigation */}
                <div className="w-full shrink-0 md:w-64">
                    <TabGroup
                        variant="vertical"
                        tabs={tabs}
                        activeTab={activeTab}
                        onChange={setActiveTab}
                    />
                </div>
                {/* Main Content Area */}
                <div className="min-w-0 flex-1">
                    <div className="min-h-[500px] rounded-card border border-border bg-surface p-5 sm:p-6">
                        {/* Tab Title */}
                        <div className="mb-6 border-b border-border pb-4">
                            <h2 className="text-xl font-bold text-text-primary sm:text-2xl">
                                {tabs.find(tab => tab.id === activeTab)?.label}
                            </h2>
                            <p className="mt-1 text-sm text-text-secondary">
                                {activeTab === 'general' && t('static.user_profile.desc.general')}
                                {activeTab === 'security' && t('static.user_profile.desc.security')}
                                {activeTab === 'pwa' && t('settings.headers.pwa')}
                            </p>
                        </div>
                        {/* TAB CONTENT */}
                        {activeTab === 'general' && (
                            <GeneralSettings
                                currentUser={currentUser}
                                loadUserInfo={loadUserInfo}
                                setMessage={handleMessage}
                            />
                        )}
                        {activeTab === 'security' && (
                            <SecuritySettings />
                        )}
                        {activeTab === 'pwa' && (
                            <div className="space-y-4">
                                <PwaInstallSection />
                                <PwaPushSection />
                                <PwaDiagnostics />
                            </div>
                        )}
                    </div>
                </div>
            </div>
        </div>
    );
}
