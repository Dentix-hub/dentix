import { useEffect, useState } from 'react';
import { useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { getPatientInvoice } from '../api';
import { ContactLine, Letterhead, PrintDocument } from '../features/print/PrintDocument';

function formatMoney(value) {
    if (value === null || value === undefined) return '0.00';
    return Number(value).toLocaleString('en-US', {
        minimumFractionDigits: 2,
        maximumFractionDigits: 2,
    });
}

export default function PrintInvoice() {
    const { id } = useParams();
    return <DocumentForId key={id} id={id} />;
}

function DocumentForId({ id }) {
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

    const fileNumber = Object.prototype.hasOwnProperty.call(invoice, 'clinic_file_number')
        ? invoice.clinic_file_number
        : invoice.patient_file_number;
    const credit = Number(totals.remaining_total || 0) < 0;
    const summary = [
        [t('print_invoice.gross_total'), totals.gross_total],
        [t('print_invoice.discount_total'), totals.discount_total],
        [t('print_invoice.general_discount_total'), totals.general_discount_total, true],
        [t('print_invoice.net_total'), totals.net_total],
        [t('print_invoice.paid_total'), totals.paid_total],
        [t('print_invoice.refund_total'), totals.refund_total, true],
        [t('print_invoice.transfer_net'), totals.transfer_net, true],
    ];
    const columns = [
        t('print_invoice.col_procedure'), t('print_invoice.col_date'), t('print_invoice.col_cost'),
        t('print_invoice.col_discount'), t('print_invoice.col_net'),
    ];
    return (
        <PrintDocument kind="invoice" isRtl={isRtl}>
            <Letterhead
                name={invoice.clinic_name}
                subtitle={invoice.clinic_tagline}
                title={t('print_invoice.title')}
                reference={<p><span className="sr-only">{t('print_invoice.invoice_number')}</span><bdi dir="ltr">{invoice.invoice_number}</bdi></p>}
            >
                <div>
                    <dt>{t('print_invoice.patient_name')}</dt>
                    <dd>
                        <bdi>{invoice.patient_name}</bdi>
                        {fileNumber != null && <bdi className="doc-file" dir="ltr">(#{fileNumber})</bdi>}
                    </dd>
                </div>
                <div>
                    <dt>{t('print_invoice.patient_phone')}</dt>
                    <dd><bdi dir="ltr">{invoice.patient_phone || '-'}</bdi></dd>
                </div>
                <div>
                    <dt>{t('print_invoice.date')}</dt>
                    <dd><bdi>{(invoice.data_as_of ? new Date(invoice.data_as_of) : new Date()).toLocaleDateString(dateLocale)}</bdi></dd>
                </div>
            </Letterhead>
            <table className="invoice-items" aria-label={t('print_invoice.title')}>
                <thead>
                    <tr>{columns.map(label => <th key={label} scope="col">{label}</th>)}</tr>
                </thead>
                <tbody>
                    {invoice.line_items.map(item => (
                        <tr key={item.id}>
                            <td>
                                <strong><bdi>{item.procedure}</bdi></strong>
                                <div className="invoice-detail">
                                    {item.diagnosis && <bdi>{item.diagnosis} </bdi>}
                                    (<bdi>{item.tooth_numbers || item.tooth_number || t('print_invoice.tooth_general')}</bdi>)
                                </div>
                            </td>
                            <td data-label={columns[1]}><bdi>{item.date ? new Date(item.date).toLocaleDateString(dateLocale) : '-'}</bdi></td>
                            {[item.cost, item.discount, item.net_amount].map((amount, index) => (
                                <td key={index} data-label={columns[index + 2]}><bdi dir="ltr">{formatMoney(amount)}</bdi></td>
                            ))}
                        </tr>
                    ))}
                </tbody>
            </table>
            <div className="doc-end">
                <dl className="invoice-summary">
                    {summary.map(([label, amount, optional]) => optional && Number(amount || 0) === 0 ? null : (
                        <div key={label} className={optional ? 'invoice-adjustment' : undefined}>
                            <dt>{label}</dt>
                            <dd><bdi dir="ltr">{formatMoney(amount)}</bdi> {currencyLabel}</dd>
                        </div>
                    ))}
                    <div className="invoice-balance">
                        <dt>{credit ? t('print_invoice.credit_balance') : t('print_invoice.remaining_total')}</dt>
                        <dd><bdi dir="ltr">{formatMoney(credit ? Math.abs(Number(totals.remaining_total)) : totals.remaining_total)}</bdi> {currencyLabel}</dd>
                    </div>
                </dl>
                <ContactLine phone={invoice.clinic_phone} address={invoice.clinic_address} />
            </div>
        </PrintDocument>
    );
}
