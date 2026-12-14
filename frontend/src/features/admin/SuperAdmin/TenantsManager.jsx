import { useState } from 'react';
import { Edit3, Clock, Trash2, Key, CalendarPlus, RotateCcw, Search, Loader2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';

const TenantsManager = ({
    tenants,
    plans,
    handlePlanChange,
    getDaysRemaining,
    handleArchiveTenant,
    handleRestoreTenant,
    handlePermanentDelete,
    onResetPassword,
    onManualRenew,
    onSelectTenant,
    onSearch,
    searchLoading = false,
    hasMore = false,
    loadingMore = false,
    onLoadMore,
}) => {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');
    const [searchTerm, setSearchTerm] = useState('');

    const handleSearchSubmit = (e) => {
        e.preventDefault();
        if (onSearch) onSearch(searchTerm);
    };

    return (
        <div className="space-y-6" dir={isRtl ? 'rtl' : 'ltr'}>
            {onSearch && (
                <div className="flex flex-col md:flex-row justify-between items-center gap-4 bg-white dark:bg-slate-900 p-4 rounded-card border border-slate-200/80 dark:border-slate-800">
                    <form
                        onSubmit={handleSearchSubmit}
                        className="flex items-center gap-2 w-full md:w-1/2 bg-slate-50 dark:bg-slate-800 px-3 py-1.5 rounded-xl border border-slate-200 dark:border-slate-700 focus-within:border-indigo-500 transition-colors"
                    >
                        <Search className="text-text-muted shrink-0" size={17} />
                        <input
                            type="text"
                            placeholder={t('super_admin.tenants.search_placeholder', 'ابحث باسم العيادة أو النطاق أو الهاتف...')}
                            className="bg-transparent border-none outline-none w-full font-semibold text-slate-800 dark:text-slate-200 placeholder-slate-400 text-start text-sm"
                            value={searchTerm}
                            onChange={(e) => setSearchTerm(e.target.value)}
                        />
                        <button
                            type="submit"
                            disabled={searchLoading}
                            className="bg-indigo-600 hover:bg-indigo-700 disabled:opacity-50 text-white px-3.5 py-1.5 rounded-lg text-xs font-bold transition-colors flex items-center gap-1.5 shrink-0 cursor-pointer"
                        >
                            {searchLoading && <Loader2 size={14} className="animate-spin" />}
                            <span>{searchLoading ? t('common.searching', 'جاري البحث...') : t('super_admin.tenants.search_btn', 'بحث')}</span>
                        </button>
                    </form>
                </div>
            )}

            <div className="bg-white dark:bg-slate-900 rounded-card border border-slate-200/80 dark:border-slate-800 overflow-hidden">
            <div className="overflow-x-auto min-w-full">
                <table className="w-full text-start">
                    <thead>
                        <tr className="bg-slate-50 dark:bg-slate-800/50 text-slate-500 dark:text-slate-400 text-xs font-bold text-start border-b border-slate-100 dark:border-slate-800">
                            <th className="px-4 py-3.5 text-start">{t('super_admin.tenants.title', 'العيادة والمستأجر')}</th>
                            <th className="px-4 py-3.5 text-start">{t('super_admin.tenants.plan', 'الباقة')}</th>
                            <th className="px-4 py-3.5 text-center">{t('super_admin.tenants.status', 'الحالة')}</th>
                            <th className="px-4 py-3.5 text-center">{t('super_admin.tenants.duration', 'المدة المتبقية')}</th>
                            <th className="px-4 py-3.5 text-start">{t('super_admin.tenants.revenue', 'الإيرادات')}</th>
                            <th className="px-4 py-3.5 text-center">{t('super_admin.tenants.actions', 'الإجراءات')}</th>
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                        {(tenants || []).map((tenant) => {
                            const daysLeft = getDaysRemaining(tenant.subscription_end_date);
                            const isDeleted = tenant.is_deleted;
                            const domainDisplay = tenant.domain ? `${tenant.domain}.dentix.com` : '—';

                            return (
                                <tr key={tenant.id} className={`transition-colors ${isDeleted ? 'bg-rose-50/50 dark:bg-rose-950/15' : 'hover:bg-slate-50/50 dark:hover:bg-slate-800/40'}`}>
                                    <td className="px-4 py-3.5 font-bold text-slate-800 dark:text-slate-200">
                                        <div className="flex items-center gap-3 cursor-pointer group" onClick={() => onSelectTenant && onSelectTenant(tenant.id)}>
                                            <div className={`w-9 h-9 rounded-xl flex items-center justify-center font-bold text-sm shrink-0 ${isDeleted ? 'bg-rose-100 text-rose-600 dark:bg-rose-950/40 dark:text-rose-400' : 'bg-indigo-100 text-indigo-600 dark:bg-indigo-900/50 dark:text-indigo-400'}`}>
                                                {tenant.name?.charAt(0) || '?'}
                                            </div>
                                            <div className="flex flex-col text-start">
                                                <span className="group-hover:text-indigo-600 dark:group-hover:text-indigo-400 transition-colors text-sm font-bold">{tenant.name || 'بدون اسم'}</span>
                                                <span className="text-xs text-text-muted font-medium" dir="ltr">{domainDisplay}</span>
                                                {isDeleted && <span className="text-xs text-rose-500 font-bold">({t('super_admin.tenants.archived', 'مؤرشفة')})</span>}
                                            </div>
                                        </div>
                                    </td>
                                    <td className="px-4 py-3.5">
                                        {!isDeleted ? (
                                            <div className="relative">
                                                <select
                                                    value={tenant.plan_id || ''}
                                                    onChange={(e) => handlePlanChange(e, tenant.id)}
                                                    className={`appearance-none w-full bg-slate-50 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-300 py-2 ${isRtl ? 'pe-3.5 ps-9' : 'ps-3.5 pe-9'} rounded-xl focus:outline-none focus:ring-2 focus:ring-indigo-500 font-semibold text-xs cursor-pointer`}
                                                >
                                                    <option value="" disabled>{t('super_admin.tenants.select_plan', 'اختر الباقة')}</option>
                                                    {(plans || []).map(p => (
                                                        <option key={p.id} value={p.id}>{i18n.language?.startsWith('ar') ? (p.display_name_ar || p.name) : (p.display_name_en || p.name)}</option>
                                                    ))}
                                                </select>
                                                <Edit3 size={14} className={`absolute ${isRtl ? 'start-3' : 'end-3'} top-1/2 -translate-y-1/2 text-text-muted pointer-events-none`} />
                                            </div>
                                        ) : (
                                            <span className="text-text-muted text-sm font-bold">—</span>
                                        )}
                                    </td>
                                    <td className="px-4 py-3.5 text-center">
                                        <span className={`px-3 py-1 rounded-full text-xs font-bold inline-flex items-center gap-1.5 ${!isDeleted && tenant.is_active && (daysLeft === null || daysLeft >= 0)
                                            ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950/40 dark:text-emerald-300'
                                            : 'bg-rose-100 text-rose-700 dark:bg-rose-950/40 dark:text-rose-300'
                                            }`}>
                                            <span className={`w-1.5 h-1.5 rounded-full ${!isDeleted && tenant.is_active && (daysLeft === null || daysLeft >= 0) ? 'bg-emerald-500' : 'bg-rose-500'}`} />
                                            {isDeleted ? (t('super_admin.tenants.archived', 'مؤرشف') || 'مؤرشف') : (!tenant.is_active || (daysLeft !== null && daysLeft < 0) ? (t('super_admin.tenants.inactive', 'غير نشط') || 'غير نشط') : (t('super_admin.tenants.active', 'نشط') || 'نشط'))}
                                        </span>
                                    </td>

                                    <td className="px-4 py-3.5 text-center">
                                        <div className="flex justify-center">
                                            {daysLeft !== null ? (
                                                <div className={`flex items-center gap-1.5 font-bold text-xs tabular-nums ${daysLeft < 7 ? 'text-rose-600 dark:text-rose-400' : 'text-slate-600 dark:text-slate-300'}`}>
                                                    <Clock size={14} />
                                                    <span>{daysLeft} {t('common.days', 'يوم')}</span>
                                                </div>
                                            ) : (
                                                <span className="text-text-muted text-lg font-bold">∞</span>
                                            )}
                                        </div>
                                    </td>
                                    <td className="px-4 py-3.5 font-bold text-emerald-600 dark:text-emerald-400 text-sm text-start tabular-nums whitespace-nowrap">
                                        {Number(tenant.total_revenue || 0).toLocaleString()} {t('super_admin.finance.currency', 'USD')}
                                    </td>
                                    <td className="px-4 py-3.5 text-center">
                                        {!isDeleted ? (
                                            <div className="flex items-center justify-center gap-1.5">
                                                <button
                                                    type="button"
                                                    onClick={() => onSelectTenant && onSelectTenant(tenant.id)}
                                                    className="inline-flex items-center justify-center w-8 h-8 bg-indigo-50 hover:bg-indigo-100 dark:bg-indigo-900/30 dark:hover:bg-indigo-900/50 text-indigo-600 dark:text-indigo-400 rounded-lg transition-colors cursor-pointer"
                                                    title={t('super_admin.tenants.details', 'تفاصيل العيادة')}
                                                >
                                                    <Edit3 size={15} />
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => onManualRenew && onManualRenew(tenant)}
                                                    className="inline-flex items-center justify-center w-8 h-8 bg-emerald-50 hover:bg-emerald-100 dark:bg-emerald-900/30 dark:hover:bg-emerald-900/50 text-emerald-600 dark:text-emerald-400 rounded-lg transition-colors cursor-pointer"
                                                    title={t('super_admin.tenants.manual_renewal', 'تجديد اشتراك يدوي')}
                                                >
                                                    <CalendarPlus size={15} />
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => onResetPassword && onResetPassword(tenant.id)}
                                                    className="inline-flex items-center justify-center w-8 h-8 bg-amber-50 hover:bg-amber-100 dark:bg-amber-900/30 dark:hover:bg-amber-900/50 text-amber-600 dark:text-amber-400 rounded-lg transition-colors cursor-pointer"
                                                    title={t('super_admin.tenants.reset_password', 'إعادة تعيين كلمة المرور')}
                                                >
                                                    <Key size={15} />
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => handleArchiveTenant(tenant.id)}
                                                    className="inline-flex items-center justify-center w-8 h-8 bg-rose-50 hover:bg-rose-100 dark:bg-rose-900/30 dark:hover:bg-rose-900/50 text-rose-600 dark:text-rose-400 rounded-lg transition-colors cursor-pointer"
                                                    title={t('super_admin.tenants.archive_action', 'أرشفة العيادة (قابلة للاستعادة)')}
                                                >
                                                    <Trash2 size={15} />
                                                </button>
                                            </div>
                                        ) : (
                                            <div className="flex items-center justify-center gap-2">
                                                <button
                                                    type="button"
                                                    onClick={() => handleRestoreTenant(tenant.id)}
                                                    className="inline-flex items-center gap-1 px-2.5 py-1.5 bg-emerald-100 hover:bg-emerald-200 dark:bg-emerald-900/40 text-emerald-700 dark:text-emerald-300 rounded-lg text-xs font-bold transition-colors cursor-pointer"
                                                >
                                                    <RotateCcw size={14} />
                                                    <span>{t('super_admin.tenants.restore', 'استعادة')}</span>
                                                </button>
                                                <button
                                                    type="button"
                                                    onClick={() => handlePermanentDelete(tenant.id)}
                                                    className="inline-flex items-center gap-1 px-2.5 py-1.5 bg-rose-600 hover:bg-rose-700 text-white rounded-lg text-xs font-bold transition-colors cursor-pointer"
                                                    title={t('super_admin.tenants.permanent_delete_title', 'حذف نهائي مدمر')}
                                                >
                                                    <Trash2 size={14} />
                                                    <span>{t('super_admin.tenants.permanent_short', 'حذف نهائي')}</span>
                                                </button>
                                            </div>
                                        )}
                                    </td>
                                </tr>
                            );
                        })}
                        {tenants.length === 0 && (
                            <tr>
                                <td colSpan="6" className="p-10 text-center text-text-muted font-bold">
                                    {searchTerm
                                        ? t('super_admin.tenants.no_search_results', 'لم يتم العثور على عيادات تطابق البحث')
                                        : t('super_admin.tenants.no_tenants', 'لا توجد عيادات مسجلة')}
                                </td>
                            </tr>
                        )}
                    </tbody>
                </table>
            </div>
            </div>

            {hasMore && onLoadMore && (
                <div className="flex justify-center pt-2">
                    <button
                        type="button"
                        onClick={onLoadMore}
                        disabled={loadingMore}
                        className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-white dark:bg-slate-900 border border-slate-200 dark:border-slate-700 text-slate-700 dark:text-slate-200 font-bold text-sm hover:bg-slate-50 dark:hover:bg-slate-800 disabled:opacity-50 transition-colors cursor-pointer"
                    >
                        {loadingMore && <Loader2 size={16} className="animate-spin" />}
                        <span>{loadingMore ? t('common.loading', 'جاري التحميل...') : t('common.load_more')}</span>
                    </button>
                </div>
            )}
        </div>
    );
};

export default TenantsManager;
