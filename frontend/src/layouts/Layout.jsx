import { useEffect, Suspense, lazy, useCallback, useRef, useState } from 'react';
import logger from '@/utils/logger';
import { motion } from '@/lib/motion';
import { useLocation, Link, useNavigate, Outlet } from 'react-router-dom';
import {
    Home,
    Banknote,
    Calendar,
    Menu,
    Settings as SettingsIcon,
    Package,
    Globe,
    LogOut,
    Shield,
    Sun,
    Moon,
    FlaskConical,
    Brain,
    HelpCircle,
    AlertTriangle,
    Building2,
    ChevronRight,
    ChevronLeft,
    UserCog,
    Users2,
    User,
    Search
} from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useHotkeys } from 'react-hotkeys-hook';
import { useAuth } from '@/auth/useAuth';
import GlobalSearch from '@/shared/ui/GlobalSearch';
import LoadingSpinner from '@/shared/ui/LoadingSpinner';
import NotificationBell from '@/shared/ui/NotificationBell';
import GlobalBanner from '@/shared/ui/GlobalBanner';
import SubscriptionBanner from '@/shared/ui/SubscriptionBanner';
import CommandPalette from '@/shared/ui/CommandPalette';
import SuperAdminCommandPalette from '@/features/admin/SuperAdmin/SuperAdminCommandPalette';
import { usePatients, usePrefetchPatients } from '@/hooks/usePatients';
import { useAppointments, usePrefetchAppointments } from '@/hooks/useAppointments';
import { usePrefetchDashboard } from '@/hooks/useDashboard';
import Tooltip from '@/shared/ui/Tooltip';
import KeyboardShortcutsModal from '@/shared/ui/modals/KeyboardShortcutsModal';
import ErrorBoundary from '@/shared/ui/ErrorBoundary';
import GlobalErrorFallback from '@/shared/ui/GlobalErrorFallback';
import { useUIStore } from '@/store/ui.store';
import { useTenantStore } from '@/store/tenant.store';
import { useTenantEntitlements } from '@/hooks/useTenantEntitlements';
import AssistantRouteContextSync from '@/features/ai/AssistantRouteContextSync';
import { API_URL } from '@/api';
import { shouldLoadCommandPaletteData } from './layoutDataPolicy';

const AIChat = lazy(() => import('@/features/ai/AIChat'));
const DESKTOP_BREAKPOINT = 1024;

