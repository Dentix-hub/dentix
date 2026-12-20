import { useCallback, useEffect, useMemo, useState } from 'react';
import logger from '@/utils/logger';
import { useTranslation } from 'react-i18next';
import {
    FlaskConical,
    Plus,
    Edit2,
    Trash2,
    Phone,
    MapPin,
    Mail,
    User,
    Search,
    Building2,
    Clock,
    CheckCircle2,
    Home
} from 'lucide-react';
import {
    getLaboratories,
    createLaboratory,
    updateLaboratory,
    deleteLaboratory,
    getLabOrdersStats,
    getLaboratoriesPerformance
} from '../api';
import LabDetailsModal from './LabDetailsModal';
import GlobalLabOrdersModal from './GlobalLabOrdersModal';
import LabPerformanceCard from '@/features/lab/LabPerformanceCard';
import { usePermissions } from '@/auth/usePermissions';
import { Button, ConfirmDialog, Modal, PageHeader, toast } from '@/shared/ui';

const emptyForm = {
    name: '',
    phone: '',
    address: '',
    contact_person: '',
    email: '',
    specialties: '',
    notes: ''
};

export default function Labs() {
    const { canEditModule } = usePermissions();
    const canEditLabs = canEditModule('labs');
    const { t } = useTranslation();
    const [labs, setLabs] = useState([]);
    const [loading, setLoading] = useState(true);
    const [searchQuery, setSearchQuery] = useState('');
    const [stats, setStats] = useState(null);
    const [labPerformance, setLabPerformance] = useState({});
    const [selectedLab, setSelectedLab] = useState(null);
    const [isDetailsModalOpen, setIsDetailsModalOpen] = useState(false);
    const [isGlobalModalOpen, setIsGlobalModalOpen] = useState(false);
    const [globalModalTitle, setGlobalModalTitle] = useState('');
    const [globalModalStatus, setGlobalModalStatus] = useState('');
    const [isModalOpen, setIsModalOpen] = useState(false);
    const [editingLab, setEditingLab] = useState(null);
    const [formData, setFormData] = useState(emptyForm);
    const [saving, setSaving] = useState(false);
    const [deleteLabId, setDeleteLabId] = useState(null);

    const loadData = useCallback(async ({ silent = false } = {}) => {
        try {
            if (!silent) {
                setLoading(true);
            }
            const [labsRes, statsRes, perfRes] = await Promise.allSettled([
                getLaboratories(),
                getLabOrdersStats(),
                getLaboratoriesPerformance()
            ]);

            if (labsRes.status === 'fulfilled') {
                setLabs(Array.isArray(labsRes.value.data) ? labsRes.value.data : []);
            } else {
                logger.error('Failed to load labs:', labsRes.reason);
            }

            if (statsRes.status === 'fulfilled') {
                setStats(statsRes.value.data);
            } else {
                logger.warn('Failed to load lab stats (likely permission issue):', statsRes.reason);
            }

            if (perfRes.status === 'fulfilled' && perfRes.value?.data && typeof perfRes.value.data === 'object') {
                setLabPerformance(perfRes.value.data);
            } else if (perfRes.status === 'rejected') {
                logger.warn('Failed to load lab performance metrics:', perfRes.reason);
            }
        } catch (error) {
            logger.error('Critical error loading labs data:', error);
        } finally {
            if (!silent) {
                setLoading(false);
            }
        }
    }, []);

    useEffect(() => {
        loadData();
    }, [loadData]);

    const handleOpenModal = (lab = null) => {
        if (lab) {
            setEditingLab(lab);
            setFormData({
                name: lab.name || '',
                phone: lab.phone || '',
                address: lab.address || '',
                contact_person: lab.contact_person || '',
                email: lab.email || '',
                specialties: lab.specialties || '',
                notes: lab.notes || ''
            });
        } else {
            setEditingLab(null);
            setFormData(emptyForm);
        }
        setIsModalOpen(true);
    };

    const handleCloseModal = () => {
        if (saving) return;
        setIsModalOpen(false);
        setEditingLab(null);
    };

    const handleSubmit = async (event) => {
        event.preventDefault();
        try {
            setSaving(true);
            if (editingLab) await updateLaboratory(editingLab.id, formData);
            else await createLaboratory(formData);
            setIsModalOpen(false);
            setEditingLab(null);
            await loadData();
        } catch (error) {
            toast.error(t('labs.messages.save_error'));
            logger.error(error);
        } finally {
            setSaving(false);
        }
    };

    const handleDelete = (id) => {
        setDeleteLabId(id);
    };

    const confirmDeleteLab = async () => {
        if (!deleteLabId) return;
        try {
            await deleteLaboratory(deleteLabId);
            await loadData();
        } catch (error) {
            toast.error(t('labs.messages.delete_error'));
            logger.error(error);
        }
    };

    const openGlobalOrders = (status, title) => {
        setGlobalModalTitle(title);
        setGlobalModalStatus(status);
        setIsGlobalModalOpen(true);
    };

    const filteredLabs = useMemo(() => {
        const query = searchQuery.trim().toLowerCase();
        return labs.filter(lab =>
            lab.name?.toLowerCase().includes(query)
            || lab.contact_person?.toLowerCase().includes(query)
            || lab.phone?.toLowerCase().includes(query)
        );
    }, [labs, searchQuery]);

    if (loading) {
        return (
            <div className="flex min-h-[50dvh] items-center justify-center">
                <div className="h-12 w-12 animate-spin rounded-full border-4 border-primary border-t-transparent" />
            </div>
        );
    }

    return (
        <div className="min-w-0 space-y-5 pb-8 sm:space-y-6 sm:pb-12">
            <PageHeader
                title={t('labs.title')}
                subtitle={t('labs.subtitle')}
                icon={FlaskConical}
                breadcrumbs={[
                    { label: t('nav.home', 'Home'), icon: Home, path: '/' },
                    { label: t('labs.title') }
                ]}
                actions={canEditLabs ? (
                    <Button
                        variant="primary"
                        icon={Plus}
                        onClick={() => handleOpenModal()}
                        className="min-h-11 w-full sm:w-auto"
                    >
                        {t('labs.actions.add_lab')}
                    </Button>
                ) : undefined}
            />

            {stats && (
                <div className="grid grid-cols-2 gap-3 sm:gap-4 lg:grid-cols-4">
                    <StatCard
                        label={t('labs.stats.total_labs')}
                        value={stats.total_labs}
                        icon={Building2}
                        iconClass="bg-primary/10 text-primary"
                    />
                    <StatCard
                        label={t('labs.stats.pending_orders')}
                        value={stats.pending_orders}
                        icon={Clock}
                        iconClass="bg-amber-100 text-amber-700 dark:bg-amber-950/60 dark:text-amber-300"
                        valueClass="text-amber-700 dark:text-amber-300"
                        onClick={() => openGlobalOrders('pending', t('labs.stats.pending_orders'))}
                    />
                    <StatCard
                        label={t('labs.stats.in_progress_orders', 'قيد التنفيذ')}
                        value={stats.in_progress_orders ?? 0}
                        icon={Clock}
                        iconClass="bg-blue-100 text-blue-700 dark:bg-blue-950/60 dark:text-blue-300"
                        valueClass="text-blue-700 dark:text-blue-300"
                        onClick={() => openGlobalOrders('in_progress', t('labs.stats.in_progress_orders', 'قيد التنفيذ'))}
                    />
                    <StatCard
                        label={t('labs.stats.completed_orders')}
                        value={stats.completed_orders}
                        icon={CheckCircle2}
                        iconClass="bg-emerald-100 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300"
                        valueClass="text-emerald-700 dark:text-emerald-300"
                        onClick={() => openGlobalOrders('completed', t('labs.stats.completed_orders'))}
                    />
                    <StatCard
                        label={t('labs.stats.profit')}
                        value={stats.profit?.toFixed?.(0) ?? stats.profit ?? 0}
                        icon={FlaskConical}
                        iconClass="bg-primary/10 text-primary"
                        valueClass="text-primary"
                    />
                </div>
            )}

            <div className="relative min-w-0">
                <Search className="pointer-events-none absolute end-3 top-1/2 -translate-y-1/2 text-text-muted sm:end-4" size={20} aria-hidden="true" />
                <input
                    type="search"
                    placeholder={t('labs.search_placeholder')}
                    value={searchQuery}
                    onChange={event => setSearchQuery(event.target.value)}
                    className="min-h-11 w-full rounded-control border border-border bg-surface py-2.5 ps-3 pe-11 text-text-primary placeholder:text-text-muted outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20 sm:ps-4 sm:pe-12 sm:py-3"
                />
            </div>

            <div className="grid min-w-0 grid-cols-1 gap-3 md:grid-cols-2 md:gap-4 lg:grid-cols-3">
                {filteredLabs.map(lab => (
                    <article key={lab.id} className="min-w-0 rounded-card border border-border bg-surface p-3.5 transition-colors hover:border-border-strong sm:p-5">
                        <button
                            type="button"
                            onClick={() => {
                                setSelectedLab(lab);
                                setIsDetailsModalOpen(true);
                            }}
                            className="w-full min-w-0 text-start"
                            aria-label={`${t('labs.title')}: ${lab.name}`}
                        >
                            <div className="mb-3 flex min-w-0 items-start gap-3 sm:mb-4">
                                <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-control bg-primary/10 text-primary">
                                    <FlaskConical size={22} aria-hidden="true" />
                                </div>
                                <div className="min-w-0 flex-1">
                                    <h3 className="break-words font-bold text-text-primary" dir="auto">{lab.name}</h3>
                                    {lab.contact_person && (
                                        <p className="mt-1 flex min-w-0 items-center gap-1 text-sm text-text-secondary">
                                            <User size={12} className="shrink-0" aria-hidden="true" />
                                            <span className="min-w-0 truncate" dir="auto">{lab.contact_person}</span>
                                        </p>
                                    )}
                                </div>
                                <span className={`shrink-0 rounded-full px-2 py-1 text-[11px] font-bold ${lab.is_active ? 'bg-emerald-100 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300' : 'bg-rose-100 text-rose-700 dark:bg-rose-950/60 dark:text-rose-300'}`}>
                                    {lab.is_active ? t('labs.active') : t('labs.inactive')}
                                </span>
                            </div>

                            <div className="mb-3 min-w-0 space-y-2 text-sm text-text-secondary sm:mb-4">
                                {lab.phone && (
                                    <span className="flex min-w-0 items-center gap-2">
                                        <Phone size={14} className="shrink-0 text-text-muted" aria-hidden="true" />
                                        <span dir="ltr" className="break-all tabular-nums">{lab.phone}</span>
                                    </span>
                                )}
                                {lab.email && (
                                    <span className="flex min-w-0 items-center gap-2">
                                        <Mail size={14} className="shrink-0 text-text-muted" aria-hidden="true" />
                                        <span className="min-w-0 break-all" dir="ltr">{lab.email}</span>
                                    </span>
                                )}
                                {lab.address && (
                                    <span className="flex min-w-0 items-start gap-2">
                                        <MapPin size={14} className="mt-0.5 shrink-0 text-text-muted" aria-hidden="true" />
                                        <span className="min-w-0 break-words" dir="auto">{lab.address}</span>
                                    </span>
                                )}
                            </div>

                            {labPerformance[String(lab.id)] && (
                                <LabPerformanceCard
                                    performance={labPerformance[String(lab.id)]}
                                    variant="compact"
                                    t={t}
                                />
                            )}

                            {lab.specialties && (
                                <div className="mb-3 flex min-w-0 flex-wrap gap-1.5">
                                    {lab.specialties.split(',').filter(Boolean).map((specialty, index) => (
                                        <span key={`${specialty}-${index}`} className="rounded-full bg-primary/10 px-2.5 py-0.5 text-xs font-medium text-primary">
                                            {specialty.trim()}
                                        </span>
                                    ))}
                                </div>
                            )}
                            {lab.notes && (
                                <p className="mb-3 line-clamp-2 break-words rounded-control bg-surface-subtle p-2 text-xs text-text-secondary sm:mb-4" dir="auto">{lab.notes}</p>
                            )}
                        </button>

                        {canEditLabs && (
                        <div className="grid grid-cols-2 gap-2 border-t border-border pt-3">
                            <button
                                type="button"
                                onClick={() => handleOpenModal(lab)}
                                className="inline-flex min-h-11 items-center justify-center gap-2 rounded-control px-3 py-2 text-sm font-bold text-text-secondary transition-colors hover:bg-surface-hover hover:text-text-primary"
                            >
                                <Edit2 size={16} aria-hidden="true" />
                                {t('labs.actions.edit')}
                            </button>
                            <button
                                type="button"
                                onClick={() => handleDelete(lab.id)}
                                className="inline-flex min-h-11 items-center justify-center gap-2 rounded-control px-3 py-2 text-sm font-bold text-rose-600 transition-colors hover:bg-rose-50 dark:text-rose-400 dark:hover:bg-rose-950/40"
                            >
                                <Trash2 size={16} aria-hidden="true" />
                                {t('labs.actions.delete')}
                            </button>
                        </div>
                        )}
                    </article>
                ))}

                {filteredLabs.length === 0 && (
                    <div className="col-span-full rounded-card border border-dashed border-border bg-surface-subtle/40 px-4 py-10 text-center sm:py-12">
                        <FlaskConical size={44} className="mx-auto mb-3 text-text-muted" aria-hidden="true" />
                        <p className="text-text-secondary">{t('labs.empty')}</p>
                        {canEditLabs && (
                        <Button
                            variant="ghost"
                            onClick={() => handleOpenModal()}
                            className="mt-3 min-h-11"
                        >
                            {t('labs.add_new_empty')}
                        </Button>
                        )}
                    </div>
                )}
            </div>

            <Modal
                isOpen={isModalOpen}
                onClose={handleCloseModal}
                title={editingLab ? t('labs.form.edit_title') : t('labs.form.add_title')}
                size="lg"
                closeOnOutside={!saving}
            >
                <form onSubmit={handleSubmit} className="min-w-0 space-y-4">
                    <LabField label={t('labs.form.name')} required>
                        <input
                            type="text"
                            value={formData.name}
                            onChange={event => setFormData({ ...formData, name: event.target.value })}
                            className="min-h-11 w-full rounded-control border border-border bg-surface px-3 py-2.5 text-text-primary placeholder:text-text-muted outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            placeholder={t('labs.form.placeholders.name')}
                            required
                            autoComplete="organization"
                        />
                    </LabField>

                    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                        <LabField label={t('labs.form.phone')}>
                            <input
                                type="tel"
                                inputMode="tel"
                                value={formData.phone}
                                onChange={event => setFormData({ ...formData, phone: event.target.value })}
                                className="min-h-11 w-full rounded-control border border-border bg-surface px-3 py-2.5 text-text-primary placeholder:text-text-muted tabular-nums outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                placeholder={t('labs.form.placeholders.phone')}
                                dir="ltr"
                                autoComplete="tel"
                            />
                        </LabField>
                        <LabField label={t('labs.form.email')}>
                            <input
                                type="email"
                                value={formData.email}
                                onChange={event => setFormData({ ...formData, email: event.target.value })}
                                className="min-h-11 w-full rounded-control border border-border bg-surface px-3 py-2.5 text-text-primary placeholder:text-text-muted outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                                placeholder={t('labs.form.placeholders.email')}
                                dir="ltr"
                                autoComplete="email"
                            />
                        </LabField>
                    </div>

                    <LabField label={t('labs.form.address')}>
                        <input
                            type="text"
                            value={formData.address}
                            onChange={event => setFormData({ ...formData, address: event.target.value })}
                            className="min-h-11 w-full rounded-control border border-border bg-surface px-3 py-2.5 text-text-primary placeholder:text-text-muted outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            placeholder={t('labs.form.placeholders.address')}
                            autoComplete="street-address"
                        />
                    </LabField>

                    <LabField label={t('labs.form.contact_person')}>
                        <input
                            type="text"
                            value={formData.contact_person}
                            onChange={event => setFormData({ ...formData, contact_person: event.target.value })}
                            className="min-h-11 w-full rounded-control border border-border bg-surface px-3 py-2.5 text-text-primary placeholder:text-text-muted outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            placeholder={t('labs.form.placeholders.contact_person')}
                            autoComplete="name"
                        />
                    </LabField>

                    <LabField label={t('labs.form.specialties')} hint={t('labs.form.specialties_hint')}>
                        <input
                            type="text"
                            value={formData.specialties}
                            onChange={event => setFormData({ ...formData, specialties: event.target.value })}
                            className="min-h-11 w-full rounded-control border border-border bg-surface px-3 py-2.5 text-text-primary placeholder:text-text-muted outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            placeholder={t('labs.form.placeholders.specialties')}
                        />
                    </LabField>

                    <LabField label={t('labs.form.notes')}>
                        <textarea
                            value={formData.notes}
                            onChange={event => setFormData({ ...formData, notes: event.target.value })}
                            className="min-h-24 w-full resize-y rounded-control border border-border bg-surface px-3 py-2.5 text-text-primary placeholder:text-text-muted outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            placeholder={t('labs.form.placeholders.notes')}
                        />
                    </LabField>

                    <div className="sticky bottom-0 z-10 -mx-3 grid grid-cols-1 gap-2 border-t border-border bg-surface-elevated px-3 pb-[max(0.25rem,env(safe-area-inset-bottom))] pt-3 min-[360px]:grid-cols-2 sm:-mx-4 sm:px-4">
                        <Button
                            type="button"
                            variant="secondary"
                            onClick={handleCloseModal}
                            disabled={saving}
                            className="min-h-11"
                        >
                            {t('labs.actions.cancel')}
                        </Button>
                        <Button
                            type="submit"
                            variant="primary"
                            isLoading={saving}
                            className="min-h-11"
                        >
                            {saving ? t('common.saving', 'Saving...') : editingLab ? t('labs.actions.save') : t('labs.actions.add')}
                        </Button>
                    </div>
                </form>
            </Modal>

            <LabDetailsModal
                lab={selectedLab}
                isOpen={isDetailsModalOpen}
                onClose={() => setIsDetailsModalOpen(false)}
                onUpdate={() => loadData({ silent: true })}
            />
            <GlobalLabOrdersModal
                isOpen={isGlobalModalOpen}
                onClose={() => setIsGlobalModalOpen(false)}
                initialStatus={globalModalStatus}
                title={globalModalTitle}
            />
            <ConfirmDialog
                isOpen={deleteLabId !== null}
                onClose={() => setDeleteLabId(null)}
                onConfirm={confirmDeleteLab}
                title={t('common.confirm', 'تأكيد الحذف')}
                message={t('labs.actions.confirm_delete')}
                confirmText={t('common.delete', 'حذف')}
                cancelText={t('labs.actions.cancel')}
                variant="danger"
            />
        </div>
    );
}

