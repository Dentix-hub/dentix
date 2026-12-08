import { useState, useEffect, useCallback } from 'react';
import logger from '@/utils/logger';
import { getMaterials, getProcedureWeights, setProcedureWeight, deleteProcedureWeight } from '@/api/inventory';
import * as api from '@/api';
import { Package, X, Search, Plus, Edit2, Trash2, FlaskConical } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { ConfirmDialog, toast } from '@/shared/ui';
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
        <div className="fixed inset-0 bg-black/60 z-50 flex items-center justify-center p-4 backdrop-blur-sm animate-in fade-in">
            <div className="bg-white dark:bg-slate-800 w-full max-w-2xl rounded-3xl p-6 shadow-2xl scale-100 animate-in zoom-in-95 duration-200 flex flex-col">
                <div className="flex justify-between items-center mb-6">
                    <div>
                        <h3 className="text-xl font-bold text-slate-800 dark:text-white">{t('procedures_settings.materials_title', { name: procedure?.name || '' })}</h3>
                        <p className="text-sm text-slate-500">{t('procedures_settings.materials_subtitle')}</p>
                    </div>
                    <button onClick={onClose}><X /></button>
                </div>
                <div className="space-y-4 animate-in fade-in slide-in-from-start-4">
                    <div className="flex gap-2 items-end bg-slate-50 dark:bg-slate-900/50 p-4 rounded-xl border border-slate-100 dark:border-slate-700">
                        <div className="flex-1">
                            <label className="text-xs font-bold mb-1 block text-slate-600 dark:text-slate-400">{t('procedures_settings.material_label')}</label>
                            <select
                                value={selectedMaterial}
                                onChange={e => setSelectedMaterial(e.target.value)}
                                className="w-full p-2 rounded-lg border bg-white dark:bg-slate-800 dark:border-slate-600"
                            >
                                <option value="">{t('procedures_settings.choose_material')}</option>
                                {materials.map(m => (
                                    <option key={m.id} value={m.id}>{m.name} ({m.base_unit})</option>
                                ))}
                            </select>
                        </div>
                        <div className="w-24">
                            <label className="text-xs font-bold mb-1 block text-slate-600 dark:text-slate-400">{t('procedures_settings.quantity_label')}</label>
                            <input
                                type="number" step="0.1"
                                value={amount}
                                onChange={e => setAmount(e.target.value)}
                                className="w-full p-2 rounded-lg border text-center bg-white dark:bg-slate-800 dark:border-slate-600"
                            />
                        </div>
                        <button
                            onClick={handleAdd}
                            disabled={!selectedMaterial}
                            className="bg-indigo-600 text-white p-2.5 rounded-lg hover:bg-indigo-700 disabled:opacity-50"
                        >
                            <Plus size={20} />
                        </button>
                    </div>
                    {/* List */}
                    <div className="space-y-2">
                        {weights.length === 0 ? (
                            <div className="text-center py-8 text-slate-500">{t('procedures_settings.no_materials')}</div>
                        ) : weights.map(w => {
                            const mat = materials.find(m => m.id === w.material_id);
                            return (
                                <div key={w.id} className="flex justify-between items-center p-3 bg-white dark:bg-slate-800 border dark:border-slate-700 rounded-xl shadow-sm">
                                    <div className="flex items-center gap-3">
                                        <div className="p-2 bg-indigo-50 dark:bg-indigo-900/30 text-indigo-600 rounded-lg"><Package size={18} /></div>
                                        <div>
                                            <div className="font-bold dark:text-slate-200">{mat?.name || t('procedures_settings.unknown_material')}</div>
                                            <div className="text-xs text-slate-500">{t('procedures_settings.deducts', { weight: w.weight, unit: mat?.base_unit || '' })}</div>
                                        </div>
                                    </div>
                                    <button onClick={() => handleDelete(w.id)} className="text-xs text-red-500 hover:align-baseline hover:text-red-700">{t('procedures_settings.delete')}</button>
                                </div>
                            );
                        })}
                    </div>
                    <div className="bg-blue-50 dark:bg-blue-900/20 p-3 rounded-lg text-xs text-blue-700 dark:text-blue-300 mt-4">
                        💡 {t('procedures_settings.coverage_tip_prefix')} <b>{t('procedures_settings.coverage_tip_section')}</b>.
                    </div>
                </div>
                <div className="pt-4 border-t dark:border-slate-700 mt-6">
                    <button onClick={onClose} className="w-full py-3 bg-slate-100 dark:bg-slate-700 text-slate-700 dark:text-slate-300 font-bold rounded-xl hover:bg-slate-200 dark:hover:bg-slate-600">{t('procedures_settings.close')}</button>
                </div>
            </div>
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
        </div>
    );
};
const ProceduresSettings = ({ setMessage }) => {
    const { t } = useTranslation();
    const { procedures, loading: isProcLoading, refresh: refreshProcedures } = useProcedures();
    const { styles, savingByName, saveStyle, clearStyle } = useProcedureChartStyles();
    const [isProcModalOpen, setIsProcModalOpen] = useState(false);
    const [editingProc, setEditingProc] = useState(null);
    const [newProc, setNewProc] = useState({ name: '', price: '', requires_lab: false });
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
        try {
            const cleanName = String(newProc.name || '').trim();
            const payload = {
                name: cleanName,
                price: parseFloat(newProc.price) || 0,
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
            await refreshProcedures();
            notify({ type: 'success', text: editingProc ? t('procedures_settings.proc_updated') : t('procedures_settings.proc_added') });
        } catch (err) {
            notify({ type: 'error', text: t('procedures_settings.proc_save_fail') });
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
                    <Search className="absolute end-4 top-3.5 text-slate-500" size={20} />
                    <input
                        type="text"
                        placeholder={t('procedures_settings.search_placeholder')}
                        className="w-full p-3 pe-12 bg-slate-50 dark:bg-slate-900/50 rounded-xl border border-slate-200 outline-none focus:border-indigo-500 font-bold"
                        value={procSearch}
                        onChange={(e) => setProcSearch(e.target.value)}
                    />
                </div>
                <button
                    onClick={() => {
                        setEditingProc(null);
                        setNewProc({ name: '', price: '', requires_lab: false });
                        setNewProcStyle({
                            template: NEW_PROCEDURE_DEFAULT_CHART_STYLE.template,
                            color_key: NEW_PROCEDURE_DEFAULT_CHART_STYLE.color_key,
                        });
                        setIsProcModalOpen(true);
                    }}
                    className="px-6 py-3 bg-indigo-600 text-white rounded-xl font-bold hover:bg-indigo-700 transition flex items-center gap-2"
                >
                    <Plus size={20} />
                    {t('procedures_settings.add_btn', 'إضافة')}
                </button>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                {isProcLoading ? (
                    <div className="col-span-2 text-center py-10 text-slate-500">{t('procedures_settings.loading')}</div>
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
                            className="group p-4 bg-slate-50 dark:bg-slate-900/30 rounded-xl border border-slate-100 dark:border-white/5 flex flex-col justify-between hover:bg-white dark:hover:bg-slate-800 transition-colors shadow-sm hover:shadow-md"
                        >
                            <div className="flex justify-between items-center">
                                <div>
                                    <div className="flex flex-wrap items-center gap-2">
                                        <h4 className="font-bold text-slate-800 dark:text-white">{proc.name}</h4>
                                        {proc.requires_lab && (
                                            <span
                                                data-testid={`procedure-lab-badge-${proc.id}`}
                                                className="inline-flex items-center gap-1 rounded-md bg-teal-50 px-2 py-0.5 text-xs font-bold text-teal-700 dark:bg-teal-900/30 dark:text-teal-300"
                                            >
                                                <FlaskConical size={12} aria-hidden="true" />
                                                {t('procedures_settings.lab_badge', 'معمل')}
                                            </span>
                                        )}
                                        {isGlobalTemplate && (
                                            <span
                                                data-testid={`global-procedure-badge-${proc.id}`}
                                                className="rounded-md bg-slate-200/80 px-2 py-0.5 text-xs font-semibold text-slate-700 dark:bg-slate-700 dark:text-slate-200"
                                            >
                                                {t('procedures_settings.global_badge')}
                                            </span>
                                        )}
                                    </div>
                                    <p className="text-indigo-600 font-bold mt-1">{proc.price} {t('procedures_settings.currency')}</p>
                                </div>
                                <div className="flex gap-2 opacity-100 md:opacity-0 md:group-hover:opacity-100 transition-opacity">
                                    <button
                                        onClick={() => setMaterialModal({ open: true, procedure: proc })}
                                        className="p-2 text-slate-500 hover:text-emerald-600 hover:bg-emerald-50 rounded-lg"
                                        title={t('procedures_settings.consumed_materials')}
                                    >
                                        <Package size={18} />
                                    </button>
                                    <button
                                        data-testid={`edit-procedure-${proc.id}`}
                                        disabled={isGlobalTemplate}
                                        onClick={() => openEditProc(proc)}
                                        title={isGlobalTemplate ? t('procedures_settings.global_edit_title') : t('procedures_settings.edit')}
                                        className="p-2 text-slate-500 hover:text-indigo-600 hover:bg-indigo-50 rounded-lg disabled:cursor-not-allowed disabled:opacity-40"
                                    >
                                        <Edit2 size={18} />
                                    </button>
                                    <button
                                        data-testid={`delete-procedure-${proc.id}`}
                                        disabled={isGlobalTemplate}
                                        onClick={() => handleDeleteProcedure(proc.id)}
                                        title={isGlobalTemplate ? t('procedures_settings.global_delete_title') : t('procedures_settings.delete')}
                                        className="p-2 text-slate-500 hover:text-red-600 hover:bg-red-50 rounded-lg disabled:cursor-not-allowed disabled:opacity-40"
                                    >
                                        <Trash2 size={18} />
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
            {isProcModalOpen && (
                <div className="fixed inset-0 bg-black/60 z-50 flex items-center justify-center p-4 backdrop-blur-sm animate-in fade-in">
                    <div className="bg-white dark:bg-slate-800 w-full max-w-md rounded-3xl p-8 shadow-2xl scale-100 animate-in zoom-in-95 duration-200">
                        <h3 className="text-2xl font-bold mb-6 text-slate-800 dark:text-white">{editingProc ? t('procedures_settings.edit_modal_title') : t('procedures_settings.add_modal_title')}</h3>
                        <form onSubmit={handleSaveProcedure} className="space-y-5">
                            <div>
                                <label className="text-sm font-bold text-slate-600 dark:text-slate-400 mb-2 block">{t('procedures_settings.service_name')}</label>
                                <input
                                    data-testid="procedure-modal-name-input"
                                    value={newProc.name}
                                    onChange={e => setNewProc({ ...newProc, name: e.target.value })}
                                    className="w-full p-4 bg-slate-50 dark:bg-slate-900 rounded-xl outline-none border focus:border-indigo-500 font-bold"
                                    required
                                />
                            </div>
                            <div>
                                <label className="text-sm font-bold text-slate-600 dark:text-slate-400 mb-2 block">{t('procedures_settings.service_price')}</label>
                                <input
                                    data-testid="procedure-modal-price-input"
                                    value={newProc.price}
                                    onChange={e => setNewProc({ ...newProc, price: e.target.value })}
                                    type="number"
                                    className="w-full p-4 bg-slate-50 dark:bg-slate-900 rounded-xl outline-none border focus:border-indigo-500 font-bold"
                                    required
                                />
                            </div>
                            <label className="flex items-start gap-3 rounded-xl border border-teal-200 bg-teal-50/70 p-3.5 cursor-pointer dark:border-teal-800 dark:bg-teal-950/30">
                                <input
                                    type="checkbox"
                                    data-testid="procedure-modal-requires-lab-checkbox"
                                    checked={Boolean(newProc.requires_lab || isCanonicalLabProc)}
                                    disabled={isCanonicalLabProc}
                                    onChange={(e) => setNewProc({ ...newProc, requires_lab: e.target.checked })}
                                    className="mt-0.5 h-4 w-4 rounded border-teal-400 text-teal-600 focus:ring-teal-500 disabled:opacity-60"
                                />
                                <div className="space-y-0.5">
                                    <div className="flex items-center gap-1.5 text-sm font-bold text-teal-900 dark:text-teal-200">
                                        <FlaskConical size={15} className="shrink-0 text-teal-600 dark:text-teal-400" aria-hidden="true" />
                                        <span>{t('procedures_settings.requires_lab_label', 'خدمة مرتبطة بالمعمل')}</span>
                                    </div>
                                    <p className="text-xs text-teal-700 dark:text-teal-300">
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
                            <div className="flex gap-3 mt-8">
                                <button type="button" onClick={() => setIsProcModalOpen(false)} className="flex-1 py-3 hover:bg-slate-100 dark:hover:bg-slate-700 rounded-xl font-bold text-slate-600 transition">{t('procedures_settings.cancel')}</button>
                                <button data-testid="procedure-modal-submit-button" type="submit" className="flex-1 py-3 bg-indigo-600 text-white rounded-xl hover:bg-indigo-700 font-bold shadow-lg shadow-indigo-500/20 transition">{t('procedures_settings.save')}</button>
                            </div>
                        </form>
                    </div>
                </div>
            )}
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

