import { useState } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { getWarehouses, deleteWarehouse } from '@/api/inventory';
import { Warehouse, Trash2, MapPin, Plus } from 'lucide-react';
import LoadingSpinner from '@/shared/ui/LoadingSpinner';
import { Button, ConfirmDialog, toast } from '@/shared/ui';
import AddWarehouseModal from './components/AddWarehouseModal';
import WarehouseDetailsModal from './components/WarehouseDetailsModal';
import { useTranslation } from 'react-i18next';
import { usePermissions } from '@/auth/usePermissions';
import { inventoryKeys } from './queryKeys';
const WarehouseList = () => {
    const { t } = useTranslation();
    const { canEditModule } = usePermissions();
    const canEditInventory = canEditModule('inventory');
    const queryClient = useQueryClient();
    const [isAddOpen, setIsAddOpen] = useState(false);
    const [selectedWarehouse, setSelectedWarehouse] = useState(null);
    const [deleteTarget, setDeleteTarget] = useState(null);
    const { data: warehouses, isLoading, isError, refetch } = useQuery({
        queryKey: inventoryKeys.warehouses,
        queryFn: async () => {
            const res = await getWarehouses();
            return Array.isArray(res.data) ? res.data : [];
        }
    });
    const deleteMutation = useMutation({
        mutationFn: deleteWarehouse,
        onSuccess: async () => {
            await queryClient.invalidateQueries({ queryKey: inventoryKeys.warehouses });
            toast.success(t('inventory.warehouses.delete_success'));
        },
        onError: (err) => {
            toast.error(err.response?.data?.detail || t('inventory.warehouses.delete_fail'));
        }
    });
    const handleDelete = (e, id, name) => {
        e.stopPropagation(); // Prevent opening modal
        setDeleteTarget({ id, name });
    };
    if (isLoading) return <LoadingSpinner />;
    if (isError) {
        return (
            <div className="space-y-3 rounded-card border border-rose-200 bg-surface py-12 text-center dark:border-rose-900/50">
                <p className="font-bold text-text-primary">
                    {t('inventory.warehouses.load_error')}
                </p>
                <Button
                    type="button"
                    variant="primary"
                    onClick={() => refetch()}
                >
                    {t('common.retry')}
                </Button>
            </div>
        );
    }
    return (
        <div className="space-y-6">
            {/* Header Actions */}
            {canEditInventory && (
                <div className="flex justify-end">
                    <Button
                        type="button"
                        variant="primary"
                        icon={Plus}
                        onClick={() => setIsAddOpen(true)}
                    >
                        {t('inventory.warehouses.add_button')}
                    </Button>
                </div>
            )}
            {/* Grid */}
            {!warehouses || warehouses.length === 0 ? (
                <div className="rounded-card border border-dashed border-border bg-surface-subtle/40 py-12 text-center text-text-secondary">
                    <Warehouse size={48} className="mx-auto mb-3 text-text-muted opacity-40" aria-hidden="true" />
                    <p>{t('inventory.warehouses.empty_desc')}</p>
                </div>
            ) : (
                <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
                    {warehouses.map((wh) => (
                        <div
                            key={wh.id}
                            onClick={() => setSelectedWarehouse(wh)}
                            className="group relative cursor-pointer rounded-card border border-border bg-surface p-5 transition-colors hover:border-border-strong"
                        >
                            <div className="flex items-start justify-between gap-2">
                                <div className="flex min-w-0 items-start gap-2.5">
                                    <Warehouse size={20} className="mt-0.5 shrink-0 text-primary" aria-hidden="true" />
                                    <div className="min-w-0">
                                        <h3 className="break-words text-lg font-bold text-text-primary">{wh.name}</h3>
                                        {wh.location && (
                                            <div className="mt-1 flex items-center gap-1 text-sm text-text-secondary">
                                                <MapPin size={14} className="shrink-0" aria-hidden="true" />
                                                <span className="truncate">{wh.location}</span>
                                            </div>
                                        )}
                                    </div>
                                </div>
                                {canEditInventory && (
                                    <button
                                        type="button"
                                        onClick={(e) => handleDelete(e, wh.id, wh.name)}
                                        className="rounded-control p-2 text-text-muted opacity-100 transition-colors hover:bg-rose-50 hover:text-rose-600 focus:opacity-100 md:opacity-0 md:group-hover:opacity-100 dark:hover:bg-rose-950/30 dark:hover:text-rose-400"
                                        title={t('inventory.warehouses.delete_tooltip', 'حذف المخزن')}
                                        aria-label={t('inventory.warehouses.delete_tooltip', 'حذف المخزن')}
                                    >
                                        <Trash2 size={18} aria-hidden="true" />
                                    </button>
                                )}
                            </div>
                            {wh.description && (
                                <p className="mt-4 line-clamp-2 text-sm text-text-secondary">
                                    {wh.description}
                                </p>
                            )}
                            <div className="mt-4 flex justify-end border-t border-border pt-4">
                                <span className="text-xs font-semibold text-primary">{t('inventory.warehouses.click_to_view')}</span>
                            </div>
                        </div>
                    ))}
                </div>
            )}
            <AddWarehouseModal
                isOpen={isAddOpen}
                onClose={() => setIsAddOpen(false)}
            />
            <WarehouseDetailsModal
                isOpen={!!selectedWarehouse}
                warehouse={selectedWarehouse}
                onClose={() => setSelectedWarehouse(null)}
            />
            <ConfirmDialog
                isOpen={Boolean(deleteTarget)}
                onClose={() => setDeleteTarget(null)}
                onConfirm={() => {
                    if (!deleteTarget) return;
                    return deleteMutation.mutateAsync(deleteTarget.id);
                }}
                title={t('common.confirm', 'تأكيد')}
                message={t('inventory.warehouses.delete_confirm', { name: deleteTarget?.name || '' })}
                confirmText={t('common.delete', 'حذف')}
                cancelText={t('common.cancel', 'إلغاء')}
                variant="danger"
            />
        </div>
    );
};
export default WarehouseList;

