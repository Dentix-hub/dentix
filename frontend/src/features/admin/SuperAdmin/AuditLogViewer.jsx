import { useState, useEffect, useCallback, useRef, useMemo } from 'react';
import logger from '@/utils/logger';
import { User, Activity, Search, RotateCcw, Download, ChevronRight, ChevronLeft, Eye, AlertCircle } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { DateTimePicker, toast, Modal } from '@/shared/ui';
import { api } from '@/api';

const AuditLogViewer = ({ tenants = [] }) => {
    const { t, i18n } = useTranslation();
    const isRtl = i18n.language?.startsWith('ar');
    const [data, setData] = useState({ logs: [], total: 0, pages: 0, current_page: 1 });
    const [loading, setLoading] = useState(false);
    const [fetchError, setFetchError] = useState(null);
    const [filters, setFilters] = useState({
        tenant_id: '',
        user_id: '',
        action: '',
        start_date: '',
        end_date: '',
        page: 1,
        limit: 20
    });

    const [selectedLog, setSelectedLog] = useState(null);
    const [reversalState, setReversalState] = useState({
        open: false,
        reason: '',
        loading: false,
    });
    const filtersRef = useRef(filters);
    filtersRef.current = filters;

    // Tenant ID to name lookup map
    const tenantMap = useMemo(() => {
        const map = new Map();
        (tenants || []).forEach(tenant => {
            if (tenant && tenant.id != null) {
                const label = tenant.name || tenant.clinic_name || `Tenant #${tenant.id}`;
                map.set(Number(tenant.id), label);
                map.set(String(tenant.id), label);
            }
        });
        return map;
    }, [tenants]);

    const getTenantLabel = useCallback((tenantId) => {
        if (tenantId == null || tenantId === '') {
            return t('super_admin.audit.system_global') || 'System Global';
        }
        return tenantMap.get(tenantId) || tenantMap.get(Number(tenantId)) || `Tenant #${tenantId}`;
    }, [tenantMap, t]);

    const fetchLogs = useCallback(async (requestedFilters = filtersRef.current) => {
        try {
            setLoading(true);
            setFetchError(null);
            const params = new URLSearchParams();
            const pageNum = Number(requestedFilters.page) || 1;
            const limitNum = Number(requestedFilters.limit) || 20;
            const skip = (pageNum - 1) * limitNum;

            params.append('skip', String(skip));
            params.append('limit', String(limitNum));

            Object.entries(requestedFilters).forEach(([key, val]) => {
                if (key !== 'page' && key !== 'limit' && val !== undefined && val !== null && val !== '') {
                    params.append(key, val);
                }
            });
            const res = await api.get(`/api/v1/admin/system/audit-logs?${params.toString()}`);
            const responseData = res.data.data || res.data;
            setData({
                logs: Array.isArray(responseData.logs) ? responseData.logs : [],
                total: responseData.total || 0,
                pages: responseData.pages || 0,
                current_page: responseData.current_page || 1
            });
        } catch (err) {
            logger.error('Fetch logs error:', err);
            setFetchError(err.response?.data?.detail || err.message || 'Failed to fetch audit logs');
        } finally {
            setLoading(false);
        }
    }, []);

    useEffect(() => {
        fetchLogs();
    }, [fetchLogs, filters.page, filters.limit]);

    const handleExport = async () => {
        try {
            const params = new URLSearchParams();
            Object.entries(filters).forEach(([key, val]) => {
                if (val && key !== 'page' && key !== 'limit') params.append(key, val);
            });
            const res = await api.get(`/api/v1/admin/system/audit-logs/export?${params.toString()}`, {
                responseType: 'blob'
            });
            const blob = new Blob([res.data], { type: 'text/csv;charset=utf-8;' });
            const url = window.URL.createObjectURL(blob);
            const link = document.createElement('a');
            link.href = url;
            link.setAttribute('download', `audit_logs_${new Date().toISOString().split('T')[0]}.csv`);
            document.body.appendChild(link);
            link.click();
            document.body.removeChild(link);
            window.URL.revokeObjectURL(url);
            toast.success(t('super_admin.audit.export_success') || 'تم تصدير سجل التدقيق بنجاح');
        } catch (err) {
            logger.error('Export logs error:', err);
            toast.error(t('super_admin.audit.export_error') || 'فشل في تصدير السجل');
        }
    };

    const handleFilterChange = (key, value) => {
        setFilters(prev => ({ ...prev, [key]: value, page: 1 }));
    };

    const handleReset = () => {
        const resetFilters = {
            tenant_id: '',
            user_id: '',
            action: '',
            start_date: '',
            end_date: '',
            page: 1,
            limit: 20
        };
        setFilters(resetFilters);
        fetchLogs(resetFilters);
    };

    const getActionColor = (action) => {
        switch (action) {
            case 'create': return 'bg-emerald-100 text-emerald-700 dark:bg-emerald-900/30 dark:text-emerald-400';
            case 'update': return 'bg-amber-100 text-amber-700 dark:bg-amber-900/30 dark:text-amber-400';
            case 'delete': return 'bg-rose-100 text-rose-700 dark:bg-rose-900/30 dark:text-rose-400';
            default: return 'bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-400';
        }
    };

    const formatJSON = (val) => {
        if (!val) return null;
        try {
            return JSON.stringify(val, null, 2);
        } catch {
            return val;
        }
    };

    const REVERSIBLE_ACTIONS = [
        'TENANT_COMMERCIAL_SUSPEND',
        'TENANT_SECURITY_DISABLE',
        'TENANT_REACTIVATE',
        'TENANT_COMMERCIAL_OVERRIDES_UPDATE',
        'SUBSCRIPTION_PLAN_UPDATE',
        'TENANT_CATALOG_RECONCILE',
    ];

    const handleReversalSubmit = async () => {
        if (!selectedLog || !reversalState.reason || reversalState.reason.trim().length < 5) return;
        try {
            setReversalState((prev) => ({ ...prev, loading: true }));
            const res = await api.post(`/api/v1/admin/audit-logs/${selectedLog.id}/reversal`, {
                audit_log_id: selectedLog.id,
                reason: reversalState.reason.trim(),
                preview: false,
            });
            toast.success(res.data?.message || t('super_admin.audit.reversal_success', 'تم التراجع عن الإجراء الإداري بنجاح'));
            setReversalState({ open: false, reason: '', loading: false });
            setSelectedLog(null);
            fetchLogs();
        } catch (err) {
            logger.error('Reversal failed:', err);
            toast.error(err.response?.data?.detail || t('super_admin.audit.reversal_failed', 'فشل التراجع عن الإجراء'));
            setReversalState((prev) => ({ ...prev, loading: false }));
        }
    };

    return (
        <div className="space-y-6 animate-fade-in-up pb-10" dir={isRtl ? 'rtl' : 'ltr'}>
            <div className="flex flex-col md:flex-row justify-between items-start md:items-center gap-4">
                <h2 className="text-xl font-bold text-slate-900 dark:text-white flex items-center gap-3">
                    <div className="p-2 bg-indigo-100 dark:bg-indigo-900/30 text-indigo-600 dark:text-indigo-400 rounded-xl">
                        <Activity size={20} />
                    </div>
                    {t('super_admin.audit.title')}
                </h2>
                <button
                    type="button"
                    onClick={handleExport}
                    className="flex items-center gap-2 px-4 py-2.5 bg-emerald-600 hover:bg-emerald-700 text-white rounded-xl font-bold text-sm transition-colors cursor-pointer"
                >
                    <Download size={16} />
                    {t('super_admin.audit.export_csv')}
                </button>
            </div>

            {/* Filters */}
            <div className="bg-white dark:bg-slate-900 rounded-card border border-slate-200/80 dark:border-slate-800 p-6">
                <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4 text-start">
                    <div>
                        <label className="block text-xs font-bold text-slate-500 dark:text-slate-400 mb-1.5">{t('super_admin.audit.all_tenants')}</label>
                        <select
                            value={filters.tenant_id}
                            onChange={(e) => handleFilterChange('tenant_id', e.target.value)}
                            className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-sm font-semibold text-slate-800 dark:text-slate-200 outline-none focus:ring-2 focus:ring-indigo-500/20 transition-colors"
                            dir={isRtl ? 'rtl' : 'ltr'}
                        >
                            <option value="">{t('super_admin.audit.all_tenants')}</option>
                            {tenants.map(tn => <option key={tn.id} value={tn.id}>{tn.name || tn.clinic_name}</option>)}
                        </select>
                    </div>
                    <div>
                        <label className="block text-xs font-bold text-slate-500 dark:text-slate-400 mb-1.5">{t('super_admin.audit.action_type')}</label>
                        <select
                            value={filters.action}
                            onChange={(e) => handleFilterChange('action', e.target.value)}
                            className="w-full px-3.5 py-2.5 rounded-xl border border-slate-200 dark:border-slate-700 bg-slate-50 dark:bg-slate-800 text-sm font-semibold text-slate-800 dark:text-slate-200 outline-none focus:ring-2 focus:ring-indigo-500/20 transition-colors"
                            dir={isRtl ? 'rtl' : 'ltr'}
                        >
                            <option value="">{t('super_admin.audit.all')}</option>
                            <option value="create">{t('super_admin.audit.create')}</option>
                            <option value="update">{t('super_admin.audit.update')}</option>
                            <option value="delete">{t('super_admin.audit.delete')}</option>
                        </select>
                    </div>
                    <div>
                        <label className="block text-xs font-bold text-slate-500 dark:text-slate-400 mb-1.5">{t('super_admin.audit.from_date')}</label>
                        <DateTimePicker
                            mode="date"
                            value={filters.start_date}
                            onChange={(e) => handleFilterChange('start_date', e.target.value)}
                        />
                    </div>
                    <div className="flex items-end gap-2">
                        <div className="flex-1">
                            <label className="block text-xs font-bold text-slate-500 dark:text-slate-400 mb-1.5">{t('super_admin.audit.to_date')}</label>
                            <DateTimePicker
                                mode="date"
                                value={filters.end_date}
                                onChange={(e) => handleFilterChange('end_date', e.target.value)}
                            />
                        </div>
                        <button
                            type="button"
                            onClick={() => fetchLogs()}
                            className="p-2.5 bg-indigo-600 hover:bg-indigo-700 text-white rounded-xl transition-colors cursor-pointer"
                            title={t('super_admin.audit.search')}
                        >
                            <Search size={18} />
                        </button>
                        <button
                            type="button"
                            onClick={handleReset}
                            className="p-2.5 bg-slate-100 dark:bg-slate-800 hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300 rounded-xl transition-colors cursor-pointer"
                            title={t('super_admin.audit.reset')}
                        >
                            <RotateCcw size={18} />
                        </button>
                    </div>
                </div>
            </div>

            {/* Table */}
            <div className="bg-white dark:bg-slate-900 rounded-card border border-slate-200/80 dark:border-slate-800 overflow-hidden relative">
                {loading && (
                    <div className="absolute inset-0 bg-white/70 dark:bg-slate-900/70 z-10 flex items-center justify-center">
                        <div className="w-8 h-8 border-4 border-indigo-600 border-t-transparent rounded-full animate-spin"></div>
                    </div>
                )}
                
                <div className="overflow-x-auto">
                    <table className="w-full border-collapse" dir={isRtl ? 'rtl' : 'ltr'}>
                        <thead>
                            <tr className="bg-slate-50/70 dark:bg-slate-800/40 text-slate-500 dark:text-slate-400 text-xs font-bold text-start border-b border-slate-100 dark:border-slate-800">
                                <th className="px-4 py-3.5">{t('super_admin.audit.time')}</th>
                                <th className="px-4 py-3.5">{t('super_admin.audit.admin')}</th>
                                <th className="px-4 py-3.5">{t('super_admin.audit.all_tenants')}</th>
                                <th className="px-4 py-3.5">{t('super_admin.audit.action')}</th>
                                <th className="px-4 py-3.5">{t('super_admin.audit.target')}</th>
                                <th className="px-4 py-3.5"></th>
                            </tr>
                        </thead>
                        <tbody className="divide-y divide-slate-100 dark:divide-slate-800">
                            {fetchError ? (
                                <tr>
                                    <td colSpan="6" className="p-12 text-center">
                                        <div className="flex flex-col items-center justify-center gap-3">
                                            <AlertCircle size={40} className="text-rose-500" />
                                            <p className="text-slate-800 dark:text-slate-200 font-bold text-sm">{fetchError}</p>
                                            <button
                                                type="button"
                                                onClick={() => fetchLogs()}
                                                className="px-4 py-2 bg-indigo-600 hover:bg-indigo-700 text-white rounded-xl text-xs font-bold transition-colors cursor-pointer"
                                            >
                                                {t('common.retry') || 'إعادة المحاولة'}
                                            </button>
                                        </div>
                                    </td>
                                </tr>
                            ) : data.logs.map(log => (
                                <tr key={log.id} className="hover:bg-slate-50/70 dark:hover:bg-slate-800/30 transition-colors">
                                    <td className="px-4 py-3.5 text-xs font-semibold text-slate-600 dark:text-slate-400 tabular-nums whitespace-nowrap" dir="ltr">
                                        {new Date(log.created_at).toLocaleString(isRtl ? 'ar-EG' : 'en-US', { dateStyle: 'medium', timeStyle: 'short' })}
                                    </td>
                                    <td className="px-4 py-3.5">
                                        <div className="flex items-center gap-3">
                                            <div className="w-8 h-8 rounded-full bg-slate-100 dark:bg-slate-800 flex items-center justify-center text-slate-500 dark:text-slate-400 shrink-0">
                                                <User size={15} />
                                            </div>
                                            <div className="text-start">
                                                <p className="text-sm font-bold text-slate-800 dark:text-white">{log.performed_by_username || (isRtl ? 'النظام' : 'System')}</p>
                                                <p className="text-xs text-text-muted font-medium tabular-nums">{t('super_admin.audit.ip')}: {log.ip_address || (isRtl ? 'داخلي' : 'Internal')}</p>
                                            </div>
                                        </div>
                                    </td>
                                    <td className="px-4 py-3.5">
                                        <span className="text-xs font-semibold bg-slate-100 dark:bg-slate-800 px-2.5 py-1 rounded-full text-slate-600 dark:text-slate-300">
                                            {getTenantLabel(log.tenant_id)}
                                        </span>
                                    </td>
                                    <td className="px-4 py-3.5">
                                        <span className={`px-3 py-1 rounded-lg text-xs font-bold ${getActionColor(log.action)}`}>
                                            {log.action}
                                        </span>
                                    </td>
                                    <td className="px-4 py-3.5 text-start">
                                        <p className="text-xs font-bold text-indigo-600 dark:text-indigo-400">{log.entity_type}</p>
                                        <p className="text-xs text-text-muted font-medium mt-0.5 tabular-nums">{t('super_admin.audit.id_label')}: {log.entity_id}</p>
                                    </td>
                                    <td className="px-4 py-3.5 text-end">
                                        <button 
                                            type="button"
                                            onClick={() => setSelectedLog(log)}
                                            className="p-2 bg-slate-100 dark:bg-slate-800 hover:bg-indigo-600 hover:text-white text-slate-600 dark:text-slate-300 rounded-xl transition-colors cursor-pointer"
                                            aria-label={t('super_admin.audit.view_details') || 'عرض التفاصيل'}
                                        >
                                            <Eye size={16} />
                                        </button>
                                    </td>
                                </tr>
                            ))}
                            {data.logs.length === 0 && !loading && !fetchError && (
                                <tr>
                                    <td colSpan="6" className="p-14 text-center">
                                        <Activity size={44} className="mx-auto text-slate-300 dark:text-slate-600 mb-3" />
                                        <p className="text-slate-500 dark:text-slate-400 font-bold text-base">{t('super_admin.audit.no_results_found')}</p>
                                    </td>
                                </tr>
                            )}
                        </tbody>
                    </table>
                </div>

                {/* Pagination */}
                {data.pages > 1 && (
                    <div className="px-6 py-4 border-t border-slate-100 dark:border-slate-800 flex flex-wrap items-center justify-between gap-4">
                        <div className="text-xs font-semibold text-slate-500 dark:text-slate-400 tabular-nums">
                            {t('super_admin.audit.showing_x_of_y', { count: data.logs.length, total: data.total })}
                        </div>
                        <div className="flex items-center gap-1.5 tabular-nums">
                            <button
                                type="button"
                                disabled={filters.page === 1}
                                onClick={() => handleFilterChange('page', filters.page - 1)}
                                className="p-2 bg-slate-100 dark:bg-slate-800 rounded-xl disabled:opacity-30 transition-colors hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300 cursor-pointer"
                            >
                                {isRtl ? <ChevronRight size={18} /> : <ChevronLeft size={18} />}
                            </button>
                            {[...Array(data.pages)].map((_, i) => (
                                <button
                                    key={i}
                                    type="button"
                                    onClick={() => handleFilterChange('page', i + 1)}
                                    className={`w-9 h-9 rounded-xl font-bold text-xs transition-colors cursor-pointer ${filters.page === i + 1 ? 'bg-indigo-600 text-white' : 'hover:bg-slate-100 dark:hover:bg-slate-800 text-slate-600 dark:text-slate-300'}`}
                                >
                                    {i + 1}
                                </button>
                            ))}
                            <button
                                type="button"
                                disabled={filters.page === data.pages}
                                onClick={() => handleFilterChange('page', filters.page + 1)}
                                className="p-2 bg-slate-100 dark:bg-slate-800 rounded-xl disabled:opacity-30 transition-colors hover:bg-slate-200 dark:hover:bg-slate-700 text-slate-600 dark:text-slate-300 cursor-pointer"
                            >
                                {isRtl ? <ChevronLeft size={18} /> : <ChevronRight size={18} />}
                            </button>
                        </div>
                    </div>
                )}
            </div>

            {/* Details Modal */}
            <Modal
                isOpen={Boolean(selectedLog)}
                onClose={() => setSelectedLog(null)}
                title={t('super_admin.audit.details_title')}
                maxWidth="max-w-4xl"
            >
                {selectedLog && (
                    <div className="space-y-6 text-start" dir={isRtl ? 'rtl' : 'ltr'}>
                        <div className="flex items-center gap-3 pb-4 border-b border-slate-100 dark:border-slate-800">
                            <div className={`p-2.5 rounded-xl ${getActionColor(selectedLog.action)}`}>
                                <Activity size={20} />
                            </div>
                            <p className="text-sm text-slate-600 dark:text-slate-300 font-bold tabular-nums">
                                {selectedLog.entity_type} {t('super_admin.audit.id_label')} #{selectedLog.entity_id}
                            </p>
                        </div>

                        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
                            <div className="space-y-4">
                                <h4 className="text-xs font-bold text-slate-500 dark:text-slate-400">{t('super_admin.audit.basic_info')}</h4>
                                <div className="space-y-3 text-sm">
                                    <div className="flex justify-between gap-4">
                                        <span className="font-semibold text-slate-500 dark:text-slate-400">{t('super_admin.audit.time')}:</span>
                                        <span className="font-mono text-indigo-600 dark:text-indigo-400 font-semibold tabular-nums" dir="ltr">{new Date(selectedLog.created_at).toLocaleString(isRtl ? 'ar-EG' : 'en-US')}</span>
                                    </div>
                                    <div className="flex justify-between gap-4">
                                        <span className="font-semibold text-slate-500 dark:text-slate-400">{t('super_admin.audit.admin')}:</span>
                                        <span className="font-bold text-slate-900 dark:text-white">{selectedLog.performed_by_username}</span>
                                    </div>
                                    <div className="flex justify-between gap-4">
                                        <span className="font-semibold text-slate-500 dark:text-slate-400">{t('super_admin.audit.all_tenants')}:</span>
                                        <span className="font-bold text-slate-900 dark:text-white">{getTenantLabel(selectedLog.tenant_id)}</span>
                                    </div>
                                    <div className="flex justify-between gap-4">
                                        <span className="font-semibold text-slate-500 dark:text-slate-400">{t('super_admin.audit.ip')}:</span>
                                        <span className="font-mono text-slate-700 dark:text-slate-300 tabular-nums" dir="ltr">{selectedLog.ip_address}</span>
                                    </div>
                                </div>
                            </div>
                            <div className="space-y-3">
                                <h4 className="text-xs font-bold text-slate-500 dark:text-slate-400">{t('super_admin.audit.description')}</h4>
                                <div className="p-4 bg-slate-50 dark:bg-slate-800 rounded-xl border border-slate-200/70 dark:border-slate-700">
                                    <p className="text-sm text-slate-700 dark:text-slate-200 font-semibold">{selectedLog.details}</p>
                                </div>
                            </div>
                        </div>

                        {/* Values Comparison (Diff) */}
                        {(selectedLog.old_value || selectedLog.new_value) && (
                            <div className="space-y-4">
                                <h4 className="text-xs font-bold text-slate-500 dark:text-slate-400">{t('super_admin.audit.data_diff')}</h4>
                                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                    <div className="space-y-2">
                                        <p className="text-xs font-bold text-rose-600 dark:text-rose-400 bg-rose-50 dark:bg-rose-900/20 px-3 py-1 rounded-full w-fit">{t('super_admin.audit.old_value')}</p>
                                        <pre className="p-4 bg-slate-900 text-emerald-400 rounded-xl font-mono text-xs overflow-x-auto min-h-[160px]" dir="ltr">
                                            {formatJSON(selectedLog.old_value) || t('super_admin.audit.no_data')}
                                        </pre>
                                    </div>
                                    <div className="space-y-2">
                                        <p className="text-xs font-bold text-emerald-600 dark:text-emerald-400 bg-emerald-50 dark:bg-emerald-900/20 px-3 py-1 rounded-full w-fit">{t('super_admin.audit.new_value')}</p>
                                        <pre className="p-4 bg-slate-900 text-amber-400 rounded-xl font-mono text-xs overflow-x-auto min-h-[160px]" dir="ltr">
                                            {formatJSON(selectedLog.new_value) || t('super_admin.audit.no_data')}
                                        </pre>
                                    </div>
                                </div>
                            </div>
                        )}

                        {/* Financial Notice */}
                        {(selectedLog.action?.includes('PAYMENT') || selectedLog.action?.includes('CHECKOUT')) && (
                            <div className="p-4 bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-800 rounded-xl text-xs text-amber-800 dark:text-amber-200 font-semibold flex items-center gap-2">
                                <AlertCircle size={16} className="text-amber-600 shrink-0" />
                                <span>{t('super_admin.audit.financial_reversal_notice', 'لا يمكن التراجع عن المعاملات المالية عبر التراجع الإداري؛ استخدم دورة الاسترداد المالي المعتمدة.')}</span>
                            </div>
                        )}

                        {/* Reversible Action Trigger */}
                        {REVERSIBLE_ACTIONS.includes(selectedLog.action) && (
                            <div className="pt-4 border-t border-slate-100 dark:border-slate-800 flex justify-end">
                                <button
                                    type="button"
                                    onClick={() => setReversalState({ open: true, reason: '', loading: false })}
                                    className="flex items-center gap-2 px-4 py-2 bg-rose-50 hover:bg-rose-100 text-rose-700 dark:bg-rose-950/30 dark:hover:bg-rose-950/50 dark:text-rose-300 border border-rose-200 dark:border-rose-800 rounded-xl text-xs font-bold transition-colors cursor-pointer"
                                >
                                    <RotateCcw size={15} />
                                    <span>{t('super_admin.audit.btn_reverse_policy', 'التراجع عن هذا الإجراء الإداري')}</span>
                                </button>
                            </div>
                        )}
                    </div>
                )}
            </Modal>

            {/* Reversal Reason Modal */}
            <Modal
                isOpen={reversalState.open && Boolean(selectedLog)}
                onClose={() => setReversalState({ open: false, reason: '', loading: false })}
                title={
                    <span className="flex items-center gap-2">
                        <RotateCcw size={18} className="text-rose-600" />
                        <span>{t('super_admin.audit.reversal_modal_title', 'تأكيد التراجع عن القرار الإداري')}</span>
                    </span>
                }
                maxWidth="max-w-md"
            >
                <div className="space-y-4 pt-2">
                    <p className="text-xs text-slate-500">
                        {t('super_admin.audit.reversal_modal_subtitle', 'سيتم استعادة القيم السابقة وتوثيق عملية الإلغاء في سجل التدقيق.')}
                    </p>
                    <div>
                        <label className="block text-xs font-bold text-slate-600 dark:text-slate-400 mb-1">
                            {t('super_admin.audit.reversal_reason_label', 'سبب التراجع (5 أحرف على الأقل):')}
                        </label>
                        <textarea
                            value={reversalState.reason}
                            onChange={(e) => setReversalState((prev) => ({ ...prev, reason: e.target.value }))}
                            placeholder={t('super_admin.audit.reversal_reason_placeholder', 'اكتب سبب التراجع هنا...')}
                            rows={3}
                            className="w-full bg-slate-50 dark:bg-slate-800 border border-slate-200 dark:border-slate-700 rounded-xl p-3 text-xs outline-none focus:ring-2 focus:ring-rose-500"
                        />
                        {reversalState.reason && reversalState.reason.trim().length < 5 && (
                            <p className="text-[11px] text-rose-500 mt-1">
                                {t('super_admin.audit.min_reason', 'الحد الأدنى 5 أحرف')}
                            </p>
                        )}
                    </div>
                    <div className="flex gap-2 pt-2">
                        <button
                            type="button"
                            onClick={() => setReversalState({ open: false, reason: '', loading: false })}
                            className="flex-1 py-2.5 bg-slate-100 hover:bg-slate-200 dark:bg-slate-800 dark:hover:bg-slate-700 text-slate-700 dark:text-slate-300 font-bold text-xs rounded-xl transition-all cursor-pointer"
                        >
                            {t('common.cancel', 'إلغاء')}
                        </button>
                        <button
                            type="button"
                            onClick={handleReversalSubmit}
                            disabled={!reversalState.reason || reversalState.reason.trim().length < 5 || reversalState.loading}
                            className="flex-1 py-2.5 bg-rose-600 hover:bg-rose-700 disabled:opacity-40 text-white font-bold text-xs rounded-xl transition-all cursor-pointer"
                        >
                            {reversalState.loading ? t('common.loading', 'جاري التنفيذ...') : t('common.confirm', 'تأكيد التراجع')}
                        </button>
                    </div>
                </div>
            </Modal>
        </div>
    );
};

export default AuditLogViewer;
