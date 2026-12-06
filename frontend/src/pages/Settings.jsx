import { useState, useEffect, useMemo } from 'react';
import logger from '@/utils/logger';
import { useTranslation } from 'react-i18next';
import { Database, List, User, Settings as SettingsIcon, CreditCard, CheckCircle, AlertTriangle, Printer, Home, Info, Wifi } from 'lucide-react';
import { getMe, getBackupStatus } from '../api';
import { TabGroup, PageHeader } from '@/shared/ui';
// Import newly created components
import GeneralSettings from '@/features/settings/SettingsTabs/GeneralSettings';
import SubscriptionSettings from '@/features/settings/SettingsTabs/SubscriptionSettings';
import ServicesSettings from '@/features/settings/SettingsTabs/ServicesSettings';
import BackupSettings from '@/features/settings/SettingsTabs/BackupSettings';
import RxSettings from '@/features/settings/SettingsTabs/RxSettings';
import PwaDiagnostics from '@/features/settings/SettingsTabs/PwaDiagnostics';
import PwaInstallSection from '@/features/settings/SettingsTabs/PwaInstallSection';
import PwaPushSection from '@/features/settings/SettingsTabs/PwaPushSection';
import { isLocalEdition } from '@/local/edition';
import { useEditionStore } from '@/store/edition.store';
import ConnectDevicesPage from '@/local/ConnectDevicesPage';
// Legacy imports removed (PriceLists, InsuranceProviders now inside ServicesSettings)
export default function Settings() {
    const { t } = useTranslation();
    const [activeTab, setActiveTab] = useState('general');
    const [message, setMessage] = useState(null);
    const [currentUser, setCurrentUser] = useState(null);
    // Backup State
    const [backupStatus, setBackupStatus] = useState({ connected: false, loading: true });
    useEffect(() => {
        // Parse URL params for status (redirected from Google)
        const query = new URLSearchParams(window.location.search);
        const status = query.get('backup_status') || query.get('status');
        const detail = query.get('detail');
        const tabParam = query.get('tab');
        if (status === 'success') {
            setMessage({ type: 'success', text: 'Google Account Linked Successfully' }); // Could keep backend msg or translate
            window.history.replaceState({}, document.title, window.location.pathname);
            setActiveTab('backup'); // Switch to backup tab
            checkBackupConnection();
        } else if (status === 'error') {
            setMessage({ type: 'error', text: detail || 'Failed to link Google Account' });
            window.history.replaceState({}, document.title, window.location.pathname);
            setActiveTab('backup');
        } else if (tabParam) {
            setActiveTab(tabParam);
            checkBackupConnection();
        } else {
            checkBackupConnection();
        }
        loadUserInfo();
    }, []);
    const checkBackupConnection = async () => {
        try {
            const res = await getBackupStatus();
            setBackupStatus({
                connected: res.data.connected === true,
                loading: false,
                lastBackup: res.data.last_backup,
                connectionStatus: res.data.connection_status,
                accountEmail: res.data.account_email,
                google_configured: res.data.google_configured,
                google_unconfigured_reason: res.data.google_unconfigured_reason,
                archive_configured: res.data.archive_configured,
                archive_unconfigured_reason: res.data.archive_unconfigured_reason,
            });
        } catch (err) {
            setBackupStatus({
                connected: false,
                loading: false,
                google_configured: false,
                google_unconfigured_reason: null,
                archive_configured: false,
                archive_unconfigured_reason: null,
            });
        }
    };
    const loadUserInfo = async () => {
        try {
            const res = await getMe();
            setCurrentUser(res.data);
        } catch (err) {
            logger.error('Failed to load user info', err);
        }
    };
    const localEdition = isLocalEdition();
    const capabilities = useEditionStore((state) => state.capabilities);
    const tabs = useMemo(() => [
        { id: 'general', label: t('settings.tabs.general'), icon: User },
        ...(capabilities.billing_subscriptions ? [{ id: 'subscription', label: t('settings.tabs.subscription'), icon: CreditCard }] : []),
        { id: 'services', label: t('settings.tabs.services'), icon: List }, // Combined Tab
        { id: 'rx', label: t('settings.tabs.rx'), icon: Printer },
        { id: 'backup', label: t('settings.tabs.backup'), icon: Database },
        ...(localEdition ? [{ id: 'devices', label: 'ربط الأجهزة', icon: Wifi }] : []),
        ...(!localEdition && capabilities.web_push ? [{ id: 'pwa', label: t('settings.tabs.pwa'), icon: Info }] : []),
    ], [t, localEdition, capabilities.billing_subscriptions, capabilities.web_push]);
    return (
        <div className="p-6 max-w-7xl mx-auto space-y-6 animate-in fade-in active">
            <PageHeader
                title={t('settings.title')}
                subtitle={t('nav.settings', 'Manage your application preferences')}
                icon={SettingsIcon}
                breadcrumbs={[
                    { label: t('nav.home', 'Home'), icon: Home, path: '/' },
                    { label: t('settings.title') }
                ]}
            />
            <div className="flex flex-col md:flex-row gap-6">
                <div className="w-full md:w-64 flex-shrink-0 space-y-4">
                    <TabGroup
                        variant="vertical"
                        tabs={tabs}
                        activeTab={activeTab}
                        onChange={setActiveTab}
                    />
                </div>
            {/* Main Content Area */}
            <div className="flex-1">
                <div className="bg-white dark:bg-slate-800 rounded-2xl shadow-sm border border-slate-100 dark:border-white/5 min-h-[600px] relative overflow-hidden">
                    {/* Header Banner */}
                    <div className="h-32 bg-gradient-to-r from-primary to-cyan-600 relative overflow-hidden">
                        <div className="absolute inset-0 opacity-10" style={{backgroundImage: 'linear-gradient(45deg, currentColor 25%, transparent 25%), linear-gradient(-45deg, currentColor 25%, transparent 25%), linear-gradient(45deg, transparent 75%, currentColor 75%), linear-gradient(-45deg, transparent 75%, currentColor 75%)', backgroundSize: '20px 20px', backgroundPosition: '0 0, 0 10px, 10px -10px, -10px 0px'}}></div>
                        <div className="absolute -bottom-6 end-8">
                            <div className="p-4 bg-white dark:bg-slate-800 rounded-2xl shadow-lg border-4 border-white dark:border-slate-800">
                                {activeTab === 'general' && <User size={32} className="text-primary" />}
                                {activeTab === 'subscription' && <CreditCard size={32} className="text-primary" />}
                                {activeTab === 'services' && <List size={32} className="text-primary" />}
                                {activeTab === 'backup' && <Database size={32} className="text-primary" />}
                                {activeTab === 'devices' && <Wifi size={32} className="text-primary" />}
                                {activeTab === 'rx' && <Printer size={32} className="text-primary" />}
                                {activeTab === 'pwa' && <Info size={32} className="text-primary" />}
                            </div>
                        </div>
                    </div>
                    <div className="p-8 pt-12">
                        {/* Tab Title */}
                        <div className="mb-8">
                            <h2 className="text-2xl font-bold text-slate-800 dark:text-white">
                                {tabs.find(t => t.id === activeTab)?.label}
                            </h2>
                            <p className="text-slate-500 dark:text-slate-400">
                                {activeTab === 'general' && t('settings.headers.general')}
                                {activeTab === 'subscription' && t('settings.headers.subscription')}
                                {activeTab === 'services' && t('settings.headers.services')}
                                {activeTab === 'rx' && t('settings.headers.rx')}
                                {activeTab === 'backup' && t('settings.headers.backup')}
                                {activeTab === 'devices' && 'ربط أجهزة الاستقبال والأطباء والتابلت على نفس شبكة العيادة بدون إنترنت'}
                                {activeTab === 'pwa' && t('settings.headers.pwa')}
                            </p>
                        </div>
                        {/* TAB CONTENT */}
                        {activeTab === 'general' && (
                            <GeneralSettings
                                currentUser={currentUser}
                                loadUserInfo={loadUserInfo}
                                setMessage={setMessage}
                            />
                        )}
                        {capabilities.billing_subscriptions && activeTab === 'subscription' && (
                            <SubscriptionSettings
                                currentUser={currentUser}
                            />
                        )}
                        {activeTab === 'services' && (
                            <ServicesSettings
                                setMessage={setMessage}
                            />
                        )}
                        {activeTab === 'rx' && (
                            <RxSettings
                                setMessage={setMessage}
                            />
                        )}
                        {activeTab === 'backup' && (
                            <BackupSettings
                                backupStatus={backupStatus}
                                refreshBackupStatus={checkBackupConnection}
                                currentUser={currentUser}
                                setMessage={setMessage}
                                loadUserInfo={loadUserInfo}
                            />
                        )}
                        {localEdition && activeTab === 'devices' && (
                            <ConnectDevicesPage />
                        )}
                        {!localEdition && activeTab === 'pwa' && (
                            <>
                                <PwaInstallSection />
                                <PwaPushSection />
                                <PwaDiagnostics />
                            </>
                        )}
                    </div>
                </div>
            </div>
            {/* End of flex container */}
            </div>
            {/* Toast Message */}
            {message && (
                <div className={`fixed bottom-[max(2rem,env(safe-area-inset-bottom))] start-8 p-4 rounded-2xl flex items-center gap-3 shadow-2xl animate-in slide-in-from-bottom-10 z-toast ${message.type === 'success' ? 'bg-emerald-500 text-white' : 'bg-red-500 text-white'}`}>
                    {message.type === 'success' ? <CheckCircle size={24} /> : <AlertTriangle size={24} />}
                    <span className="font-bold text-lg">{message.text}</span>
                </div>
            )}
        </div>
    );
}
