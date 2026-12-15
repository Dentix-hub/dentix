import { useState, useEffect, useMemo, useCallback } from 'react';
import logger from '@/utils/logger';
import { useTranslation } from 'react-i18next';
import { Database, List, User, Settings as SettingsIcon, CreditCard, Printer, Home, Info } from 'lucide-react';
import { getMe, getBackupStatus } from '../api';
import { useAuth } from '@/auth/useAuth';
import { TabGroup, PageHeader, toast } from '@/shared/ui';
// Import newly created components
import GeneralSettings from '@/features/settings/SettingsTabs/GeneralSettings';
import SubscriptionSettings from '@/features/settings/SettingsTabs/SubscriptionSettings';
import ServicesSettings from '@/features/settings/SettingsTabs/ServicesSettings';
import BackupSettings from '@/features/settings/SettingsTabs/BackupSettings';
import RxSettings from '@/features/settings/SettingsTabs/RxSettings';
import PwaDiagnostics from '@/features/settings/SettingsTabs/PwaDiagnostics';
import PwaInstallSection from '@/features/settings/SettingsTabs/PwaInstallSection';
import PwaPushSection from '@/features/settings/SettingsTabs/PwaPushSection';
// Legacy imports removed (PriceLists, InsuranceProviders now inside ServicesSettings)
export default function Settings() {
    const { t } = useTranslation();
    const { user: authUser } = useAuth();
    const [activeTab, setActiveTab] = useState('general');
    const [currentUser, setCurrentUser] = useState(authUser ?? null);
    const [userLoadState, setUserLoadState] = useState(authUser ? 'ready' : 'loading');
    // Backup State
    const [backupStatus, setBackupStatus] = useState({ connected: false, loading: true });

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
        const query = new URLSearchParams(window.location.search);
        const status = query.get('backup_status') || query.get('status');
        const detail = query.get('detail');
        const tabParam = query.get('tab');
        if (status === 'success') {
            toast.success(t('backup.oauth_success'));
            window.history.replaceState({}, document.title, window.location.pathname);
            setActiveTab('backup');
        } else if (status === 'error') {
            toast.error(detail || t('backup.oauth_error'));
            window.history.replaceState({}, document.title, window.location.pathname);
            setActiveTab('backup');
        } else if (tabParam) {
            setActiveTab(tabParam);
        }
    }, [t]);

    useEffect(() => {
        checkBackupConnection();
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
        setUserLoadState((previous) => (previous === 'ready' ? previous : 'loading'));
        try {
            const res = await getMe();
            setCurrentUser(res.data);
            setUserLoadState('ready');
        } catch (err) {
            logger.error('Failed to load user info', err);
            setUserLoadState('error');
        }
    };
    const tabs = useMemo(() => [
        { id: 'general', label: t('settings.tabs.general'), icon: User },
        { id: 'subscription', label: t('settings.tabs.subscription'), icon: CreditCard },
        { id: 'services', label: t('settings.tabs.services'), icon: List }, // Combined Tab
        { id: 'rx', label: t('settings.tabs.rx'), icon: Printer },
        { id: 'backup', label: t('settings.tabs.backup'), icon: Database },
        { id: 'pwa', label: t('settings.tabs.pwa'), icon: Info },
    ], [t]);
    return (
        <div className="mx-auto max-w-7xl space-y-6 p-4 sm:p-6">
            <PageHeader
                title={t('settings.title')}
                subtitle={t('nav.settings', 'Manage your application preferences')}
                icon={SettingsIcon}
                breadcrumbs={[
                    { label: t('nav.home', 'Home'), icon: Home, path: '/' },
                    { label: t('settings.title') }
                ]}
            />
            <div className="flex flex-col gap-6 md:flex-row">
                <div className="w-full shrink-0 space-y-4 md:w-64">
                    <TabGroup
                        variant="vertical"
                        tabs={tabs}
                        activeTab={activeTab}
                        onChange={setActiveTab}
                    />
                </div>
                {/* Main Content Area */}
                <div className="min-w-0 flex-1">
                    <div className="min-h-[600px] rounded-card border border-border bg-surface p-5 sm:p-6">
                        {/* Tab Title */}
                        <div className="mb-6 border-b border-border pb-4">
                            <h2 className="text-xl font-bold text-text-primary sm:text-2xl">
                                {tabs.find(tab => tab.id === activeTab)?.label}
                            </h2>
                            <p className="mt-1 text-sm text-text-secondary">
                                {activeTab === 'general' && t('settings.headers.general')}
                                {activeTab === 'subscription' && t('settings.headers.subscription')}
                                {activeTab === 'services' && t('settings.headers.services')}
                                {activeTab === 'rx' && t('settings.headers.rx')}
                                {activeTab === 'backup' && t('settings.headers.backup')}
                                {activeTab === 'pwa' && t('settings.headers.pwa')}
                            </p>
                        </div>
                        {/* TAB CONTENT */}
                        {activeTab === 'general' && (
                            <>
                                {userLoadState === 'error' && (
                                    <div
                                        role="alert"
                                        className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-control border border-danger/20 bg-danger/10 px-4 py-3 text-sm text-danger"
                                    >
                                        <span>{t('settings.general.load_error')}</span>
                                        <button
                                            type="button"
                                            onClick={loadUserInfo}
                                            className="rounded-control border border-danger/20 bg-surface px-3 py-1.5 text-xs font-bold text-danger transition-colors hover:bg-surface-hover"
                                        >
                                            {t('settings.general.retry')}
                                        </button>
                                    </div>
                                )}
                                {userLoadState === 'loading' && !currentUser ? (
                                    <div role="status" className="py-10 text-center text-sm text-text-secondary">
                                        {t('settings.general.loading')}
                                    </div>
                                ) : (
                                    <GeneralSettings
                                        currentUser={currentUser}
                                        loadUserInfo={loadUserInfo}
                                        setMessage={handleMessage}
                                    />
                                )}
                            </>
                        )}
                        {activeTab === 'subscription' && (
                            <SubscriptionSettings
                                currentUser={currentUser}
                            />
                        )}
                        {activeTab === 'services' && (
                            <ServicesSettings
                                setMessage={handleMessage}
                            />
                        )}
                        {activeTab === 'rx' && (
                            <RxSettings
                                setMessage={handleMessage}
                            />
                        )}
                        {activeTab === 'backup' && (
                            <BackupSettings
                                backupStatus={backupStatus}
                                refreshBackupStatus={checkBackupConnection}
                                currentUser={currentUser}
                                setMessage={handleMessage}
                                loadUserInfo={loadUserInfo}
                            />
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
