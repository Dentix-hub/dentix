import { useState, useEffect } from 'react';
import { Save, Plus, Scale, Brain } from 'lucide-react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { getProcedureWeights, setProcedureWeight, deleteProcedureWeight } from '@/api/inventory';
import { useProcedures } from '@/shared/context/ProceduresContext';
import LoadingSpinner from '@/shared/ui/LoadingSpinner';
import { Button, ConfirmDialog, Modal } from '@/shared/ui';
import { useTranslation } from 'react-i18next';

const SmartLearningModal = ({ isOpen, onClose, material }) => {
    const { t } = useTranslation();
    const queryClient = useQueryClient();
    const { procedures: allProcedures } = useProcedures();
    const [weights, setWeights] = useState([]);
    const [newProcName, setNewProcName] = useState('');
    const [newProcWeight, setNewProcWeight] = useState(1.0);
    const [isAdding, setIsAdding] = useState(false);
    const [editingId, setEditingId] = useState(null);
    const [pendingDeleteWeight, setPendingDeleteWeight] = useState(null);

    const { data: existingWeights, isLoading: isLoadingWeights } = useQuery({
        queryKey: ['procedure-weights', material?.id],
        queryFn: async () => {
            const res = await getProcedureWeights(material?.id);
            return Array.isArray(res.data) ? res.data : [];
        },
        enabled: !!material?.id,
        retry: 1,
    });

    useEffect(() => {
        setWeights(Array.isArray(existingWeights) ? existingWeights : []);
    }, [existingWeights]);

    const mutation = useMutation({
        mutationFn: setProcedureWeight,
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['procedure-weights', material?.id] });
            setIsAdding(false);
            setEditingId(null);
            setNewProcName('');
            setNewProcWeight(1.0);
        },
    });

    const deleteMutation = useMutation({
        mutationFn: (weightId) => deleteProcedureWeight(weightId),
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['procedure-weights', material?.id] });
            setPendingDeleteWeight(null);
        },
    });

    const handleAdd = async (procName, weight) => {
        await mutation.mutateAsync({
            procedure_name: procName,
            material_id: material.id,
            weight: parseFloat(weight),
        });
    };

    const handleUpdate = async (item, newWeight) => {
        if (!newWeight || Number.isNaN(Number(newWeight))) return;
        await mutation.mutateAsync({
            procedure_name: item.procedure?.name || item.procedure_name,
            material_id: material.id,
            weight: parseFloat(newWeight),
        });
    };

    return (
        <>
            <Modal
                isOpen={isOpen && Boolean(material)}
                onClose={onClose}
                title={t('inventory.smart_learning.title')}
                size="2xl"
            >
                {material ? (
                    <div className="space-y-5">
                        <div className="flex items-center gap-3 rounded-card border border-border bg-surface-subtle p-3">
                            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-control border border-primary-200/70 bg-primary-50 text-primary-700 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-300">
                                <Brain size={20} aria-hidden="true" />
                            </div>
                            <p className="text-sm font-medium text-text-secondary">
                                {t('inventory.smart_learning.subtitle', { name: material.name })}
                            </p>
                        </div>

                        <div className="flex items-start gap-3 rounded-card border border-blue-200/70 bg-blue-50 p-4 text-sm text-blue-900 dark:border-blue-800/60 dark:bg-blue-950/30 dark:text-blue-200">
                            <Scale size={20} className="mt-0.5 shrink-0" aria-hidden="true" />
                            <div>
                                <p className="mb-1 font-bold">{t('inventory.smart_learning.help_title')}</p>
                                <p>{t('inventory.smart_learning.help_desc')}</p>
                                <p className="mt-1 opacity-85">{t('inventory.smart_learning.help_note')}</p>
                            </div>
                        </div>

                        {isLoadingWeights ? (
                            <div className="flex justify-center py-8">
                                <LoadingSpinner />
                            </div>
                        ) : (
                            <div className="overflow-x-auto rounded-card border border-border">
                                <table className="w-full text-start">
                                    <thead className="border-b border-border bg-surface-subtle">
                                        <tr>
                                            <th scope="col" className="px-4 py-3 text-start text-xs font-bold text-text-secondary">{t('inventory.smart_learning.table.procedure')}</th>
                                            <th scope="col" className="px-4 py-3 text-start text-xs font-bold text-text-secondary">{t('inventory.smart_learning.table.weight')}</th>
                                            <th scope="col" className="px-4 py-3 text-start text-xs font-bold text-text-secondary">{t('inventory.smart_learning.table.average')}</th>
                                            <th scope="col" className="px-4 py-3 text-start text-xs font-bold text-text-secondary">{t('inventory.smart_learning.table.edit')}</th>
                                        </tr>
                                    </thead>
                                    <tbody className="divide-y divide-border bg-surface">
                                        {weights.length === 0 && !isAdding && (
                                            <tr>
                                                <td colSpan="4" className="px-4 py-8 text-center text-text-secondary">
                                                    {t('inventory.smart_learning.empty')}
                                                </td>
                                            </tr>
                                        )}
                                        {weights.map((w) => {
                                            const isEditing = editingId === w.id;
                                            return (
                                                <tr key={w.id} className="transition-colors hover:bg-surface-hover">
                                                    <td className="px-4 py-3 font-medium text-text-primary">
                                                        {w.procedure?.name || w.procedure_name || `ID: ${w.procedure_id}`}
                                                    </td>
                                                    <td className="px-4 py-3">
                                                        {isEditing ? (
                                                            <input
                                                                type="number"
                                                                step="0.01"
                                                                min="0.01"
                                                                className="w-20 rounded-control border border-primary-700 bg-input p-1 text-center text-text-primary outline-none tabular-nums"
                                                                defaultValue={w.weight}
                                                                onKeyDown={(e) => {
                                                                    if (e.key === 'Enter') handleUpdate(w, e.currentTarget.value);
                                                                }}
                                                                onBlur={(e) => handleUpdate(w, e.currentTarget.value)}
                                                                autoFocus
                                                            />
                                                        ) : (
                                                            <span className="inline-block rounded-control border border-primary-200 bg-primary-50 px-2 py-1 text-xs font-bold text-primary-800 dark:border-primary-800/60 dark:bg-primary-950/50 dark:text-primary-300 tabular-nums">
                                                                {w.weight}x
                                                            </span>
                                                        )}
                                                    </td>
                                                    <td className="px-4 py-3 font-mono text-sm text-text-secondary tabular-nums" dir="ltr">
                                                        {w.current_average_usage > 0 ? `${w.current_average_usage.toFixed(3)} ${material.unit || t('inventory.units.unit', 'units')}` : '-'}
                                                    </td>
                                                    <td className="px-4 py-3">
                                                        {isEditing ? (
                                                            <button type="button" onClick={() => setEditingId(null)} className="text-xs text-text-muted hover:text-text-primary">
                                                                {t('inventory.smart_learning.actions.cancel')}
                                                            </button>
                                                        ) : (
                                                            <div className="flex gap-3">
                                                                <button
                                                                    type="button"
                                                                    onClick={() => setEditingId(w.id)}
                                                                    className="text-xs font-semibold text-primary-700 hover:underline dark:text-primary-400"
                                                                >
                                                                    {t('inventory.smart_learning.actions.edit')}
                                                                </button>
                                                                <button
                                                                    type="button"
                                                                    onClick={() => setPendingDeleteWeight(w)}
                                                                    className="text-xs font-semibold text-red-700 hover:underline dark:text-red-400"
                                                                >
                                                                    {t('inventory.smart_learning.actions.delete')}
                                                                </button>
                                                            </div>
                                                        )}
                                                    </td>
                                                </tr>
                                            );
                                        })}
                                        {isAdding && (
                                            <tr className="bg-primary-50/40 dark:bg-primary-950/20">
                                                <td className="px-4 py-3">
                                                    <select
                                                        className="w-full rounded-control border border-border bg-input p-2 text-sm text-text-primary"
                                                        value={newProcName}
                                                        onChange={(e) => setNewProcName(e.target.value)}
                                                    >
                                                        <option value="">{t('inventory.smart_learning.select_placeholder')}</option>
                                                        {allProcedures
                                                            ?.filter((p) => !weights.some((w) => w.procedure_id === p.id || w.procedure?.id === p.id))
                                                            .map((p) => (
                                                                <option key={p.id} value={p.name}>{p.name}</option>
                                                            ))}
                                                    </select>
                                                </td>
                                                <td className="px-4 py-3">
                                                    <input
                                                        type="number"
                                                        step="0.01"
                                                        min="0.01"
                                                        className="w-20 rounded-control border border-border bg-input p-2 text-center text-text-primary tabular-nums"
                                                        value={newProcWeight}
                                                        onChange={(e) => setNewProcWeight(e.target.value)}
                                                    />
                                                </td>
                                                <td className="px-4 py-3 text-center">-</td>
                                                <td className="px-4 py-3">
                                                    <Button
                                                        type="button"
                                                        size="sm"
                                                        variant="primary"
                                                        onClick={() => handleAdd(newProcName, newProcWeight)}
                                                        disabled={!newProcName || mutation.isPending}
                                                        isLoading={mutation.isPending}
                                                        aria-label={t('inventory.smart_learning.actions.save', 'Save')}
                                                    >
                                                        <Save size={16} aria-hidden="true" />
                                                    </Button>
                                                </td>
                                            </tr>
                                        )}
                                    </tbody>
                                </table>
                            </div>
                        )}

                        {!isAdding && (
                            <button
                                type="button"
                                onClick={() => setIsAdding(true)}
                                className="flex w-full items-center justify-center gap-2 rounded-card border-2 border-dashed border-border py-3 text-sm font-semibold text-text-secondary transition-colors hover:border-primary-700 hover:bg-primary-50/40 hover:text-primary-700 dark:hover:border-primary-400 dark:hover:text-primary-300"
                            >
                                <Plus size={18} aria-hidden="true" />
                                <span>{t('inventory.smart_learning.add_button')}</span>
                            </button>
                        )}

                        <div className="flex justify-end border-t border-border pt-4">
                            <Button type="button" variant="secondary" onClick={onClose}>
                                {t('inventory.smart_learning.actions.close')}
                            </Button>
                        </div>
                    </div>
                ) : null}
            </Modal>

            <ConfirmDialog
                isOpen={Boolean(pendingDeleteWeight)}
                onClose={() => setPendingDeleteWeight(null)}
                onConfirm={() => {
                    if (!pendingDeleteWeight?.id) return;
                    return deleteMutation.mutateAsync(pendingDeleteWeight.id);
                }}
                title={t('common.confirm', 'تأكيد')}
                message={t('inventory.smart_learning.delete_confirm')}
                confirmText={t('inventory.smart_learning.actions.delete')}
                cancelText={t('inventory.smart_learning.actions.cancel')}
                variant="danger"
            />
        </>
    );
};

export default SmartLearningModal;

