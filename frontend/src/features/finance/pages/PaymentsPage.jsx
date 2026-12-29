import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
    Plus,
    CreditCard,
    Eye,
    Ban,
    X,
} from 'lucide-react';
import { usePayments } from '../payments/hooks/usePayments';
import { useFinancePermissions } from '../useFinancePermissions';
import FilterBar from '../components/FilterBar';
import DataTable from '../components/DataTable';
import Money from '../components/Money';
import PaymentDetailDrawer from '../payments/components/PaymentDetailDrawer';
import RecordPaymentModal from '../payments/components/RecordPaymentModal';
import { getPaymentMethodLabel } from '../utils/paymentMethods';

/**
 * Payments V2 Page (§12 MASTER_SPEC).
 * URL-owned patient/file/receipt identifiers make Activity links, refresh, and
 * browser navigation reproduce the same server-filtered collection view.
 */
export default function PaymentsPage() {
    const { t, i18n } = useTranslation();
    const isArabic = (i18n.resolvedLanguage || i18n.language || 'ar').startsWith('ar');
    const { canWriteFinance, canVoidPayment } = useFinancePermissions();
    const canVoid = canVoidPayment !== undefined ? canVoidPayment : canWriteFinance;

    const {
        items,
        search,
        patientId,
        fileNumber,
        paymentId,
        doctorId,
        currentPage,
        pageSize,
        hasNextPage,
        hasIdentifierFilters,
        isLoading,
        isError,
        refetch,
        updateSearch,
        updateDateRange,
        setPage,
        setPaymentSelection,
        clearPaymentSelection,
        clearIdentifierFilters,
        createPayment,
        isCreating,
        voidPayment,
        isVoiding,
    } = usePayments(20);

    const [selectedPayment, setSelectedPayment] = useState(null);
    const [isRecordModalOpen, setIsRecordModalOpen] = useState(false);
    const dismissedPaymentIdRef = useRef(null);

    const openPayment = (payment) => {
        dismissedPaymentIdRef.current = null;
        setSelectedPayment(payment);
        setPaymentSelection(payment.id);
    };

    const closePayment = () => {
        dismissedPaymentIdRef.current = paymentId ?? selectedPayment?.id ?? null;
        setSelectedPayment(null);
        if (paymentId) clearPaymentSelection();
    };

    useEffect(() => {
        if (paymentId) {
            if (Number(dismissedPaymentIdRef.current) === Number(paymentId)) {
                return;
            }
            const match = items.find((item) => Number(item.id) === Number(paymentId));
            if (match) setSelectedPayment(match);
            return;
        }
        dismissedPaymentIdRef.current = null;
        setSelectedPayment((prev) => {
            if (!prev) return prev;
            return items.find((item) => Number(item.id) === Number(prev.id)) || prev;
        });
    }, [items, paymentId]);

    const columns = [
        {
            id: 'id',
            header: t('finance.payments.receipt_num', 'رقم السند'),
            sortable: false,
            width: '100px',
            cell: (row) => (
                <div className="space-y-0.5">
                    <span className="block font-mono tabular-nums font-bold text-text-primary">
                        #{row.receipt_number ?? row.id}
                    </span>
                    {row.receipt_number != null && Number(row.receipt_number) !== Number(row.id) && (
                        <span className="block font-mono tabular-nums text-xs text-text-secondary">
                            ID: {row.id}
                        </span>
                    )}
                </div>
            ),
        },
        {
            id: 'patient',
            header: t('finance.payments.patient', 'المريض'),
            sortable: false,
            cell: (row) => (
                <div className="space-y-0.5">
                    <button
                        type="button"
                        onClick={() => openPayment(row)}
                        className="block text-start font-bold text-text-primary transition-colors hover:text-primary"
                    >
                        {row.patient_name || row.patient?.name || `${t('patients.patient', 'مريض')} #${row.patient_id}`}
                    </button>
                    <span className="font-mono tabular-nums text-[11px] text-text-secondary">
                        {t('patients.file_number', 'الملف')}: {(() => {
                            const rawFile = Object.prototype.hasOwnProperty.call(row, 'patient_clinic_file_number')
                                ? row.patient_clinic_file_number
                                : row.patient_file_number;
                            return rawFile !== null && rawFile !== undefined && rawFile !== ''
                                ? rawFile
                                : t('patients.unassigned_file', 'غير مخصص');
                        })()}
                    </span>
                </div>
            ),
        },
        {
            id: 'amount',
            header: t('finance.payments.amount', 'المبلغ المحصل'),
            align: 'end',
            sortable: false,
            cell: (row) => (
                <div className="flex flex-col items-end gap-1">
                    <span className={row.is_voided ? 'line-through opacity-60' : ''}>
                        <Money amount={row.amount} tone={row.is_voided ? 'neutral' : 'positive'} size="sm" />
                    </span>
                    <div className="flex items-center gap-1">
                        {row.is_voided && (
                            <span
                                data-testid={`payment-voided-badge-${row.id}`}
                                className="rounded-control border border-rose-200 bg-rose-50 px-1.5 py-0.5 text-[11px] font-bold text-rose-700 dark:border-rose-900/50 dark:bg-rose-950/30 dark:text-rose-300"
                            >
                                {t('finance.payments.voided_badge', 'ملغي')}
                            </span>
                        )}
                        {row.payment_method && (
                            <span className="rounded-control border border-border bg-surface-subtle px-1.5 py-0.5 text-xs font-medium text-text-secondary">
                                {getPaymentMethodLabel(row.payment_method, t)}
                            </span>
                        )}
                    </div>
                </div>
            ),
        },
        {
            id: 'date',
            header: t('finance.payments.date', 'تاريخ التحصيل'),
            sortable: false,
            cell: (row) => {
                if (!row.date) return '—';
                try {
                    const date = new Date(row.date);
                    return (
                        <span className="font-mono tabular-nums text-xs text-text-secondary">
                            {date.toLocaleDateString(isArabic ? 'ar-EG' : 'en-US', {
                                year: 'numeric',
                                month: 'short',
                                day: 'numeric',
                            })}
                        </span>
                    );
                } catch {
                    return <span className="font-mono tabular-nums text-xs text-text-secondary">{String(row.date).split('T')[0]}</span>;
                }
            },
        },
        {
            id: 'notes',
            header: t('finance.payments.notes', 'ملاحظات'),
            sortable: false,
            cell: (row) => (
                <span className="line-clamp-1 max-w-[200px] text-xs text-text-secondary" title={row.notes}>
                    {row.notes || '—'}
                </span>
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
                        onClick={() => openPayment(row)}
                        className="rounded-control p-1.5 text-text-secondary transition-colors hover:bg-primary/10 hover:text-primary"
                        title={t('common.view_details', 'عرض التفاصيل')}
                        aria-label={t('common.view_details', 'عرض التفاصيل')}
                    >
                        <Eye className="h-4 w-4" aria-hidden="true" />
                    </button>
                    {canVoid && !row.is_voided && (
                        <button
                            type="button"
                            onClick={() => openPayment(row)}
                            className="rounded-control p-1.5 text-text-secondary transition-colors hover:bg-rose-500/10 hover:text-rose-600"
                            title={t('finance.payments.void_payment', 'إلغاء سند التحصيل')}
                            aria-label={t('finance.payments.void_payment', 'إلغاء سند التحصيل')}
                        >
                            <Ban className="h-4 w-4" aria-hidden="true" />
                        </button>
                    )}
                </div>
            ),
        },
    ];

    const renderMobileCard = (row) => (
        <div
            key={row.id}
            onClick={() => openPayment(row)}
            className="cursor-pointer space-y-2.5 rounded-card border border-border bg-card p-4 transition-colors hover:border-primary/30"
        >
            <div className="flex items-center justify-between">
                <span className="font-mono tabular-nums text-xs font-bold text-text-secondary">
                    #{row.receipt_number ?? row.id}
                </span>
                <div className="flex items-center gap-2">
                    {row.is_voided && (
                        <span className="rounded-control border border-rose-200 bg-rose-50 px-1.5 py-0.5 text-[11px] font-bold text-rose-700 dark:border-rose-900/50 dark:bg-rose-950/30 dark:text-rose-300">
                            {t('finance.payments.voided_badge', 'ملغي')}
                        </span>
                    )}
                    {row.payment_method && (
                        <span className="rounded-control border border-border bg-surface-subtle px-1.5 py-0.5 text-xs font-medium text-text-secondary">
                            {getPaymentMethodLabel(row.payment_method, t)}
                        </span>
                    )}
                    <span className={row.is_voided ? 'line-through opacity-60' : ''}>
                        <Money amount={row.amount} tone={row.is_voided ? 'neutral' : 'positive'} size="sm" />
                    </span>
                </div>
            </div>

            <div className="space-y-1">
                <p className="text-sm font-bold text-text-primary">
                    {row.patient_name || row.patient?.name || `${t('patients.patient', 'مريض')} #${row.patient_id}`}
                </p>
                <div className="flex items-center gap-3 font-mono tabular-nums text-xs text-text-secondary">
                    <span>{t('patients.file_number', 'الملف')}: {(() => {
                        const rawFile = Object.prototype.hasOwnProperty.call(row, 'patient_clinic_file_number')
                            ? row.patient_clinic_file_number
                            : row.patient_file_number;
                        return rawFile !== null && rawFile !== undefined && rawFile !== ''
                            ? rawFile
                            : t('patients.unassigned_file', 'غير مخصص');
                    })()}</span>
                    <span>•</span>
                    <span>{row.date ? String(row.date).split('T')[0] : '—'}</span>
                </div>
                {row.notes && <p className="line-clamp-1 pt-1 text-xs text-text-secondary">{row.notes}</p>}
            </div>
        </div>
    );

    const totalVisibleAmount = items.reduce(
        (sum, item) => sum + (item.is_voided ? 0 : (Number(item.amount) || 0)),
        0,
    );
    const estimatedTotal = hasNextPage
        ? currentPage * pageSize + 1
        : (currentPage - 1) * pageSize + items.length;

    return (
        <div className="space-y-6">
            <div className="flex flex-col justify-between gap-4 sm:flex-row sm:items-center">
                <div>
                    <h2 className="flex items-center gap-2 text-base font-bold text-text-primary sm:text-lg">
                        <CreditCard className="h-5 w-5 text-text-muted" aria-hidden="true" />
                        <span>{t('finance.payments.title', 'سجل التحصيلات النقدية')}</span>
                    </h2>
                    <p className="text-xs text-text-secondary">
                        {t('finance.payments.subtitle', 'كشف حركات القبض الصادرة من المرضى')}
                    </p>
                </div>

                {canWriteFinance && (
                    <button
                        type="button"
                        onClick={() => setIsRecordModalOpen(true)}
                        className="inline-flex self-start items-center gap-2 rounded-control bg-primary px-4 py-2 text-xs font-bold text-white transition-colors hover:bg-primary/90 sm:self-auto sm:text-sm"
                    >
                        <Plus className="h-4 w-4" aria-hidden="true" />
                        <span>{t('finance.payments.record_btn', 'تسجيل دفعة جديدة')}</span>
                    </button>
                )}
            </div>

            <FilterBar
                searchValue={search}
                onSearchChange={updateSearch}
                searchPlaceholder={t('finance.payments.search_placeholder', 'البحث برقم السند أو الملف، اسم المريض، أو البيان...')}
                filters={[]}
                onReset={() => {
                    updateSearch('');
                    updateDateRange('', '');
                    clearIdentifierFilters();
                }}
            />

            {hasIdentifierFilters && (
                <div className="flex flex-wrap items-center gap-2 rounded-card border border-primary/15 bg-primary/5 px-3 py-2 text-xs">
                    <span className="font-bold text-text-secondary">
                        {t('finance.payments.active_identifier_filters', 'فلاتر الرابط النشطة')}:
                    </span>
                    {patientId && (
                        <span className="rounded-control bg-card px-2 py-1 font-mono tabular-nums">
                            {t('finance.payments.filter_patient_prefix', 'patient')} #{patientId}
                        </span>
                    )}
                    {fileNumber && (
                        <span className="rounded-control bg-card px-2 py-1 font-mono tabular-nums">
                            {t('finance.payments.filter_file_prefix', 'file')} #{fileNumber}
                        </span>
                    )}
                    {paymentId && (
                        <span className="rounded-control bg-card px-2 py-1 font-mono tabular-nums">
                            {t('finance.payments.filter_receipt_prefix', 'receipt')} #{paymentId}
                        </span>
                    )}
                    {doctorId && (
                        <span className="rounded-control bg-card px-2 py-1 font-mono tabular-nums">
                            {t('finance.payments.filter_doctor_prefix', 'doctor')} #{doctorId}
                        </span>
                    )}
                    <button
                        type="button"
                        onClick={clearIdentifierFilters}
                        className="ms-auto inline-flex items-center gap-1 rounded-control px-2 py-1 font-bold text-primary hover:bg-primary/10"
                    >
                        <X className="h-3.5 w-3.5" aria-hidden="true" />
                        {t('common.clear', 'مسح')}
                    </button>
                </div>
            )}

            <div className="flex items-center justify-between rounded-card border border-border bg-card p-4 text-xs">
                <span className="text-text-secondary">
                    {t('finance.payments.visible_count', 'عدد السندات المعروضة')}: <strong className="font-mono tabular-nums text-text-primary">{items.length}</strong>
                </span>
                <div className="flex items-center gap-2">
                    <span className="text-text-secondary">{t('finance.payments.visible_total', 'إجمالي المعروض')}:</span>
                    <Money amount={totalVisibleAmount} size="sm" tone="positive" />
                </div>
            </div>

            <DataTable
                columns={columns}
                data={items}
                keyField="id"
                isLoading={isLoading}
                isError={isError}
                onRetry={refetch}
                renderMobileCard={renderMobileCard}
                emptyMessage={t('finance.payments.no_payments', 'لا توجد سندات تحصيل')}
                page={currentPage}
                pageSize={pageSize}
                totalItems={estimatedTotal}
                onPageChange={setPage}
            />

            <PaymentDetailDrawer
                payment={selectedPayment}
                isOpen={Boolean(selectedPayment)}
                onClose={closePayment}
                onVoid={voidPayment}
                isVoiding={isVoiding}
            />

            <RecordPaymentModal
                isOpen={isRecordModalOpen}
                initialPatientId={patientId || ''}
                onClose={() => setIsRecordModalOpen(false)}
                onSubmit={createPayment}
                isSubmitting={isCreating}
            />
        </div>
    );
}
