import { useState } from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
    Users,
    AlertTriangle,
    Eye,
    Plus,
} from 'lucide-react';
import { exportPatientAccounts } from '@/api/financials';
import { usePatientAccounts } from '../patient-accounts/hooks/usePatientAccounts';
import { useFinancePermissions } from '../useFinancePermissions';
import MetricCard from '../components/MetricCard';
import FilterBar from '../components/FilterBar';
import DataTable from '../components/DataTable';
import Money from '../components/Money';
import ExportCsvButton from '../components/ExportCsvButton';
import PatientStatementDrawer from '../patient-accounts/components/PatientStatementDrawer';
import RecordPaymentModal from '../payments/components/RecordPaymentModal';

/**
 * Patient Accounts & Receivables Page (§11 MASTER_SPEC).
 * The patientId route segment owns statement state so refresh/back/deep links
 * reproduce the same patient account instead of relying on transient React state.
 */
export default function PatientAccountsPage() {
    const { t, i18n } = useTranslation();
    const { patientId: routePatientId } = useParams();
    const location = useLocation();
    const navigate = useNavigate();
    const { canWriteFinance, canExportReports } = useFinancePermissions();

    const {
        items,
        totalCount,
        allTimeOutstanding,
        search,
        fileNumber,
        from,
        to,
        outstandingOnly,
        currentPage,
        pageSize,
        isLoading,
        isError,
        refetch,
        updateSearch,
        updateFilter,
        setPage,
        createPayment,
        isCreating,
    } = usePatientAccounts(20);

    const [selectedPatient, setSelectedPatient] = useState(null);
    const [recordPaymentForPatient, setRecordPaymentForPatient] = useState(null);
    const [isRecordModalOpen, setIsRecordModalOpen] = useState(false);

    const baseRoute = '/finance/patient-accounts';
    const openStatement = (patient) => {
        if (!patient?.patient_id) return;
        setSelectedPatient(patient);
        navigate(
            {
                pathname: `${baseRoute}/${patient.patient_id}`,
                search: location.search,
            },
            { state: { financeStatementFromList: true } },
        );
    };

    const closeStatement = () => {
        setSelectedPatient(null);
        if (location.state?.financeStatementFromList) {
            navigate(-1);
            return;
        }
        navigate(
            { pathname: baseRoute, search: location.search },
            { replace: true },
        );
    };

    const openPaymentFromStatement = (patient) => {
        setSelectedPatient(null);
        setRecordPaymentForPatient(patient);
        setIsRecordModalOpen(true);
        navigate(
            { pathname: baseRoute, search: location.search },
            { replace: true },
        );
    };

    const exportAccounts = () => {
        const params = {
            outstanding_only: outstandingOnly,
            locale: i18n.language?.startsWith('ar') ? 'ar' : 'en',
        };
        if (fileNumber) params.patient_id = fileNumber;
        else if (search?.trim()) params.search = search.trim();
        if (from) params.start_date = from;
        if (to) params.end_date = to;
        return exportPatientAccounts(params);
    };

    const columns = [
        {
            id: 'file_number',
            header: t('patients.file_number', 'رقم الملف'),
            sortable: false,
            width: '100px',
            cell: (row) => (
                <span className="font-mono tabular-nums font-bold text-text-primary">
                    #{row.file_number || row.patient_id}
                </span>
            ),
        },
        {
            id: 'patient_name',
            header: t('patients.patient_name', 'اسم المريض'),
            sortable: false,
            cell: (row) => (
                <div className="space-y-0.5">
                    <button
                        type="button"
                        onClick={() => openStatement(row)}
                        className="block text-start font-bold text-text-primary transition-colors hover:text-primary"
                    >
                        {row.patient_name}
                    </button>
                    {row.patient_phone && (
                        <span className="font-mono tabular-nums text-[11px] text-text-secondary" dir="ltr">
                            {row.patient_phone}
                        </span>
                    )}
                </div>
            ),
        },
        {
            id: 'total_invoiced',
            header: t('finance.metrics.invoiced', 'المحتسب'),
            align: 'end',
            sortable: false,
            cell: (row) => <Money amount={row.total_invoiced} size="sm" />,
        },
        {
            id: 'total_paid',
            header: t('finance.metrics.collected', 'المسدد'),
            align: 'end',
            sortable: false,
            cell: (row) => <Money amount={row.total_paid} tone="positive" size="sm" />,
        },
        {
            id: 'all_time_outstanding',
            header: t('finance.receivables.total_debt', 'المديونية القائمة'),
            align: 'end',
            sortable: false,
            cell: (row) => (
                <Money
                    amount={row.all_time_outstanding}
                    tone={Number(row.all_time_outstanding) > 0 ? 'warning' : 'neutral'}
                    size="sm"
                />
            ),
        },
        {
            id: 'actions',
            header: t('common.actions', 'إجراءات'),
            align: 'end',
            sortable: false,
            cell: (row) => (
                <div className="flex items-center justify-end gap-1.5">
                    <button
                        type="button"
                        onClick={() => openStatement(row)}
                        className="rounded-lg p-1.5 text-text-secondary transition-colors hover:bg-primary/10 hover:text-primary"
                        title={t('finance.receivables.view_statement', 'عرض كشف الحساب')}
                    >
                        <Eye className="h-4 w-4" />
                    </button>
                    {canWriteFinance && row.all_time_outstanding > 0 && (
                        <button
                            type="button"
                            onClick={() => {
                                setRecordPaymentForPatient(row);
                                setIsRecordModalOpen(true);
                            }}
                            className="rounded-lg p-1.5 text-text-secondary transition-colors hover:bg-emerald-500/10 hover:text-emerald-600"
                            title={t('finance.payments.record_btn', 'تسجيل دفعة')}
                        >
                            <Plus className="h-4 w-4" />
                        </button>
                    )}
                </div>
            ),
        },
    ];

    const renderMobileCard = (row) => (
        <div
            key={row.patient_id}
            onClick={() => openStatement(row)}
            className="cursor-pointer space-y-3 rounded-card border border-border bg-card p-4 transition-colors hover:border-primary/30"
        >
            <div className="flex items-center justify-between">
                <div className="space-y-0.5">
                    <span className="font-mono tabular-nums text-xs font-bold text-text-secondary">
                        #{row.file_number || row.patient_id}
                    </span>
                    <p className="text-sm font-bold text-text-primary">{row.patient_name}</p>
                </div>
                <div className="text-end">
                    <span className="block text-[10px] font-semibold text-text-secondary">
                        {t('finance.receivables.total_debt', 'المديونية')}
                    </span>
                    <Money
                        amount={row.all_time_outstanding}
                        tone={Number(row.all_time_outstanding) > 0 ? 'warning' : 'neutral'}
                        size="sm"
                    />
                </div>
            </div>

            <div className="grid grid-cols-2 gap-2 border-t border-border/50 pt-2 text-xs">
                <div>
                    <span className="text-text-secondary">{t('finance.metrics.invoiced', 'المحتسب')}: </span>
                    <Money amount={row.total_invoiced} size="xs" />
                </div>
                <div className="text-end">
                    <span className="text-text-secondary">{t('finance.metrics.collected', 'المسدد')}: </span>
                    <Money amount={row.total_paid} tone="positive" size="xs" />
                </div>
            </div>
        </div>
    );

    return (
        <div className="space-y-6">
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                <MetricCard
                    title={t('finance.obligations.patient_debt', 'إجمالي الديون التراكمية على المرضى')}
                    amount={allTimeOutstanding}
                    scope="all_time"
                    emphasis="hero"
                    tone={Number(allTimeOutstanding) > 0 ? 'warning' : 'neutral'}
                    subtitle={t('finance.receivables.total_clinic_debt_sub', 'مجموع الذمم غير المسددة لجميع المرضى عبر العيادة')}
                    icon={AlertTriangle}
                    isLoading={isLoading}
                />
                <MetricCard
                    title={t('finance.receivables.active_accounts_count', 'إجمالي حسابات المرضى المالية')}
                    amount={totalCount}
                    isCurrency={false}
                    subtitle={t('finance.receivables.active_accounts_sub', 'المرضى الذين يمتلكون سجلات علاجية أو دفعات')}
                    icon={Users}
                    isLoading={isLoading}
                />
            </div>

            <div className="space-y-3">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                    <div className="flex flex-wrap items-center gap-2">
                        <button
                            type="button"
                            onClick={() => updateFilter('all')}
                            className={`rounded-control px-4 py-2 text-xs font-bold transition-colors ${
                                !outstandingOnly
                                    ? 'bg-primary text-white'
                                    : 'border border-border bg-card text-text-secondary hover:text-text-primary'
                            }`}
                        >
                            {t('finance.receivables.filter_all', 'جميع الحسابات')}
                        </button>
                        <button
                            type="button"
                            onClick={() => updateFilter('debtors')}
                            className={`flex items-center gap-1.5 rounded-control border px-4 py-2 text-xs font-bold transition-colors ${
                                outstandingOnly
                                    ? 'border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300'
                                    : 'border-border bg-card text-text-secondary hover:text-text-primary'
                            }`}
                        >
                            <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
                            <span>{t('finance.receivables.filter_debtors', 'المدينون فقط')}</span>
                        </button>
                    </div>

                    {canExportReports && (
                        <ExportCsvButton
                            onExport={exportAccounts}
                            filename="finance-patient-accounts.csv"
                            disabled={isLoading || isError || totalCount === 0}
                            label={t('finance.reports.export_filtered_csv', 'تصدير النتائج المفلترة')}
                        />
                    )}
                </div>

                <FilterBar
                    searchValue={search}
                    onSearchChange={updateSearch}
                    searchPlaceholder={t('finance.receivables.search_placeholder', 'البحث برقم الملف، اسم المريض، أو رقم الهاتف...')}
                    filters={[]}
                    onReset={() => {
                        updateSearch('');
                        updateFilter('all');
                    }}
                />
            </div>

            <DataTable
                columns={columns}
                data={items}
                keyField="patient_id"
                isLoading={isLoading}
                isError={isError}
                onRetry={refetch}
                renderMobileCard={renderMobileCard}
                emptyMessage={
                    outstandingOnly
                        ? t('finance.receivables.no_debtors', 'لا يوجد مرضى عليهم مديونيات قائمة')
                        : t('finance.receivables.no_accounts', 'لا توجد حسابات مرضى مسجلة')
                }
                page={currentPage}
                pageSize={pageSize}
                totalItems={totalCount}
                onPageChange={setPage}
            />

            <PatientStatementDrawer
                patient={selectedPatient}
                patientId={routePatientId}
                from={from}
                to={to}
                isOpen={Boolean(routePatientId)}
                onClose={closeStatement}
                onRecordPayment={openPaymentFromStatement}
            />

            <RecordPaymentModal
                isOpen={isRecordModalOpen}
                initialPatientId={recordPaymentForPatient?.patient_id || recordPaymentForPatient?.id || ''}
                onClose={() => {
                    setIsRecordModalOpen(false);
                    setRecordPaymentForPatient(null);
                }}
                onSubmit={createPayment}
                isSubmitting={isCreating}
            />
        </div>
    );
}
