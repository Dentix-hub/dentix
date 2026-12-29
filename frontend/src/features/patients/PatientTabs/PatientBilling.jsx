import AllocateCreditModal from '../modals/AllocateCreditModal';
import { resolveExpectedClinicFileNumber } from '@/utils/patientIdentity';
import { useState } from 'react';
import { ArrowLeftRight, Ban, MoreVertical, Percent, Printer, RotateCcw, Trash2 } from 'lucide-react';
import { formatTreatmentTeeth } from '@/utils/toothUtils';
import { useTranslation } from 'react-i18next';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
    usePatientAccountAdjustments,
    useTenantFeatures,
    useVoidPatientAccountAdjustment,
} from '@/hooks/usePatientDetails';
import { getPatientClinicalCharges, invoiceClinicalCharge, voidClinicalCharge } from '@/api/clinicalCharges';
import { useFinancePermissions } from '@/features/finance/useFinancePermissions';
import { formatMoney } from '@/features/finance/utils/currencyFormatter';
import { getPaymentMethodLabel } from '@/features/finance/utils/paymentMethods';
import { Button, DentixMenu, DentixMenuItem, EmptyState, Input, Modal, TabGroup, toast } from '@/shared/ui';
import { invalidatePatientClinicalQueries } from '@/features/patients/utils/invalidatePatientClinicalQueries';
import { formatApiError } from '@/utils/formatApiError';
import { DEFAULT_TENANT_TIMEZONE, formatClinicDate } from '@/utils/dateTime';
import { useTenantStore } from '@/store/tenant.store';
import PatientAccountAdjustmentModal from '../modals/PatientAccountAdjustmentModal';
import PatientInstallmentsSection from '@/features/installments/PatientInstallmentsSection';

const roundMoney = (val) => Math.round((Number(val || 0) + Number.EPSILON) * 100) / 100;

const CURRENCY_LABEL = 'EGP';

const MoneyAmount = ({ value, className = '', minimumFractionDigits = 0 }) => (
    <span className={`inline-flex items-baseline gap-1 ${className}`}>
        <span className="tabular-nums">
            {formatMoney(value, {
                currency: CURRENCY_LABEL,
                locale: 'en-US',
                minimumFractionDigits,
                showSymbol: false,
            })}
        </span>
        <span className="text-[0.65em] font-semibold text-text-muted">{CURRENCY_LABEL}</span>
    </span>
);

