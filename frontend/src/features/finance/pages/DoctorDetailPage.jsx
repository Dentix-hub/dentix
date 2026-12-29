import { useQuery } from '@tanstack/react-query';
import { getCommissionPeriodLocks, getDoctorPolicies } from '@/api/financials';
import CompensationModelAndPeriodControls from '../compensation/components/CompensationModelAndPeriodControls';
import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useParams, Link } from 'react-router-dom';
import {
    ArrowLeft,
    ArrowRight,
    Stethoscope,
    Settings,
    FileSpreadsheet,
    FlaskConical,
} from 'lucide-react';
import { useDoctorDetails } from '../compensation/hooks/useDoctorDetails';
import { useFinancePermissions } from '../useFinancePermissions';
import DateRangePicker from '../components/DateRangePicker';
import DataTable from '../components/DataTable';
import Money from '../components/Money';
import DoctorCompensationEquation from '../compensation/components/DoctorCompensationEquation';
import DoctorSettingsDrawer from '../compensation/components/DoctorSettingsDrawer';

function DoctorPolicyPanel({ doctorId }) {
    const policies = useQuery({
        queryKey: ['finance', 'doctor-policies', doctorId],
        queryFn: async () => {
            const { data } = await getDoctorPolicies(doctorId);
            return (data.data ?? data).policies;
        },
    });
    const locks = useQuery({
        queryKey: ['finance', 'commission-period-locks'],
        queryFn: async () => {
            const { data } = await getCommissionPeriodLocks();
            return (data.data ?? data).period_locks;
        },
    });
    if (policies.isError || locks.isError) {
        return <p role="alert">Could not load compensation policies or period locks.</p>;
    }
    if (!policies.data || !locks.data) return null;
    return (
        <section>
            <ul aria-label="Recorded compensation policies">
                {policies.data.map(policy => (
                    <li key={policy.id}>{policy.model} · {policy.effective_from} · {policy.policy_ref}</li>
                ))}
            </ul>
            <CompensationModelAndPeriodControls
                doctorId={doctorId}
                periodLocks={locks.data}
                onPolicyCreated={() => policies.refetch()}
                onPeriodClosed={() => locks.refetch()}
            />
        </section>
    );
}

/**
 * Routed Doctor Finance Detail Page (§22 MASTER_SPEC).
 * Displays full treatment/lab breakdown, case timeline, and entitlement formula.
 */
