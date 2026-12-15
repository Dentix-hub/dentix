import { useState, useEffect } from 'react';
import logger from '@/utils/logger';
import {
    getInsuranceProviders,
    createInsuranceProvider,
    updateInsuranceProvider,
    deactivateInsuranceProvider
} from '../../api';
import { Building2, Plus, Edit2, Trash2, Phone, Mail } from 'lucide-react';
import { Button, Modal, toast, ConfirmDialog, EmptyState } from '@/shared/ui';
import { useTranslation } from 'react-i18next';
export default function InsuranceProviders() {
    const { t } = useTranslation();
    const [providers, setProviders] = useState([]);
    const [loading, setLoading] = useState(true);
    const [isModalOpen, setIsModalOpen] = useState(false);
    const [isSaving, setIsSaving] = useState(false);
    const [formError, setFormError] = useState('');
    const [editingProvider, setEditingProvider] = useState(null);
    // Form State
    const [formData, setFormData] = useState({
        name: '',
        code: '',
        contact_email: '',
        contact_phone: '',
        address: '',
        notes: ''
    });
    useEffect(() => {
        fetchProviders();
    }, []);
    const fetchProviders = async () => {
        try {
            setLoading(true);
            const response = await getInsuranceProviders();
            setProviders(response.data || []);
        } catch (error) {
            logger.error("Error fetching providers:", error);
        } finally {
            setLoading(false);
        }
    };
    const handleOpenModal = (provider = null) => {
        if (provider) {
            setEditingProvider(provider);
            setFormData({
                name: provider.name,
                code: provider.code || '',
                contact_email: provider.contact_email || '',
                contact_phone: provider.contact_phone || '',
                address: provider.address || '', // Note: API might not return address in list view, check API
                notes: provider.notes || ''
            });
        } else {
            setEditingProvider(null);
            setFormData({
                name: '',
                code: '',
                contact_email: '',
                contact_phone: '',
                address: '',
                notes: ''
            });
        }
        setIsModalOpen(true);
    };
    const handleSubmit = async (e) => {
        e.preventDefault();
        setFormError('');
        if (!String(formData.name || '').trim()) {
            setFormError(t('insurance.name_required', 'اسم شركة التأمين مطلوب'));
            return;
        }
        setIsSaving(true);
        try {
            const payload = { ...formData, name: String(formData.name).trim() };
            if (editingProvider) {
                await updateInsuranceProvider(editingProvider.id, payload);
            } else {
                await createInsuranceProvider(payload);
            }
            setIsModalOpen(false);
            fetchProviders();
        } catch (error) {
            logger.error("Error saving provider:", error);
            setFormError(
                error?.response?.data?.detail
                || t('insurance.save_fail', 'حدث خطأ أثناء حفظ شركة التأمين. يرجى مراجعة البيانات.'),
            );
            toast.error(t('insurance.save_fail', 'حدث خطأ أثناء حفظ شركة التأمين. يرجى مراجعة البيانات.'));
        } finally {
            setIsSaving(false);
        }
    };
    const [confirmDeactivateId, setConfirmDeactivateId] = useState(null);

    const handleDelete = (id) => {
        setConfirmDeactivateId(id);
    };

    const handleConfirmDeactivate = async () => {
        if (!confirmDeactivateId) return;
        try {
            await deactivateInsuranceProvider(confirmDeactivateId);
            toast.success(t('insurance.deactivated_success', 'تم تعطيل شركة التأمين بنجاح'));
            fetchProviders();
        } catch (error) {
            logger.error("Error deactivating:", error);
            toast.error(error.response?.data?.detail || t('insurance.deactivate_fail', 'فشل تعطيل شركة التأمين'));
        } finally {
            setConfirmDeactivateId(null);
        }
    };
    if (loading) return <div className="p-8 text-center text-text-secondary">{t('common.loading')}</div>;
    return (
        <div className="space-y-6">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <h2 className="flex items-center gap-2 text-xl font-bold text-text-primary">
                        <Building2 className="h-6 w-6 text-primary" aria-hidden="true" />
                        {t('insurance.title')}
                    </h2>
                    <p className="mt-1 text-sm text-text-secondary">{t('insurance.subtitle')}</p>
                </div>
                <Button
                    type="button"
                    variant="primary"
                    icon={Plus}
                    onClick={() => handleOpenModal()}
                >
                    {t('insurance.add_btn')}
                </Button>
            </div>
            {providers.length === 0 ? (
                <EmptyState
                    icon={Building2}
                    title={t('insurance.empty_title', 'لا توجد شركات تأمين بعد')}
                    description={t('insurance.empty_description', 'أضف أول شركة تأمين لربط قوائم الأسعار وخطط التغطية.')}
                    action={(
                        <Button type="button" variant="primary" icon={Plus} onClick={() => handleOpenModal()}>
                            {t('insurance.add_btn')}
                        </Button>
                    )}
                />
            ) : (
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
                {providers.map((provider) => (
                    <div key={provider.id} className="rounded-card border border-border bg-surface-subtle/40 p-5 transition-colors hover:border-border-strong">
                        <div className="mb-4 flex items-start justify-between gap-2">
                            <div className="rounded-control bg-primary/10 p-2.5 text-primary">
                                <Building2 className="h-6 w-6" aria-hidden="true" />
                            </div>
                            <div className="flex gap-1.5">
                                <button
                                    type="button"
                                    onClick={() => handleOpenModal(provider)}
                                    className="rounded-control p-2 text-text-secondary transition-colors hover:bg-surface-hover hover:text-primary"
                                    title={t('insurance.edit_title')}
                                    aria-label={t('insurance.edit_title')}
                                >
                                    <Edit2 className="h-4 w-4" aria-hidden="true" />
                                </button>
                                <button
                                    type="button"
                                    onClick={() => handleDelete(provider.id)}
                                    className="rounded-control p-2 text-text-secondary transition-colors hover:bg-rose-50 hover:text-rose-600 dark:hover:bg-rose-950/30 dark:hover:text-rose-400"
                                    title={t('insurance.deactivate_btn', 'تعطيل')}
                                    aria-label={t('insurance.deactivate_btn', 'تعطيل')}
                                >
                                    <Trash2 className="h-4 w-4" aria-hidden="true" />
                                </button>
                            </div>
                        </div>
                        <h3 className="mb-1 text-lg font-bold text-text-primary">{provider.name}</h3>
                        {provider.code && <span className="inline-block rounded-control bg-surface px-2 py-0.5 text-xs tabular-nums text-text-secondary border border-border">{t('insurance.code')}: {provider.code}</span>}
                        <div className="mt-4 space-y-2 text-sm text-text-secondary">
                            {provider.contact_phone && (
                                <div className="flex items-center gap-2">
                                    <Phone className="h-4 w-4 shrink-0 text-text-muted" aria-hidden="true" />
                                    <span dir="ltr" className="tabular-nums">{provider.contact_phone}</span>
                                </div>
                            )}
                            {provider.contact_email && (
                                <div className="flex items-center gap-2">
                                    <Mail className="h-4 w-4 shrink-0 text-text-muted" aria-hidden="true" />
                                    <span dir="ltr" className="truncate">{provider.contact_email}</span>
                                </div>
                            )}
                        </div>
                        <div className="mt-4 flex items-center justify-between border-t border-border pt-4 text-sm">
                            <span className="text-text-secondary">{t('insurance.price_lists_count')}</span>
                            <span className="rounded-full bg-primary/10 px-2.5 py-0.5 font-semibold tabular-nums text-primary">
                                {provider.price_lists_count}
                            </span>
                        </div>
                    </div>
                ))}
            </div>
            )}
            {/* Modal */}
            <Modal
                isOpen={isModalOpen}
                onClose={() => setIsModalOpen(false)}
                title={editingProvider ? t('insurance.edit_title') : t('insurance.add_title')}
                size="lg"
            >
                <form onSubmit={handleSubmit} noValidate className="space-y-4">
                    {formError && (
                        <p role="alert" className="rounded-control border border-rose-500/20 bg-rose-500/10 p-3 text-sm font-semibold text-rose-600 dark:text-rose-400">
                            {formError}
                        </p>
                    )}
                    <div>
                        <label htmlFor="ins-company-name" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('insurance.company_name')}</label>
                        <input
                            id="ins-company-name"
                            type="text"
                            required
                            aria-invalid={Boolean(formError)}
                            className="w-full rounded-control border border-border bg-surface px-3 py-2 text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            value={formData.name}
                            onChange={e => {
                                setFormData({ ...formData, name: e.target.value });
                                if (formError) setFormError('');
                            }}
                        />
                    </div>
                    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                        <div>
                            <label htmlFor="ins-code" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('insurance.code')}</label>
                            <input
                                id="ins-code"
                                type="text"
                                dir="ltr"
                                className="w-full rounded-control border border-border bg-surface px-3 py-2 text-start text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                value={formData.code}
                                onChange={e => setFormData({ ...formData, code: e.target.value })}
                                placeholder="EX: ALLIANZ-EG"
                            />
                        </div>
                        <div>
                            <label htmlFor="ins-phone" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('insurance.phone')}</label>
                            <input
                                id="ins-phone"
                                type="tel"
                                dir="ltr"
                                className="w-full rounded-control border border-border bg-surface px-3 py-2 text-start tabular-nums text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                value={formData.contact_phone}
                                onChange={e => setFormData({ ...formData, contact_phone: e.target.value })}
                            />
                        </div>
                    </div>
                    <div>
                        <label htmlFor="ins-email" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('insurance.email')}</label>
                        <input
                            id="ins-email"
                            type="email"
                            dir="ltr"
                            className="w-full rounded-control border border-border bg-surface px-3 py-2 text-start text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            value={formData.contact_email}
                            onChange={e => setFormData({ ...formData, contact_email: e.target.value })}
                        />
                    </div>
                    <div>
                        <label htmlFor="ins-address" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('insurance.address')}</label>
                        <textarea
                            id="ins-address"
                            className="h-20 w-full rounded-control border border-border bg-surface px-3 py-2 text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            value={formData.address}
                            onChange={e => setFormData({ ...formData, address: e.target.value })}
                        />
                    </div>
                    <div className="flex gap-3 pt-4">
                        <Button
                            type="button"
                            variant="secondary"
                            onClick={() => setIsModalOpen(false)}
                            className="flex-1"
                        >
                            {t('insurance.cancel')}
                        </Button>
                        <Button
                            type="submit"
                            variant="primary"
                            className="flex-1"
                            isLoading={isSaving}
                            disabled={isSaving}
                        >
                            {t('insurance.save')}
                        </Button>
                    </div>
                </form>
            </Modal>

            <ConfirmDialog
                isOpen={Boolean(confirmDeactivateId)}
                title={t('insurance.deactivate_title', 'تعطيل شركة التأمين')}
                message={t('insurance.deactivate_confirm', 'هل أنت متأكد من تعطيل شركة التأمين هذه؟')}
                confirmText={t('insurance.deactivate_btn', 'تعطيل')}
                variant="danger"
                onConfirm={handleConfirmDeactivate}
                onClose={() => setConfirmDeactivateId(null)}
                onCancel={() => setConfirmDeactivateId(null)}
            />
        </div>
    );
}

