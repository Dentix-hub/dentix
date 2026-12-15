import { useState, useEffect, useCallback } from 'react';
import logger from '@/utils/logger';
import { getMaterials, getProcedureWeights, setProcedureWeight, deleteProcedureWeight } from '@/api/inventory';
import * as api from '@/api';
import { Package, Search, Plus, Edit2, Trash2, FlaskConical, Info } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { Button, ConfirmDialog, Modal, toast } from '@/shared/ui';
import { useProcedures } from '@/shared/context/ProceduresContext';
import { useProcedureChartStyles } from '@/features/clinical-chart/hooks/useProcedureChartStyles';
import {
    NEW_PROCEDURE_DEFAULT_CHART_STYLE,
    suggestProcedureChartTemplate,
} from '@/features/clinical-chart/domain/procedureChartAppearance';
import ProcedureChartAppearanceControl from './ProcedureChartAppearanceControl';

const LAB_CATEGORIES = new Set([
    'prosthodontic',
    'prosthetics',
    'معامل وتركيبات',
    'معامل وتركيبات خارجية',
]);
const CANONICAL_LAB_CODES = new Set([
    'PROS_CROWN',
    'PROS_BRIDGE',
    'IMPLANT_CROWN',
    'PROS_DENTURE',
]);

const ProceduresMaterialsModal = ({ isOpen, onClose, procedure }) => {
    const { t } = useTranslation();
    const [materials, setMaterials] = useState([]);
    const [weights, setWeights] = useState([]);
    // Form state
    const [selectedMaterial, setSelectedMaterial] = useState('');
    const [amount, setAmount] = useState(1);
    const [deleteWeightId, setDeleteWeightId] = useState(null);
    const loadData = useCallback(async () => {
        try {
            const [matRes, weightRes] = await Promise.all([
                getMaterials(),
                getProcedureWeights({ procedure_id: procedure.id })
            ]);
            setMaterials(matRes.data);
            setWeights(weightRes.data);
        } catch (err) {
            logger.error("Failed to load inventory data", err);
        }
    }, [procedure]);
    useEffect(() => {
        if (isOpen && procedure) {
            void loadData();
        }
    }, [isOpen, procedure, loadData]);
    const handleAdd = async () => {
        if (!selectedMaterial || amount <= 0) return;
        try {
            await setProcedureWeight({
                procedure_name: procedure.name, // API uses name currently
                material_id: parseInt(selectedMaterial),
                weight: parseFloat(amount)
            });
            loadData();
            setSelectedMaterial('');
            setAmount(1);
        } catch (err) {
            toast.error(t('procedures_settings.add_material_fail'));
        }
    };
    const handleDelete = (weightId) => {
        setDeleteWeightId(weightId);
    };
    const confirmDeleteWeight = async () => {
        if (!deleteWeightId) return;
        try {
            await deleteProcedureWeight(deleteWeightId);
            loadData();
        } catch (err) {
            toast.error(t('procedures_settings.remove_material_fail'));
        }
    };
    if (!isOpen) return null;
    return (
        <>
            <Modal
                isOpen={isOpen}
                onClose={onClose}
                title={t('procedures_settings.materials_title', { name: procedure?.name || '' })}
                size="2xl"
            >
                <div className="space-y-4">
                    <p className="-mt-1 text-sm text-text-secondary">{t('procedures_settings.materials_subtitle')}</p>

                    <div className="flex flex-wrap items-end gap-2 rounded-card border border-border bg-surface-subtle/60 p-4">
                        <div className="min-w-44 flex-1">
                            <label htmlFor="proc-material-select" className="mb-1 block text-xs font-bold text-text-secondary">{t('procedures_settings.material_label')}</label>
                            <select
                                id="proc-material-select"
                                value={selectedMaterial}
                                onChange={e => setSelectedMaterial(e.target.value)}
                                className="w-full rounded-control border border-border bg-surface px-3 py-2 text-sm text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            >
                                <option value="">{t('procedures_settings.choose_material')}</option>
                                {materials.map(m => (
                                    <option key={m.id} value={m.id}>{m.name} ({m.base_unit})</option>
                                ))}
                            </select>
                        </div>
                        <div className="w-24">
                            <label htmlFor="proc-material-amount" className="mb-1 block text-xs font-bold text-text-secondary">{t('procedures_settings.quantity_label')}</label>
                            <input
                                id="proc-material-amount"
                                type="number"
                                step="0.1"
                                value={amount}
                                onChange={e => setAmount(e.target.value)}
                                className="w-full rounded-control border border-border bg-surface px-3 py-2 text-center text-sm tabular-nums text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            />
                        </div>
                        <Button
                            type="button"
                            variant="primary"
                            size="sm"
                            icon={Plus}
                            onClick={handleAdd}
                            disabled={!selectedMaterial}
                            aria-label={t('procedures_settings.add_btn', 'إضافة')}
                            className="h-10"
                        />
                    </div>

                    {/* List */}
                    <div className="space-y-2">
                        {weights.length === 0 ? (
                            <div className="py-8 text-center text-text-secondary">{t('procedures_settings.no_materials')}</div>
                        ) : weights.map(w => {
                            const mat = materials.find(m => m.id === w.material_id);
                            return (
                                <div key={w.id} className="flex items-center justify-between rounded-control border border-border bg-surface p-3">
                                    <div className="flex items-center gap-3">
                                        <div className="rounded-control bg-primary/10 p-2 text-primary">
                                            <Package size={18} aria-hidden="true" />
                                        </div>
                                        <div>
                                            <div className="font-bold text-text-primary">{mat?.name || t('procedures_settings.unknown_material')}</div>
                                            <div className="text-xs tabular-nums text-text-secondary">{t('procedures_settings.deducts', { weight: w.weight, unit: mat?.base_unit || '' })}</div>
                                        </div>
                                    </div>
                                    <button
                                        type="button"
                                        onClick={() => handleDelete(w.id)}
                                        className="rounded-control px-2.5 py-1 text-xs font-bold text-rose-600 transition-colors hover:bg-rose-50 dark:text-rose-400 dark:hover:bg-rose-950/30"
                                    >
                                        {t('procedures_settings.delete')}
                                    </button>
                                </div>
                            );
                        })}
                    </div>

                    <div className="flex items-start gap-2 rounded-control border border-primary/20 bg-primary/5 p-3 text-xs text-text-secondary">
                        <Info size={14} className="mt-0.5 shrink-0 text-primary" aria-hidden="true" />
                        <span>{t('procedures_settings.coverage_tip_prefix')} <b className="text-text-primary">{t('procedures_settings.coverage_tip_section')}</b>.</span>
                    </div>

                    <div className="border-t border-border pt-4">
                        <Button type="button" variant="secondary" onClick={onClose} className="w-full">
                            {t('procedures_settings.close')}
                        </Button>
                    </div>
                </div>
            </Modal>

            <ConfirmDialog
                isOpen={deleteWeightId !== null}
                onClose={() => setDeleteWeightId(null)}
                onConfirm={confirmDeleteWeight}
                title={t('procedures_settings.confirm_delete_title')}
                message={t('procedures_settings.remove_material_confirm')}
                confirmText={t('procedures_settings.delete')}
                cancelText={t('procedures_settings.cancel')}
                variant="danger"
            />
        </>
    );
};
const ProceduresSettings = ({ setMessage }) => {
    const { t } = useTranslation();
    const { procedures, loading: isProcLoading, refresh: refreshProcedures } = useProcedures();
    const { styles, savingByName, saveStyle, clearStyle } = useProcedureChartStyles();
    const [isProcModalOpen, setIsProcModalOpen] = useState(false);
    const [editingProc, setEditingProc] = useState(null);
    const [newProc, setNewProc] = useState({ name: '', price: '', requires_lab: false });
    const [procFormError, setProcFormError] = useState('');
    const [isSavingProc, setIsSavingProc] = useState(false);
    const [newProcStyle, setNewProcStyle] = useState({
        template: NEW_PROCEDURE_DEFAULT_CHART_STYLE.template,
        color_key: NEW_PROCEDURE_DEFAULT_CHART_STYLE.color_key,
    });
    const [draftStylesById, setDraftStylesById] = useState({});
    const [procSearch, setProcSearch] = useState('');
    // Material Modal State
    const [materialModal, setMaterialModal] = useState({ open: false, procedure: null });
    const [deleteProcedureId, setDeleteProcedureId] = useState(null);

    const notify = (msg) => {
        if (typeof setMessage === 'function') {
            setMessage(msg);
            if (msg) {
                setTimeout(() => setMessage(null), 3000);
            }
        }
    };

    const resolveInitialRowStyle = (proc) => {
        const fromProc = proc?.chart_style;
        if (fromProc?.template) {
            return {
                template: fromProc.template,
                color_key: fromProc.color_key || null,
                hasSavedOverride: true,
            };
        }
        const matchedSaved = styles.find((s) => s.procedure_name === proc?.name);
        if (matchedSaved?.template) {
            return {
                template: matchedSaved.template,
                color_key: matchedSaved.color_key || null,
                hasSavedOverride: true,
                styleId: matchedSaved.id,
            };
        }
        return {
            template: proc?.canonical_code || '',
            color_key: null,
            hasSavedOverride: false,
        };
    };

    const getRowDraftStyle = (proc) => {
        const draft = draftStylesById[proc.id];
        if (draft) {
            return draft;
        }
        const initial = resolveInitialRowStyle(proc);
        return {
            template: initial.template,
            color_key: initial.color_key,
        };
    };

    const updateRowDraftStyle = (proc, patch) => {
        const current = getRowDraftStyle(proc);
        const nextTemplate = patch.template !== undefined ? patch.template : current.template;
        const nextColorKey = nextTemplate === 'NONE'
            ? null
            : (patch.color_key !== undefined ? patch.color_key : current.color_key);
        setDraftStylesById((prev) => ({
            ...prev,
            [proc.id]: {
                template: nextTemplate,
                color_key: nextColorKey,
            },
        }));
    };

    const handleSaveRowStyle = async (proc) => {
        const draft = getRowDraftStyle(proc);
        if (!draft.template) {
            await handleClearRowStyle(proc);
            return;
        }
        try {
            await saveStyle({
                procedure_name: proc.name,
                template: draft.template,
                color_key: draft.template === 'NONE' ? null : (draft.color_key || null),
            });
            setDraftStylesById((prev) => {
                const next = { ...prev };
                delete next[proc.id];
                return next;
            });
            notify({ type: 'success', text: t('procedures_settings.style_saved') });
        } catch (err) {
            notify({ type: 'error', text: t('procedures_settings.style_save_fail') });
        }
    };

    const handleClearRowStyle = async (proc) => {
        try {
            const matchedSaved = styles.find((s) => s.procedure_name === proc.name);
            await clearStyle({ id: matchedSaved?.id, procedure_name: proc.name });
            setDraftStylesById((prev) => {
                const next = { ...prev };
                delete next[proc.id];
                return next;
            });
            notify({ type: 'success', text: t('procedures_settings.style_restored') });
        } catch (err) {
            notify({ type: 'error', text: t('procedures_settings.style_restore_fail') });
        }
    };

    const isCanonicalLabProc = Boolean(
        editingProc?.canonical_code && CANONICAL_LAB_CODES.has(editingProc.canonical_code)
    );

    const handleSaveProcedure = async (e) => {
        e.preventDefault();
        setProcFormError('');
        const cleanName = String(newProc.name || '').trim();
        if (!cleanName) {
            setProcFormError(t('procedures_settings.name_required', 'اسم الخدمة مطلوب'));
            return;
        }
        const parsedPrice = Number.parseFloat(newProc.price);
        if (Number.isNaN(parsedPrice) || parsedPrice < 0) {
            setProcFormError(t('procedures_settings.price_invalid', 'السعر يجب أن يكون رقماً صفراً أو أكبر'));
            return;
        }
        setIsSavingProc(true);
        try {
            const payload = {
                name: cleanName,
                price: parsedPrice,
            };
            if (newProc.requires_lab) {
                payload.category = 'prosthodontic';
            } else if (editingProc) {
                payload.category = (editingProc.category && !LAB_CATEGORIES.has(editingProc.category))
                    ? editingProc.category
                    : null;
            }
            if (editingProc) {
                await api.updateProcedure(editingProc.id, payload);
            } else {
                await api.createProcedure(payload);
            }
            if (newProcStyle.template) {
                await saveStyle({
                    procedure_name: cleanName,
                    template: newProcStyle.template,
                    color_key: newProcStyle.template === 'NONE' ? null : (newProcStyle.color_key || null),
                });
            }
            setIsProcModalOpen(false);
            setNewProc({ name: '', price: '', requires_lab: false });
            setNewProcStyle({
                template: NEW_PROCEDURE_DEFAULT_CHART_STYLE.template,
                color_key: NEW_PROCEDURE_DEFAULT_CHART_STYLE.color_key,
            });
            setEditingProc(null);
            setProcFormError('');
            await refreshProcedures();
            notify({ type: 'success', text: editingProc ? t('procedures_settings.proc_updated') : t('procedures_settings.proc_added') });
        } catch (err) {
            setProcFormError(t('procedures_settings.proc_save_fail', 'تعذر حفظ الخدمة. حاول مرة أخرى.'));
            notify({ type: 'error', text: t('procedures_settings.proc_save_fail') });
        } finally {
            setIsSavingProc(false);
        }
    };
    const handleDeleteProcedure = (id) => {
        setDeleteProcedureId(id);
    };
    const confirmDeleteProcedure = async () => {
        if (!deleteProcedureId) return;
        try {
            await api.deleteProcedure(deleteProcedureId);
            await refreshProcedures();
            notify({ type: 'success', text: t('procedures_settings.proc_deleted') });
        } catch (err) {
            notify({ type: 'error', text: t('procedures_settings.proc_delete_fail') });
        }
    };
    const openEditProc = (proc) => {
        if (proc && 'tenant_id' in proc && proc.tenant_id === null) return;
        setEditingProc(proc);
        setNewProc({
            name: proc.name,
            price: proc.price,
            requires_lab: Boolean(proc.requires_lab || LAB_CATEGORIES.has(proc.category)),
        });
        const initialStyle = resolveInitialRowStyle(proc);
        setNewProcStyle({
            template: initialStyle.template || NEW_PROCEDURE_DEFAULT_CHART_STYLE.template,
            color_key: initialStyle.color_key || null,
        });
        setIsProcModalOpen(true);
    };
    const filteredProcedures = procedures.filter(p => p.name.toLowerCase().includes(procSearch.toLowerCase()));
    return (
        <div className="space-y-6">
            <div className="flex justify-between gap-4">
                <div className="relative flex-1">
                    <Search className="pointer-events-none absolute end-4 top-3.5 text-text-muted" size={20} aria-hidden="true" />
                    <input
                        type="text"
                        placeholder={t('procedures_settings.search_placeholder')}
                        className="w-full rounded-control border border-border bg-surface p-3 pe-12 font-bold text-text-primary placeholder:text-text-muted outline-none transition-colors focus:border-primary focus:ring-2 focus:ring-primary/20"
                        value={procSearch}
                        onChange={(e) => setProcSearch(e.target.value)}
                    />
                </div>
                <Button
                    type="button"
                    variant="primary"
                    icon={Plus}
                    onClick={() => {
                        setEditingProc(null);
                        setNewProc({ name: '', price: '', requires_lab: false });
                        setNewProcStyle({
                            template: NEW_PROCEDURE_DEFAULT_CHART_STYLE.template,
                            color_key: NEW_PROCEDURE_DEFAULT_CHART_STYLE.color_key,
                        });
                        setIsProcModalOpen(true);
                    }}
                    className="px-6 py-3"
                >
                    {t('procedures_settings.add_btn', 'إضافة')}
                </Button>
            </div>
            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
                {isProcLoading ? (
                    <div className="col-span-2 py-10 text-center text-text-secondary">{t('procedures_settings.loading')}</div>
                ) : filteredProcedures.map(proc => {
                    const isGlobalTemplate = 'tenant_id' in proc && proc.tenant_id === null;
                    const initialStyle = resolveInitialRowStyle(proc);
                    const draftStyle = getRowDraftStyle(proc);
                    const isDirty = draftStyle.template !== initialStyle.template || (draftStyle.color_key || null) !== (initialStyle.color_key || null);
                    const suggestion = !initialStyle.hasSavedOverride
                        ? suggestProcedureChartTemplate(proc)
                        : null;
                    return (
                        <div
                            key={proc.id}
                            data-testid={`procedure-settings-row-${proc.id}`}
                            data-is-global={isGlobalTemplate ? 'true' : 'false'}
                            className="group flex flex-col justify-between rounded-card border border-border bg-surface-subtle/40 p-4 transition-colors hover:border-border-strong hover:bg-surface"
                        >
                            <div className="flex items-center justify-between gap-2">
                                <div>
                                    <div className="flex flex-wrap items-center gap-2">
                                        <h4 className="font-bold text-text-primary">{proc.name}</h4>
                                        {proc.requires_lab && (
                                            <span
                                                data-testid={`procedure-lab-badge-${proc.id}`}
                                                className="inline-flex items-center gap-1 rounded-md bg-teal-50 px-2 py-0.5 text-xs font-bold text-teal-700 dark:bg-teal-950/50 dark:text-teal-300"
                                            >
                                                <FlaskConical size={12} aria-hidden="true" />
                                                {t('procedures_settings.lab_badge', 'معمل')}
                                            </span>
                                        )}
                                        {isGlobalTemplate && (
                                            <span
                                                data-testid={`global-procedure-badge-${proc.id}`}
                                                className="rounded-md bg-surface-subtle px-2 py-0.5 text-xs font-semibold text-text-secondary"
                                            >
                                                {t('procedures_settings.global_badge')}
                                            </span>
                                        )}
                                    </div>
                                    <p className="mt-1 font-bold tabular-nums text-primary">{proc.price} {t('procedures_settings.currency')}</p>
                                </div>
                                <div className="flex gap-1.5 opacity-100 transition-opacity md:opacity-0 md:group-hover:opacity-100 focus-within:opacity-100">
                                    <button
                                        type="button"
                                        onClick={() => setMaterialModal({ open: true, procedure: proc })}
                                        className="rounded-control p-2 text-text-secondary transition-colors hover:bg-surface-hover hover:text-emerald-600 dark:hover:text-emerald-400"
                                        title={t('procedures_settings.consumed_materials')}
                                        aria-label={t('procedures_settings.consumed_materials')}
                                    >
                                        <Package size={18} aria-hidden="true" />
                                    </button>
                                    <button
                                        type="button"
                                        data-testid={`edit-procedure-${proc.id}`}
                                        disabled={isGlobalTemplate}
                                        onClick={() => openEditProc(proc)}
                                        title={isGlobalTemplate ? t('procedures_settings.global_edit_title') : t('procedures_settings.edit')}
                                        aria-label={isGlobalTemplate ? t('procedures_settings.global_edit_title') : t('procedures_settings.edit')}
                                        className="rounded-control p-2 text-text-secondary transition-colors hover:bg-surface-hover hover:text-primary disabled:cursor-not-allowed disabled:opacity-40"
                                    >
                                        <Edit2 size={18} aria-hidden="true" />
                                    </button>
                                    <button
                                        type="button"
                                        data-testid={`delete-procedure-${proc.id}`}
                                        disabled={isGlobalTemplate}
                                        onClick={() => handleDeleteProcedure(proc.id)}
                                        title={isGlobalTemplate ? t('procedures_settings.global_delete_title') : t('procedures_settings.delete')}
                                        aria-label={isGlobalTemplate ? t('procedures_settings.global_delete_title') : t('procedures_settings.delete')}
                                        className="rounded-control p-2 text-text-secondary transition-colors hover:bg-rose-50 hover:text-rose-600 disabled:cursor-not-allowed disabled:opacity-40 dark:hover:bg-rose-950/30 dark:hover:text-rose-400"
                                    >
                                        <Trash2 size={18} aria-hidden="true" />
                                    </button>
                                </div>
                            </div>

                            <ProcedureChartAppearanceControl
                                controlId={proc.id}
                                template={draftStyle.template}
                                colorKey={draftStyle.color_key}
                                onChangeTemplate={(nextTemplate) => updateRowDraftStyle(proc, { template: nextTemplate })}
                                onChangeColorKey={(nextColorKey) => updateRowDraftStyle(proc, { color_key: nextColorKey })}
                                suggestion={suggestion}
                                onApplySuggestion={(suggestedTemplate) => updateRowDraftStyle(proc, { template: suggestedTemplate })}
                                onSave={() => handleSaveRowStyle(proc)}
                                onClear={() => handleClearRowStyle(proc)}
                                hasSavedOverride={initialStyle.hasSavedOverride}
                                isDirty={isDirty}
                                isSaving={Boolean(savingByName[proc.name])}
                            />
                        </div>
                    );
                })}
            </div>
            {/* Proc Modal */}
            <Modal
                isOpen={isProcModalOpen}
                onClose={() => setIsProcModalOpen(false)}
                title={editingProc ? t('procedures_settings.edit_modal_title') : t('procedures_settings.add_modal_title')}
                size="md"
            >
                <form onSubmit={handleSaveProcedure} noValidate className="space-y-4">
                    {procFormError && (
                        <p role="alert" className="rounded-control border border-rose-500/20 bg-rose-500/10 p-3 text-sm font-semibold text-rose-600 dark:text-rose-400">
                            {procFormError}
                        </p>
                    )}
                    <div>
                        <label htmlFor="procedure-modal-name" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('procedures_settings.service_name')}</label>
                        <input
                            id="procedure-modal-name"
                            data-testid="procedure-modal-name-input"
                            value={newProc.name}
                            onChange={e => setNewProc({ ...newProc, name: e.target.value })}
                            className="w-full rounded-control border border-border bg-surface px-4 py-3 font-bold text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            required
                        />
                    </div>
                    <div>
                        <label htmlFor="procedure-modal-price" className="mb-1.5 block text-sm font-bold text-text-secondary">{t('procedures_settings.service_price')}</label>
                        <input
                            id="procedure-modal-price"
                            data-testid="procedure-modal-price-input"
                            value={newProc.price}
                            onChange={e => {
                                setNewProc({ ...newProc, price: e.target.value });
                                if (procFormError) setProcFormError('');
                            }}
                            type="number"
                            min="0"
                            step="0.01"
                            aria-invalid={Boolean(procFormError)}
                            className="w-full rounded-control border border-border bg-surface px-4 py-3 font-bold tabular-nums text-text-primary outline-none focus:border-primary focus:ring-2 focus:ring-primary/20"
                            required
                        />
                    </div>
                    <label className="flex cursor-pointer items-start gap-3 rounded-card border border-primary/25 bg-primary/5 p-3.5">
                        <input
                            type="checkbox"
                            data-testid="procedure-modal-requires-lab-checkbox"
                            checked={Boolean(newProc.requires_lab || isCanonicalLabProc)}
                            disabled={isCanonicalLabProc}
                            onChange={(e) => setNewProc({ ...newProc, requires_lab: e.target.checked })}
                            className="mt-0.5 h-4 w-4 rounded border-border text-primary focus:ring-primary/20 disabled:opacity-60"
                        />
                        <div className="space-y-0.5">
                            <div className="flex items-center gap-1.5 text-sm font-bold text-text-primary">
                                <FlaskConical size={15} className="shrink-0 text-primary" aria-hidden="true" />
                                <span>{t('procedures_settings.requires_lab_label', 'خدمة مرتبطة بالمعمل')}</span>
                            </div>
                            <p className="text-xs text-text-secondary">
                                {isCanonicalLabProc
                                    ? t('procedures_settings.requires_lab_canonical_note', 'هذا الإجراء القياسي يدعم طلبات وحسابات المعمل تلقائياً.')
                                    : t('procedures_settings.requires_lab_hint', 'عند تفعيلها يفتح قسم طلب وحساب المعمل تلقائياً عند تسجيل هذا الإجراء للمريض')}
                            </p>
                        </div>
                    </label>
                    <ProcedureChartAppearanceControl
                        controlId="modal-new"
                        template={newProcStyle.template}
                        colorKey={newProcStyle.color_key}
                        onChangeTemplate={(nextTemplate) => setNewProcStyle((prev) => ({
                            template: nextTemplate,
                            color_key: nextTemplate === 'NONE' ? null : prev.color_key,
                        }))}
                        onChangeColorKey={(nextColorKey) => setNewProcStyle((prev) => ({
                            ...prev,
                            color_key: nextColorKey,
                        }))}
                        suggestion={suggestProcedureChartTemplate(newProc.name)}
                        onApplySuggestion={(suggestedTemplate) => setNewProcStyle((prev) => ({
                            ...prev,
                            template: suggestedTemplate,
                        }))}
                        showCreateDefaultHint={!editingProc}
                    />
                    <div className="flex gap-3 pt-2">
                        <Button type="button" variant="secondary" onClick={() => setIsProcModalOpen(false)} className="flex-1 py-2.5">
                            {t('procedures_settings.cancel')}
                        </Button>
                        <Button data-testid="procedure-modal-submit-button" type="submit" variant="primary" className="flex-1 py-2.5" isLoading={isSavingProc} disabled={isSavingProc}>
                            {t('procedures_settings.save')}
                        </Button>
                    </div>
                </form>
            </Modal>
            {/* Materials Modal */}
            <ProceduresMaterialsModal
                isOpen={materialModal.open}
                onClose={() => setMaterialModal({ ...materialModal, open: false })}
                procedure={materialModal.procedure}
            />
            <ConfirmDialog
                isOpen={deleteProcedureId !== null}
                onClose={() => setDeleteProcedureId(null)}
                onConfirm={confirmDeleteProcedure}
                title={t('procedures_settings.confirm_delete_title')}
                message={t('procedures_settings.proc_delete_confirm')}
                confirmText={t('procedures_settings.delete')}
                cancelText={t('procedures_settings.cancel')}
                variant="danger"
            />
        </div>
    );
};
export default ProceduresSettings;