export default function DoctorDetailPage() {
    const { doctorId } = useParams();
    const { t, i18n } = useTranslation();
    const isRtl = (i18n.resolvedLanguage || i18n.language || 'ar').startsWith('ar');
    const dateLocale = isRtl ? 'ar-EG' : 'en-US';
    const { canConfigFinance } = useFinancePermissions();

    const {
        data,
        from,
        to,
        isLoading,
        isError,
        refetch,
        updateCompensation,
        isUpdating,
    } = useDoctorDetails(doctorId);

    const [activeTab, setActiveTab] = useState('treatments');
    const [isSettingsOpen, setIsSettingsOpen] = useState(false);

    const treatments = data?.treatments || [];
    const labOrders = data?.lab_orders || [];

    // Treatment Columns
    const treatmentColumns = [
        {
            id: 'patient_name',
            header: t('patients.patient_name', 'المريض'),
            sortable: false,
            cell: (row) => (
                <div className="space-y-0.5">
                    <span className="font-bold text-text-primary block">{row.patient_name}</span>
                    <span className="text-[11px] text-text-secondary">{row.procedure || '—'}</span>
                </div>
            ),
        },
        {
            id: 'date',
            header: t('finance.expenses.date', 'التاريخ'),
            sortable: false,
            width: '130px',
            cell: (row) => (
                <span className="font-mono tabular-nums text-xs text-text-secondary">
                    {row.date ? new Date(row.date).toLocaleDateString(dateLocale) : '—'}
                </span>
            ),
        },
        {
            id: 'cost',
            header: t('finance.metrics.invoiced', 'القيمة'),
            align: 'end',
            sortable: false,
            cell: (row) => (
                <Money amount={row.cost} size="sm" />
            ),
        },
        {
            id: 'discount',
            header: t('finance.metrics.discount', 'الخصم'),
            align: 'end',
            sortable: false,
            cell: (row) => (
                <Money amount={row.discount} size="sm" />
            ),
        },
        {
            id: 'net',
            header: t('finance.metrics.net_invoiced', 'الصافي'),
            align: 'end',
            sortable: false,
            cell: (row) => (
                <Money amount={row.net} size="sm" />
            ),
        },
    ];

    // Lab Order Columns
    const labColumns = [
        {
            id: 'patient_name',
            header: t('patients.patient_name', 'المريض'),
            sortable: false,
            cell: (row) => (
                <div className="space-y-0.5">
                    <span className="font-bold text-text-primary block">{row.patient_name}</span>
                    <span className="text-[11px] text-text-secondary">{row.work_type || '—'}</span>
                </div>
            ),
        },
        {
            id: 'date',
            header: t('finance.expenses.date', 'التاريخ'),
            sortable: false,
            width: '130px',
            cell: (row) => (
                <span className="font-mono tabular-nums text-xs text-text-secondary">
                    {row.date ? new Date(row.date).toLocaleDateString(dateLocale) : '—'}
                </span>
            ),
        },
        {
            id: 'cost',
            header: t('finance.expenses.lab_order_costs', 'تكلفة طلبات المعمل'),
            align: 'end',
            sortable: false,
            cell: (row) => (
                <Money amount={row.cost} size="sm" />
            ),
        },
    ];

    return (
        <div className="space-y-6">
            {/* Navigation Header */}
            <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-4">
                <div className="flex items-center gap-3">
                    <Link
                        to={`/finance/team/doctors?from=${from}&to=${to}`}
                        className="p-2 rounded-control bg-card border border-border text-text-secondary hover:text-text-primary hover:bg-muted/60 transition-colors"
                        aria-label={t('common.back', 'رجوع')}
                    >
                        {isRtl ? <ArrowRight className="w-5 h-5" aria-hidden="true" /> : <ArrowLeft className="w-5 h-5" aria-hidden="true" />}
                    </Link>
                    <div>
                        <h2 className="text-lg sm:text-xl font-bold text-text-primary flex items-center gap-2">
                            <Stethoscope className="w-5 h-5 text-primary" aria-hidden="true" />
                            <span>{data?.doctor_name || t('finance.compensation.doctor_details', 'تفاصيل حساب الطبيب')}</span>
                        </h2>
                        <p className="text-xs text-text-secondary">
                            {t('finance.compensation.doctor_details_sub', 'كشف حساب الحالات العلاجية ومطالبات المعامل')}
                        </p>
                    </div>
                </div>

                <div className="flex items-center gap-2">
                    <DateRangePicker />

                    {canConfigFinance && (
                        <button
                            type="button"
                            onClick={() => setIsSettingsOpen(true)}
                            className="p-2.5 rounded-control bg-card border border-border text-text-secondary hover:text-primary hover:bg-primary/5 transition-colors"
                            title={t('finance.compensation.edit_rules', 'تعديل القواعد')}
                            aria-label={t('finance.compensation.edit_rules', 'تعديل القواعد')}
                        >
                            <Settings className="w-4 h-4" aria-hidden="true" />
                        </button>
                    )}
                </div>
            </div>

            {/* Compensation Visual Equation */}
            <DoctorCompensationEquation
                collected={data?.collected || 0}
                labCost={data?.lab_cost || 0}
                commissionPercent={data?.commission_percent || 0}
                postedCommission={data?.commission_source === 'postings' ? data.commission_amount : null}
                fixedSalaryPeriod={data?.fixed_salary_period}
                fixedSalary={data?.fixed_salary || 0}
                totalDue={data?.total_due || 0}
            />

            {/* Tabs & Case Drill-down Table */}
            <div className="space-y-4">
                <div className="flex items-center gap-2 border-b border-border pb-3">
                    <button
                        type="button"
                        onClick={() => setActiveTab('treatments')}
                        className={`flex items-center gap-2 px-3.5 py-2 text-xs font-bold rounded-control transition-colors ${
                            activeTab === 'treatments'
                                ? 'border border-primary/20 bg-primary/10 text-primary'
                                : 'text-text-secondary hover:text-text-primary hover:bg-muted/40'
                        }`}
                    >
                        <FileSpreadsheet className="w-4 h-4" aria-hidden="true" />
                        <span>
                            {t('finance.compensation.treatments_tab', 'الحالات العلاجية المنفذة')}{' '}
                            <span className="tabular-nums">({treatments.length})</span>
                        </span>
                    </button>

                    <button
                        type="button"
                        onClick={() => setActiveTab('labs')}
                        className={`flex items-center gap-2 px-3.5 py-2 text-xs font-bold rounded-control transition-colors ${
                            activeTab === 'labs'
                                ? 'border border-primary/20 bg-primary/10 text-primary'
                                : 'text-text-secondary hover:text-text-primary hover:bg-muted/40'
                        }`}
                    >
                        <FlaskConical className="w-4 h-4" aria-hidden="true" />
                        <span>
                            {t('finance.compensation.lab_orders_tab', 'مطالبات المعامل')}{' '}
                            <span className="tabular-nums">({labOrders.length})</span>
                        </span>
                    </button>
                </div>

                {activeTab === 'treatments' ? (
                    <DataTable
                        columns={treatmentColumns}
                        data={treatments}
                        keyField="id"
                        isLoading={isLoading}
                        isError={isError}
                        onRetry={refetch}
                        emptyMessage={t('appointments.no_treatments_period', 'لا توجد علاجات منفذة لهذا الطبيب في هذه الفترة')}
                    />
                ) : (
                    <DataTable
                        columns={labColumns}
                        data={labOrders}
                        keyField="id"
                        isLoading={isLoading}
                        isError={isError}
                        onRetry={refetch}
                        emptyMessage={t('finance.expenses.no_labs_period', 'لا توجد طلبات معامل مسجلة لهذا الطبيب في هذه الفترة')}
                    />
                )}
            </div>

            {canConfigFinance && data && /^[1-9]\d*$/.test(doctorId) && (
                <DoctorPolicyPanel key={doctorId} doctorId={Number(doctorId)} />
            )}
            {/* Doctor Settings Drawer */}
            <DoctorSettingsDrawer
                doctor={data ? { doctor_id: doctorId, doctor_name: data.doctor_name, commission_percent: data.commission_percent, fixed_salary: data.fixed_salary, hire_date: data.hire_date } : null}
                isOpen={isSettingsOpen}
                onClose={() => setIsSettingsOpen(false)}
                onSave={async (formData) => {
                    await updateCompensation(formData);
                    setIsSettingsOpen(false);
                }}
                isSaving={isUpdating}
            />
        </div>
    );
}
