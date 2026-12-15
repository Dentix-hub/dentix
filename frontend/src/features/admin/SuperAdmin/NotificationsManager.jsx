import { useState } from 'react';
import { Send, Bell, Trash2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { ConfirmDialog } from '@/shared/ui';

const NotificationsManager = ({
    notifForm,
    setNotifForm,
    handleSendNotification,
    notifications = [],
    handleDeleteNotification,
    tenants = [],
    isSending = false,
}) => {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');

    const [notifToDelete, setNotifToDelete] = useState(null);
    const [isDeleting, setIsDeleting] = useState(false);

    const handleTargetChange = (val) => {
        if (val === 'all') {
            setNotifForm(prev => ({
                ...prev,
                is_global: true,
                tenant_id: null,
            }));
        } else {
            setNotifForm(prev => ({
                ...prev,
                is_global: false,
                tenant_id: prev.tenant_id || (tenants.length > 0 ? tenants[0].id : null),
            }));
        }
    };

    const confirmDelete = async () => {
        if (!notifToDelete) return;
        setIsDeleting(true);
        try {
            if (handleDeleteNotification) {
                await handleDeleteNotification(notifToDelete.id);
            }
            setNotifToDelete(null);
        } finally {
            setIsDeleting(false);
        }
    };

    const safeNotifications = Array.isArray(notifications) ? notifications : [];

    return (
        <div className="space-y-6 animate-fade-in text-start" dir={isRtl ? 'rtl' : 'ltr'}>
            <div className="bg-white dark:bg-slate-900 p-6 rounded-card border border-slate-200/80 dark:border-slate-800">
                <h3 className="text-lg font-bold mb-5 flex items-center gap-2 text-slate-900 dark:text-white">
                    <Send className="text-indigo-500" size={18} />
                    {t('super_admin.notifications.title') || 'إرسال إشعار للنظام'}
                </h3>

                <form
                    onSubmit={(e) => {
                        e.preventDefault();
                        if (!isSending && handleSendNotification) {
                            handleSendNotification();
                        }
                    }}
                    className="grid grid-cols-1 md:grid-cols-2 gap-5"
                >
                    <div className="space-y-4">
                        <div>
                            <label htmlFor="notif_title" className="block text-sm font-semibold text-slate-600 dark:text-slate-300 mb-1.5">
                                {t('super_admin.notifications.form_title') || 'عنوان الإشعار'}
                            </label>
                            <input
                                id="notif_title"
                                type="text"
                                value={notifForm.title}
                                onChange={(e) => setNotifForm(prev => ({ ...prev, title: e.target.value }))}
                                className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-sm text-slate-800 dark:text-white focus:ring-2 focus:ring-indigo-500 outline-none font-semibold"
                                placeholder={t('super_admin.notifications.form_title') || 'عنوان الإشعار'}
                            />
                        </div>

                        <div className="flex gap-3">
                            <div className="flex-1">
                                <label htmlFor="notif_type" className="block text-sm font-semibold text-slate-600 dark:text-slate-300 mb-1.5">
                                    {t('super_admin.notifications.alert_type') || 'نوع التنبيه'}
                                </label>
                                <select
                                    id="notif_type"
                                    value={notifForm.type}
                                    onChange={(e) => setNotifForm(prev => ({ ...prev, type: e.target.value }))}
                                    className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-sm text-slate-800 dark:text-white focus:ring-2 focus:ring-indigo-500 outline-none font-semibold cursor-pointer"
                                >
                                    <option value="info">{t('super_admin.notifications.info') || 'معلومات'}</option>
                                    <option value="warning">{t('super_admin.notifications.warning') || 'تحذير'}</option>
                                    <option value="success">{t('super_admin.notifications.success') || 'نجاح'}</option>
                                    <option value="error">{t('super_admin.notifications.error') || 'خطأ'}</option>
                                    <option value="system">{t('super_admin.notifications.system') || 'نظام'}</option>
                                </select>
                            </div>
                            <div className="flex-1">
                                <label htmlFor="notif_target" className="block text-sm font-semibold text-slate-600 dark:text-slate-300 mb-1.5">
                                    {t('super_admin.notifications.target') || 'المستهدف'}
                                </label>
                                <select
                                    id="notif_target"
                                    value={notifForm.is_global ? 'all' : 'specific'}
                                    onChange={(e) => handleTargetChange(e.target.value)}
                                    className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-sm text-slate-800 dark:text-white focus:ring-2 focus:ring-indigo-500 outline-none font-semibold cursor-pointer"
                                >
                                    <option value="all">{t('super_admin.notifications.all_clinics') || 'جميع العيادات'}</option>
                                    <option value="specific">{t('super_admin.notifications.specific_clinic') || 'عيادة محددة'}</option>
                                </select>
                            </div>
                        </div>

                        {!notifForm.is_global && (
                            <div>
                                <label htmlFor="notif_tenant_id" className="block text-sm font-semibold text-slate-600 dark:text-slate-300 mb-1.5">
                                    {t('super_admin.notifications.select_clinic') || 'اختر العيادة'}
                                </label>
                                <select
                                    id="notif_tenant_id"
                                    value={notifForm.tenant_id || ''}
                                    onChange={(e) => setNotifForm(prev => ({ ...prev, tenant_id: e.target.value ? parseInt(e.target.value, 10) : null }))}
                                    className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-sm text-slate-800 dark:text-white focus:ring-2 focus:ring-indigo-500 outline-none font-semibold cursor-pointer"
                                >
                                    <option value="" disabled>{t('super_admin.notifications.select_clinic') || 'اختر العيادة'}...</option>
                                    {(tenants || []).map(t => (
                                        <option key={t.id} value={t.id}>{t.name}</option>
                                    ))}
                                </select>
                            </div>
                        )}
                    </div>

                    <div className="flex flex-col">
                        <label htmlFor="notif_content" className="block text-sm font-semibold text-slate-600 dark:text-slate-300 mb-1.5">
                            {t('super_admin.notifications.content') || 'محتوى الإشعار'}
                        </label>
                        <textarea
                            id="notif_content"
                            value={notifForm.content}
                            onChange={(e) => setNotifForm(prev => ({ ...prev, content: e.target.value }))}
                            className="flex-1 px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-sm text-slate-800 dark:text-white focus:ring-2 focus:ring-indigo-500 outline-none min-h-[120px]"
                            placeholder={(t('super_admin.notifications.content') || 'محتوى الإشعار') + "..."}
                        />
                        <button
                            type="submit"
                            disabled={isSending}
                            className="mt-3 w-full py-2.5 px-4 bg-indigo-600 hover:bg-indigo-700 disabled:bg-slate-400 dark:disabled:bg-slate-700 text-white rounded-xl font-bold text-sm flex items-center justify-center gap-2 transition-colors cursor-pointer"
                        >
                            <Bell size={18} />
                            {isSending ? (t('common.saving') || 'جاري الإرسال...') : (t('super_admin.notifications.broadcast_btn') || 'إرسال الإشعار')}
                        </button>
                    </div>
                </form>
            </div>

            <div className="bg-white dark:bg-slate-900 rounded-card border border-slate-200/80 dark:border-slate-800 overflow-hidden">
                <div className="px-5 py-4 border-b border-slate-100 dark:border-slate-800">
                    <h3 className="font-bold text-slate-900 dark:text-white">{t('super_admin.notifications.history_title') || 'سجل الإشعارات المرسلة'}</h3>
                </div>
                <div className="overflow-x-auto">
                    <table className="w-full text-start">
                        <thead className="bg-slate-50 dark:bg-slate-800/50 text-slate-500 dark:text-slate-400 text-xs font-bold border-b border-slate-100 dark:border-slate-800">
                            <tr>
                                <th className="px-4 py-3.5">{t('super_admin.notifications.date_col') || 'التاريخ'}</th>
                                <th className="px-4 py-3.5">{t('super_admin.notifications.form_title') || 'العنوان'}</th>
                                <th className="px-4 py-3.5">{t('super_admin.notifications.alert_type') || 'النوع'}</th>
                                <th className="px-4 py-3.5">{t('super_admin.notifications.target') || 'المستهدف'}</th>
                                <th className="px-4 py-3.5 text-center">{t('super_admin.support.actions_col') || 'الإجراءات'}</th>
                            </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                            {safeNotifications.length > 0 ? safeNotifications.map(notif => (
                                <tr key={notif.id} className="hover:bg-slate-50/50 dark:hover:bg-slate-800/40 transition-colors">
                                    <td className="px-4 py-3.5 text-xs text-slate-500 dark:text-slate-400 tabular-nums whitespace-nowrap">
                                        {notif.created_at ? new Date(notif.created_at).toLocaleDateString(i18n.language?.startsWith('ar') ? 'ar-EG' : 'en-US') : '-'}
                                    </td>
                                    <td className="px-4 py-3.5 font-bold text-sm text-slate-900 dark:text-white">{notif.title}</td>
                                    <td className="px-4 py-3.5 whitespace-nowrap">
                                        <span className={`px-2.5 py-1 rounded-lg text-xs font-bold ${notif.type === 'error' ? 'bg-rose-100 text-rose-700 dark:bg-rose-950/40 dark:text-rose-300' :
                                            notif.type === 'warning' ? 'bg-amber-100 text-amber-700 dark:bg-amber-950/40 dark:text-amber-300' :
                                                'bg-blue-100 text-blue-700 dark:bg-blue-950/40 dark:text-blue-300'
                                            }`}>
                                            {t(`super_admin.notifications.${notif.type}`) || notif.type}
                                        </span>
                                    </td>
                                    <td className="px-4 py-3.5 text-sm text-slate-700 dark:text-slate-300 whitespace-nowrap">
                                        {notif.is_global 
                                            ? (t('super_admin.notifications.all_clinics') || 'جميع العيادات') 
                                            : (tenants.find(tn => tn.id === notif.tenant_id)?.name || (t('super_admin.notifications.specific_clinic') || 'عيادة محددة'))}
                                    </td>
                                    <td className="px-4 py-3.5 text-center whitespace-nowrap">
                                        <button
                                            type="button"
                                            onClick={() => setNotifToDelete(notif)}
                                            className="text-rose-500 hover:bg-rose-50 dark:hover:bg-rose-950/30 p-1.5 rounded-lg transition-colors cursor-pointer"
                                            title={t('super_admin.notifications.delete_notif') || 'حذف الإشعار'}
                                            aria-label={t('super_admin.notifications.delete_notif') || 'حذف الإشعار'}
                                        >
                                            <Trash2 size={16} />
                                        </button>
                                    </td>
                                </tr>
                            )) : (
                                <tr>
                                    <td colSpan="5" className="p-10 text-center text-slate-500 dark:text-slate-400 text-sm">
                                        {t('super_admin.notifications.no_notifications') || 'لا توجد إشعارات سابقة'}
                                    </td>
                                </tr>
                            )}
                        </tbody>
                    </table>
                </div>
            </div>

            {/* Confirm Dialog for Deleting Notification */}
            <ConfirmDialog
                isOpen={Boolean(notifToDelete)}
                onClose={() => setNotifToDelete(null)}
                onConfirm={confirmDelete}
                title={t('super_admin.notifications.delete_title') || 'حذف الإشعار'}
                message={t('super_admin.notifications.delete_confirm_msg') || 'هل أنت متأكد من حذف هذا الإشعار؟'}
                confirmText={t('common.delete') || 'حذف'}
                cancelText={t('common.cancel') || 'إلغاء'}
                variant="danger"
                isLoading={isDeleting}
            />
        </div>
    );
};

export default NotificationsManager;
