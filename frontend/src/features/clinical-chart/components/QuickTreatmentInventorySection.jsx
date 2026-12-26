import { Droplets, Package, Plus, Trash2 } from 'lucide-react';
import MaterialConsumptionPanel from '@/features/inventory/MaterialConsumptionPanel';

/** Inventory BOM summary, consumed materials list, and MaterialConsumptionPanel inside QuickTreatmentSheet. */
const QuickTreatmentInventorySection = ({
    consumedMaterials,
    setConsumedMaterials,
    availableMaterials,
    queryClient,
    treatment,
    safeProcedures,
    onOpenManualMaterial,
    disableAutoSync = false,
    isMultiToothSeparate = false,
    multiToothCount = 1,
    t,
}) => (
    <div className="space-y-2 rounded-xl border border-slate-200 bg-slate-50/50 p-3 dark:border-slate-800 dark:bg-slate-900/30">
        <div className="flex items-center justify-between">
            <h4 className="flex items-center gap-1.5 text-xs font-bold text-slate-700 dark:text-slate-300">
                <Package size={15} />
                <span>{t('quick_treatment_sheet.materials_title', 'المواد المستهلكة')}</span>
            </h4>
            <button
                type="button"
                onClick={onOpenManualMaterial}
                className="inline-flex items-center gap-1 rounded-lg bg-blue-600 px-2.5 py-1 text-[11px] font-bold text-white shadow-xs hover:bg-blue-700"
            >
                <Plus size={12} />
                <span>{t('quick_treatment_sheet.add_material', 'إضافة مادة')}</span>
            </button>
        </div>

        {consumedMaterials.length > 0 && (
            <div
                data-testid="quick-treatment-bom-summary"
                className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-indigo-200/80 bg-indigo-50/60 px-3 py-2 text-xs text-indigo-900 dark:border-indigo-900/50 dark:bg-indigo-950/30 dark:text-indigo-200"
            >
                <span className="inline-flex items-center gap-1.5 font-semibold">
                    <Package className="h-4 w-4 text-indigo-600 dark:text-indigo-400" aria-hidden="true" />
                    <span>
                        سيتم خصم {consumedMaterials.length} مواد ({consumedMaterials.length} materials will be deducted)
                        {isMultiToothSeparate && multiToothCount > 1 && (
                            <> — {t('quick_treatment_sheet.per_tooth_deduction_badge', 'لكل سن (×{{count}} أسنان)', { count: multiToothCount })}</>
                        )}
                    </span>
                </span>
                <button
                    type="button"
                    data-testid="quick-treatment-bom-details-link"
                    onClick={onOpenManualMaterial}
                    className="font-bold text-indigo-700 underline hover:text-indigo-900 dark:text-indigo-300"
                >
                    تعديل المواد / Details
                </button>
            </div>
        )}

        {isMultiToothSeparate && (
            <p
                role="note"
                data-testid="quick-treatment-multi-tooth-notice"
                className="rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-xs font-semibold text-amber-900 dark:border-amber-800/60 dark:bg-amber-950/30 dark:text-amber-200"
            >
                {t(
                    'quick_treatment_sheet.multi_tooth_materials_per_tooth_notice',
                    'تنبيه: الكميات المدخلة تُطبَّق لكل سن منفصل.'
                )}
            </p>
        )}

        {consumedMaterials.length > 0 && (
            <div className="space-y-1.5 pt-1" data-testid="quick-treatment-materials-list">
                {consumedMaterials.map((item, idx) => {
                    const mId = item.material_id || item.id;
                    const matInfo = availableMaterials.find((m) =>
                        String(m.material_id || m.id) === String(mId)
                    );
                    const matName = item.name || item.material_name || matInfo?.material_name || matInfo?.name || 'Material';
                    const isDivisible = (item.material_type || matInfo?.material_type || matInfo?.type) === 'DIVISIBLE';

                    return (
                        <div
                            key={idx}
                            className="flex items-center justify-between rounded-lg border border-slate-200 bg-white p-2 text-xs dark:border-slate-700 dark:bg-slate-800"
                        >
                            <div className="flex items-center gap-2">
                                <Droplets size={14} className="text-blue-500" />
                                <span className="font-semibold text-slate-800 dark:text-slate-200">{matName}</span>
                            </div>
                            <div className="flex items-center gap-2">
                                <span className="rounded bg-slate-100 px-2 py-0.5 font-mono text-[11px] font-bold text-slate-700 dark:bg-slate-700 dark:text-slate-300">
                                    {item.quantity} {isDivisible ? t('inventory.units.relative_weight', 'وزن') : (item.unit || 'وحدة')}
                                </span>
                                <button
                                    type="button"
                                    onClick={() => {
                                        const updated = [...consumedMaterials];
                                        updated.splice(idx, 1);
                                        setConsumedMaterials(updated);
                                    }}
                                    aria-label={`حذف ${matName} من المواد المستهلكة`}
                                    className="p-1 text-text-muted hover:text-red-500"
                                >
                                    <Trash2 size={13} />
                                </button>
                            </div>
                        </div>
                    );
                })}
            </div>
        )}

        {Boolean(queryClient && treatment.procedure) && (
            <div className="pt-1">
                <MaterialConsumptionPanel
                    key={`mat-panel-${treatment.id || 'new'}-${treatment.procedure || 'none'}`}
                    procedureId={safeProcedures.find((p) => p.name === treatment.procedure)?.id}
                    doctorId={treatment.doctor_id}
                    initialMaterials={consumedMaterials}
                    disableAutoSync={disableAutoSync}
                    onMaterialsChange={(materials) => {
                        const formatted = materials
                            .map((m) => {
                                const isCountBased = m.material_type === 'NON_DIVISIBLE' || m.material_type === 'REUSABLE';
                                const qty = isCountBased
                                    ? (Number.isFinite(parseFloat(m.quantity)) ? parseFloat(m.quantity) : 0)
                                    : m.weight;
                                return {
                                    material_id: m.material_id,
                                    quantity: qty,
                                    unit: m.base_unit,
                                    material_type: m.material_type,
                                    weight_score: m.weight,
                                    is_manual_override: m.is_manual_override,
                                    is_direct_material: Boolean(m.is_direct_material),
                                    source: 'panel',
                                    session_id: m.session_id,
                                    name: m.material_name,
                                    category_id: m.category_id ?? null,
                                };
                            })
                            .filter((m) => Number(m.quantity) > 0 && m.material_id);

                        setConsumedMaterials((prev) => {
                            const incomingMaterialIds = new Set(formatted.map((m) => String(m.material_id)));
                            const incomingCategories = new Set(
                                formatted
                                    .filter((m) => !m.is_direct_material && m.category_id != null)
                                    .map((m) => m.category_id)
                            );
                            const preservedManual = prev.filter((p) => {
                                if (p.source === 'panel') return false;
                                const pid = String(p.material_id || p.id || '');
                                if (pid && incomingMaterialIds.has(pid)) return false;
                                if (!p.is_direct_material && p.category_id != null && incomingCategories.has(p.category_id)) {
                                    return false;
                                }
                                return true;
                            });
                            return [...preservedManual, ...formatted];
                        });
                    }}
                />
            </div>
        )}
    </div>
);

export default QuickTreatmentInventorySection;
