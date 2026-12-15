import { useState, useEffect, useCallback } from 'react';
import logger from '@/utils/logger';
import {
    getPriceLists,
    createPriceList,
    updatePriceList,
    deactivatePriceList,
    getInsuranceProviders,
    getPriceList,
    addPriceListItem
} from '../../api';
import { DollarSign, Plus, Edit2, Trash2, List, ShieldCheck } from 'lucide-react';
import { Button, Modal, toast, ConfirmDialog, EmptyState } from '@/shared/ui';
import { useTranslation } from 'react-i18next';
import { useProcedures } from '@/shared/context/ProceduresContext';
const PriceListEditor = ({ priceListId, onClose }) => {
    const { t } = useTranslation();
    const [listDetails, setListDetails] = useState(null);
    const { procedures } = useProcedures();
    const [loading, setLoading] = useState(true);
    const [searchTerm, setSearchTerm] = useState('');
    const loadData = useCallback(async () => {
        setLoading(true);
        try {
            const listRes = await getPriceList(priceListId);
            setListDetails(listRes.data);
        } catch (error) {
            logger.error("Error loading details:", error);
        } finally {
            setLoading(false);
        }
    }, [priceListId]);
    useEffect(() => {
        void loadData();
    }, [loadData]);
    const handlePriceUpdate = async (procId, price) => {
        try {
            await addPriceListItem(priceListId, {
                procedure_id: procId,
                price: parseFloat(price),
                discount_percent: 0 // Optional: Add discount support
            });
            // Update local state without reload
            setListDetails(prev => {
                const existingItemIndex = prev.items.findIndex(i => i.procedure_id === procId);
                const newItem = { procedure_id: procId, price: parseFloat(price) };
                const newItems = [...prev.items];
                if (existingItemIndex >= 0) {
                    newItems[existingItemIndex] = { ...newItems[existingItemIndex], ...newItem };
                } else {
                    newItems.push(newItem);
                }
                return { ...prev, items: newItems };
            });
        } catch (error) {
            logger.error("Error updating price:", error);
            toast.error(t('settings.price_lists.editor.update_fail', 'فشل تحديث السعر'));
        }
    };
    const filteredProcedures = procedures.filter(p =>
        p.name.toLowerCase().includes(searchTerm.toLowerCase())
    );
    return (
        <Modal
            isOpen
            onClose={onClose}
            title={`${t('settings.price_lists.editor.title')} ${listDetails?.name || ''}`}
            size="4xl"
            scrollable={false}
        >
            {loading ? (
                <div className="p-8 text-center text-text-secondary">{t('common.loading')}</div>
            ) : (
                <div className="flex min-h-0 flex-col space-y-4">
                    {listDetails?.type === 'insurance' && (
                        <p className="-mt-1 text-sm tabular-nums text-text-secondary">
                            {t('settings.price_lists.editor.coverage_info', { coverage: listDetails.coverage_percent, copay: listDetails.copay_percent })}
                        </p>
                    )}
                    <div>
                        <input
                            type="search"
                            placeholder={t('settings.price_lists.editor.search_placeholder')}
                            className="w-full rounded-control border border-border bg-surface px-4 py-2.5 text-text-primary placeholder:text-text-muted outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            value={searchTerm}
                            onChange={e => setSearchTerm(e.target.value)}
                        />
                    </div>
                    <div className="min-h-0 flex-1 overflow-y-auto rounded-card border border-border">
                        <table className="w-full text-start">
                            <thead className="sticky top-0 border-b border-border bg-surface-subtle text-text-secondary">
                                <tr>
                                    <th className="p-3.5 text-sm font-bold">{t('settings.price_lists.editor.table.service_name')}</th>
                                    <th className="w-32 p-3.5 text-sm font-bold">{t('settings.price_lists.editor.table.base_price')}</th>
                                    <th className="w-40 p-3.5 text-sm font-bold">{t('settings.price_lists.editor.table.list_price')}</th>
                                    <th className="w-32 p-3.5"></th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-border">
                                {filteredProcedures.map(proc => {
                                    const item = listDetails?.items?.find(i => i.procedure_id === proc.id);
                                    const price = item ? item.price : '';
                                    return (
                                        <tr key={proc.id} className="hover:bg-surface-hover/50">
                                            <td className="p-3.5 font-medium text-text-primary">{proc.name}</td>
                                            <td className="p-3.5 tabular-nums text-text-secondary">{proc.price}</td>
                                            <td className="p-3.5">
                                                <input
                                                    type="number"
                                                    dir="ltr"
                                                    className="w-full rounded-control border border-border bg-surface px-3 py-1.5 text-start tabular-nums text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                                    placeholder={proc.price}
                                                    defaultValue={price}
                                                    onBlur={(e) => {
                                                        const val = e.target.value;
                                                        if (val && parseFloat(val) !== price) {
                                                            handlePriceUpdate(proc.id, val);
                                                        }
                                                    }}
                                                />
                                            </td>
                                            <td className="p-3.5 text-sm text-text-secondary">
                                                {item && <span className="font-medium text-emerald-600 dark:text-emerald-400">{t('settings.price_lists.editor.table.saved')}</span>}
                                            </td>
                                        </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    </div>
                </div>
            )}
        </Modal>
    );
};
export default function PriceLists() {
    const { t } = useTranslation();
    const [priceLists, setPriceLists] = useState([]);
    const [insuranceProviders, setInsuranceProviders] = useState([]);
    const [loading, setLoading] = useState(true);
    const [isModalOpen, setIsModalOpen] = useState(false);
    const [isSaving, setIsSaving] = useState(false);
    const [formError, setFormError] = useState('');
    const [editingList, setEditingList] = useState(null); // For metadata editing
    const [editingItemsListId, setEditingItemsListId] = useState(null); // For items editing (full screen)
    const [formData, setFormData] = useState({
        name: '',
        type: 'cash',
        insurance_provider_id: '',
        coverage_percent: 100,
        copay_percent: 0,
        copay_fixed: 0,
        is_default: false
    });
    useEffect(() => {
        fetchData();
    }, []);
    const fetchData = async () => {
        try {
            setLoading(true);
            const [listsRes, providersRes] = await Promise.all([
                getPriceLists(),
                getInsuranceProviders()
            ]);
            setPriceLists(listsRes.data || []);
            setInsuranceProviders(providersRes.data || []);
        } catch (error) {
            logger.error(error);
        } finally {
            setLoading(false);
        }
    };
    const handleOpenModal = (list = null) => {
        if (list) {
            setEditingList(list);
            // Fetch full details (lazy usually, but here we might need fetching if lists doesn't include details)
            // Lists from API: id, name, type, is_default, is_active.
            // We need full details for modal. Let's assume we fetch details or reset form logic.
            // For now, simpler logic:
            setFormData({
                name: list.name,
                type: list.type,
                insurance_provider_id: '', // Need to fetch detailed info if not in list
                coverage_percent: 100, // Should fetch real values
                copay_percent: 0,
                copay_fixed: 0,
                is_default: list.is_default
            });
            // We should ideally fetch details here if we allow editing metadata
            // We should ideally fetch details here if we allow editing metadata
            getPriceList(list.id).then(response => {
                const details = response.data;
                setFormData({
                    name: details.name,
                    type: details.type,
                    insurance_provider_id: details.insurance_provider_id ? parseInt(details.insurance_provider_id) : '',
                    coverage_percent: details.coverage_percent,
                    copay_percent: details.copay_percent,
                    copay_fixed: details.copay_fixed || 0,
                    is_default: details.is_default
                });
            });
        } else {
            setEditingList(null);
            setFormData({
                name: '',
                type: 'cash',
                insurance_provider_id: '',
                coverage_percent: 100,
                copay_percent: 0,
                copay_fixed: 0,
                is_default: false
            });
        }
        setIsModalOpen(true);
    };
    const handleSubmit = async (e) => {
        e.preventDefault();
        setFormError('');
        if (!String(formData.name || '').trim()) {
            setFormError(t('settings.price_lists.name_required', 'اسم قائمة الأسعار مطلوب'));
            return;
        }
        setIsSaving(true);
        try {
            const payload = { ...formData };
            payload.name = String(payload.name).trim();
            if (payload.type === 'cash') {
                payload.insurance_provider_id = null;
            }
            if (payload.insurance_provider_id === '') payload.insurance_provider_id = null;
            // Type conversion
            payload.coverage_percent = parseFloat(payload.coverage_percent) || 0;
            payload.copay_percent = parseFloat(payload.copay_percent) || 0;
            payload.copay_fixed = parseFloat(payload.copay_fixed) || 0;
            // Date handling
            if (payload.effective_from === '') payload.effective_from = null;
            if (payload.effective_to === '') payload.effective_to = null;
            if (editingList) {
                await updatePriceList(editingList.id, payload);
            } else {
                await createPriceList(payload);
            }
            setIsModalOpen(false);
            fetchData();
        } catch (error) {
            logger.error(error);
            setFormError(
                error?.response?.data?.detail
                || t('settings.price_lists.save_fail', 'حدث خطأ أثناء حفظ قائمة الأسعار'),
            );
            toast.error(t('settings.price_lists.save_fail', 'حدث خطأ أثناء حفظ قائمة الأسعار'));
        } finally {
            setIsSaving(false);
        }
    };
    const [confirmDeactivate, setConfirmDeactivate] = useState({ isOpen: false, list: null });

    const handleDeactivateList = (list) => {
        setConfirmDeactivate({ isOpen: true, list });
    };

    const handleConfirmDeactivate = async () => {
        const list = confirmDeactivate.list;
        if (!list) return;
        try {
            await deactivatePriceList(list.id);
            toast.success(t('settings.price_lists.deactivated_success', 'تم تعطيل قائمة الأسعار بنجاح'));
            fetchData();
        } catch (error) {
            logger.error(error);
            toast.error(error.response?.data?.detail || t('settings.price_lists.deactivate_fail', 'فشل تعطيل قائمة الأسعار'));
        } finally {
            setConfirmDeactivate({ isOpen: false, list: null });
        }
    };
    if (loading) return <div className="p-6 text-center text-text-secondary">{t('common.loading')}</div>;
    return (
        <div className="relative space-y-6">
            {editingItemsListId && (
                <PriceListEditor
                    priceListId={editingItemsListId}
                    onClose={() => setEditingItemsListId(null)}
                />
            )}
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <h2 className="flex items-center gap-2 text-xl font-bold text-text-primary">
                        <List className="h-6 w-6 text-primary" aria-hidden="true" />
                        {t('settings.price_lists.title')}
                    </h2>
                    <p className="mt-1 text-sm text-text-secondary">{t('settings.price_lists.subtitle')}</p>
                </div>
                <Button
                    type="button"
                    variant="primary"
                    icon={Plus}
                    onClick={() => handleOpenModal()}
                >
                    {t('settings.price_lists.add_btn')}
                </Button>
            </div>
            {priceLists.length === 0 ? (
                <EmptyState
                    icon={List}
                    title={t('settings.price_lists.empty_title', 'لا توجد قوائم أسعار بعد')}
                    description={t('settings.price_lists.empty_description', 'أضف أول قائمة أسعار لتحديد أسعار الخدمات النقدية والتأمين.')}
                    action={(
                        <Button type="button" variant="primary" icon={Plus} onClick={() => handleOpenModal()}>
                            {t('settings.price_lists.add_btn')}
                        </Button>
                    )}
                />
            ) : (
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
                {priceLists.map((list) => (
                    <div key={list.id} className={`rounded-card border p-5 transition-colors ${list.is_default ? 'border-primary/35 bg-primary/5' : 'border-border bg-surface-subtle/40 hover:border-border-strong'}`}>
                        <div className="mb-4 flex items-start justify-between gap-2">
                            <div className="rounded-control bg-primary/10 p-2.5 text-primary">
                                {list.type === 'insurance' ? <ShieldCheck className="h-6 w-6" aria-hidden="true" /> : <DollarSign className="h-6 w-6" aria-hidden="true" />}
                            </div>
                            <div className="flex items-center gap-1.5">
                                <Button
                                    type="button"
                                    variant="secondary"
                                    size="sm"
                                    onClick={() => setEditingItemsListId(list.id)}
                                >
                                    {t('settings.price_lists.edit_prices')}
                                </Button>
                                <button
                                    type="button"
                                    onClick={() => handleOpenModal(list)}
                                    className="rounded-control p-2 text-text-secondary transition-colors hover:bg-surface-hover hover:text-primary"
                                    title={t('settings.price_lists.edit_modal_title')}
                                    aria-label={t('settings.price_lists.edit_modal_title')}
                                >
                                    <Edit2 className="h-4 w-4" aria-hidden="true" />
                                </button>
                                <button
                                    type="button"
                                    onClick={() => {
                                        if (list.is_default) {
                                            toast.error(t('settings.price_lists.cannot_deactivate_default'));
                                            return;
                                        }
                                        handleDeactivateList(list);
                                    }}
                                    className={`rounded-control p-2 transition-colors ${list.is_default ? 'cursor-not-allowed text-text-muted/40' : 'text-text-secondary hover:bg-rose-50 hover:text-rose-600 dark:hover:bg-rose-950/30 dark:hover:text-rose-400'}`}
                                    title={list.is_default ? t('settings.price_lists.cannot_deactivate_default') : t('settings.price_lists.deactivate_confirm')}
                                    aria-label={list.is_default ? t('settings.price_lists.cannot_deactivate_default') : t('settings.price_lists.deactivate_btn', 'تعطيل')}
                                >
                                    <Trash2 className="h-4 w-4" aria-hidden="true" />
                                </button>
                            </div>
                        </div>
                        <h3 className="mb-1 flex flex-wrap items-center gap-2 text-lg font-bold text-text-primary">
                            <span>{list.name}</span>
                            {list.is_default && <span className="rounded-full bg-emerald-100 px-2 py-0.5 text-xs font-semibold text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300">{t('settings.price_lists.default_badge')}</span>}
                        </h3>
                        <p className="text-sm text-text-secondary">
                            {list.type === 'insurance' ? t('settings.price_lists.insurance_list') : t('settings.price_lists.cash_list')}
                        </p>
                        {!list.is_active && (
                            <div className="mt-4 rounded-control bg-rose-50 py-1 text-center text-xs font-medium text-rose-600 dark:bg-rose-950/30 dark:text-rose-400">
                                {t('settings.price_lists.inactive')}
                            </div>
                        )}
                    </div>
                ))}
            </div>
            )}
            {/* Modal for Metadata */}
            <Modal
                isOpen={isModalOpen}
                onClose={() => setIsModalOpen(false)}
                title={editingList ? t('settings.price_lists.edit_modal_title') : t('settings.price_lists.add_modal_title')}
                size="lg"
            >
                <form onSubmit={handleSubmit} noValidate className="space-y-4">
                    {formError && (
                        <p role="alert" className="rounded-control border border-rose-500/20 bg-rose-500/10 p-3 text-sm font-semibold text-rose-600 dark:text-rose-400">
                            {formError}
                        </p>
                    )}
                    <div>
                        <label htmlFor="price-list-name" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('settings.price_lists.list_name')}</label>
                        <input
                            id="price-list-name"
                            type="text"
                            required
                            aria-invalid={Boolean(formError)}
                            className="w-full rounded-control border border-border bg-surface px-3 py-2 text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            value={formData.name}
                            onChange={e => {
                                setFormData({ ...formData, name: e.target.value });
                                if (formError) setFormError('');
                            }}
                            placeholder={t('settings.price_lists.list_name_placeholder')}
                        />
                    </div>
                    <div className="flex flex-col gap-4 sm:flex-row">
                        <div className="flex-1">
                            <label htmlFor="price-list-type" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('settings.price_lists.type')}</label>
                            <select
                                id="price-list-type"
                                className="w-full rounded-control border border-border bg-surface px-3 py-2 text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                value={formData.type}
                                onChange={e => setFormData({ ...formData, type: e.target.value })}
                            >
                                <option value="cash">{t('settings.price_lists.type_cash')}</option>
                                <option value="insurance">{t('settings.price_lists.type_insurance')}</option>
                            </select>
                        </div>
                        {formData.type === 'insurance' && (
                            <div className="flex-1">
                                <label htmlFor="price-list-provider" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('settings.price_lists.insurance_provider')}</label>
                                <select
                                    id="price-list-provider"
                                    className="w-full rounded-control border border-border bg-surface px-3 py-2 text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                    value={formData.insurance_provider_id}
                                    onChange={e => setFormData({ ...formData, insurance_provider_id: e.target.value })}
                                    required={formData.type === 'insurance'}
                                >
                                    <option value="">{t('settings.price_lists.select_provider')}</option>
                                    {insuranceProviders.map(p => (
                                        <option key={p.id} value={p.id}>{p.name}</option>
                                    ))}
                                </select>
                            </div>
                        )}
                    </div>
                    {formData.type === 'insurance' && (
                        <div className="grid grid-cols-2 gap-4 rounded-card border border-primary/20 bg-primary/5 p-4">
                            <div>
                                <label htmlFor="price-list-coverage" className="mb-1 block text-xs font-bold text-text-secondary">{t('settings.price_lists.coverage_percent')}</label>
                                <input
                                    id="price-list-coverage"
                                    type="number"
                                    dir="ltr"
                                    className="w-full rounded-control border border-border bg-surface px-2.5 py-1.5 text-start tabular-nums text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                    value={formData.coverage_percent}
                                    onChange={e => setFormData({ ...formData, coverage_percent: parseFloat(e.target.value) })}
                                />
                            </div>
                            <div>
                                <label htmlFor="price-list-copay" className="mb-1 block text-xs font-bold text-text-secondary">{t('settings.price_lists.copay_percent')}</label>
                                <input
                                    id="price-list-copay"
                                    type="number"
                                    dir="ltr"
                                    className="w-full rounded-control border border-border bg-surface px-2.5 py-1.5 text-start tabular-nums text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                    value={formData.copay_percent}
                                    onChange={e => setFormData({ ...formData, copay_percent: parseFloat(e.target.value) })}
                                />
                            </div>
                        </div>
                    )}
                    <label className="mt-2 flex cursor-pointer items-center gap-2 text-text-primary">
                        <input
                            type="checkbox"
                            checked={formData.is_default}
                            onChange={e => setFormData({ ...formData, is_default: e.target.checked })}
                            className="h-4 w-4 rounded border-border text-primary focus:ring-primary/20"
                        />
                        <span className="text-sm font-medium">{t('settings.price_lists.set_default')}</span>
                    </label>
                    <div className="flex gap-3 pt-4">
                        <Button
                            type="button"
                            variant="secondary"
                            onClick={() => setIsModalOpen(false)}
                            className="flex-1"
                        >
                            {t('settings.price_lists.cancel')}
                        </Button>
                        <Button
                            type="submit"
                            variant="primary"
                            className="flex-1"
                            isLoading={isSaving}
                            disabled={isSaving}
                        >
                            {t('settings.price_lists.save')}
                        </Button>
                    </div>
                </form>
            </Modal>

            <ConfirmDialog
                isOpen={confirmDeactivate.isOpen}
                title={t('settings.price_lists.deactivate_title', 'تعطيل قائمة الأسعار')}
                message={`${t('settings.price_lists.deactivate_confirm', 'هل أنت متأكد من تعطيل قائمة الأسعار')}: ${confirmDeactivate.list?.name || ''}؟`}
                confirmText={t('settings.price_lists.deactivate_btn', 'تعطيل')}
                variant="danger"
                onConfirm={handleConfirmDeactivate}
                onClose={() => setConfirmDeactivate({ isOpen: false, list: null })}
                onCancel={() => setConfirmDeactivate({ isOpen: false, list: null })}
            />
        </div>
    );
}
