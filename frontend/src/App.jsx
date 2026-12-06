import { Routes, Route, useLocation, Navigate } from 'react-router-dom';
import logger from '@/utils/logger';
import { useEffect, useState, useSyncExternalStore, Suspense, lazy } from 'react';
import { useTranslation } from 'react-i18next';
// Auth
import AuthProvider from '@/auth/AuthProvider';
import { useAuth } from '@/auth/useAuth';
import ProtectedRoute from '@/auth/ProtectedRoute';
import { resolvePostLoginPath } from '@/auth/postLoginRedirect';
import ToastProvider from '@/shared/ui/ToastProvider';
import { isLocalEdition } from '@/local/edition';
import { api } from '@/api';
// Components
import LoadingSpinner from '@/shared/ui/LoadingSpinner';
import { ProceduresProvider } from '@/shared/context/ProceduresContext';
import { RoutePerfDiagnostics } from '@/utils/perfDiagnostics';
const Layout = lazy(() => import('@/layouts/Layout'));
import BackgroundWrapper from '@/shared/ui/BackgroundWrapper';
import RootErrorBoundary from '@/shared/ui/ErrorBoundary';
import GlobalErrorFallback from '@/shared/ui/GlobalErrorFallback';
// React Query for data caching
import { QueryClientProvider } from '@tanstack/react-query';
import {
    getSessionQueryClient,
    sessionQueryClientVersion,
    setQueryClientOwner,
    subscribeToSessionQueryClient,
} from '@/lib/queryClient';
import { useAuthStore } from '@/store/auth.store';
import { useTenantStore } from '@/store/tenant.store';
import { useEditionStore } from '@/store/edition.store';
import { MotionProvider } from '@/lib/motion';
// Lazy load pages
const Dashboard = lazy(() => import('./pages/Dashboard'));
const Patients = lazy(() => import('./pages/Patients'));
const Appointments = lazy(() => import('./pages/Appointments'));
const PatientDetails = lazy(() => import('./pages/PatientDetails'));
const Login = lazy(() => import('./pages/Login'));
const Settings = lazy(() => import('./pages/Settings'));
const UsersManager = lazy(() => import('./pages/UsersManager'));
const Labs = lazy(() => import('./pages/Labs'));
const ForgotPassword = lazy(() => import('./pages/ForgotPassword'));
const ResetPassword = lazy(() => import('./pages/ResetPassword'));
const PrintInvoice = lazy(() => import('./pages/PrintInvoice'));
const PrintRx = lazy(() => import('./pages/PrintRx'));
const RegisterClinic = lazy(() => import('./pages/RegisterClinic'));
const AIStatsPage = lazy(() => import('./pages/admin/AIStatsPage'));
const Support = lazy(() => import('./pages/Support'));
const UserProfile = lazy(() => import('./pages/UserProfile'));
const Terms = lazy(() => import('./pages/Terms'));
const Privacy = lazy(() => import('./pages/Privacy'));
const NotFound = lazy(() => import('./pages/NotFound'));
const Unauthorized = lazy(() => import('./pages/Unauthorized'));
const Inventory = lazy(() => import('./pages/Inventory'));
const ActivatePage = lazy(() => import('@/local/ActivatePage'));
const SetupWizardPage = lazy(() => import('@/local/SetupWizardPage'));
const ClinicalChartWorkspace = import.meta.env.DEV
    ? lazy(() => import('@/features/clinical-chart/ClinicalChartWorkspace'))
    : null;