function StatCard({ label, value, icon: Icon, iconClass, valueClass = 'text-text-primary', onClick }) {
    const content = (
        <>
            <span className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-control ${iconClass}`}>
                <Icon size={19} aria-hidden="true" />
            </span>
            <span className="min-w-0">
                <span className="block break-words text-xs font-semibold text-text-secondary">{label}</span>
                <strong className={`mt-0.5 block break-words text-lg font-bold tabular-nums sm:text-xl ${valueClass}`}>{value}</strong>
            </span>
        </>
    );

    if (onClick) {
        return (
            <button
                type="button"
                onClick={onClick}
                className="flex min-h-24 min-w-0 items-center gap-2 rounded-card border border-border bg-surface p-3 text-start transition-colors hover:border-border-strong sm:gap-3 sm:p-4"
            >
                {content}
            </button>
        );
    }

    return (
        <div className="flex min-h-24 min-w-0 items-center gap-2 rounded-card border border-border bg-surface p-3 sm:gap-3 sm:p-4">
            {content}
        </div>
    );
}

function LabField({ label, required = false, hint, children }) {
    return (
        <div className="min-w-0">
            <label className="mb-1 block text-sm font-bold text-text-secondary">
                {label}{required && <span className="ms-1 text-red-500">*</span>}
            </label>
            {children}
            {hint && <p className="mt-1 break-words text-xs text-text-muted">{hint}</p>}
        </div>
    );
}
