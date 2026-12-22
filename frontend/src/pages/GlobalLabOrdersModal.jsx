import { useState, useEffect } from 'react';
import { FlaskConical, Search } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import logger from '@/utils/logger';
import { getLabOrders, updateLabOrder } from '../api';
import { EmptyState, Modal, toast } from '@/shared/ui';
import { formatApiError } from '@/utils/formatApiError';
import LabOrderStatusActions from '@/features/lab/LabOrderStatusActions';
import LabOrderStatusBadge from '@/features/lab/LabOrderStatusBadge';
import LoadingSpinner from '@/shared/ui/LoadingSpinner';

const GlobalLabOrdersModal = ({ isOpen, onClose, initialStatus = '', title = '' }) => {
    const { t, i18n } = useTranslation();
    const isArabic = String(i18n?.resolvedLanguage || i18n?.language || 'ar').toLowerCase().startsWith('ar');
    const dateLocale = isArabic ? 'ar-EG' : 'en-US';

    const [orders, setOrders] = useState([]);
    const [loading, setLoading] = useState(false);
    const [statusFilter, setStatusFilter] = useState(initialStatus);
    const [searchQuery, setSearchQuery] = useState('');

    useEffect(() => {
        if (isOpen) {
            setStatusFilter(initialStatus);
            loadOrders(initialStatus);
        }
    }, [isOpen, initialStatus]);

    const loadOrders = async (status) => {
        setLoading(true);
        try {
            const res = await getLabOrders({ status: status || undefined });
            setOrders(Array.isArray(res.data) ? res.data : []);
        } catch (error) {
            logger.error('Failed to load global orders', error);
            setOrders([]);
        } finally {
            setLoading(false);
        }
    };

    const handleFilterChange = (status) => {
        setStatusFilter(status);
        loadOrders(status);
    };

    const handleQuickStatusTransition = async (order, payload) => {
        try {
            await updateLabOrder(order.id, payload);
            await loadOrders(statusFilter);
        } catch (error) {
            toast.error(formatApiError(error, t('patientDetails.lab_orders.save_error', 'فشل تحديث حالة الطلب')));
            logger.error('Failed to update lab order status', error);
        }
    };

    const filteredOrders = orders.filter((order) =>
        (order.patient_name?.toLowerCase() || '').includes(searchQuery.toLowerCase())
        || (order.laboratory_name?.toLowerCase() || '').includes(searchQuery.toLowerCase()),
    );

    const resolveStatusLabel = (status) => {
        const key = String(status || '').trim().toLowerCase();
        return t(`labs.global_modal.status.${key}`, status || '');
    };

    const formatOrderDate = (value) => {
        if (!value) return '-';
        const parsed = new Date(value);
        return Number.isNaN(parsed.getTime()) ? '-' : parsed.toLocaleDateString(dateLocale);
    };

    return (
        <Modal
            isOpen={isOpen}
            onClose={onClose}
            title={title || t('labs.global_modal.title', 'طلبات المعامل')}
            size="4xl"
        >
            <div className="space-y-4">
                <div className="flex items-center justify-between rounded-card border border-border bg-surface-subtle p-3">
                    <div className="flex items-center gap-3">
                        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-control border border-teal-200/70 bg-teal-50 text-teal-700 dark:border-teal-800/60 dark:bg-teal-950/50 dark:text-teal-300">
                            <FlaskConical size={20} aria-hidden="true" />
                        </div>
                        <span className="text-sm font-semibold text-text-secondary tabular-nums">
                            {t('labs.global_modal.orders_count', { count: filteredOrders.length, defaultValue: `${filteredOrders.length} طلب` })}
                        </span>
                    </div>
                </div>

                <div className="flex flex-col gap-3 sm:flex-row">
                    <div className="relative flex-1">
                        <label htmlFor="global-lab-orders-search" className="sr-only">
                            {t('labs.global_modal.search_label', 'Search by patient or lab name')}
                        </label>
                        <Search className="pointer-events-none absolute end-3 top-1/2 -translate-y-1/2 text-text-muted" size={16} aria-hidden="true" />
                        <input
                            id="global-lab-orders-search"
                            type="search"
                            placeholder={t('labs.global_modal.search_placeholder', 'بحث باسم المريض أو المعمل...')}
                            value={searchQuery}
                            onChange={(e) => setSearchQuery(e.target.value)}
                            className="w-full rounded-control border border-border bg-input py-2.5 pe-10 ps-4 text-sm text-text-primary outline-none focus:border-focus focus:ring-1 focus:ring-focus"
                        />
                    </div>
                    <div>
                        <label htmlFor="global-lab-orders-status" className="sr-only">
                            {t('labs.global_modal.status_filter_label', 'Filter by order status')}
                        </label>
                        <select
                            id="global-lab-orders-status"
                            className="min-h-11 w-full rounded-control border border-border bg-input px-3 py-2 text-sm text-text-primary outline-none focus:border-focus focus:ring-1 focus:ring-focus sm:w-48"
                            value={statusFilter}
                            onChange={(e) => handleFilterChange(e.target.value)}
                        >
                            <option value="">{t('labs.global_modal.all_statuses', 'كل الحالات')}</option>
                            <option value="pending">{t('labs.global_modal.status.pending', 'معلق')}</option>
                            <option value="in_progress">{t('labs.global_modal.status.in_progress', 'جاري التنفيذ')}</option>
                            <option value="try_in">{t('labs.global_modal.status.try_in', 'تجربة')}</option>
                            <option value="completed">{t('labs.global_modal.status.completed', 'مكتمل')}</option>
                            <option value="delivered">{t('labs.global_modal.status.delivered', 'تم التسليم')}</option>
                            <option value="cancelled">{t('labs.global_modal.status.cancelled', 'ملغي')}</option>
                        </select>
                    </div>
                </div>

                {loading ? (
                    <div className="flex justify-center py-12">
                        <LoadingSpinner />
                    </div>
                ) : filteredOrders.length === 0 ? (
                    <EmptyState
                        icon={FlaskConical}
                        title={t('labs.global_modal.empty', 'لا توجد طلبات')}
                    />
                ) : (
                    <>
                        {/* Mobile Cards */}
                        <div className="space-y-3 md:hidden">
                            {filteredOrders.map((order) => (
                                <div key={order.id} className="space-y-2 rounded-card border border-border bg-surface p-3.5 shadow-low">
                                    <div className="flex items-start justify-between gap-2">
                                        <div className="min-w-0">
                                            <p className="font-semibold text-primary-700 dark:text-primary-400" dir="auto">{order.laboratory_name}</p>
                                            <p className="text-sm font-medium text-text-primary" dir="auto">{order.patient_name}</p>
                                        </div>
                                        <LabOrderStatusBadge
                                            status={order.status}
                                            label={resolveStatusLabel(order.status)}
                                            t={t}
                                        />
                                    </div>
                                    <div className="text-xs text-text-secondary">
                                        <span className="font-medium text-text-primary">{order.work_type}</span>
                                        {(order.material || order.shade) && (
                                            <span className="ms-1.5 text-text-muted">
                                                {order.material} {order.shade && `(${order.shade})`}
                                            </span>
                                        )}
                                    </div>
                                    <div className="flex items-center justify-between border-t border-border pt-2 text-xs text-text-secondary tabular-nums">
                                        <span className="font-mono font-semibold text-text-primary">
                                            {order.cost} {t('common.currency', 'ج.م')}
                                        </span>
                                        <span dir="ltr">{formatOrderDate(order.order_date)}</span>
                                    </div>
                                    {Array.isArray(order.allowed_next_states) && (
                                        <LabOrderStatusActions
                                            order={order}
                                            mode="immediate"
                                            compact
                                            showSectionLabel
                                            onTransition={(payload) => handleQuickStatusTransition(order, payload)}
                                            t={t}
                                        />
                                    )}
                                </div>
                            ))}
                        </div>

                        {/* Desktop Table */}
                        <div className="hidden overflow-x-auto rounded-card border border-border bg-surface md:block">
                            <table className="w-full text-start text-sm">
                                <thead className="border-b border-border bg-surface-subtle text-text-secondary">
                                    <tr>
                                        <th scope="col" className="p-3 text-start font-semibold">{t('labs.global_modal.table.lab', 'المعمل')}</th>
                                        <th scope="col" className="p-3 text-start font-semibold">{t('labs.global_modal.table.patient', 'المريض')}</th>
                                        <th scope="col" className="p-3 text-start font-semibold">{t('labs.global_modal.table.work', 'العمل')}</th>
                                        <th scope="col" className="p-3 text-start font-semibold">{t('labs.global_modal.table.status', 'الحالة')}</th>
                                        <th scope="col" className="p-3 text-start font-semibold">{t('labs.global_modal.table.cost', 'التكلفة')}</th>
                                        <th scope="col" className="p-3 text-start font-semibold">{t('labs.global_modal.table.date', 'تاريخ الطلب')}</th>
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-border">
                                    {filteredOrders.map((order) => (
                                        <tr key={order.id} className="transition-colors hover:bg-surface-hover">
                                            <td className="p-3 font-semibold text-primary-700 dark:text-primary-400" dir="auto">{order.laboratory_name}</td>
                                            <td className="p-3 font-medium text-text-primary" dir="auto">{order.patient_name}</td>
                                            <td className="p-3">
                                                <div className="font-medium text-text-primary">{order.work_type}</div>
                                                <div className="text-xs text-text-secondary">
                                                    {order.material} {order.shade && `(${order.shade})`}
                                                </div>
                                            </td>
                                            <td className="p-3 align-top">
                                                <div className="flex flex-col items-start gap-1.5">
                                                    <LabOrderStatusBadge
                                                        status={order.status}
                                                        label={resolveStatusLabel(order.status)}
                                                        t={t}
                                                    />
                                                    {Array.isArray(order.allowed_next_states) && (
                                                        <LabOrderStatusActions
                                                            order={order}
                                                            mode="immediate"
                                                            compact
                                                            collapsible
                                                            onTransition={(payload) => handleQuickStatusTransition(order, payload)}
                                                            t={t}
                                                        />
                                                    )}
                                                </div>
                                            </td>
                                            <td className="p-3 font-mono font-semibold text-text-primary tabular-nums">
                                                {order.cost} {t('common.currency', 'ج.م')}
                                            </td>
                                            <td className="p-3 text-text-secondary tabular-nums" dir="ltr">
                                                {formatOrderDate(order.order_date)}
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    </>
                )}
            </div>
        </Modal>
    );
};

export default GlobalLabOrdersModal;