// Finance V2 Pages
const FinanceLayout = lazy(() => import('@/features/finance/FinanceLayout'));
import FinanceIndexRedirect from '@/features/finance/FinanceIndexRedirect';
import LegacyFinanceRedirect from '@/features/finance/LegacyFinanceRedirect';
const OverviewPage = lazy(() => import('@/features/finance/pages/OverviewPage'));
const PatientAccountsPage = lazy(() => import('@/features/finance/pages/PatientAccountsPage'));
const CashMovementsLayout = lazy(() => import('@/features/finance/pages/CashMovementsLayout'));
const PaymentsPage = lazy(() => import('@/features/finance/pages/PaymentsPage'));
const ExpensesPage = lazy(() => import('@/features/finance/pages/ExpensesPage'));
const ActivityPage = lazy(() => import('@/features/finance/pages/ActivityPage'));
const TeamLayout = lazy(() => import('@/features/finance/pages/TeamLayout'));
const DoctorsPage = lazy(() => import('@/features/finance/pages/DoctorsPage'));
const DoctorDetailPage = lazy(() => import('@/features/finance/pages/DoctorDetailPage'));
const PayrollPage = lazy(() => import('@/features/finance/pages/PayrollPage'));
const ReportsPage = lazy(() => import('@/features/finance/pages/ReportsPage'));
// New Admin Pages
const AdminOverview = lazy(() => import('./pages/admin/Overview'));
const AdminTenants = lazy(() => import('./pages/admin/TenantsPage'));
const AdminUsers = lazy(() => import('./pages/admin/UsersPage'));
const AdminFinance = lazy(() => import('./pages/admin/FinancePage'));
const AdminComms = lazy(() => import('./pages/admin/CommunicationsPage'));
const AdminSystem = lazy(() => import('./pages/admin/SystemPage'));
const SystemLogs = lazy(() => import('./pages/admin/SystemLogs'));
const PriceLists = lazy(() => import('./pages/admin/PriceLists'));
const InsuranceProviders = lazy(() => import('./pages/admin/InsuranceProviders'));
const WorkflowTemplateList = lazy(() => import('@/features/templates/WorkflowTemplateList'));
// Stores
import { useUIStore } from '@/store/ui.store';
import ImpersonationBar from '@/components/common/ImpersonationBar';
import { InstallPrompt } from '@/components/InstallPrompt';
import NetworkStatusBanner from '@/shared/ui/NetworkStatusBanner';
import { BUILD_INFO } from '@/config/buildInfo';

