import { useQuery } from '@tanstack/react-query';
import { Package } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { api } from '@/api';
import { Badge, Button, EmptyState, Modal } from '@/shared/ui';
import LoadingSpinner from '@/shared/ui/LoadingSpinner';

const WarehouseDetailsModal = ({ isOpen, onClose, warehouse }) => {
    const { t } = useTranslation();

    const { data: stockItems, isLoading } = useQuery({
        queryKey: ['warehouse-stock', warehouse?.id],
        queryFn: async () => {
            const res = await api.get('/api/v1/inventory/stock', {
                params: { warehouse_id: warehouse.id },
            });
            return Array.isArray(res.data) ? res.data : [];
        },
        enabled: !!isOpen && !!warehouse,
    });

    const modalTitle = warehouse
        ? t('inventory.warehouses.details.title', { name: warehouse.name, defaultValue: `محتويات: ${warehouse.name}` })
        : t('inventory.warehouses.title', 'المخازن');

    return (
        <Modal
            isOpen={isOpen && Boolean(warehouse)}
            onClose={onClose}
            title={modalTitle}
            size="2xl"
        >
            {warehouse ? (
                <div className="space-y-4">
                    {isLoading ? (
                        <div className="flex justify-center py-12">
                            <LoadingSpinner />
                        </div>
                    ) : !stockItems || stockItems.length === 0 ? (
                        <EmptyState
                            icon={Package}
                            title={t('inventory.warehouses.details.empty_title', 'المخزن فارغ')}
                            description={t('inventory.warehouses.details.empty_desc', 'لا توجد مواد مخزنة هنا حالياً.')}
                        />
                    ) : (
                        <div className="overflow-x-auto rounded-card border border-border">
                            <table className="w-full text-start">
                                <thead className="border-b border-border bg-surface-subtle">
                                    <tr>
                                        <th scope="col" className="px-4 py-3 text-start text-xs font-semibold text-text-secondary">
                                            {t('inventory.warehouses.details.table.material', 'المادة')}
                                        </th>
                                        <th scope="col" className="px-4 py-3 text-start text-xs font-semibold text-text-secondary">
                                            {t('inventory.warehouses.details.table.type', 'النوع')}
                                        </th>
                                        <th scope="col" className="px-4 py-3 text-start text-xs font-semibold text-text-secondary">
                                            {t('inventory.warehouses.details.table.total_quantity', 'الكمية الإجمالية')}
                                        </th>
                                        <th scope="col" className="px-4 py-3 text-start text-xs font-semibold text-text-secondary">
                                            {t('inventory.warehouses.details.table.status', 'الحالة')}
                                        </th>
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-border bg-surface">
                                    {stockItems.map((item) => (
                                        <tr key={item.material_id} className="transition-colors hover:bg-surface-hover">
                                            <td className="px-4 py-3">
                                                <div className="font-semibold text-text-primary">{item.material_name}</div>
                                            </td>
                                            <td className="px-4 py-3">
                                                <Badge variant="neutral" size="xs">
                                                    {item.material_type}
                                                </Badge>
                                            </td>
                                            <td className="px-4 py-3">
                                                <div className="font-mono font-bold text-primary-700 dark:text-primary-400 tabular-nums">
                                                    {item.total_quantity} <span className="text-xs font-normal text-text-secondary">{item.unit}</span>
                                                </div>
                                                {item.packaging_ratio > 1 && (
                                                    <div className="mt-0.5 text-xs text-text-muted tabular-nums">
                                                        {(item.total_quantity / item.packaging_ratio).toFixed(1)} {t('inventory.warehouses.details.box_unit', 'box')}
                                                    </div>
                                                )}
                                            </td>
                                            <td className="px-4 py-3">
                                                {item.alert_status === 'CRITICAL' ? (
                                                    <Badge variant="danger" size="xs">
                                                        {t('inventory.status.out_of_stock', 'نفذت')}
                                                    </Badge>
                                                ) : item.alert_status === 'LOW' ? (
                                                    <Badge variant="warning" size="xs">
                                                        {t('inventory.status.low', 'منخفض')}
                                                    </Badge>
                                                ) : (
                                                    <Badge variant="success" size="xs">
                                                        {t('inventory.status.available', 'متوفر')}
                                                    </Badge>
                                                )}
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    )}

                    <div className="flex justify-end border-t border-border pt-4">
                        <Button type="button" variant="secondary" onClick={onClose}>
                            {t('common.close', 'إغلاق')}
                        </Button>
                    </div>
                </div>
            ) : null}
        </Modal>
    );
};

export default WarehouseDetailsModal;
