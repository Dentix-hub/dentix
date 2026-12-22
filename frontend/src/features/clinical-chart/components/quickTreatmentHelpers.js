export const CLINICAL_SURFACES = [
    { code: 'M', label: 'M', description: 'Mesial (ميزيال)' },
    { code: 'O', label: 'O', description: 'Occlusal (أوكلوزال)' },
    { code: 'D', label: 'D', description: 'Distal (ديستال)' },
    { code: 'B', label: 'B', description: 'Buccal (باكال)' },
    { code: 'L', label: 'L', description: 'Lingual (لينجوال)' },
    { code: 'I', label: 'I', description: 'Incisal (إنسايزال)' },
    { code: 'P', label: 'P', description: 'Palatal (بالاتال)' },
];

export const TOOTH_CONDITIONS = [
    { key: 'Healthy', labelKey: 'dental_chart.status_healthy', defaultAr: 'سليم' },
    { key: 'Missing', labelKey: 'dental_chart.status_missing', defaultAr: 'مفقود' },
    { key: 'Impacted', labelKey: 'dental_chart.status_impacted', defaultAr: 'منطمر' },
    { key: 'Unerupted', labelKey: 'dental_chart.status_unerupted', defaultAr: 'غير بازغ' },
    { key: 'Retained Root', labelKey: 'dental_chart.status_retained_root', defaultAr: 'جذر متبقي' },
];

export const normalizeSheetData = (data) => {
    if (!data) return null;
    const rawSurfaces = Array.isArray(data.surfaces)
        ? data.surfaces
        : (data.surface ? String(data.surface).replace(/[^A-Za-z]/g, '').toUpperCase().split('') : []);
    return {
        ...data,
        tooth_numbers: data.tooth_numbers ?? '',
        target_roles: data.target_roles || null,
        status: data.status || 'Done',
        surface: data.surface || rawSurfaces.join(''),
        surfaces: rawSurfaces,
        target_kind: data.target_kind || (rawSurfaces.length > 0 ? 'surface' : 'tooth'),
        canals: Array.isArray(data.canals) ? data.canals : [{ name: '', length: '' }],
        canal_count: data.canal_count ?? '',
        sessions: data.sessions || '',
        complications: data.complications || '',
        notes: data.notes || '',
        diagnosis: data.diagnosis || '',
        discount: data.discount ?? '',
        treatment_sessions: Array.isArray(data.treatment_sessions) ? data.treatment_sessions : [],
    };
};

export const getClinicalLinkErrorMessage = (errorCode, t) => {
    switch (errorCode) {
        case 'CLINICAL_LINK_UNAVAILABLE':
            return t('clinical_plans.errors.link_unavailable', 'Clinical shadow mode is not active.');
        case 'CLINICAL_LINK_NOT_OPEN':
            return t('clinical_plans.errors.link_not_open', 'This planned item is already completed or closed.');
        case 'CLINICAL_LINK_CODE_MISMATCH':
            return t('clinical_plans.errors.link_code_mismatch', 'Selected procedure code does not match the planned item.');
        case 'CLINICAL_LINK_TARGET_MISMATCH':
            return t('clinical_plans.errors.link_target_mismatch', 'Selected tooth or surfaces do not match the planned item.');
        case 'CLINICAL_LINK_ALREADY_LINKED':
            return t('clinical_plans.errors.link_already_linked', 'This plan item has already been performed and linked.');
        case 'CLINICAL_LINK_CONFLICT':
            return t('clinical_plans.errors.link_conflict', 'A concurrent update occurred. Please refresh.');
        default:
            return errorCode;
    }
};

export const suggestConditionForProcedure = (procName) => {
    if (!procName) return null;
    const lower = procName.toLowerCase();
    if (lower.includes('خلع') || lower.includes('extract')) return 'Missing';
    if (lower.includes('طربوش') || lower.includes('تاج') || lower.includes('crown') || lower.includes('bridge')) return 'Crown';
    if (lower.includes('عصب') || lower.includes('endo') || lower.includes('root canal')) return 'Endo';
    if (lower.includes('حشو') || lower.includes('fill') || lower.includes('composite')) return 'Filled';
    return null;
};

export const generateIdempotencyKey = () => {
    const cryptoObj = globalThis.crypto;
    if (cryptoObj && typeof cryptoObj.randomUUID === 'function') {
        return cryptoObj.randomUUID();
    }
    if (cryptoObj && typeof cryptoObj.getRandomValues === 'function') {
        const bytes = new Uint8Array(16);
        cryptoObj.getRandomValues(bytes);
        return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    }
    return `req_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`;
};
