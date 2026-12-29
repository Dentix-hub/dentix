import { useMemo, useState } from 'react';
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
import DueInstallmentsCard from '@/features/installments/DueInstallmentsCard';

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
        patientId,
        hasInvalidFileNumber,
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

    const resolveRowClinicFile = (row) => {
        if (!row) return null;
        const raw = Object.prototype.hasOwnProperty.call(row, 'clinic_file_number')
            ? row.clinic_file_number
            : row.file_number;
        return raw !== null && raw !== undefined && raw !== '' ? raw : null;
    };

    const formatFileNumberLabel = (row) => {
        const resolved = resolveRowClinicFile(row);
        return resolved !== null ? `#${resolved}` : t('patients.unassigned_file', 'غير مخصص');
    };

    const [selectedPatient, setSelectedPatient] = useState(null);
    const [recordPaymentForPatient, setRecordPaymentForPatient] = useState(null);
    const [isRecordModalOpen, setIsRecordModalOpen] = useState(false);

    const initialPatientForRecordModal = useMemo(() => {
        if (!recordPaymentForPatient) return null;
        const hasCanonicalFile = Object.prototype.hasOwnProperty.call(recordPaymentForPatient, 'clinic_file_number');
        return {
            id: recordPaymentForPatient.patient_id || recordPaymentForPatient.id,
            name: recordPaymentForPatient.patient_name || recordPaymentForPatient.name,
            ...(hasCanonicalFile ? { clinic_file_number: recordPaymentForPatient.clinic_file_number } : {}),
        };
    }, [recordPaymentForPatient]);
    const [sortBy, setSortBy] = useState(null);
    const [sortDirection, setSortDirection] = useState('desc');

    const handleSort = (colId, direction) => {
        setSortBy(colId);
        setSortDirection(direction);
    };

    const hasCreditBalances = useMemo(
        () => (Array.isArray(items) ? items : []).some((row) => Number(row.credit_balance) > 0),
        [items],
    );

    const sortedItems = useMemo(() => {
        if (!sortBy || !Array.isArray(items) || items.length === 0) return items;
        const dir = sortDirection === 'asc' ? 1 : -1;
        return [...items].sort((a, b) => {
            if (sortBy === 'patient_name') {
                return dir * String(a.patient_name || '').localeCompare(
                    String(b.patient_name || ''),
                    i18n.language || undefined,
                    { sensitivity: 'base' },
                );
            }
            const valA = Number(a[sortBy] ?? 0);
            const valB = Number(b[sortBy] ?? 0);
            return dir * (valA - valB);
        });
    }, [items, sortBy, sortDirection, i18n.language]);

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
        if (patientId) params.patient_id = patientId;
        if (fileNumber) params.file_number = fileNumber;
        else if (hasInvalidFileNumber) params.file_number = search;
        else if (search?.trim()) params.search = search.trim();
        if (from) params.start_date = from;
        if (to) params.end_date = to;
        return exportPatientAccounts(params);
    };

    const columns = [
        {
            id: 'patient_name',
            header: t('patients.patient_name', 'اسم المريض'),
            sortable: true,
            cell: (row) => (
                <div className="space-y-0.5">
                    <button
                        type="button"
                        onClick={() => openStatement(row)}
                        className="block text-start font-bold text-text-primary transition-colors hover:text-primary-700 dark:hover:text-primary-400"
                    >
                        {row.patient_name}
                    </button>
                    {row.patient_phone && (
                        <span className="block font-mono tabular-nums text-xs text-text-secondary" dir="ltr">
                            {row.patient_phone}
                        </span>
                    )}
                </div>
            ),
        },
        {
            id: 'file_number',
            header: t('patients.file_number', 'رقم الملف'),
            sortable: false,
            width: '100px',
            cell: (row) => (
                <span className="font-mono tabular-nums font-bold text-text-primary">
                    {formatFileNumberLabel(row)}
                </span>
            ),
        },
        {
            id: 'total_invoiced',
            header: t('finance.metrics.invoiced', 'المحتسب'),
            align: 'end',
            sortable: true,
            cell: (row) => <Money amount={row.total_invoiced} size="sm" />,
        },
        {
            id: 'total_paid',
            header: t('finance.metrics.collected', 'المسدد'),
            align: 'end',
            sortable: true,
            cell: (row) => <Money amount={row.total_paid} tone="positive" size="sm" />,
        },
        {
            id: 'all_time_outstanding',
            header: t('finance.receivables.total_debt', 'المديونية القائمة'),
            align: 'end',
            sortable: true,
            cell: (row) => (
                <Money
                    amount={row.all_time_outstanding}
                    tone={Number(row.all_time_outstanding) > 0 ? 'warning' : 'neutral'}
                    size="sm"
                />
            ),
        },
        ...(hasCreditBalances ? [{
            id: 'credit_balance',
            header: t('finance.receivables.credit_balance', 'رصيد دائن للمريض'),
            align: 'end',
            sortable: true,
            cell: (row) => (
                Number(row.credit_balance) > 0 ? (
                    <span className="inline-flex items-center rounded-full border border-emerald-200 bg-emerald-50 px-2 py-0.5 text-xs font-bold text-emerald-700 dark:border-emerald-900/50 dark:bg-emerald-950/30 dark:text-emerald-300">
                        <Money amount={row.credit_balance} tone="positive" size="xs" />
                    </span>
                ) : (
                    <span className="text-text-muted">—</span>
                )
            ),
        }] : []),
        {
            id: 'actions',
            header: t('common.actions', 'إجراءات'),
            align: 'end',
            sortable: false,
            cell: (row) => (
                <div className="flex items-center justify-end gap-2">
                    <button
                        type="button"
                        onClick={() => openStatement(row)}
                        className="inline-flex h-10 w-10 items-center justify-center rounded-lg text-text-secondary transition-colors hover:bg-primary-50 hover:text-primary-700 dark:hover:bg-primary-950/40 dark:hover:text-primary-300"
                        title={t('finance.receivables.view_statement', 'عرض كشف الحساب')}
                        aria-label={t('finance.receivables.view_statement', 'عرض كشف الحساب')}
                    >
                        <Eye className="h-4 w-4" aria-hidden="true" />
                    </button>
                    {canWriteFinance && row.all_time_outstanding > 0 && (
                        <button
                            type="button"
                            onClick={() => {
                                setRecordPaymentForPatient(row);
                                setIsRecordModalOpen(true);
                            }}
                            className="inline-flex h-10 w-10 items-center justify-center rounded-lg text-text-secondary transition-colors hover:bg-emerald-50 hover:text-emerald-700 dark:hover:bg-emerald-950/40 dark:hover:text-emerald-300"
                            title={t('finance.payments.record_btn', 'تسجيل دفعة')}
                            aria-label={t('finance.payments.record_btn', 'تسجيل دفعة')}
                        >
                            <Plus className="h-4 w-4" aria-hidden="true" />
                        </button>
                    )}
                </div>
            ),
        },
    ];

    const renderMobileCard = (row) => (
        <article
            key={row.patient_id}
            className="space-y-3 rounded-card border border-border bg-card p-4 transition-colors hover:border-primary-300 dark:hover:border-primary-700"
        >
            <div className="flex items-start justify-between gap-2">
                <button
                    type="button"
                    onClick={() => openStatement(row)}
                    className="min-h-11 text-start space-y-0.5 rounded-control focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary-700"
                >
                    <span className="block text-sm font-bold text-text-primary hover:text-primary-700 dark:hover:text-primary-400">
                        {row.patient_name}
                    </span>
                    <span className="block font-mono tabular-nums text-xs font-semibold text-text-secondary">
                        {formatFileNumberLabel(row)}
                    </span>
                </button>
                <div className="text-end shrink-0">
                    <span className="block text-xs font-semibold text-text-secondary">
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

            {Number(row.credit_balance) > 0 && (
                <div className="flex items-center justify-between rounded-control border border-emerald-200 bg-emerald-50/60 px-2.5 py-1.5 text-xs font-semibold text-emerald-800 dark:border-emerald-900/50 dark:bg-emerald-950/30 dark:text-emerald-300">
                    <span>{t('finance.receivables.credit_balance', 'رصيد دائن للمريض')}</span>
                    <Money amount={row.credit_balance} tone="positive" size="xs" />
                </div>
            )}
        </article>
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

            <DueInstallmentsCard />

            <div className="space-y-3">
                <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                    <div className="flex flex-wrap items-center gap-2">
                        <button
                            type="button"
                            onClick={() => updateFilter('all')}
                            aria-pressed={!outstandingOnly}
                            className={`min-h-10 rounded-control px-4 py-2 text-xs font-bold transition-colors ${
                                !outstandingOnly
                                    ? 'bg-primary-700 text-white hover:bg-primary-800'
                                    : 'border border-border bg-card text-text-secondary hover:text-text-primary'
                            }`}
                        >
                            {t('finance.receivables.filter_all', 'جميع الحسابات')}
                        </button>
                        <button
                            type="button"
                            onClick={() => updateFilter('debtors')}
                            aria-pressed={outstandingOnly}
                            className={`min-h-10 flex items-center gap-1.5 rounded-control border px-4 py-2 text-xs font-bold transition-colors ${
                                outstandingOnly
                                    ? 'border-amber-500/40 bg-amber-50 text-amber-800 dark:bg-amber-950/40 dark:text-amber-300'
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
                            disabled={isLoading || isError || totalCount === 0 || hasInvalidFileNumber}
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
                data={sortedItems}
                keyField="patient_id"
                sortBy={sortBy}
                sortDirection={sortDirection}
                onSort={handleSort}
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
                initialPatient={initialPatientForRecordModal}
                remainingBalance={recordPaymentForPatient?.all_time_outstanding ?? null}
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