const Layout = () => {
    const location = useLocation();
    const navigate = useNavigate();
    const { t, i18n } = useTranslation();
    const { sidebarOpen, setSidebarOpen, darkMode: isDarkMode, toggleDarkMode } = useUIStore();
    const { tenant, hasFeature } = useTenantStore();
    const { entitlements } = useTenantEntitlements();
    const { user: currentUser, logout } = useAuth();
    const hasAIAssistant = hasFeature('AI_ASSISTANT');
    const [logoError, setLogoError] = useState(false);
    const [isSidebarCollapsed, setIsSidebarCollapsed] = useState(false);
    const [isDesktop, setIsDesktop] = useState(() => typeof window !== 'undefined' && window.innerWidth >= DESKTOP_BREAKPOINT);
    const [isCommandPaletteOpen, setIsCommandPaletteOpen] = useState(false);
    const [isShortcutsOpen, setIsShortcutsOpen] = useState(false);
    const menuButtonRef = useRef(null);
    const previousSidebarOpenRef = useRef(sidebarOpen);

    const role = currentUser?.role || 'doctor';
    const isAdmin = role === 'admin';
    const isSuperAdmin = role === 'super_admin';

    useEffect(() => {
        logger.log(`[LAYOUT] Rendering Layout (Path: ${location.pathname})`);
        if (!isDesktop) setSidebarOpen(false);
    }, [location.pathname, isDesktop, setSidebarOpen]);

    useEffect(() => {
        const handleResize = () => {
            const nextIsDesktop = window.innerWidth >= DESKTOP_BREAKPOINT;
            setIsDesktop(nextIsDesktop);
            setSidebarOpen(nextIsDesktop);
        };
        window.addEventListener('resize', handleResize);
        handleResize();
        return () => window.removeEventListener('resize', handleResize);
    }, [setSidebarOpen]);

    useEffect(() => {
        if (isDesktop || !sidebarOpen) return undefined;
        const previousOverflow = document.body.style.overflow;
        document.body.style.overflow = 'hidden';
        return () => {
            document.body.style.overflow = previousOverflow;
        };
    }, [isDesktop, sidebarOpen]);

    useEffect(() => {
        const wasOpen = previousSidebarOpenRef.current;
        previousSidebarOpenRef.current = sidebarOpen;
        if (!isDesktop && wasOpen && !sidebarOpen) {
            menuButtonRef.current?.focus?.({ preventScroll: true });
        }
    }, [isDesktop, sidebarOpen]);

    const loadCommandPaletteData = shouldLoadCommandPaletteData({
        isOpen: isCommandPaletteOpen,
        isSuperAdmin,
    });
    const { data: patientsData } = usePatients({ enabled: loadCommandPaletteData });
    const { data: appointmentsData } = useAppointments({ enabled: loadCommandPaletteData });
    const patients = patientsData || [];
    const appointments = appointmentsData || [];

    useHotkeys('g+p', () => navigate('/patients'), { preventDefault: true });
    useHotkeys('g+a', () => navigate('/appointments'), { preventDefault: true });
    useHotkeys('g+b', () => navigate('/finance'), { preventDefault: true });
    useHotkeys('g+d', () => navigate('/'), { preventDefault: true });
    useHotkeys('g+s', () => navigate('/settings'), { preventDefault: true });
    useHotkeys('g+i', () => navigate('/inventory'), { preventDefault: true });

    useEffect(() => {
        const handleKeyDown = (event) => {
            if ((event.metaKey || event.ctrlKey) && event.key === 'k') {
                event.preventDefault();
                setIsCommandPaletteOpen(prev => !prev);
            }
            if (event.key === '?' && !['INPUT', 'TEXTAREA'].includes(event.target.tagName)) {
                event.preventDefault();
                setIsShortcutsOpen(true);
            }
        };
        window.addEventListener('keydown', handleKeyDown);
        return () => window.removeEventListener('keydown', handleKeyDown);
    }, []);

    useEffect(() => {
        if (isSuperAdmin && location.pathname === '/') {
            navigate('/admin', { replace: true });
        }
    }, [isSuperAdmin, location.pathname, navigate]);

    let navItems = [];
    if (isSuperAdmin) {
        navItems = [
            { icon: Shield, label: t('sidebar.dashboard', 'لوحة التحكم'), path: '/admin' },
            { icon: Building2, label: t('sidebar.clinics', 'العيادات والمستأجرين'), path: '/admin/tenants' },
            { icon: UserCog, label: t('sidebar.users', 'إدارة المستخدمين'), path: '/admin/users' },
            { icon: Banknote, label: t('sidebar.finance', 'المالية والفوترة'), path: '/admin/finance' },
            { icon: HelpCircle, label: t('sidebar.support_inbox', 'صندوق الدعم'), path: '/admin/messages' },
            { icon: Brain, label: t('sidebar.ai', 'الذكاء الاصطناعي'), path: '/ai/stats' },
            { icon: AlertTriangle, label: t('sidebar.error_log', 'سجل الأخطاء'), path: '/admin/system/logs' },
            { icon: SettingsIcon, label: t('sidebar.settings', 'إعدادات النظام'), path: '/admin/settings' },
        ];
    } else {
        navItems = [
            { icon: Home, label: t('sidebar.dashboard'), path: '/' },
            { icon: Calendar, label: t('sidebar.appointments'), path: '/appointments' },
            { icon: Users2, label: t('sidebar.patients'), path: '/patients' },
            { icon: Package, label: t('sidebar.inventory'), path: '/inventory' },
        ];

        let hasLabPermission = isAdmin;
        if (!isAdmin && currentUser?.permissions) {
            try {
                const perms = typeof currentUser.permissions === 'string'
                    ? JSON.parse(currentUser.permissions)
                    : currentUser.permissions;
                if (Array.isArray(perms) && perms.includes('manage_lab')) hasLabPermission = true;
            } catch {
                // Preserve current behavior when legacy permission payloads are malformed.
            }
        }
        if (hasLabPermission && hasFeature('LABORATORIES')) {
            navItems.push({ icon: FlaskConical, label: t('sidebar.labs'), path: '/labs' });
        }

        const canAccessFinance = isAdmin || role === 'manager' || role === 'accountant' || role === 'receptionist' || role === 'doctor';
        if (canAccessFinance) {
            navItems.push({ icon: Banknote, label: t('sidebar.finance', 'المالية'), path: '/finance' });
        }

        if (isAdmin) {
            navItems.push(
                { icon: UserCog, label: t('sidebar.users'), path: '/users' },
                { icon: SettingsIcon, label: t('sidebar.settings'), path: '/settings' },
            );
        }
    }

    const getSubscriptionStatus = () => {
        if (entitlements) {
            const status = entitlements.effective_subscription_status;
            if (status === 'EXPIRED' || (entitlements.is_past_end && !entitlements.is_in_grace)) {
                return { text: t('sidebar.subscription.expired'), color: 'text-red-600 dark:text-red-400 font-semibold' };
            }
            if (status === 'GRACE' || entitlements.is_in_grace) {
                let graceDays = 0;
                if (entitlements.grace_period_until) {
                    const graceDate = new Date(entitlements.grace_period_until);
                    graceDays = Math.max(0, Math.ceil((graceDate - new Date()) / (1000 * 60 * 60 * 24)));
                }
                return { text: t('sidebar.subscription.grace_period', { count: graceDays }), color: 'text-amber-600 dark:text-amber-400 font-medium' };
            }
            if (status === 'TRIAL' && entitlements.subscription_end_date) {
                const daysLeft = Math.max(0, Math.ceil((new Date(entitlements.subscription_end_date) - new Date()) / (1000 * 60 * 60 * 24)));
                return { text: t('sidebar.subscription.trial_badge', { count: daysLeft, defaultValue: `تجريبي: ${daysLeft} يوم` }), color: 'text-cyan-500 font-bold' };
            }
            if (entitlements.subscription_end_date) {
                const daysLeft = Math.ceil((new Date(entitlements.subscription_end_date) - new Date()) / (1000 * 60 * 60 * 24));
                if (daysLeft === 0) return { text: t('sidebar.subscription.ends_today'), color: 'text-amber-500' };
                if (daysLeft <= 7 && daysLeft > 0) return { text: t('sidebar.subscription.days_left', { count: daysLeft }), color: 'text-amber-500' };
                if (daysLeft > 7) return { text: t('sidebar.subscription.days_left', { count: daysLeft }), color: 'text-text-secondary' };
            }
        }

        if (!tenant?.subscription_end_date) return null;
        const now = new Date();
        const endDate = new Date(tenant.subscription_end_date);
        const daysLeft = Math.ceil((endDate - now) / (1000 * 60 * 60 * 24));

        if (daysLeft < 0) {
            const graceDate = tenant.grace_period_until ? new Date(tenant.grace_period_until) : null;
            if (graceDate && now <= graceDate) {
                const graceDaysLeft = Math.ceil((graceDate - now) / (1000 * 60 * 60 * 24));
                return { text: t('sidebar.subscription.grace_period', { count: graceDaysLeft }), color: 'text-amber-600 dark:text-amber-400 font-medium' };
            }
            return { text: t('sidebar.subscription.expired'), color: 'text-red-600 dark:text-red-400 font-semibold' };
        }
        if (daysLeft === 0) return { text: t('sidebar.subscription.ends_today'), color: 'text-amber-500' };
        if (daysLeft <= 7) return { text: t('sidebar.subscription.days_left', { count: daysLeft }), color: 'text-amber-500' };
        return { text: t('sidebar.subscription.days_left', { count: daysLeft }), color: 'text-text-secondary' };
    };
    const subStatus = getSubscriptionStatus();

    const prefetchPatients = usePrefetchPatients();
    const prefetchAppointments = usePrefetchAppointments();
    const prefetchDashboard = usePrefetchDashboard();
    const handlePrefetch = useCallback((path) => {
        switch (path) {
            case '/':
                prefetchDashboard?.();
                break;
            case '/patients':
                prefetchPatients?.();
                break;
            case '/appointments':
                prefetchAppointments?.();
                break;
            default:
                break;
        }
    }, [prefetchPatients, prefetchAppointments, prefetchDashboard]);

    const sidebarWidthClass = isDesktop && isSidebarCollapsed
        ? 'w-20'
        : 'w-[min(18rem,calc(100vw-1rem))] lg:w-72';

    return (
        <div className="flex h-[100dvh] min-h-0 w-full min-w-0 flex-col bg-background">
            <div className="relative z-drawer shrink-0">
                <GlobalBanner />
                <SubscriptionBanner />
            </div>

            {isSuperAdmin ? (
                <SuperAdminCommandPalette
                    isOpen={isCommandPaletteOpen}
                    onClose={() => setIsCommandPaletteOpen(false)}
                />
            ) : (
                <CommandPalette
                    isOpen={isCommandPaletteOpen}
                    onClose={() => setIsCommandPaletteOpen(false)}
                    patients={patients}
                    appointments={appointments}
                />
            )}
            <KeyboardShortcutsModal
                isOpen={isShortcutsOpen}
                onClose={() => setIsShortcutsOpen(false)}
            />

            <div className="relative flex min-h-0 min-w-0 flex-1">
                {sidebarOpen && !isDesktop && (
                    <button
                        type="button"
                        aria-label={t('common.close_menu', 'Close menu')}
                        className="absolute inset-0 z-40 bg-black/50"
                        onClick={() => setSidebarOpen(false)}
                    />
                )}

                <aside
                    data-sidebar
                    aria-label={t('common.main_navigation', 'Main navigation')}
                    aria-hidden={!isDesktop && !sidebarOpen}
                    className={`
                        absolute inset-y-0 start-0 z-50 flex min-w-0 flex-col border-e border-border bg-surface pt-[env(safe-area-inset-top)] pb-[env(safe-area-inset-bottom)] shadow-high lg:shadow-none
                        transition-[transform,width] duration-300 ease-in-out lg:static lg:translate-x-0
                        ${sidebarOpen ? 'translate-x-0' : 'ltr:-translate-x-full rtl:translate-x-full'}
                        ${sidebarWidthClass}
                    `}
                >
                    <button
                        type="button"
                        onClick={() => setIsSidebarCollapsed(prev => !prev)}
                        aria-label={t('common.toggle_sidebar', 'Toggle Sidebar')}
                        className="absolute -end-3 top-8 z-40 hidden h-7 w-7 items-center justify-center rounded-full border border-border bg-surface text-text-muted transition-colors hover:bg-surface-hover lg:flex rtl:rotate-180"
                    >
                        {isSidebarCollapsed ? <ChevronRight size={16} /> : <ChevronLeft size={16} />}
                    </button>

                    <div className="flex shrink-0 flex-col items-center justify-center border-b border-border p-3 transition-all duration-300 sm:p-4">
                        <div className={`${isDesktop && isSidebarCollapsed ? 'h-10' : 'h-14'} mb-2 flex w-full items-center justify-center overflow-hidden transition-all duration-300`}>
                            {!logoError ? (
                                <img
                                    src={tenant?.logo && tenant.logo !== 'null'
                                        ? (tenant.logo.startsWith('http') || tenant.logo.startsWith('/') ? tenant.logo : `${API_URL}/${tenant.logo}`)
                                        : '/logo.webp'}
                                    alt={t('common.logo')}
                                    onError={(event) => {
                                        if (event.target.src.includes('/logo.webp')) setLogoError(true);
                                        else event.target.src = '/logo.webp';
                                    }}
                                    className="max-h-12 max-w-full object-contain"
                                />
                            ) : (
                                <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-control border border-primary-200/70 bg-primary-50 text-primary-700 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-300">
                                    <Building2 size={isDesktop && isSidebarCollapsed ? 20 : 24} />
                                </div>
                            )}
                        </div>

                        {!(isDesktop && isSidebarCollapsed) && (
                            <div className="flex w-full min-w-0 flex-col items-center">
                                <p
                                    id="sidebar-clinic-name"
                                    className="max-w-full break-words text-center text-sm font-semibold tracking-tight text-text-primary sm:text-base"
                                >
                                    {isSuperAdmin ? t('sidebar.system_admin') : (tenant?.name || t('common.default_clinic_name'))}
                                </p>
                                {tenant && (
                                    <div className="mt-2 text-center text-xs">
                                        <span className={`rounded-full px-2 py-0.5 font-semibold ${tenant.plan === 'premium' ? 'bg-amber-500/15 text-amber-700 dark:text-amber-300' : tenant.plan === 'basic' ? 'bg-primary/10 text-primary-700 dark:text-primary-300' : 'bg-surface-subtle text-text-secondary'}`}>
                                            {tenant.plan === 'premium'
                                                ? t('sidebar.subscription.plan_premium')
                                                : tenant.plan === 'basic'
                                                    ? t('sidebar.subscription.plan_basic')
                                                    : t('sidebar.subscription.plan_trial')}
                                        </span>
                                        {subStatus && <p className={`mt-1 tabular-nums ${subStatus.color}`}>{subStatus.text}</p>}
                                    </div>
                                )}
                            </div>
                        )}
                    </div>

                    <nav className="flex min-h-0 flex-1 flex-col space-y-1 overflow-y-auto overscroll-contain p-3 sm:space-y-1.5 sm:p-4">
                        {navItems.map((item) => {
                            const isActive = location.pathname === item.path || (item.path !== '/' && location.pathname.startsWith(item.path));
                            const Icon = item.icon;
                            const link = (
                                <Link
                                    key={item.path}
                                    id={`nav-${item.path.replace(/\//g, '') || 'dashboard'}`}
                                    to={item.path}
                                    onClick={() => {
                                        if (!isDesktop) setSidebarOpen(false);
                                    }}
                                    onMouseEnter={() => handlePrefetch(item.path)}
                                    onFocus={() => handlePrefetch(item.path)}
                                    className={`relative flex min-h-11 items-center gap-3 rounded-control px-3 py-2.5 transition-colors duration-fast group sm:px-3.5 ${isActive ? 'bg-primary-50 border border-primary-200/80 font-semibold text-primary-800 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-200' : 'border border-transparent font-medium text-text-secondary hover:bg-surface-hover hover:text-text-primary'}`}
                                >
                                    {isActive && <div className="absolute start-0 top-1/2 h-6 w-[3px] -translate-y-1/2 rounded-e-full bg-primary-700 dark:bg-primary-400" />}
                                    <Icon size={20} className="shrink-0" aria-hidden="true" />
                                    {!(isDesktop && isSidebarCollapsed) && <span className="min-w-0 break-words text-sm">{item.label}</span>}
                                </Link>
                            );

                            if (isDesktop && isSidebarCollapsed) {
                                return (
                                    <Tooltip key={item.path} content={item.label} side={i18n.language?.startsWith('ar') ? 'left' : 'right'}>
                                        {link}
                                    </Tooltip>
                                );
                            }
                            return link;
                        })}

                        <div className="mt-auto border-t border-border pt-4">
                            {!(isDesktop && isSidebarCollapsed) && currentUser && (
                                <div className="mb-3 flex min-w-0 items-center gap-3 rounded-control border border-border bg-surface-subtle p-2.5">
                                    <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded-control border border-primary-200/70 bg-primary-50 font-semibold text-primary-800 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-200">
                                        {currentUser.name ? currentUser.name.charAt(0).toUpperCase() : <User size={18} />}
                                    </div>
                                    <div className="min-w-0 flex-1">
                                        <p className="truncate text-sm font-semibold text-text-primary">{currentUser.name || t('sidebar.user')}</p>
                                        <p className="truncate text-xs capitalize text-text-muted">{currentUser.role}</p>
                                    </div>
                                </div>
                            )}

                            <div className={`grid ${isDesktop && isSidebarCollapsed ? 'grid-cols-1 gap-2' : 'grid-cols-2 gap-2.5'} mb-2.5`}>
                                {(() => {
                                    const isArabicUi = (i18n.resolvedLanguage || i18n.language || 'ar').startsWith('ar');
                                    return (
                                        <button
                                            type="button"
                                            onClick={() => i18n.changeLanguage(isArabicUi ? 'en' : 'ar')}
                                            className="flex min-h-11 items-center justify-center gap-1.5 rounded-control bg-surface-subtle text-text-secondary transition-colors duration-fast hover:bg-primary-50 hover:text-primary-700 dark:hover:bg-primary-950/40 dark:hover:text-primary-300"
                                            title={t('common.language')}
                                            aria-label={t('common.language')}
                                        >
                                            <Globe size={18} aria-hidden="true" />
                                            {!(isDesktop && isSidebarCollapsed) && (
                                                <span className="text-xs font-semibold">{isArabicUi ? 'EN' : 'عربي'}</span>
                                            )}
                                        </button>
                                    );
                                })()}
                                <button
                                    type="button"
                                    onClick={toggleDarkMode}
                                    className="flex min-h-11 items-center justify-center rounded-control bg-surface-subtle text-text-secondary transition-colors duration-fast hover:bg-amber-50 hover:text-amber-700 dark:hover:bg-amber-950/40 dark:hover:text-amber-300"
                                    title={isDarkMode ? t('sidebar.mode.light') : t('sidebar.mode.dark')}
                                    aria-label={isDarkMode ? t('sidebar.mode.light') : t('sidebar.mode.dark')}
                                >
                                    {isDarkMode ? <Sun size={18} aria-hidden="true" /> : <Moon size={18} aria-hidden="true" />}
                                </button>
                            </div>

                            <Link
                                to="/support"
                                onClick={() => {
                                    if (!isDesktop) setSidebarOpen(false);
                                }}
                                className={`flex min-h-11 w-full items-center justify-center gap-3 rounded-control px-3.5 py-2.5 transition-colors duration-fast lg:justify-start ${location.pathname === '/support' ? 'bg-primary-50 border border-primary-200/80 font-semibold text-primary-800 dark:bg-primary-950/50 dark:border-primary-800/60 dark:text-primary-200' : 'border border-transparent font-medium text-text-secondary hover:bg-surface-hover hover:text-text-primary'}`}
                            >
                                <HelpCircle size={20} className="shrink-0" aria-hidden="true" />
                                {!(isDesktop && isSidebarCollapsed) && <span className="text-sm">{t('common.help_support')}</span>}
                            </Link>

                            <button
                                type="button"
                                onClick={() => logout()}
                                className="mt-1.5 flex min-h-11 w-full items-center justify-center gap-3 rounded-control px-3.5 py-2.5 font-semibold text-red-600 transition-colors duration-fast hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/30 lg:justify-start"
                            >
                                <LogOut size={20} className="shrink-0" aria-hidden="true" />
                                {!(isDesktop && isSidebarCollapsed) && <span className="text-sm">{t('sidebar.logout')}</span>}
                            </button>

                            {!isAdmin && !isSuperAdmin && !(isDesktop && isSidebarCollapsed) && (
                                <div className="mt-3 rounded-control bg-surface-subtle p-3 text-center">
                                    <p className="text-xs text-text-secondary">{t('sidebar.limited_account')}</p>
                                </div>
                            )}
                        </div>
                    </nav>
                </aside>

                <div className="flex min-h-0 min-w-0 flex-1 flex-col bg-background">
                    <header className="sticky top-0 z-30 flex min-h-16 shrink-0 items-center gap-2 border-b border-border bg-surface pb-2 ps-2.5 pe-2.5 pt-[max(0.5rem,env(safe-area-inset-top))] sm:ps-4 sm:pe-4 md:ps-6 md:pe-6 lg:ps-8 lg:pe-8">
                        <div className="flex min-w-0 shrink items-center gap-1.5 lg:hidden sm:gap-2">
                            <button
                                ref={menuButtonRef}
                                type="button"
                                onClick={() => setSidebarOpen(true)}
                                aria-label={t('common.open_menu', 'Open Menu')}
                                aria-expanded={sidebarOpen}
                                className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-control text-text-secondary transition-colors hover:bg-surface-hover active:bg-surface-subtle"
                            >
                                <Menu size={22} aria-hidden="true" />
                            </button>
                            <p className="hidden max-w-[11rem] truncate text-sm font-bold text-text-primary min-[430px]:block sm:max-w-[14rem] sm:text-base" dir="auto">
                                {tenant?.name || currentUser?.tenant?.name || t('common.default_clinic_name')}
                            </p>
                        </div>

                        <div className="mx-auto flex min-w-0 flex-1 items-center justify-end gap-2 sm:max-w-xl sm:gap-3">
                            {isSuperAdmin ? (
                                <button
                                    type="button"
                                    onClick={() => setIsCommandPaletteOpen(true)}
                                    aria-label={t('super_admin.palette.search_placeholder', 'بحث في النظام...')}
                                    className="flex min-h-11 w-full max-w-md items-center justify-between rounded-control border border-border bg-surface-subtle px-4 py-2 text-sm font-medium text-text-muted transition-colors hover:border-border-strong hover:bg-surface cursor-pointer"
                                >
                                    <span className="flex items-center gap-2">
                                        <Search size={18} className="text-text-muted shrink-0" />
                                        <span className="truncate">{t('super_admin.palette.search_placeholder', 'ابحث عن عيادة، مستخدم، أو صفحة إدارية...')}</span>
                                    </span>
                                    <kbd className="hidden sm:inline-flex items-center gap-0.5 rounded-lg border border-border bg-surface px-2 py-0.5 font-mono text-xs font-bold text-text-secondary shrink-0">
                                        <span>Ctrl</span>+<span>K</span>
                                    </kbd>
                                </button>
                            ) : (
                                <GlobalSearch />
                            )}
                            <div className="hidden lg:block">
                                <NotificationBell />
                            </div>
                        </div>
                        <div className="shrink-0 lg:hidden">
                            <NotificationBell />
                        </div>
                    </header>

                    <main className="relative min-h-0 min-w-0 flex-1 overflow-x-hidden overflow-y-auto px-3 pt-4 pb-[max(1rem,env(safe-area-inset-bottom))] sm:px-4 sm:pt-4 lg:px-8 lg:pt-8 lg:pb-[max(2rem,env(safe-area-inset-bottom))]" id="main-content">
                        <ErrorBoundary fallback={<GlobalErrorFallback />}>
                            <Suspense fallback={
                                <div className="flex min-h-[50dvh] items-center justify-center">
                                    <LoadingSpinner variant="page" />
                                </div>
                            }>
                                <motion.div
                                    key={location.pathname}
                                    initial={{ opacity: 0, y: 8 }}
                                    animate={{ opacity: 1, y: 0 }}
                                    transition={{ duration: 0.2, ease: 'easeOut' }}
                                    className="min-h-full min-w-0"
                                >
                                    <Outlet />
                                </motion.div>
                            </Suspense>
                        </ErrorBoundary>
                    </main>

                    <AssistantRouteContextSync />
                    {hasAIAssistant && (
                        <Suspense fallback={null}>
                            <AIChat />
                        </Suspense>
                    )}
                </div>
            </div>
        </div>
    );
};

export default Layout;