function AppRoutes() {
    const localEdition = isLocalEdition();
    const { isAuthenticated, isBooting, user } = useAuth();
    const capabilities = useEditionStore((state) => state.capabilities);
    const fetchEditionInfo = useEditionStore((state) => state.fetchEditionInfo);
    const location = useLocation();
    const { darkMode, setDarkMode, toggleDarkMode } = useUIStore();
    const { i18n } = useTranslation();
    const [setupCompleted, setSetupCompleted] = useState(localEdition ? null : true);

    useEffect(() => {
        fetchEditionInfo();
    }, [fetchEditionInfo]);

    useEffect(() => {
        if (!localEdition) return undefined;
        let cancelled = false;
        api.get('/api/v1/local/setup/status')
            .then((res) => {
                if (cancelled) return;
                const data = res.data?.data ?? res.data;
                setSetupCompleted(Boolean(data?.setup_completed));
            })
            .catch(() => {
                if (!cancelled) setSetupCompleted(true);
            });
        return () => {
            cancelled = true;
        };
    }, [localEdition, location.pathname]);

    useEffect(() => {
        logger.log(`[DENTIX] Build: ${BUILD_INFO.shaShort || 'unknown'} env=${BUILD_INFO.environment || 'unknown'} at=${BUILD_INFO.builtAt || 'n/a'}`);
    }, []);

    useEffect(() => {
        if (!isBooting) {
            logger.log(`[ROUTER] Navigation detected: ${location.pathname} (Authenticated: ${isAuthenticated})`);
        }
    }, [location.pathname, isAuthenticated, isBooting]);

    useEffect(() => {
        const activeLang = (i18n.resolvedLanguage || i18n.language || 'ar').startsWith('ar') ? 'ar' : 'en';
        document.documentElement.dir = activeLang === 'ar' ? 'rtl' : 'ltr';
        document.documentElement.lang = activeLang;
    }, [i18n.language, i18n.resolvedLanguage]);

    useEffect(() => {
        const storedTheme = localStorage.getItem('theme');
        if (storedTheme === 'dark') {
            setDarkMode(true);
        } else {
            setDarkMode(false);
        }
    }, [setDarkMode]);

    if (import.meta.env.DEV && location.pathname === '/clinical-chart/demo' && ClinicalChartWorkspace) {
        return (
            <Suspense fallback={<LoadingSpinner />}>
                <ClinicalChartWorkspace />
            </Suspense>
        );
    }

    if (isBooting) {
        return <LoadingSpinner />;
    }

    if (!isAuthenticated) {
        const needsSetup = localEdition && setupCompleted === false;
        return (
            <>
                <ImpersonationBar />
                <BackgroundWrapper />
                <NetworkStatusBanner />
                <Suspense fallback={<LoadingSpinner />}>
                    <Routes>
                        {localEdition && (
                            <Route path="/setup" element={<SetupWizardPage onFinished={() => setSetupCompleted(true)} />} />
                        )}
                        <Route path="/" element={needsSetup ? <Navigate to="/setup" replace /> : <Login isDarkMode={darkMode} toggleDarkMode={toggleDarkMode} />} />
                        <Route path="/login" element={needsSetup ? <Navigate to="/setup" replace /> : <Login isDarkMode={darkMode} toggleDarkMode={toggleDarkMode} />} />
                        {capabilities.self_registration && (
                            <Route path="/register" element={<RegisterClinic isDarkMode={darkMode} />} />
                        )}
                        {capabilities.forgot_password_email && (
                            <>
                                <Route path="/forgot-password" element={<ForgotPassword />} />
                                <Route path="/reset-password" element={<ResetPassword />} />
                            </>
                        )}
                        <Route path="/terms" element={<Terms />} />
                        <Route path="/privacy" element={<Privacy />} />
                        <Route path="*" element={needsSetup ? <Navigate to="/setup" replace /> : <Login isDarkMode={darkMode} toggleDarkMode={toggleDarkMode} />} />
                    </Routes>
                </Suspense>
            </>
        );
    }

    if (localEdition && setupCompleted === false && location.pathname !== '/setup') {
        return <Navigate to="/setup" replace />;
    }

    const postLoginTarget = resolvePostLoginPath(user?.role, location.state?.from);

    return (
        <ProceduresProvider>
            <>
                <RoutePerfDiagnostics />
                <ImpersonationBar />
                <BackgroundWrapper />
                <NetworkStatusBanner />
                <Suspense fallback={<LoadingSpinner />}>
                    <Routes>
                        <Route path="/login" element={<Navigate to={postLoginTarget} replace />} />
                        {localEdition && (
                            <Route path="/setup" element={<SetupWizardPage onFinished={() => setSetupCompleted(true)} />} />
                        )}
                        {capabilities.self_registration && (
                            <Route path="/register" element={<Navigate to={user?.role === 'super_admin' ? '/admin' : '/'} replace />} />
                        )}
                        <Route path="/print/invoice/:id" element={<PrintInvoice />} />
                        <Route path="/print/rx/:id" element={<PrintRx />} />
                        <Route element={
                            <RootErrorBoundary fallback={<GlobalErrorFallback />}>
                                <Layout />
                            </RootErrorBoundary>
                        }>
                            <Route path="/" element={<Dashboard />} />
                            {/* /dashboard is used by ErrorBoundary, impersonation
                                exit and TenantsPage; it must resolve to the app home. */}
                            <Route path="/dashboard" element={<Navigate to="/" replace />} />
                            <Route path="/unauthorized" element={<Unauthorized />} />
                            <Route path="/patients" element={<Patients />} />
                            <Route path="/patients/:id" element={<PatientDetails />} />
                            <Route path="/appointments" element={<Appointments />} />
                            <Route path="/appointments/follow-ups" element={<Navigate to="/appointments?view=follow-ups" replace />} />
                            <Route path="/follow-ups" element={<Navigate to="/appointments?view=follow-ups" replace />} />
                            <Route path="/inventory" element={<Inventory />} />

                            {/* Legacy top-level Finance links remain compatibility-only. */}
                            <Route path="/billing" element={<LegacyFinanceRedirect to="/finance/overview" />} />
                            <Route path="/billing/*" element={<LegacyFinanceRedirect to="/finance/overview" />} />
                            <Route path="/expenses" element={<LegacyFinanceRedirect to="/finance/cash-movements/expenses" />} />
                            <Route path="/expenses/*" element={<LegacyFinanceRedirect to="/finance/cash-movements/expenses" />} />

                            <Route
                                path="/finance"
                                element={
                                    <ProtectedRoute allowedRoles={['admin', 'super_admin', 'manager', 'accountant', 'receptionist', 'doctor']}>
                                        <FinanceLayout />
                                    </ProtectedRoute>
                                }
                            >
                                <Route index element={<FinanceIndexRedirect />} />
                                <Route path="overview" element={<OverviewPage />} />
                                <Route path="patient-accounts" element={<PatientAccountsPage />} />
                                <Route path="patient-accounts/:patientId" element={<PatientAccountsPage />} />

                                <Route path="cash-movements" element={<CashMovementsLayout />}>
                                    <Route path="payments" element={<PaymentsPage />} />
                                    <Route path="expenses" element={<ExpensesPage />} />
                                    <Route path="activity" element={<ActivityPage />} />
                                </Route>

                                <Route path="team" element={<TeamLayout />}>
                                    <Route path="doctors" element={<DoctorsPage />} />
                                    <Route path="doctors/:doctorId" element={<DoctorDetailPage />} />
                                    <Route path="payroll" element={<PayrollPage />} />
                                </Route>

                                <Route path="reports" element={<ReportsPage />} />

                                {/* PR5 compatibility routes: bookmarks normalize without duplicating screens. */}
                                <Route path="payments" element={<LegacyFinanceRedirect to="/finance/cash-movements/payments" />} />
                                <Route path="expenses" element={<LegacyFinanceRedirect to="/finance/cash-movements/expenses" />} />
                                <Route path="activity" element={<LegacyFinanceRedirect to="/finance/cash-movements/activity" />} />
                                <Route path="compensation" element={<LegacyFinanceRedirect to="/finance/team" />} />
                                <Route path="compensation/doctors" element={<LegacyFinanceRedirect to="/finance/team/doctors" />} />
                                <Route
                                    path="compensation/doctors/:doctorId"
                                    element={<LegacyFinanceRedirect to={({ doctorId }) => `/finance/team/doctors/${doctorId}`} />}
                                />
                                <Route path="compensation/payroll" element={<LegacyFinanceRedirect to="/finance/team/payroll" />} />
                            </Route>

                            <Route path="/labs" element={
                                <ProtectedRoute allowedRoles={['admin', 'super_admin']}>
                                    <Labs />
                                </ProtectedRoute>
                            } />
                            <Route path="/analytics" element={
                                <ProtectedRoute allowedRoles={['admin', 'super_admin']}>
                                    <LegacyFinanceRedirect to="/finance/reports" />
                                </ProtectedRoute>
                            } />
                            <Route path="/analytics/*" element={
                                <ProtectedRoute allowedRoles={['admin', 'super_admin']}>
                                    <LegacyFinanceRedirect to="/finance/reports" />
                                </ProtectedRoute>
                            } />
                            <Route path="/users" element={
                                <ProtectedRoute allowedRoles={['admin', 'super_admin']}>
                                    <UsersManager />
                                </ProtectedRoute>
                            } />
                            <Route path="/settings" element={
                                <ProtectedRoute allowedRoles={['admin', 'super_admin']}>
                                    <Settings />
                                </ProtectedRoute>
                            } />
                            <Route path="/settings/price-lists" element={
                                <ProtectedRoute allowedRoles={['admin', 'super_admin']}>
                                    <PriceLists />
                                </ProtectedRoute>
                            } />
                            <Route path="/settings/insurance" element={
                                <ProtectedRoute allowedRoles={['admin', 'super_admin']}>
                                    <InsuranceProviders />
                                </ProtectedRoute>
                            } />
                            <Route path="/settings/workflow-templates" element={
                                <ProtectedRoute allowedRoles={['admin', 'super_admin', 'doctor']}>
                                    <WorkflowTemplateList />
                                </ProtectedRoute>
                            } />
                            {capabilities.super_admin && (
                                <>
                                    <Route path="/admin" element={
                                        <ProtectedRoute allowedRoles={['super_admin']}>
                                            <AdminOverview />
                                        </ProtectedRoute>
                                    } />
                                    <Route path="/admin/tenants" element={
                                        <ProtectedRoute allowedRoles={['super_admin']}>
                                            <AdminTenants />
                                        </ProtectedRoute>
                                    } />
                                    <Route path="/admin/users" element={
                                        <ProtectedRoute allowedRoles={['super_admin']}>
                                            <AdminUsers />
                                        </ProtectedRoute>
                                    } />
                                    <Route path="/admin/finance" element={
                                        <ProtectedRoute allowedRoles={['super_admin']}>
                                            <AdminFinance />
                                        </ProtectedRoute>
                                    } />
                                    <Route path="/admin/messages" element={
                                        <ProtectedRoute allowedRoles={['super_admin']}>
                                            <AdminComms />
                                        </ProtectedRoute>
                                    } />
                                    <Route path="/admin/settings" element={
                                        <ProtectedRoute allowedRoles={['super_admin']}>
                                            <AdminSystem />
                                        </ProtectedRoute>
                                    } />
                                    <Route path="/admin/system/logs" element={
                                        <ProtectedRoute allowedRoles={['super_admin']}>
                                            <SystemLogs />
                                        </ProtectedRoute>
                                    } />
                                    <Route path="/ai/stats" element={
                                        <ProtectedRoute allowedRoles={['super_admin']}>
                                            <AIStatsPage />
                                        </ProtectedRoute>
                                    } />
                                </>
                            )}
                            <Route path="/terms" element={<Terms />} />
                            <Route path="/privacy" element={<Privacy />} />
                            <Route path="/support" element={<Support />} />
                            <Route path="/profile" element={<UserProfile />} />
                            {isLocalEdition() && (
                                <Route path="/activate" element={
                                    <ProtectedRoute allowedRoles={['admin']}>
                                        <ActivatePage />
                                    </ProtectedRoute>
                                } />
                            )}
                            <Route path="*" element={<NotFound />} />
                        </Route>
                    </Routes>
                </Suspense>
            </>
        </ProceduresProvider>
    );
}

// Rotate the cache synchronously with session identity. In-flight callbacks
// still hold the old client, so they cannot restore data for the next owner.
function syncQueryClientOwner() {
    const { tenant, entitlements } = useTenantStore.getState();
    const { user } = useAuthStore.getState();
    setQueryClientOwner(user, tenant?.id ?? user?.tenant_id ?? entitlements?.tenant_id);
}

useAuthStore.subscribe(syncQueryClientOwner);
useTenantStore.subscribe(syncQueryClientOwner);
syncQueryClientOwner();

export default function App() {
    const queryClient = useSyncExternalStore(subscribeToSessionQueryClient, getSessionQueryClient);
    return (
        <RootErrorBoundary>
            <QueryClientProvider client={queryClient}>
                <AuthProvider>
                    <MotionProvider key={sessionQueryClientVersion}>
                        <ToastProvider />
                        <AppRoutes />
                        {!isLocalEdition() && <InstallPrompt />}
                    </MotionProvider>
                </AuthProvider>
            </QueryClientProvider>
        </RootErrorBoundary>
    );
}
