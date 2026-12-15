import { Banknote, Landmark, CreditCard, Check } from 'lucide-react';
import { useTranslation } from 'react-i18next';

const PaymentsManager = ({ payments, tenants, plans }) => {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');

    return (
        <div className="bg-white dark:bg-slate-900 rounded-card border border-slate-200/80 dark:border-slate-800 overflow-hidden" dir={isRtl ? 'rtl' : 'ltr'}>
            <div className="overflow-x-auto w-full">
                <table className="w-full text-start">
                    <thead className="bg-slate-50 dark:bg-slate-800/50 text-slate-500 dark:text-slate-400 text-xs font-bold border-b border-slate-100 dark:border-slate-800">
                        <tr>
                            <th className="px-4 py-3.5 whitespace-nowrap">{t('super_admin.payments.date_col')}</th>
                            <th className="px-4 py-3.5 whitespace-nowrap">{t('super_admin.payments.tenant_col')}</th>
                            <th className="px-4 py-3.5 whitespace-nowrap">{t('super_admin.payments.plan_col')}</th>
                            <th className="px-4 py-3.5 whitespace-nowrap">{t('super_admin.payments.amount_col')}</th>
                            <th className="px-4 py-3.5 whitespace-nowrap">{t('super_admin.payments.paid_by_col')}</th>
                            <th className="px-4 py-3.5 whitespace-nowrap">{t('super_admin.payments.method_col')}</th>
                            <th className="px-4 py-3.5 whitespace-nowrap">{t('super_admin.payments.status_col')}</th>
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                        {(Array.isArray(payments) && payments.length > 0) ? payments.map(payment => {
                            const tenantName = Array.isArray(tenants) ? (tenants.find(t => t.id === payment.tenant_id)?.name || tenants.find(t => t.id === payment.tenant_id)?.clinic_name) : '-';
                            const planObj = Array.isArray(plans) ? plans.find(p => p.id === payment.plan_id) : null;
                            const planName = planObj ? (isRtl ? planObj.display_name_ar : planObj.display_name_en || planObj.name) : '-';
                            const amountFormatted = payment.amount != null ? Number(payment.amount).toLocaleString(isRtl ? 'ar-EG' : 'en-US') : '0';
                            const dateFormatted = payment.payment_date ? new Date(payment.payment_date).toLocaleDateString(isRtl ? 'ar-EG' : 'en-US', { year: 'numeric', month: 'long', day: 'numeric' }) : '-';

                            return (
                                <tr key={payment.id} className="hover:bg-slate-50/50 dark:hover:bg-slate-800/40 transition-colors">
                                    <td className="px-4 py-3.5 font-medium text-sm text-slate-600 dark:text-slate-400 tabular-nums whitespace-nowrap">
                                        {dateFormatted}
                                    </td>
                                    <td className="px-4 py-3.5 font-bold text-sm text-slate-900 dark:text-slate-200 whitespace-nowrap">
                                        {tenantName || '-'}
                                    </td>
                                    <td className="px-4 py-3.5 text-sm font-medium text-slate-600 dark:text-slate-400 whitespace-nowrap">
                                        {planName || '-'}
                                    </td>
                                    <td className="px-4 py-3.5 font-bold text-sm text-emerald-600 dark:text-emerald-400 tabular-nums whitespace-nowrap">
                                        +{amountFormatted} {t('super_admin.finance.currency')}
                                    </td>
                                    <td className="px-4 py-3.5 text-sm font-semibold text-slate-700 dark:text-slate-300 whitespace-nowrap">
                                        {payment.paid_by || '-'}
                                    </td>
                                    <td className="px-4 py-3.5 whitespace-nowrap">
                                        <span className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-bold ${payment.payment_method === 'cash' ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300' :
                                            payment.payment_method === 'bank_transfer' ? 'bg-blue-100 text-blue-700 dark:bg-blue-950/40 dark:text-blue-300' :
                                                'bg-teal-100 text-teal-700 dark:bg-teal-950/40 dark:text-teal-300'
                                            }`}>
                                            {payment.payment_method === 'cash' && <Banknote size={14} />}
                                            {payment.payment_method === 'bank_transfer' && <Landmark size={14} />}
                                            {payment.payment_method === 'credit_card' && <CreditCard size={14} />}

                                            {payment.payment_method === 'cash' ? t('super_admin.payments.cash') :
                                                payment.payment_method === 'bank_transfer' ? t('super_admin.payments.bank_transfer') :
                                                    t('super_admin.payments.credit_card')}
                                        </span>
                                    </td>
                                    <td className="px-4 py-3.5 whitespace-nowrap">
                                        <div className="flex items-center gap-1 text-emerald-600 dark:text-emerald-400 text-sm font-bold">
                                            <Check size={15} /> {t('super_admin.payments.completed')}
                                        </div>
                                    </td>
                                </tr>
                            );
                        }) : (
                            <tr>
                                <td colSpan="7" className="p-10 text-center text-slate-500 dark:text-slate-400 text-sm">{t('super_admin.payments.no_payments')}</td>
                            </tr>
                        )}
                    </tbody>
                </table>
            </div>
        </div>
    );
};

export default PaymentsManager;
