export function parseOptionalInt(val) {
    if (val === '' || val === null || val === undefined) return null;
    const parsed = Number.parseInt(val, 10);
    return Number.isNaN(parsed) ? null : parsed;
}

export function normalizePatientVersion(rawVersion) {
    if (typeof rawVersion !== 'number' || !Number.isInteger(rawVersion) || rawVersion < 1) {
        return null;
    }
    return rawVersion;
}

export function buildPatientEditSnapshot(initialData) {
    const exactDobKnown = Boolean(
        initialData?.date_of_birth
        && initialData?.date_of_birth_precision === 'exact',
    );
    const formData = {
        name: initialData?.name || '',
        age: initialData?.age ?? '',
        phone: initialData?.phone || '',
        address: initialData?.address || '',
        medical_history: initialData?.medical_history || '',
        date_of_birth: exactDobKnown ? initialData.date_of_birth : '',
        default_price_list_id: initialData?.default_price_list_id ?? '',
        assigned_doctor_id: initialData?.assigned_doctor_id ?? '',
    };
    const normalized = {
        name: formData.name.trim(),
        age: parseOptionalInt(formData.age),
        phone: formData.phone.trim(),
        address: formData.address.trim(),
        medical_history: formData.medical_history.trim(),
        date_of_birth: exactDobKnown ? (String(formData.date_of_birth || '').trim() || null) : null,
        default_price_list_id: parseOptionalInt(formData.default_price_list_id),
        assigned_doctor_id: parseOptionalInt(formData.assigned_doctor_id),
    };
    return {
        version: normalizePatientVersion(initialData?.version),
        hasExactDob: exactDobKnown,
        formData,
        normalized,
    };
}

export function buildDirtyPatientPayload({ formData, hasExactDob, baseline, canEditClinical }) {
    const baseNorm = baseline?.normalized || {
        name: '',
        age: null,
        phone: '',
        address: '',
        medical_history: '',
        date_of_birth: null,
        default_price_list_id: null,
        assigned_doctor_id: null,
    };

    const currentNorm = {
        name: String(formData?.name ?? '').trim(),
        age: parseOptionalInt(formData?.age),
        phone: String(formData?.phone ?? '').trim(),
        address: String(formData?.address ?? '').trim(),
        medical_history: String(formData?.medical_history ?? '').trim(),
        date_of_birth: hasExactDob ? (String(formData?.date_of_birth ?? '').trim() || null) : null,
        default_price_list_id: parseOptionalInt(formData?.default_price_list_id),
        assigned_doctor_id: parseOptionalInt(formData?.assigned_doctor_id),
    };

    const dirtyFields = {};
    const scalarFields = [
        'name',
        'age',
        'phone',
        'address',
        'default_price_list_id',
        'assigned_doctor_id',
    ];

    for (const field of scalarFields) {
        if (currentNorm[field] !== baseNorm[field]) {
            dirtyFields[field] = currentNorm[field];
        }
    }

    if (canEditClinical && currentNorm.medical_history !== baseNorm.medical_history) {
        dirtyFields.medical_history = currentNorm.medical_history;
    }

    if (hasExactDob) {
        if (!baseline?.hasExactDob || currentNorm.date_of_birth !== baseNorm.date_of_birth) {
            dirtyFields.date_of_birth = currentNorm.date_of_birth;
        }
    } else if (baseline?.hasExactDob) {
        // Explicit intentional clear when user turns off exact DOB mode.
        dirtyFields.date_of_birth = null;
    }

    const payload = { ...dirtyFields };
    if (baseline?.version !== null && baseline?.version !== undefined) {
        payload.version = baseline.version;
    }

    return { payload, dirtyFields };
}
