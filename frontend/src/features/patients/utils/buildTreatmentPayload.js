import { palmerToFdi } from '@/utils/toothUtils';

/**
 * Shared treatment payload builder extracted from legacy modal handleSave (U4D #1).
 * Used by `QuickTreatmentSheet` so that treatment saves
 * produce consistent, validated POST/PUT bodies.
 *
 * @param {Object} treatment - Current treatment state object
 * @param {Object} [context={}] - Context options
 * @param {Array} [context.consumedMaterials=[]] - Consumed material rows (`[{ material_id, quantity, ... }]`)
 * @param {Array} [context.procedures=[]] - Available clinic procedures (`[{ id, name, ... }]`)
 * @param {boolean} [context.isEditing=false] - Whether editing an existing treatment
 * @param {boolean} [context.forceSkipStock=false] - Whether to set `skip_stock_check: true`
 * @returns {Object} Normalized treatment payload ready for `onSave` (`useTreatmentOperations.handleSaveTreatment`)
 */
export function buildTreatmentPayload(
    treatment = {},
    {
        consumedMaterials = [],
        procedures = [],
        isEditing = false,
        forceSkipStock = false,
        includeConsumedMaterials = true,
    } = {},
) {
    const safeProcedures = Array.isArray(procedures) ? procedures : [];

    // Clean and validate consumed materials
    const cleanedMaterials = (consumedMaterials || [])
        .map((m) => ({
            material_id: m.material_id || m.id,
            quantity: Number.isFinite(parseFloat(m.quantity)) ? parseFloat(m.quantity) : 1,
            session_id: m.session_id || null,
            weight_score: Number.isFinite(parseFloat(m.weight_score))
                ? parseFloat(m.weight_score)
                : (Number.isFinite(parseFloat(m.weight)) ? parseFloat(m.weight) : 1.0),
            is_manual_override: m.is_manual_override || false,
            material_type: m.material_type || null,
            category_id: m.category_id || null,
        }))
        .filter((m) => m.quantity > 0 && m.material_id);

    const surfaceList = Array.isArray(treatment.surfaces) && treatment.surfaces.length > 0
        ? treatment.surfaces
        : (treatment.surface ? String(treatment.surface).replace(/[^A-Za-z]/g, '').toUpperCase().split('') : []);
    const surfaceStr = surfaceList.join('') || treatment.surface || null;
    const targetKind = surfaceList.length > 0 ? 'surface' : (treatment.target_kind || 'tooth');

    const { canals, ...restTreatment } = treatment;
    const hasCanalsField = Object.prototype.hasOwnProperty.call(treatment, 'canals');
    const normalizedCanals = Array.isArray(canals)
        ? canals
            .map((canal) => ({
                name: String(canal?.name ?? '').trim(),
                length: String(canal?.length ?? '').trim(),
            }))
            .filter((canal) => canal.name !== '' || canal.length !== '')
        : [];

    let serializedCanalLengths;
    if (normalizedCanals.length > 0) {
        serializedCanalLengths = JSON.stringify(normalizedCanals);
    } else if (hasCanalsField) {
        const existingRaw = typeof treatment.canal_lengths === 'string'
            ? treatment.canal_lengths.trim()
            : '';
        if (existingRaw) {
            let isJsonArray = false;
            try {
                isJsonArray = Array.isArray(JSON.parse(existingRaw));
            } catch {
                isJsonArray = false;
            }
            serializedCanalLengths = isJsonArray ? null : existingRaw;
        } else {
            serializedCanalLengths = null;
        }
    }

    return {
        ...restTreatment,
        patient_id: restTreatment.patient_id,
        doctor_id: restTreatment.doctor_id,
        tooth_number: palmerToFdi(restTreatment.tooth_number) || null,
        ...(Object.prototype.hasOwnProperty.call(restTreatment, 'tooth_numbers')
            ? {
                tooth_numbers: (
                    typeof restTreatment.tooth_numbers === 'string'
                    && restTreatment.tooth_numbers.trim()
                )
                    ? restTreatment.tooth_numbers.trim()
                    : null,
            }
            : {}),
        ...(Object.prototype.hasOwnProperty.call(restTreatment, 'target_roles')
            ? { target_roles: restTreatment.target_roles || null }
            : {}),
        surface: surfaceStr,
        surfaces: surfaceList.length > 0 ? surfaceList : undefined,
        target_kind: targetKind,
        clinical_work_item_id: !isEditing && restTreatment.clinical_work_item_id ? restTreatment.clinical_work_item_id : undefined,
        procedure_id: safeProcedures.find((p) => p.name === restTreatment.procedure)?.id,
        cost: parseFloat(restTreatment.cost) || 0,
        discount: parseFloat(restTreatment.discount) || 0,
        status: restTreatment.status || 'Done',
        notes: restTreatment.notes,
        canal_count: !isNaN(parseInt(restTreatment.canal_count)) ? parseInt(restTreatment.canal_count, 10) : null,
        ...(serializedCanalLengths !== undefined ? { canal_lengths: serializedCanalLengths } : {}),
        sessions: restTreatment.sessions,
        complications: restTreatment.complications,
        ...(includeConsumedMaterials ? { consumedMaterials: cleanedMaterials } : {}),
        skip_stock_check: forceSkipStock,
    };
}