const PatientBilling = ({
    _patientId,
    patientId,
    patient = undefined,
    history = [],
    payments = [],
    onAddPayment,
    onVoidPayment,
    onDeletePayment,
    onPrintInvoice,
    tenantFeatures: propTenantFeatures,
}) => {
    const { t } = useTranslation();
    const queryClient = useQueryClient();
    const { canAdjustPatientAccount, canVoidPayment } = useFinancePermissions();
    const canVoid = canVoidPayment !== undefined ? canVoidPayment : true;
    const tenantTimezone = useTenantStore((state) => state.tenant?.timezone) || DEFAULT_TENANT_TIMEZONE;
    const [billingTab, setBillingTab] = useState('invoices');
    const [actionLoadingId, setActionLoadingId] = useState(null);
    const [adjustmentModalMode, setAdjustmentModalMode] = useState(null);
    const [voidTarget, setVoidTarget] = useState(null);
    const [voidReason, setVoidReason] = useState('');
    const [voidPaymentTarget, setVoidPaymentTarget] = useState(null);
    const [voidPaymentReason, setVoidPaymentReason] = useState('');
    const [isVoidingPayment, setIsVoidingPayment] = useState(false);

    const [creditReceipt, setCreditReceipt] = useState(null);
    const fileNumber = resolveExpectedClinicFileNumber(patient);
    const effectivePatientId = patientId || _patientId;
    const { data: queriedFeatures = [] } = useTenantFeatures();
    const effectiveFeatures = propTenantFeatures || queriedFeatures || [];
    const isFinanceReadEnabled = Array.isArray(effectiveFeatures) && effectiveFeatures.includes('clinical_vnext_finance_read');

    const { data: adjustmentsData } = usePatientAccountAdjustments(effectivePatientId, {
        enabled: Boolean(effectivePatientId),
    });
    const voidAdjustmentMutation = useVoidPatientAccountAdjustment();

    const { data: chargesResponse, isLoading: isLoadingCharges } = useQuery({
        queryKey: ['patient-clinical-charges', effectivePatientId],
        queryFn: () => getPatientClinicalCharges(effectivePatientId),
        enabled: Boolean(isFinanceReadEnabled && effectivePatientId),
    });

    const charges = chargesResponse?.data?.data?.charges || chargesResponse?.data?.charges || [];

    const invoiceMutation = useMutation({
        networkMode: 'always',
        mutationFn: ({ chargeId, versionId }) =>
            invoiceClinicalCharge(chargeId, { expected_version_id: versionId }),
        onSuccess: () => {
            toast.success(t('patientDetails.billing.pending_charges.invoiced_success', 'Charge marked as invoiced'));
            queryClient.invalidateQueries({ queryKey: ['patient-clinical-charges', effectivePatientId] });
            invalidatePatientClinicalQueries(queryClient, effectivePatientId);
        },
        onError: (err) => {
            toast.error(err?.response?.data?.detail || t('patientDetails.billing.pending_charges.error_action', 'Failed to update charge'));
        },
        onSettled: () => setActionLoadingId(null),
    });

    const voidMutation = useMutation({
        networkMode: 'always',
        mutationFn: ({ chargeId, versionId }) =>
            voidClinicalCharge(chargeId, { expected_version_id: versionId }),
        onSuccess: () => {
            toast.success(t('patientDetails.billing.pending_charges.voided_success', 'Charge voided'));
            queryClient.invalidateQueries({ queryKey: ['patient-clinical-charges', effectivePatientId] });
        },
        onError: (err) => {
            toast.error(err?.response?.data?.detail || t('patientDetails.billing.pending_charges.error_action', 'Failed to update charge'));
        },
        onSettled: () => setActionLoadingId(null),
    });

    const handleInvoice = (charge) => {
        setActionLoadingId(charge.id);
        invoiceMutation.mutate({ chargeId: charge.id, versionId: charge.version_id });
    };

    const handleVoid = (charge) => {
        setActionLoadingId(charge.id);
        voidMutation.mutate({ chargeId: charge.id, versionId: charge.version_id });
    };

    const propTreatments = history.reduce((acc, curr) => acc + (Number(curr.cost || 0) - Number(curr.discount || 0)), 0);
    const propPayments = payments.reduce((acc, curr) => acc + (curr.is_voided ? 0 : Number(curr.amount || 0)), 0);
    const adjustmentsSummary = adjustmentsData?.summary;
    const adjustmentsList = Array.isArray(adjustmentsData?.adjustments) ? adjustmentsData.adjustments : [];

    const generalDiscounts = Number(adjustmentsSummary?.general_discounts || 0);
    const refundsTotal = Number(adjustmentsSummary?.refunds || 0);
    const transfersOut = Number(adjustmentsSummary?.transfers_out || 0);
    const transfersIn = Number(adjustmentsSummary?.transfers_in || 0);
    const transferNet = roundMoney(transfersIn - transfersOut);
    const cashDelta = transfersIn - transfersOut - refundsTotal;

    const usePropAggregation = !adjustmentsSummary || history.length > 0 || payments.length > 0;
    const totalTreatments = usePropAggregation
        ? roundMoney(propTreatments - generalDiscounts)
        : roundMoney(adjustmentsSummary.net_invoiced ?? 0);
    const totalPayments = usePropAggregation
        ? roundMoney(propPayments + cashDelta)
        : roundMoney(adjustmentsSummary.net_paid ?? 0);
    const accountBalance = roundMoney(totalTreatments - totalPayments);
    const totalRemaining = accountBalance > 0 ? accountBalance : 0;
    const creditBalance = accountBalance < 0 ? roundMoney(Math.abs(accountBalance)) : 0;

    const modalSummary = adjustmentsSummary
        ? {
              ...adjustmentsSummary,
              net_invoiced: totalTreatments,
              net_paid: totalPayments,
          }
        : {
              net_invoiced: totalTreatments,
              net_paid: totalPayments,
          };

    const handleConfirmVoidPayment = async () => {
        if (!voidPaymentTarget || !onVoidPayment) return;
        setIsVoidingPayment(true);
        try {
            await onVoidPayment(voidPaymentTarget.id, voidPaymentReason.trim() || null);
            setVoidPaymentTarget(null);
            setVoidPaymentReason('');
        } catch {
            // Keep modal open on failure; caller displays toast feedback.
        } finally {
            setIsVoidingPayment(false);
        }
    };

    const handleConfirmVoidAdjustment = async () => {
        if (!voidTarget) return;
        try {
            await voidAdjustmentMutation.mutateAsync({
                adjustmentId: voidTarget.id,
                reason: voidReason.trim() || undefined,
                patientId: effectivePatientId,
                counterpartyPatientId: voidTarget.counterparty_patient_id,
            });
            toast.success(
                t(
                    'patientDetails.billing.adjustments.void_success',
                    'Account adjustment voided successfully',
                ),
            );
            setVoidTarget(null);
            setVoidReason('');
        } catch (err) {
            toast.error(
                formatApiError(
                    err,
                    t(
                        'patientDetails.billing.adjustments.errors.void_failed',
                        'Failed to void account adjustment',
                    ),
                ),
            );
        }
    };

    return (
        <div className="min-w-0 max-w-full space-y-5">
            {/* Sub Tabs and Actions */}
            <div className="flex min-w-0 flex-col justify-between gap-3 border-b border-border pb-4 md:flex-row md:items-center">
                <TabGroup
                    variant="pill"
                    activeTab={billingTab}
                    onChange={setBillingTab}
                    className="w-full md:w-auto"
                    tabs={[
                        {
                            id: 'invoices',
                            label: t('patientDetails.billing.tabs.invoices'),
                        },
                        {
                            id: 'payments',
                            label: t('patientDetails.billing.tabs.payments'),
                        },
                        ...(adjustmentsList.length > 0 || canAdjustPatientAccount
                            ? [{
                                id: 'adjustments',
                                testId: 'tab-adjustments',
                                label: t('patientDetails.billing.tabs.adjustments', 'Account Adjustments'),
                                badge: adjustmentsList.length > 0 ? adjustmentsList.length : undefined,
                            }]
                            : []),
                    ]}
                />
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                    {onAddPayment && (
                        <Button type="button" variant="primary" size="sm" onClick={onAddPayment} className="min-h-10">
                            {t('patientDetails.billing.add_payment')}
                        </Button>
                    )}
                    <Button type="button" variant="secondary" size="sm" onClick={onPrintInvoice} className="min-h-10 gap-1.5">
                        <Printer size={14} aria-hidden="true" /> {t('patientDetails.billing.print_invoice')}
                    </Button>
                    {canAdjustPatientAccount && (
                        <DentixMenu
                            trigger={
                                <Button
                                    type="button"
                                    variant="secondary"
                                    size="sm"
                                    data-testid="btn-account-adjustments-menu"
                                    className="min-h-10 gap-1.5"
                                >
                                    <MoreVertical size={14} aria-hidden="true" />
                                    <span>{t('patientDetails.billing.adjustments.menu_label', 'Adjustments')}</span>
                                </Button>
                            }
                        >
                            <DentixMenuItem
                                data-testid="btn-general-discount"
                                onSelect={() => setAdjustmentModalMode('general_discount')}
                            >
                                <Percent size={14} className="text-text-muted" aria-hidden="true" />
                                <span>{t('patientDetails.billing.adjustments.discount_btn', 'General Discount')}</span>
                            </DentixMenuItem>
                            <DentixMenuItem
                                data-testid="btn-refund"
                                onSelect={() => setAdjustmentModalMode('refund')}
                            >
                                <RotateCcw size={14} className="text-text-muted" aria-hidden="true" />
                                <span>{t('patientDetails.billing.adjustments.refund_btn', 'Refund')}</span>
                            </DentixMenuItem>
                            <DentixMenuItem
                                data-testid="btn-credit-transfer"
                                onSelect={() => setAdjustmentModalMode('transfer')}
                            >
                                <ArrowLeftRight size={14} className="text-text-muted" aria-hidden="true" />
                                <span>{t('patientDetails.billing.adjustments.transfer_btn', 'Transfer Credit')}</span>
                            </DentixMenuItem>
                        </DentixMenu>
                    )}
                </div>
            </div>

            {/* Summary Strip */}
            <div className="grid grid-cols-1 md:grid-cols-3 divide-y md:divide-y-0 md:divide-x rtl:md:divide-x-reverse divide-border rounded-card border border-border bg-surface">
                <div className="p-4">
                    <p className="text-xs font-medium text-text-secondary mb-1">{t('patientDetails.billing.stats.total_treatments')}</p>
                    <p className="text-2xl font-bold text-text-primary tabular-nums">
                        <MoneyAmount value={totalTreatments} />
                    </p>
                    {generalDiscounts > 0 && (
                        <p className="text-xs text-amber-700 dark:text-amber-400 font-medium mt-1 tabular-nums">
                            {t('patientDetails.billing.stats.general_discount_badge', 'General discount: {{amount}}', { amount: `${formatMoney(generalDiscounts, { currency: CURRENCY_LABEL, locale: 'en-US', showSymbol: false })} ${CURRENCY_LABEL}` })}
                        </p>
                    )}
                </div>
                <div className="p-4">
                    <p className="text-xs font-medium text-text-secondary mb-1">{t('patientDetails.billing.stats.paid')}</p>
                    <p className="text-2xl font-bold text-emerald-700 dark:text-emerald-400 tabular-nums"><MoneyAmount value={totalPayments} /></p>
                    {(refundsTotal > 0 || transferNet !== 0) && (
                        <div className="flex flex-wrap gap-2 mt-1 text-xs font-medium tabular-nums">
                            {refundsTotal > 0 && (
                                <span className="text-rose-700 dark:text-rose-400">
                                    {t('patientDetails.billing.stats.refund_badge', 'Refunded: {{amount}}', { amount: `${formatMoney(refundsTotal, { currency: CURRENCY_LABEL, locale: 'en-US', showSymbol: false })} ${CURRENCY_LABEL}` })}
                                </span>
                            )}
                            {transferNet !== 0 && (
                                <span className="text-primary-700 dark:text-primary-300">
                                    {t('patientDetails.billing.stats.transfer_net_badge', 'Transfers net: {{amount}}', { amount: `${formatMoney(transferNet, { currency: CURRENCY_LABEL, locale: 'en-US', showSymbol: false })} ${CURRENCY_LABEL}` })}
                                </span>
                            )}
                        </div>
                    )}
                </div>
                <div className="p-4">
                    <p className="text-xs font-medium text-text-secondary mb-1">{t('patientDetails.billing.stats.remaining')}</p>
                    <p className={`text-2xl font-bold tabular-nums ${totalRemaining > 0 ? 'text-rose-700 dark:text-rose-400' : 'text-text-primary'}`}>
                        <MoneyAmount value={totalRemaining} />
                    </p>
                    {creditBalance > 0 && (
                        <span
                            data-testid="credit-balance-badge"
                            className="inline-block mt-1 px-2 py-0.5 text-xs font-semibold rounded-control bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300 tabular-nums"
                        >
                            {t('patientDetails.billing.stats.credit_balance', 'Credit Balance')}: <MoneyAmount value={creditBalance} />
                        </span>
                    )}
                </div>
            </div>

            {/* Pending Clinical Charges Card (gated by clinical_vnext_finance_read) */}
            {isFinanceReadEnabled && (
                <div data-testid="pending-clinical-charges-card" className="bg-surface rounded-card border border-border overflow-hidden">
                    <div className="p-4 border-b border-border bg-surface-subtle/60 flex justify-between items-center">
                        <h3 className="font-semibold text-text-primary">
                            {t('patientDetails.billing.pending_charges.title', 'Pending Clinical Charges')}
                        </h3>
                        <span className="text-xs bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300 font-semibold px-2.5 py-0.5 rounded-control tabular-nums">
                            {charges.filter(c => c.status === 'pending').length}
                        </span>
                    </div>
                    {isLoadingCharges ? (
                        <div className="p-8 text-center text-text-muted">...</div>
                    ) : charges.length === 0 ? (
                        <div className="p-8 text-center text-text-secondary">
                            {t('patientDetails.billing.pending_charges.empty', 'No pending clinical charges')}
                        </div>
                    ) : (
                        <div className="overflow-x-auto">
                            <table className="w-full text-start">
                                <thead className="bg-surface-subtle text-text-secondary text-xs font-semibold">
                                    <tr>
                                        <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.pending_charges.table.date', 'Date')}</th>
                                        <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.pending_charges.table.work_item', 'Work Item')}</th>
                                        <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.pending_charges.table.amount', 'Amount')}</th>
                                        <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.pending_charges.table.status', 'Status')}</th>
                                        <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.pending_charges.table.actions', 'Actions')}</th>
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-border">
                                    {charges.map(charge => (
                                        <tr key={charge.id} className="hover:bg-surface-hover/50 transition-colors">
                                            <td className="p-3.5 whitespace-nowrap text-sm text-text-secondary tabular-nums">
                                                {charge.created_at ? formatClinicDate(charge.created_at, { timeZone: tenantTimezone }) : '-'}
                                            </td>
                                            <td className="p-3.5 font-semibold text-text-primary tabular-nums">
                                                #{charge.work_item_id}
                                            </td>
                                            <td className="p-3.5 font-semibold text-text-primary tabular-nums">
                                                <MoneyAmount value={charge.amount} minimumFractionDigits={2} />
                                            </td>
                                            <td className="p-3.5">
                                                {charge.status === 'pending' && (
                                                    <span className="inline-flex items-center px-2 py-0.5 rounded-control text-xs font-medium bg-amber-50 dark:bg-amber-950/40 text-amber-800 dark:text-amber-300">
                                                        {t('patientDetails.billing.pending_charges.status_pending', 'Pending')}
                                                    </span>
                                                )}
                                                {charge.status === 'invoiced' && (
                                                    <span className="inline-flex items-center px-2 py-0.5 rounded-control text-xs font-medium bg-emerald-50 dark:bg-emerald-950/40 text-emerald-700 dark:text-emerald-300">
                                                        {t('patientDetails.billing.pending_charges.status_invoiced', 'Invoiced')}
                                                    </span>
                                                )}
                                                {charge.status === 'voided' && (
                                                    <span className="inline-flex items-center px-2 py-0.5 rounded-control text-xs font-medium bg-surface-subtle text-text-secondary">
                                                        {t('patientDetails.billing.pending_charges.status_voided', 'Voided')}
                                                    </span>
                                                )}
                                            </td>
                                            <td className="p-3.5 whitespace-nowrap">
                                                {charge.status === 'pending' ? (
                                                    <div className="flex items-center gap-2">
                                                        <button
                                                            type="button"
                                                            onClick={() => handleInvoice(charge)}
                                                            disabled={actionLoadingId === charge.id}
                                                            className="px-2.5 py-1 bg-primary-700 hover:bg-primary-800 disabled:opacity-50 text-white text-xs font-semibold rounded-control transition-colors"
                                                        >
                                                            {t('patientDetails.billing.pending_charges.invoice_btn', 'Invoice')}
                                                        </button>
                                                        <button
                                                            type="button"
                                                            onClick={() => handleVoid(charge)}
                                                            disabled={actionLoadingId === charge.id}
                                                            className="px-2.5 py-1 border border-border bg-surface-subtle hover:bg-rose-50 hover:text-rose-700 dark:hover:bg-rose-950/40 dark:hover:text-rose-300 disabled:opacity-50 text-text-primary text-xs font-semibold rounded-control transition-colors"
                                                        >
                                                            {t('patientDetails.billing.pending_charges.void_btn', 'Void')}
                                                        </button>
                                                    </div>
                                                ) : (
                                                    <span className="text-xs text-text-muted">-</span>
                                                )}
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    )}
                </div>
            )}

            {/* Invoices Tab Content */}
            {billingTab === 'invoices' && (
                <div className="bg-surface rounded-card border border-border overflow-hidden">
                    <div className="p-4 border-b border-border bg-surface-subtle/60 flex justify-between items-center">
                        <h3 className="font-semibold text-text-primary">{t('patientDetails.billing.invoices_title')}</h3>
                        <span className="text-xs bg-surface border border-border text-text-secondary px-2 py-0.5 rounded-control tabular-nums">{t('patientDetails.billing.procedure_count', { count: history.length })}</span>
                    </div>
                    <div className="overflow-x-auto">
                        <table className="w-full text-start">
                            <thead className="bg-surface-subtle text-text-secondary text-xs font-semibold">
                                <tr>
                                    <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.table.date')}</th>
                                    <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.table.treatment')}</th>
                                    <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.table.cost')}</th>
                                    <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.table.discount')}</th>
                                    <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.table.net')}</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-border">
                                {history.map(item => (
                                    <tr key={item.id} className="hover:bg-surface-hover/50 transition-colors">
                                        <td className="p-3.5 whitespace-nowrap text-sm text-text-secondary tabular-nums">{formatClinicDate(item.date, { timeZone: tenantTimezone })}</td>
                                        <td className="p-3.5 font-semibold text-text-primary">{item.procedure} {formatTreatmentTeeth(item, { empty: '' }) && <span className="text-xs font-normal text-text-muted tabular-nums">({formatTreatmentTeeth(item, { empty: '' })})</span>}</td>
                                        <td className="p-3.5 font-semibold text-text-primary tabular-nums"><MoneyAmount value={item.cost} /></td>
                                        <td className="p-3.5 text-rose-600 dark:text-rose-400 tabular-nums">{item.discount > 0 ? <MoneyAmount value={item.discount} /> : '-'}</td>
                                        <td className="p-3.5 font-semibold text-text-primary tabular-nums"><MoneyAmount value={item.cost - (item.discount || 0)} /></td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                    {history.length === 0 && <div className="p-8 text-center text-text-secondary">{t('patientDetails.billing.empty_treatments')}</div>}
                </div>
            )}

            {/* Payments Tab Content */}
            {billingTab === 'payments' && (
                <div className="bg-surface rounded-card border border-border overflow-hidden">
                    <div className="p-4 border-b border-border flex justify-between items-center bg-surface-subtle/60">
                        <h3 className="font-semibold text-text-primary">{t('patientDetails.billing.payments_title')}</h3>
                    </div>
                    <div className="overflow-x-auto">
                        <table className="w-full text-start">
                            <thead className="bg-surface-subtle text-text-secondary text-xs font-semibold">
                                <tr>
                                    <th className="p-3.5 whitespace-nowrap text-start">{t('finance.payments.receipt_num', 'رقم السند')}</th>
                                    <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.table.date')}</th>
                                    <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.table.amount')}</th>
                                    <th className="p-3.5 whitespace-nowrap text-start">{t('finance.payments.payment_method', 'طريقة الدفع')}</th>
                                    <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.table.notes')}</th>
                                    <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.table.actions')}</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-border">
                                {payments.map(item => (
                                    <tr key={item.id} className="hover:bg-surface-hover/50 transition-colors">
                                        <td className="p-3.5 whitespace-nowrap font-mono text-xs font-semibold text-text-secondary tabular-nums">
                                            <div className="flex items-center gap-2">
                                                <span>#{item.receipt_number ?? item.id}</span>
                                                {item.is_voided && (
                                                    <span
                                                        data-testid={`patient-payment-voided-${item.id}`}
                                                        className="rounded-control border border-rose-200 bg-rose-50 px-1.5 py-0.5 font-sans text-[11px] font-bold text-rose-700 dark:border-rose-900/50 dark:bg-rose-950/30 dark:text-rose-300"
                                                    >
                                                        {t('finance.payments.voided_badge', 'ملغي')}
                                                    </span>
                                                )}
                                            </div>
                                        </td>
                                        <td className="p-3.5 whitespace-nowrap text-sm text-text-secondary tabular-nums">{formatClinicDate(item.date, { timeZone: tenantTimezone })}</td>
                                        <td className={`p-3.5 font-semibold text-base tabular-nums ${item.is_voided ? 'text-text-muted line-through' : 'text-emerald-700 dark:text-emerald-400'}`}><MoneyAmount value={item.amount} /></td>
                                        <td className="p-3.5 whitespace-nowrap text-xs font-medium text-text-secondary">
                                            <span className="inline-flex rounded-control border border-border bg-surface-subtle px-2 py-0.5">
                                                {getPaymentMethodLabel(item.payment_method, t)}
                                            </span>
                                        </td>
                                        <td className="p-3.5 text-sm text-text-secondary">
                                            <div className="space-y-0.5">
                                                <span>{item.notes || '-'}</span>
                                                {item.is_voided && item.void_reason && (
                                                    <span className="block text-xs text-rose-600 dark:text-rose-400">
                                                        {item.void_reason}
                                                    </span>
                                                )}
                                            </div>
                                        </td>
                                        <td className="p-3.5">
                                            {item.is_voided ? (
                                                <span className="text-xs font-medium text-text-muted">
                                                    {t('finance.payments.voided_badge', 'ملغي')}
                                                </span>
                                            ) : onVoidPayment && canVoid ? (
                                                <button
                                                    type="button"
                                                    data-testid={`void-payment-${item.id}`}
                                                    aria-label={t('finance.payments.void_payment', 'إلغاء سند التحصيل')}
                                                    title={t('finance.payments.void_payment', 'إلغاء سند التحصيل')}
                                                    onClick={() => {
                                                        setVoidPaymentTarget(item);
                                                        setVoidPaymentReason('');
                                                    }}
                                                    className="p-2 text-text-muted hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-950/40 rounded-control transition-colors"
                                                >
                                                    <Ban size={15} />
                                                </button>
                                            ) : onDeletePayment ? (
                                                <button type="button" onClick={() => onDeletePayment(item.id)} className="p-2 text-text-muted hover:text-rose-600 hover:bg-rose-50 dark:hover:bg-rose-950/40 rounded-control transition-colors"><Trash2 size={15} /></button>
                                            ) : null}
                                            {!item.is_voided && onVoidPayment && canVoidPayment && fileNumber !== undefined && (
                                                <Button type="button" variant="secondary" onClick={() => setCreditReceipt(item)}>
                                                    {t('allocateCredit.title')}
                                                </Button>
                                            )}
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                    {payments.length === 0 && <div className="p-8 text-center text-text-secondary">{t('patientDetails.billing.empty_payments')}</div>}
                </div>
            )}

            {/* Account Adjustments Tab Content */}
            {billingTab === 'adjustments' && (adjustmentsList.length > 0 || canAdjustPatientAccount) && (
                <div
                    data-testid="patient-adjustments-card"
                    className="bg-surface rounded-card border border-border overflow-hidden"
                >
                    <div className="p-4 border-b border-border flex justify-between items-center bg-surface-subtle/60">
                        <h3 className="font-semibold text-text-primary">
                            {t('patientDetails.billing.adjustments.title', 'Patient Account Adjustments')}
                        </h3>
                    </div>
                    {adjustmentsList.length === 0 ? (
                        <div className="p-4 sm:p-6">
                            <EmptyState
                                icon={ArrowLeftRight}
                                title={t('patientDetails.billing.adjustments.empty_title', 'No account adjustments yet')}
                                description={canAdjustPatientAccount
                                    ? t('patientDetails.billing.adjustments.empty_description', 'Apply a general discount, refund, or credit transfer to this account.')
                                    : t('patientDetails.billing.adjustments.empty_readonly', 'Adjustments recorded by the finance team will appear here.')}
                                action={canAdjustPatientAccount ? (
                                    <Button
                                        type="button"
                                        variant="primary"
                                        size="sm"
                                        data-testid="btn-empty-adjustment"
                                        onClick={() => setAdjustmentModalMode('general_discount')}
                                    >
                                        {t('patientDetails.billing.adjustments.add_btn', 'New Adjustment')}
                                    </Button>
                                ) : undefined}
                            />
                        </div>
                    ) : (
                        <div className="overflow-x-auto">
                            <table className="w-full text-start">
                                <thead className="bg-surface-subtle text-text-secondary text-xs font-semibold">
                                    <tr>
                                        <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.adjustments.table.type', 'Type')}</th>
                                        <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.adjustments.table.amount', 'Amount')}</th>
                                        <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.adjustments.table.doctor', 'Doctor')}</th>
                                        <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.adjustments.table.counterparty', 'Other Patient')}</th>
                                        <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.adjustments.table.date', 'Date')}</th>
                                        <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.adjustments.table.notes', 'Notes')}</th>
                                        {canAdjustPatientAccount && (
                                            <th className="p-3.5 whitespace-nowrap text-start">{t('patientDetails.billing.adjustments.table.actions', 'Actions')}</th>
                                        )}
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-border">
                                    {adjustmentsList.map((row) => (
                                        <tr key={row.id} className="hover:bg-surface-hover/50 transition-colors">
                                            <td className="p-3.5 whitespace-nowrap font-medium text-text-primary">
                                                {t(
                                                    `patientDetails.billing.adjustments.types.${row.adjustment_type}`,
                                                    row.adjustment_type,
                                                )}
                                            </td>
                                            <td className="p-3.5 whitespace-nowrap font-semibold text-text-primary tabular-nums">
                                                <MoneyAmount value={row.amount} />
                                            </td>
                                            <td className="p-3.5 whitespace-nowrap text-sm text-text-secondary">
                                                {row.doctor_name || '-'}
                                            </td>
                                            <td className="p-3.5 whitespace-nowrap text-sm text-text-secondary">
                                                {row.counterparty_patient_name || '-'}
                                            </td>
                                            <td className="p-3.5 whitespace-nowrap text-sm text-text-secondary tabular-nums">
                                                {row.date ? formatClinicDate(row.date, { timeZone: tenantTimezone }) : '-'}
                                            </td>
                                            <td className="p-3.5 text-sm text-text-secondary">
                                                {row.notes || '-'}
                                            </td>
                                            {canAdjustPatientAccount && (
                                                <td className="p-3.5 whitespace-nowrap">
                                                    {!row.is_voided ? (
                                                        <button
                                                            type="button"
                                                            data-testid={`void-adjustment-${row.id}`}
                                                            onClick={() => {
                                                                setVoidTarget(row);
                                                                setVoidReason('');
                                                            }}
                                                            className="px-2.5 py-1 rounded-control text-xs font-semibold bg-rose-50 text-rose-700 hover:bg-rose-100 dark:bg-rose-950/40 dark:text-rose-300 transition-colors"
                                                        >
                                                            {t('patientDetails.billing.adjustments.void_btn', 'Void')}
                                                        </button>
                                                    ) : (
                                                        <span className="text-xs text-text-muted">
                                                            {t('patientDetails.billing.adjustments.voided_badge', 'Voided')}
                                                        </span>
                                                    )}
                                                </td>
                                            )}
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    )}
                </div>
            )}

            <PatientInstallmentsSection
                patientId={effectivePatientId}
                defaultTotal={Math.max(0, Number(totalRemaining) || 0)}
            />

            <PatientAccountAdjustmentModal
                isOpen={Boolean(adjustmentModalMode)}
                mode={adjustmentModalMode || 'general_discount'}
                patientId={effectivePatientId}
                patient={patient}
                summary={modalSummary}
                onClose={() => setAdjustmentModalMode(null)}
            />

            {creditReceipt && Number(creditReceipt.patient_id) === Number(effectivePatientId) && (
                <AllocateCreditModal payment={creditReceipt} patientId={effectivePatientId}
                    fileNumber={fileNumber} history={history} timeZone={tenantTimezone}
                    onClose={() => setCreditReceipt(null)} />
            )}
            <Modal
                isOpen={Boolean(voidPaymentTarget)}
                onClose={() => {
                    if (isVoidingPayment) return;
                    setVoidPaymentTarget(null);
                    setVoidPaymentReason('');
                }}
                title={t('finance.payments.confirm_void_title', 'تأكيد إلغاء سند التحصيل؟')}
                size="sm"
            >
                <div className="space-y-4">
                    {voidPaymentTarget && (
                        <p className="font-mono text-xs font-bold text-text-secondary tabular-nums">
                            #{voidPaymentTarget.receipt_number ?? voidPaymentTarget.id}
                        </p>
                    )}
                    <p className="text-sm text-slate-600 dark:text-slate-300">
                        {t(
                            'finance.payments.confirm_void_desc',
                            'سيتم إلغاء السند مع الاحتفاظ برقمه للسجل التدقيقي وإرجاع المبلغ لذمة المريض والأقساط المرتبطة فوراً.',
                        )}
                    </p>
                    <Input
                        data-testid="void-payment-reason-input"
                        label={t('finance.payments.void_reason_label', 'سبب الإلغاء (اختياري)')}
                        value={voidPaymentReason}
                        onChange={(e) => setVoidPaymentReason(e.target.value)}
                        placeholder={t('finance.payments.void_reason_placeholder', 'أدخل سبب الإلغاء...')}
                        disabled={isVoidingPayment}
                    />
                    <div className="flex justify-end gap-2">
                        <Button
                            type="button"
                            variant="secondary"
                            disabled={isVoidingPayment}
                            onClick={() => {
                                setVoidPaymentTarget(null);
                                setVoidPaymentReason('');
                            }}
                        >
                            {t('common.cancel', 'Cancel')}
                        </Button>
                        <Button
                            type="button"
                            variant="danger"
                            data-testid="confirm-void-payment-btn"
                            disabled={isVoidingPayment}
                            onClick={handleConfirmVoidPayment}
                        >
                            {isVoidingPayment
                                ? t('finance.payments.voiding', 'جاري الإلغاء...')
                                : t('finance.payments.confirm_void_btn', 'تأكيد الإلغاء')}
                        </Button>
                    </div>
                </div>
            </Modal>

            <Modal
                isOpen={Boolean(voidTarget)}
                onClose={() => {
                    setVoidTarget(null);
                    setVoidReason('');
                }}
                title={t('patientDetails.billing.adjustments.void_confirm_title', 'Void Account Adjustment')}
                size="sm"
            >
                <div className="space-y-4">
                    <p className="text-sm text-slate-600 dark:text-slate-300">
                        {t(
                            'patientDetails.billing.adjustments.void_confirm_desc',
                            'Are you sure you want to void this adjustment? Paired transfers will be voided together on both accounts.',
                        )}
                    </p>
                    <Input
                        label={t('patientDetails.billing.adjustments.void_reason_label', 'Void Reason (Optional)')}
                        value={voidReason}
                        onChange={(e) => setVoidReason(e.target.value)}
                        placeholder={t('patientDetails.billing.adjustments.void_reason_placeholder', 'Enter reason...')}
                    />
                    <div className="flex justify-end gap-2">
                        <Button
                            type="button"
                            variant="secondary"
                            onClick={() => {
                                setVoidTarget(null);
                                setVoidReason('');
                            }}
                        >
                            {t('common.cancel', 'Cancel')}
                        </Button>
                        <Button
                            type="button"
                            variant="danger"
                            disabled={voidAdjustmentMutation.isPending}
                            onClick={handleConfirmVoidAdjustment}
                        >
                            {voidAdjustmentMutation.isPending
                                ? t('common.saving', 'Saving...')
                                : t('patientDetails.billing.adjustments.void_btn', 'Void')}
                        </Button>
                    </div>
                </div>
            </Modal>
        </div>
    );
};

export default PatientBilling;
