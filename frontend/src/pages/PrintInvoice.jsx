import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { getPatientInvoice } from '../api';

function formatMoney(value) {
    if (value === null || value === undefined) return '0.00';
    return Number(value).toLocaleString('en-US', {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
    });
}

export default function PrintInvoice() {
    const { id } = useParams();
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');
    const dateLocale = isRtl ? 'ar-EG' : 'en-US';
    const [invoice, setInvoice] = useState(null);
    const [error, setError] = useState(null);

    useEffect(() => {
        let cancelled = false;
        async function fetchData() {
            try {
                const res = await getPatientInvoice(id);
                if (cancelled) return;
                setInvoice(res.data);
                // Auto print after small delay
                setTimeout(() => window.print(), 500);
            } catch (err) {
                if (!cancelled) {
                    setError(
                        err?.response?.status === 403
                            ? t('print_invoice.error_forbidden')
                            : t('print_invoice.error_load')
                    );
                }
            }
        }
        fetchData();
        return () => { cancelled = true; };
    }, [id, t]);

    if (error) {
        return (
            <div className="p-8 text-center text-red-600 font-cairo" dir={isRtl ? 'rtl' : 'ltr'}>
                {error}
            </div>
        );
    }
    if (!invoice) {
        return <div className="p-8 text-center" dir={isRtl ? 'rtl' : 'ltr'}>{t('print_invoice.loading')}</div>;
    }

    const currencyLabel = invoice.currency === 'EGP' ? t('print_invoice.currency_egp') : invoice.currency;
    const { totals } = invoice;

    return (
        <div className="print-light-surface min-h-screen bg-white p-8 font-cairo text-slate-900 dark:text-slate-900" dir={isRtl ? 'rtl' : 'ltr'}>
            {/* Header */}
            <div className="mb-8 flex items-end justify-between border-b-2 border-slate-800 pb-4">
                <div>
                    <h1 className="text-3xl font-bold text-slate-900">{invoice.clinic_name}</h1>
                    {invoice.clinic_tagline && <p className="mt-1 text-slate-600">{invoice.clinic_tagline}</p>}
                </div>
                <div className="text-end text-sm tabular-nums text-slate-600">
                    <p>
                        {t('print_invoice.date')}{' '}
                        {invoice.data_as_of
                            ? new Date(invoice.data_as_of).toLocaleDateString(dateLocale)
                            : new Date().toLocaleDateString(dateLocale)}
                    </p>
                    <p>{t('print_invoice.invoice_number')} {invoice.invoice_number}</p>
                </div>
            </div>
            {/* Patient Info */}
            <div className="mb-8 rounded-lg border border-slate-200 bg-slate-50 p-4">
                <h2 className="mb-2 text-lg font-bold text-slate-900">{t('print_invoice.patient_info')}</h2>
                <div className="grid grid-cols-2 gap-4">
                    <p>
                        <span className="text-slate-500">{t('print_invoice.patient_name')}</span>{' '}
                        <span className="font-bold text-slate-900">{invoice.patient_name}</span>
                        {(() => {
                            const invoiceFileNumber = Object.prototype.hasOwnProperty.call(invoice, 'clinic_file_number')
                                ? invoice.clinic_file_number
                                : invoice.patient_file_number;
                            return invoiceFileNumber != null ? (
                                <span className="ms-2 font-mono text-xs tabular-nums text-slate-600">
                                    (#{invoiceFileNumber})
                                </span>
                            ) : null;
                        })()}
                    </p>
                    <p>
                        <span className="text-slate-500">{t('print_invoice.patient_phone')}</span>{' '}
                        <span dir="ltr" className="font-mono tabular-nums text-slate-900">{invoice.patient_phone || '-'}</span>
                    </p>
                </div>
            </div>
            {/* Treatments Table */}
            <div className="mb-8">
                <table className="w-full border-collapse text-start">
                    <thead>
                        <tr className="border-b border-slate-300">
                            <th className="py-2 text-start text-slate-600">{t('print_invoice.col_procedure')}</th>
                            <th className="w-32 py-2 text-start text-slate-600">{t('print_invoice.col_date')}</th>
                            <th className="w-24 py-2 text-start text-slate-600">{t('print_invoice.col_cost')}</th>
                            <th className="w-24 py-2 text-start text-slate-600">{t('print_invoice.col_discount')}</th>
                            <th className="w-28 py-2 text-start text-slate-600">{t('print_invoice.col_net')}</th>
                        </tr>
                    </thead>
                    <tbody>
                        {invoice.line_items.map((item) => (
                            <tr key={item.id} className="border-b border-slate-100">
                                <td className="py-3 font-bold text-slate-800">
                                    {item.diagnosis} - {item.procedure}{' '}
                                    <span className="text-xs tabular-nums text-slate-500">
                                        ({item.tooth_numbers || item.tooth_number || t('print_invoice.tooth_general')})
                                    </span>
                                </td>
                                <td className="py-3 tabular-nums text-slate-600">
                                    {item.date ? new Date(item.date).toLocaleDateString(dateLocale) : '-'}
                                </td>
                                <td className="py-3 font-mono tabular-nums text-slate-800">{formatMoney(item.cost)}</td>
                                <td className="py-3 font-mono tabular-nums text-slate-800">{formatMoney(item.discount)}</td>
                                <td className="py-3 font-mono font-bold tabular-nums text-slate-900">{formatMoney(item.net_amount)}</td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
            {/* Totals */}
            <div className="flex justify-end">
                <div className="w-64 space-y-2 tabular-nums">
                    <div className="flex justify-between border-b border-slate-100 py-2">
                        <span className="text-slate-600">{t('print_invoice.gross_total')}</span>
                        <span className="text-lg font-bold text-slate-900">{formatMoney(totals.gross_total)} {currencyLabel}</span>
                    </div>
                    <div className="flex justify-between border-b border-slate-100 py-2">
                        <span className="text-slate-600">{t('print_invoice.discount_total')}</span>
                        <span className="text-slate-800">{formatMoney(totals.discount_total)} {currencyLabel}</span>
                    </div>
                    {Number(totals.general_discount_total || 0) !== 0 && (
                        <div className="flex justify-between border-b border-slate-100 py-1 text-sm text-amber-700">
                            <span>{t('print_invoice.general_discount_total', 'Incl. General Discount')}</span>
                            <span>{formatMoney(totals.general_discount_total)} {currencyLabel}</span>
                        </div>
                    )}
                    <div className="flex justify-between border-b border-slate-100 py-2">
                        <span className="text-slate-600">{t('print_invoice.net_total')}</span>
                        <span className="font-bold text-slate-900">{formatMoney(totals.net_total)} {currencyLabel}</span>
                    </div>
                    <div className="flex justify-between border-b border-slate-100 py-2 text-green-700">
                        <span>{t('print_invoice.paid_total')}</span>
                        <span className="font-bold">{formatMoney(totals.paid_total)} {currencyLabel}</span>
                    </div>
                    {Number(totals.refund_total || 0) !== 0 && (
                        <div className="flex justify-between border-b border-slate-100 py-1 text-sm text-rose-600">
                            <span>{t('print_invoice.refund_total', 'Refunded')}</span>
                            <span>{formatMoney(totals.refund_total)} {currencyLabel}</span>
                        </div>
                    )}
                    {Number(totals.transfer_net || 0) !== 0 && (
                        <div className="flex justify-between border-b border-slate-100 py-1 text-sm text-sky-700">
                            <span>{t('print_invoice.transfer_net', 'Credit Transfers Net')}</span>
                            <span>{formatMoney(totals.transfer_net)} {currencyLabel}</span>
                        </div>
                    )}
                    <div className="flex justify-between py-2 text-xl font-bold text-slate-900">
                        <span>
                            {Number(totals.remaining_total || 0) < 0
                                ? t('print_invoice.credit_balance', 'Credit Balance')
                                : t('print_invoice.remaining_total')}
                        </span>
                        <span>
                            {formatMoney(
                                Number(totals.remaining_total || 0) < 0
                                    ? Math.abs(Number(totals.remaining_total || 0))
                                    : totals.remaining_total,
                            )}{' '}
                            {currencyLabel}
                        </span>
                    </div>
                </div>
            </div>
            {/* Footer */}
            {(invoice.clinic_address || invoice.clinic_phone) && (
                <div className="fixed bottom-0 start-0 end-0 border-t border-slate-100 p-8 text-center text-sm text-slate-600">
                    {invoice.clinic_address && <p>{t('print_invoice.clinic_address')} {invoice.clinic_address}</p>}
                    {invoice.clinic_phone && (
                        <p>{t('print_invoice.clinic_phone')} <span dir="ltr" className="font-mono tabular-nums">{invoice.clinic_phone}</span></p>
                    )}
                </div>
            )}
        </div>
    );
}
