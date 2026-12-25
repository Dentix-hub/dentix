import React, { useMemo } from 'react';
import logger from '@/utils/logger';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { getMaterialStock, updateMaterial } from '@/api/inventory';
import { Package, Calendar, Truck, AlertCircle, Square, Settings } from 'lucide-react';
import LoadingSpinner from '@/shared/ui/LoadingSpinner';
import { Badge, Button, Modal, toast } from '@/shared/ui';
import { useTranslation } from 'react-i18next';
import { useTenantStore } from '@/store/tenant.store';
import { usePermissions } from '@/auth/usePermissions';
import { inventoryKeys } from '../queryKeys';

const MaterialDetailsModal = ({ isOpen, onClose, material, activeSessions = [] }) => {
    const { t, i18n } = useTranslation();
    const { canEditModule } = usePermissions();
    const canEditInventory = canEditModule('inventory');
    const tenantTimezone = useTenantStore((state) => state.tenant?.timezone);
    const isArabic = String(i18n?.resolvedLanguage || i18n?.language || 'ar').toLowerCase().startsWith('ar');
    const dateLocale = isArabic ? 'ar-EG' : 'en-US';
    // Handle both 'id' (Active Session) and 'material_id' (Stock Summary) formats
    const materialId = material?.material_id || material?.id;
    const [isEditing, setIsEditing] = React.useState(false);
    const [isSaving, setIsSaving] = React.useState(false);
    const [formData, setFormData] = React.useState({
        type: 'NON_DIVISIBLE',
        base_unit: '',
        packaging_ratio: 1.0,
        standard_price: 0.0,
    });
    const queryClient = useQueryClient();
    const { data: stockItems, isLoading } = useQuery({
        queryKey: ['material-stock', materialId],
        queryFn: async () => {
            const res = await getMaterialStock(materialId);
            return res.data;
        },
        enabled: !!materialId && isOpen,
    });

    React.useEffect(() => {
        if (material) {
            setFormData({
                type: material.type || material.material_type || 'NON_DIVISIBLE',
                base_unit: material.base_unit || material.unit || '',
                packaging_ratio: material.packaging_ratio || 1.0,
                standard_price: material.standard_price ?? '',
            });
        }
    }, [material]);

    const activeSessionMap = useMemo(() => {
        const map = {};
        const sessions = Array.isArray(activeSessions) ? activeSessions : [];
        sessions.forEach((s) => {
            map[s.stock_item_id] = s;
        });
        return map;
    }, [activeSessions]);

    const isLocked = Boolean(material?.has_history) || (Array.isArray(stockItems) && stockItems.length > 0);

    const handleSaveSettings = async () => {
        setIsSaving(true);
        try {
            const payload = isLocked
                ? { standard_price: formData.standard_price }
                : formData;
            await updateMaterial(materialId, payload);
            setIsEditing(false);
            await queryClient.invalidateQueries({ queryKey: inventoryKeys.stockRoot() });
            await queryClient.invalidateQueries({ queryKey: inventoryKeys.materials });
            toast.success(t('inventory.material_details.messages.update_success'));
            onClose();
        } catch (error) {
            logger.error('Failed to update material', error);
            const detail = error?.response?.data?.detail;
            toast.error(
                typeof detail === 'string' && detail
                    ? detail
                    : t('inventory.material_details.messages.update_fail')
            );
        } finally {
            setIsSaving(false);
        }
    };

    const modalTitle = material
        ? `${material.brand ? `${material.brand} - ` : ''}${material.material_name || material.name || ''}`
        : t('inventory.material_details.title');

    const catName = material
        ? (isArabic
            ? (material.category_name_ar || material.category?.name_ar)
            : (material.category_name_en || material.category?.name_en))
        : null;
    const matName = material?.material_name || material?.name;

    return (
        <Modal
            isOpen={isOpen && Boolean(material)}
            onClose={onClose}
            title={modalTitle}
            size="4xl"
        >
            {material ? (
                <div className="space-y-4">
                    <div className="flex flex-wrap items-center gap-2 text-sm text-text-secondary">
                        <Package className="text-primary-700 dark:text-primary-400" size={18} aria-hidden="true" />
                        <span>{t('inventory.material_details.title')}</span>
                        {catName && catName !== matName && (
                            <>
                                <span className="text-border">|</span>
                                <span className="font-medium text-primary-700 dark:text-primary-300">{catName}</span>
                            </>
                        )}
                    </div>

                    {/* Material Settings Section */}
                    <div className="rounded-card border border-border bg-surface-subtle p-4">
                        <div className="mb-3 flex items-center justify-between">
                            <h3 className="flex items-center gap-2 text-sm font-semibold text-text-primary">
                                <Settings size={16} aria-hidden="true" />
                                {t('inventory.material_details.settings.title')}
                            </h3>
                            {canEditInventory && (!isEditing ? (
                                <Button
                                    type="button"
                                    variant="ghost"
                                    size="xs"
                                    onClick={() => setIsEditing(true)}
                                >
                                    {t('inventory.material_details.settings.edit')}
                                </Button>
                            ) : (
                                <div className="flex gap-2">
                                    <Button
                                        type="button"
                                        variant="secondary"
                                        size="xs"
                                        onClick={() => setIsEditing(false)}
                                    >
                                        {t('inventory.material_details.settings.cancel')}
                                    </Button>
                                    <Button
                                        type="button"
                                        variant="primary"
                                        size="xs"
                                        isLoading={isSaving}
                                        onClick={handleSaveSettings}
                                    >
                                        {t('inventory.material_details.settings.save')}
                                    </Button>
                                </div>
                            ))}
                        </div>

                        {isEditing && isLocked && (
                            <p
                                role="note"
                                className="mb-3 flex items-center gap-2 rounded-control border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-medium text-amber-900 dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-200"
                            >
                                <AlertCircle size={14} className="shrink-0" aria-hidden="true" />
                                <span>
                                    {t(
                                        'inventory.material_details.settings.locked_notice',
                                        'لا يمكن تعديل النوع أو الوحدة أو معامل التعبئة لوجود حركات أو جلسات سابقة للمادة.'
                                    )}
                                </span>
                            </p>
                        )}

                        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 md:grid-cols-4">
                            <div>
                                <label className="mb-1 block text-xs text-text-secondary">{t('inventory.material_details.settings.type')}</label>
                                {isEditing ? (
                                    <select
                                        value={formData.type}
                                        disabled={isLocked}
                                        onChange={(e) => setFormData({ ...formData, type: e.target.value })}
                                        className="w-full rounded-control border border-border bg-input p-2 text-sm text-text-primary disabled:cursor-not-allowed disabled:opacity-60"
                                    >
                                        <option value="NON_DIVISIBLE">{t('inventory.material_details.settings.type_indivisible')}</option>
                                        <option value="DIVISIBLE">{t('inventory.material_details.settings.type_divisible')}</option>
                                        <option value="REUSABLE">{t('inventory.material_details.settings.type_reusable')}</option>
                                    </select>
                                ) : (
                                    <span className={`text-sm font-medium ${formData.type === 'DIVISIBLE' ? 'text-blue-700 dark:text-blue-300' : formData.type === 'REUSABLE' ? 'text-emerald-700 dark:text-emerald-300' : 'text-text-primary'}`}>
                                        {formData.type === 'DIVISIBLE'
                                            ? t('inventory.material_details.settings.type_divisible')
                                            : formData.type === 'REUSABLE'
                                                ? t('inventory.material_details.settings.type_reusable')
                                                : t('inventory.material_details.settings.type_indivisible')}
                                    </span>
                                )}
                            </div>
                            <div>
                                <label className="mb-1 block text-xs text-text-secondary">{t('inventory.material_details.settings.unit')}</label>
                                {isEditing ? (
                                    <input
                                        type="text"
                                        value={formData.base_unit}
                                        disabled={isLocked}
                                        onChange={(e) => setFormData({ ...formData, base_unit: e.target.value })}
                                        placeholder={t('inventory.material_details.unit_placeholder', 'e.g., ml, g, pcs')}
                                        className="w-full rounded-control border border-border bg-input p-2 text-sm text-text-primary disabled:cursor-not-allowed disabled:opacity-60"
                                    />
                                ) : (
                                    <span className="text-sm font-medium text-text-primary">{formData.base_unit || '-'}</span>
                                )}
                            </div>
                            <div>
                                <label className="mb-1 block text-xs text-text-secondary">{t('inventory.material_details.settings.ratio')}</label>
                                {isEditing ? (
                                    <input
                                        type="number"
                                        value={formData.packaging_ratio}
                                        disabled={isLocked}
                                        onChange={(e) => setFormData({ ...formData, packaging_ratio: parseFloat(e.target.value) })}
                                        step="0.01"
                                        className="w-full rounded-control border border-border bg-input p-2 text-sm text-text-primary tabular-nums disabled:cursor-not-allowed disabled:opacity-60"
                                    />
                                ) : (
                                    <span className="text-sm font-medium text-text-primary tabular-nums">{formData.packaging_ratio}</span>
                                )}
                            </div>
                            <div>
                                <label className="mb-1 block text-xs text-text-secondary">{t('inventory.material_details.settings.reference_package_price', 'سعر العبوة المرجعي')}</label>
                                {isEditing ? (
                                    <input
                                        type="number"
                                        value={formData.standard_price}
                                        onChange={(e) => setFormData({ ...formData, standard_price: parseFloat(e.target.value) })}
                                        className="w-full rounded-control border border-border bg-input p-2 text-sm text-text-primary tabular-nums"
                                    />
                                ) : (
                                    <span className="text-sm font-medium text-text-primary tabular-nums">
                                        {material.standard_price != null ? `${formData.standard_price} ${t('common.currency', 'EGP')}` : '—'}
                                    </span>
                                )}
                            </div>
                        </div>
                    </div>

                    {/* Content */}
                    {isLoading ? (
                        <div className="flex justify-center py-12">
                            <LoadingSpinner />
                        </div>
                    ) : !stockItems || stockItems.length === 0 ? (
                        <div className="py-12 text-center text-text-secondary">
                            <Package size={48} className="mx-auto mb-4 opacity-30" aria-hidden="true" />
                            <p>{t('inventory.material_details.empty')}</p>
                        </div>
                    ) : (
                        <div className="grid grid-cols-1 gap-4">
                            {stockItems.map((item) => {
                                const activeSession = activeSessionMap[item.id];
                                const expiryDate = item.batch?.expiry_date ? new Date(item.batch.expiry_date) : null;
                                const isValidExpiry = expiryDate && !Number.isNaN(expiryDate.getTime());
                                const isExpired = isValidExpiry && expiryDate < new Date();
                                const isNearExpiry = isValidExpiry && expiryDate < new Date(Date.now() + 30 * 24 * 60 * 60 * 1000);

                                return (
                                    <div
                                        key={item.id}
                                        className={`relative rounded-card border p-4 transition-colors ${
                                            activeSession
                                                ? 'border-red-200 bg-red-50/50 dark:border-red-800/60 dark:bg-red-950/20'
                                                : 'border-border bg-surface hover:border-border-strong'
                                        }`}
                                    >
                                        <div className="flex flex-col items-start justify-between gap-4 md:flex-row md:items-center">
                                            <div className="flex items-center gap-4">
                                                <div className={`rounded-control border p-3 ${
                                                    activeSession
                                                        ? 'border-red-200 bg-red-50 text-red-700 dark:border-red-800/60 dark:bg-red-950/50 dark:text-red-300'
                                                        : 'border-teal-200 bg-teal-50 text-teal-700 dark:border-teal-800/60 dark:bg-teal-950/50 dark:text-teal-300'
                                                }`}>
                                                    {activeSession ? <Square size={22} aria-hidden="true" /> : <Package size={22} aria-hidden="true" />}
                                                </div>
                                                <div>
                                                    <div className="flex flex-wrap items-center gap-2">
                                                        <span className="font-mono text-lg font-bold text-text-primary tabular-nums" dir="ltr">
                                                            {item.batch?.batch_number}
                                                        </span>
                                                        {activeSession && (
                                                            <Badge variant="danger" size="xs">
                                                                {t('inventory.material_details.active_badge')}
                                                            </Badge>
                                                        )}
                                                    </div>
                                                    <div className="mt-1 flex flex-wrap items-center gap-4 text-sm text-text-secondary">
                                                        <span className="flex items-center gap-1" title={t('inventory.material_details.expiry_date', 'Expiry Date')}>
                                                            <Calendar size={14} aria-hidden="true" />
                                                            <span className={`tabular-nums ${isExpired ? 'font-bold text-red-700 dark:text-red-400' : isNearExpiry ? 'font-bold text-amber-800 dark:text-amber-300' : ''}`} dir="ltr">
                                                                {item.batch?.expiry_date || '-'}
                                                            </span>
                                                        </span>
                                                        {item.batch?.supplier && (
                                                            <span className="flex items-center gap-1" title={t('inventory.material_details.supplier', 'Supplier')}>
                                                                <Truck size={14} aria-hidden="true" />
                                                                <span>{item.batch.supplier}</span>
                                                            </span>
                                                        )}
                                                    </div>
                                                </div>
                                            </div>
                                            <div className="text-start md:text-end">
                                                <div className="text-xl font-bold text-text-primary tabular-nums">
                                                    {item.quantity} <span className="text-sm font-normal text-text-secondary">{material.unit || material.base_unit}</span>
                                                </div>
                                                <div className="mt-0.5 text-xs text-text-secondary">
                                                    {t('inventory.material_details.warehouse_label', 'Warehouse')}: {item.warehouse?.name || t('inventory.material_details.main_warehouse', 'Main')}
                                                </div>
                                            </div>
                                        </div>

                                        {activeSession && (
                                            <div className="mt-4 flex flex-wrap items-center justify-between gap-2 border-t border-red-200/70 pt-3 text-xs text-red-700 dark:border-red-800/50 dark:text-red-300">
                                                <span className="flex items-center gap-1">
                                                    <AlertCircle size={14} aria-hidden="true" />
                                                    <span>{t('inventory.material_details.usage_bar')}</span>
                                                </span>
                                                <span className="font-mono tabular-nums" dir="ltr">
                                                    {t('inventory.material_details.started_at')} {new Date(activeSession.opened_at).toLocaleDateString(dateLocale, { timeZone: tenantTimezone || 'Africa/Cairo' })}
                                                </span>
                                            </div>
                                        )}
                                    </div>
                                );
                            })}
                        </div>
                    )}

                    <div className="flex justify-end border-t border-border pt-4">
                        <Button type="button" variant="secondary" onClick={onClose}>
                            {t('inventory.material_details.close')}
                        </Button>
                    </div>
                </div>
            ) : null}
        </Modal>
    );
};

export default MaterialDetailsModal;

